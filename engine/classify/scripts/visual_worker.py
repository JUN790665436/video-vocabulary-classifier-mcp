# -*- coding: utf-8 -*-
"""One-shot visual scan: local/URL video -> sample frames -> RapidOCR -> contact sheets.
Vocabulary keyword hits are deterministic candidates only; the Agent must inspect the
contact sheets and submit final labels separately.
"""
import argparse, contextlib, json, math, os, re, subprocess, sys, time, traceback, unicodedata
from pathlib import Path

FFMPEG = os.environ.get("VIDEO_TOOLS_FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("VIDEO_TOOLS_FFPROBE", "ffprobe")
MEDIA_SKIP = (".info.json", ".srt", ".vtt", ".ass", ".description", ".json", ".part", ".ytdl", ".jpg", ".jpeg", ".webp", ".png")


def log(*a):
    print("[video-classify]", *a, file=sys.stderr, flush=True)


def run_cmd(args, timeout=900):
    p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


def pick_url(text):
    s = text.strip()
    m = re.search(r"https?://[^\s，。；;）)< >\"']+", s)
    if m: return m.group(0)
    m = re.search(r"\b(BV[0-9A-Za-z]{10})\b", s)
    if m: return "https://www.bilibili.com/video/" + m.group(1)
    return None


def probe_duration(path):
    rc, out, err = run_cmd([FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)], timeout=60)
    if rc != 0: raise RuntimeError("ffprobe failed: " + err[-500:])
    return round(float(json.loads(out)["format"]["duration"]), 3)


def resolve_target(target, job_dir):
    text = target.strip(); url = pick_url(text); meta = {"target": text, "input_kind": "url" if url else "local"}
    if url:
        outtmpl = os.path.join(job_dir, "source.%(ext)s")
        cmd = [sys.executable, "-m", "yt_dlp", "--no-playlist", "--no-progress", "--newline", "--retries", "3", "--fragment-retries", "3", "--merge-output-format", "mp4", "-f", "bv*+ba/b", "--write-info-json", "--no-clean", "-o", outtmpl]
        cookies = os.environ.get("VIDEO_TOOLS_COOKIES")
        if cookies and os.path.isfile(cookies): cmd += ["--cookies", cookies]
        cmd.append(url); log("downloading", url)
        t0 = time.time(); rc, out, err = run_cmd(cmd, timeout=1800)
        if rc != 0: raise RuntimeError("yt-dlp download failed (B站/抖音链接可能需要登录 Cookie 或链接失效): " + (err + "\n" + out)[-2500:])
        candidates = [p for p in Path(job_dir).iterdir() if p.is_file() and p.name.startswith("source.") and not p.name.lower().endswith(MEDIA_SKIP) and not p.name.endswith(".part")]
        if not candidates: raise RuntimeError("yt-dlp finished but no media file found")
        media = max(candidates, key=lambda p: p.stat().st_size)
        meta.update({"webpage_url": url, "downloaded_path": str(media), "download_seconds": round(time.time() - t0, 1)})
        info_files = list(Path(job_dir).glob("source*.info.json"))
        if info_files:
            try:
                inf = json.loads(info_files[0].read_text(encoding="utf-8"))
                meta.update({k: inf.get(k) for k in ("title", "uploader", "description", "extractor_key", "duration", "webpage_url") if inf.get(k) is not None})
            except Exception as e: log("info json failed", repr(e))
        return media, meta
    p = Path(text.strip('"').strip("'")).expanduser()
    if not p.is_absolute(): raise ValueError("本地视频请传绝对路径: " + text)
    if not p.is_file(): raise FileNotFoundError("本地视频不存在: " + str(p))
    meta.update({"local_path": str(p), "title": p.stem})
    return p, meta


def norm(s):
    s = unicodedata.normalize("NFKC", str(s)).lower()
    return re.sub(r"[\W_]+", "", s, flags=re.UNICODE)


