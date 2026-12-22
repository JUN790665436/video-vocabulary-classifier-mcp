# -*- coding: utf-8 -*-
"""MCP stdio server: local/URL video -> timestamped frames -> RapidOCR -> per-call vocabulary candidates -> Agent visual labels."""
from __future__ import annotations
import json, os, shutil, subprocess, sys
from pathlib import Path
from typing import Any
from mcp.server.mcpserver import MCPServer, Image

HERE = Path(__file__).resolve().parent
BRIDGE = HERE / "mcp_bridge.mjs"
NODE = os.environ.get("VIDEO_TOOLS_NODE") or shutil.which("node") or "node"
OUTPUT_ROOT = Path(os.environ.get("VIDEO_CLASSIFY_OUTPUT_ROOT") or (Path.home() / "video-tools-output" / "visual"))
INSTRUCTIONS = """视频视觉分类工具（serverName: video_visual）。词表不固定：每次扫描由用户随视频给出 vocabulary 或 vocabularyPath，只对该次任务有效；禁止沿用其他任务的类别。
流程：scan 返回逐帧OCR、词表命中的候选片段以及抽帧联系表图片。联系表只是候选，最终必须由你实际看返回的图片，再按词表提交 submit。
- 类别必须来自本次词表；可以多标签；看得到的画面证据和OCR原文分开表述，OCR错字可以指出但不得伪称OCR文本。
- 类别只出现在语音里或语义推测、而没有画面/OCR证据：交给 ASR 单词插件，或明确标待核，不要硬归。
- 候选片段只是 OCR 关键词子串命中的粗分段，不能不经看图直接当最终结果。"""
mcp = MCPServer(name="video_visual", version="2.0.0", instructions=INSTRUCTIONS)


def _bridge(tool: str, args: dict[str, Any], timeout: int = 2450) -> dict[str, Any]:
    env = dict(os.environ)
    env.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
    env.setdefault("VIDEO_TOOLS_PYTHON", str(Path(sys.executable)))
    env.setdefault("VIDEO_CLASSIFY_OUTPUT_ROOT", str(OUTPUT_ROOT))
    p = subprocess.run([NODE, str(BRIDGE), "engine/classify/index.js", tool], input=json.dumps(args, ensure_ascii=False).encode("utf-8"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, env=env)
    if p.returncode != 0:
        msg = p.stderr.decode("utf-8", "replace")[-3000:] or p.stdout.decode("utf-8", "replace")[-1500:]
        raise RuntimeError(msg.strip() or f"bridge exit {p.returncode}")
    try: return json.loads(p.stdout.decode("utf-8", "replace"))
    except Exception as e: raise RuntimeError("bridge returned invalid JSON: " + p.stdout.decode("utf-8", "replace")[-1000:]) from e


def _images_for(jobId: str) -> list[Image]:
    p = OUTPUT_ROOT / jobId / "scan.json"
    if not p.is_file(): return []
    scan = json.loads(p.read_text(encoding="utf-8"))
    return [Image(path=s["path"]) for s in scan.get("sheets", []) if Path(s["path"]).is_file()]


@mcp.tool(name="scan", structured_output=False, description="对本地视频/链接（优先抖音、哔哩哔哩；也接受BV号）抽帧并RapidOCR，输出逐帧OCR、词表关键词候选片段，并返回带时间码的抽帧联系表图片。词表不固定，必须随本次调用给 vocabulary（对象/数组）或 vocabularyPath（JSON绝对路径）。调用后必须实际查看返回图片，再用 submit 提交最终视觉分类。")
def scan(target: str, vocabulary: Any = None, vocabularyPath: str | None = None, intervalSeconds: float | None = None, maxFrames: int = 18) -> list[Any]:
    args: dict[str, Any] = {"target": target, "maxFrames": maxFrames}
    if vocabularyPath: args["vocabularyPath"] = vocabularyPath
    if vocabulary is not None: args["vocabulary"] = vocabulary
    if intervalSeconds is not None: args["intervalSeconds"] = intervalSeconds
    out = _bridge("video_visual_scan", args)
    return [out["text"], *_images_for(out["jobId"])]


@mcp.tool(name="read", structured_output=False, description="重新读取视觉分类任务：逐帧OCR、本次词表、关键词候选、已有最终分类，并再次返回联系表图片。")
def read(jobId: str) -> list[Any]:
    out = _bridge("video_visual_read", {"jobId": jobId})
    return [out["text"], *_images_for(jobId)]


@mcp.tool(name="submit", description="主Agent看过联系表后提交最终视觉分类：按时间片段给词表类别、实际视觉证据（必填），可带词表关键词和帧号。插件验证类别/时间/关键词/证据并写 classification.json/.md。不要把OCR候选当最终结果，也不要提交没看过的图。")
def submit(jobId: str, segments: list[dict[str, Any]], notes: str = "") -> str:
    payload: dict[str, Any] = {"jobId": jobId, "segments": segments}
    if notes: payload["notes"] = notes
    return _bridge("video_visual_submit", payload)["text"]


if __name__ == "__main__":
    mcp.run("stdio")