def load_vocab(path):
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        if "categories" in raw: raw = raw["categories"]
        else: raw = [{"category": k, "keywords": v} for k, v in raw.items()]
    if not isinstance(raw, list): raise ValueError("词表格式：数组 [{category, keywords, description?}] 或对象 {类别:[关键词...]}")
    vocab = []
    for item in raw:
        if not isinstance(item, dict): raise ValueError("词表每一项必须是对象")
        cat = item.get("category") or item.get("name") or item.get("label"); kws = item.get("keywords") or item.get("words") or []
        if isinstance(kws, str): kws = [kws]
        if not cat or not isinstance(cat, str): raise ValueError("词表类别名缺失")
        clean = []
        for kw in kws:
            if isinstance(kw, str) and kw.strip() and kw.strip() not in clean: clean.append(kw.strip())
        if not clean: raise ValueError("类别没有关键词: " + cat)
        vocab.append({"category": cat.strip(), "keywords": clean, **({"description": item.get("description")} if item.get("description") else {})})
    if not vocab: raise ValueError("词表为空")
    if len({v["category"] for v in vocab}) != len(vocab): raise ValueError("词表类别名重复")
    return vocab


def ocr_engine():
    with contextlib.redirect_stdout(sys.stderr):
        from rapidocr_onnxruntime import RapidOCR
        return RapidOCR()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", required=True); ap.add_argument("--job", required=True); ap.add_argument("--job-id", required=True)
    ap.add_argument("--vocab", required=True); ap.add_argument("--interval", type=float, default=0); ap.add_argument("--max-frames", type=int, default=18)
    a = ap.parse_args()
    job = Path(a.job); job.mkdir(parents=True, exist_ok=True); frames_dir = job / "frames"; frames_dir.mkdir(exist_ok=True)
    t0 = time.time()
    try:
        vocab = load_vocab(a.vocab)
        media, meta = resolve_target(a.target, job)
        duration = probe_duration(media)
        max_frames = max(1, min(60, a.max_frames))
        req_interval = a.interval if a.interval and a.interval > 0 else max(1.0, duration / max_frames)
        interval = max(req_interval, duration / max_frames)
        n = max(1, min(max_frames, int(math.ceil(duration / interval))))
        times = [round(min(duration - 0.05, i * interval + interval / 2.0), 3) for i in range(n)]
        log("duration %.1fs, %d frames every %.2fs" % (duration, n, interval))
        engine = ocr_engine(); frames = []
        for i, t in enumerate(times, 1):
            fp = frames_dir / f"frame_{i:03d}.jpg"
            rc, out, err = run_cmd([FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-ss", str(t), "-i", str(media), "-frames:v", "1", "-vf", "scale='min(960,iw)':-2", "-q:v", "2", str(fp)], timeout=120)
            if rc != 0 or not fp.exists() or fp.stat().st_size == 0: raise RuntimeError(f"抽帧失败 @{t}s: {err[-500:]}")
            ocr_lines = []; ocr_items = []
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    res, _elapse = engine(str(fp))
                for row in res or []:
                    if not isinstance(row, (list, tuple)) or len(row) < 3: continue
                    txt = str(row[1]).strip()
                    try: score = float(row[2])
                    except Exception: score = 0.0
                    if txt and score >= 0.25:
                        ocr_lines.append(txt); ocr_items.append({"text": txt, "score": round(score, 3)})
            except Exception as e:
                log("OCR failed at frame", i, repr(e)); ocr_items.append({"error": str(e)})
            frames.append({"index": i, "time": t, "windowStart": round(max(0.0, t - interval / 2.0), 3), "windowEnd": round(min(duration, t + interval / 2.0), 3), "framePath": str(fp), "ocrText": " ".join(ocr_lines), "ocrItems": ocr_items})
            log("frame %d/%d @%.1fs OCR %d lines" % (i, n, t, len(ocr_lines)))
        from PIL import Image, ImageDraw, ImageFont
        cw, ch, lh, cols, rows = 480, 270, 32, 3, 2
        try: font = ImageFont.truetype(r"C:\\Windows\\Fonts\\msyhbd.ttc", 20)
        except Exception: font = ImageFont.load_default()
        sheets = []
        for si in range(0, len(frames), cols * rows):
            group = frames[si:si + cols * rows]
            sheet = Image.new("RGB", (cols * cw, rows * (ch + lh)), (18, 20, 28)); d = ImageDraw.Draw(sheet)
            for j, fr in enumerate(group):
                r, c = divmod(j, cols); x0 = c * cw; y0 = r * (ch + lh)
                im = Image.open(fr["framePath"]).convert("RGB"); im.thumbnail((cw, ch), Image.Resampling.LANCZOS)
                sheet.paste(im, (x0 + (cw - im.width) // 2, y0 + (ch - im.height) // 2))
                label = f"#{fr['index']:02d}   {fr['time']:.2f}s   [{fr['windowStart']:.1f}–{fr['windowEnd']:.1f}s]"
                d.text((x0 + 8, y0 + ch + 3), label, font=font, fill=(245, 246, 250))
            sp = frames_dir / f"sheet_{len(sheets) + 1:03d}.jpg"; sheet.save(sp, "JPEG", quality=90); sheets.append({"index": len(sheets) + 1, "path": str(sp), "frames": [f["index"] for f in group]})
        for fr in frames:
            nt = norm(fr["ocrText"]); hits = []
            for cat in vocab:
                for kw in cat["keywords"]:
                    nk = norm(kw)
                    if nk and nk in nt: hits.append({"category": cat["category"], "keyword": kw})
            fr["vocabHits"] = hits
        candidate = []
        for cat in vocab:
            cat_name = cat["category"]; hit_frames = [fr for fr in frames if any(h["category"] == cat_name for h in fr["vocabHits"])]
            if not hit_frames: continue
            groups = []; cur = [hit_frames[0]]
            for fr in hit_frames[1:]:
                if fr["index"] == cur[-1]["index"] + 1: cur.append(fr)
                else: groups.append(cur); cur = [fr]
            groups.append(cur)
            for g in groups:
                kws = []
                for fr in g:
                    for h in fr["vocabHits"]:
                        if h["category"] == cat_name and h["keyword"] not in kws: kws.append(h["keyword"])
                candidate.append({"category": cat_name, "start": g[0]["windowStart"], "end": g[-1]["windowEnd"], "frames": [f["index"] for f in g], "keywords": kws, "basis": "OCR关键词命中，待Agent视觉复核"})
        candidate.sort(key=lambda x: (x["start"], x["category"]))
        scan = {"schema_version": 1, "job_id": a.job_id, "created_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"), "source": meta, "duration": duration, "intervalSeconds": round(interval, 3), "requestedInterval": a.interval, "maxFrames": max_frames, "engine": "ffmpeg + RapidOCR (onnxruntime CPU)", "vocabulary": vocab, "frames": frames, "sheets": sheets, "ocrKeywordHits": [{"frame": f["index"], "time": f["time"], **h} for f in frames for h in f["vocabHits"]], "candidateSegments": candidate, "elapsedSeconds": round(time.time() - t0, 1)}
        (job / "scan.json").write_text(json.dumps(scan, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"ok": True, "jobId": a.job_id, "jobDir": str(job), "title": meta.get("title") or Path(str(media)).stem, "duration": duration, "frames": len(frames), "sheets": sheets, "candidateCount": len(candidate), "hitCount": len(scan["ocrKeywordHits"]), "elapsedSeconds": scan["elapsedSeconds"]}, ensure_ascii=False))
    except Exception as e:
        log("FAILED", repr(e)); print(traceback.format_exc(), file=sys.stderr)
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)); sys.exit(1)


if __name__ == "__main__":
    main()
