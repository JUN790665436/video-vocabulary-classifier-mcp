import { spawn } from 'node:child_process'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join, dirname, basename } from 'node:path'
import { fileURLToPath } from 'node:url'
import { randomBytes } from 'node:crypto'

export const name = 'video-visual-vocab-classify'
export const inject = ['tools', 'attachments']
const HERE = dirname(fileURLToPath(import.meta.url))
const WORKER = join(HERE, 'scripts', 'visual_worker.py')
const PYTHON = process.env.VIDEO_TOOLS_PYTHON || (process.platform === 'win32' ? 'python.exe' : 'python3')
const OUTPUT_ROOT = process.env.VIDEO_CLASSIFY_OUTPUT_ROOT || join(process.env.USERPROFILE || process.env.HOME || '.', 'video-tools-output', 'visual')
const active = new Set(); const timers = new Set()

function runWorker(args, timeoutMs = 40 * 60 * 1000) {
  return new Promise((resolve, reject) => {
    if (!existsSync(PYTHON)) return reject(new Error(`找不到视频工具 Python：${PYTHON}`))
    const child = spawn(PYTHON, ['-u', WORKER, ...args], { windowsHide: true, env: { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' } })
    active.add(child); let out = '', err = ''
    child.stdout.setEncoding('utf8'); child.stderr.setEncoding('utf8')
    child.stdout.on('data', d => { out += d; if (out.length > 4 * 1024 * 1024) child.kill() })
    child.stderr.on('data', d => { err += d; if (err.length > 2 * 1024 * 1024) err = err.slice(-1024 * 1024) })
    const timer = setTimeout(() => { try { child.kill() } catch {}; reject(new Error('视频视觉扫描超时')) }, timeoutMs); timers.add(timer)
    child.on('error', e => { active.delete(child); timers.delete(timer); clearTimeout(timer); reject(new Error('无法启动视频视觉扫描进程：' + e.message)) })
    child.on('close', code => {
      active.delete(child); timers.delete(timer); clearTimeout(timer)
      let result = null
      for (const line of out.trim().split(/\r?\n/).reverse()) { try { const x = JSON.parse(line); if (x && typeof x === 'object') { result = x; break } } catch {} }
      if (code !== 0 || !result || result.ok === false) return reject(new Error(result?.error || err.trim().slice(-2600) || out.trim().slice(-1000) || ('exit ' + code)))
      resolve({ result, log: err })
    })
  })
}

function jobDir(jobId) {
  if (typeof jobId !== 'string' || !/^[A-Za-z0-9_-]{4,80}$/.test(jobId)) throw new Error('jobId 格式不对')
  return join(OUTPUT_ROOT, jobId)
}
function load(jobId) {
  const dir = jobDir(jobId)
  const scanPath = join(dir, 'scan.json')
  if (!existsSync(scanPath)) throw new Error('找不到视觉扫描任务：' + jobId)
  const scan = JSON.parse(readFileSync(scanPath, 'utf8'))
  let final = null; try { final = JSON.parse(readFileSync(join(dir, 'classification.json'), 'utf8')) } catch {}
  return { dir, scan, final }
}
function fmt(t) { t = Number(t) || 0; const m = Math.floor(t / 60), s = t - m * 60; return `${String(m).padStart(2, '0')}:${s.toFixed(2).padStart(5, '0')}` }
function scanText(scan, dir, final = null) {
  const lines = []
  lines.push(`jobId: ${scan.job_id}`)
  lines.push(`标题: ${scan.source?.title || '(未知)'}　来源: ${scan.source?.webpage_url || scan.source?.local_path || ''}`)
  lines.push(`时长: ${scan.duration}s　抽帧: ${scan.frames.length} 帧 / 间隔 ${scan.intervalSeconds}s（中心时刻起每帧覆盖约 ±${(scan.intervalSeconds / 2).toFixed(2)}s）　OCR: RapidOCR　耗时: ${scan.elapsedSeconds}s`)
  lines.push(`状态: ${final ? 'reviewed（已有最终分类）' : 'pending（待Agent看联系表并提交分类）'}`)
  lines.push('词表: ' + scan.vocabulary.map(v => `${v.category} ← ${v.keywords.join('、')}`).join('； '))
  lines.push('--- 逐帧 OCR（可直接核对词表命中）---')
  for (const f of scan.frames) {
    const hits = f.vocabHits?.length ? '　命中: ' + [...new Set(f.vocabHits.map(h => h.category + '/' + h.keyword))].join(', ') : ''
    lines.push(`#${String(f.index).padStart(2, '0')} ${fmt(f.time)} [${fmt(f.windowStart)}–${fmt(f.windowEnd)}] OCR: ${f.ocrText || '(未识别到文字)'}${hits}`)
  }
  lines.push('--- OCR 关键词候选片段（规则命中，仅供辅助，不是最终标签）---')
  if (!scan.candidateSegments.length) lines.push('(词表关键词在OCR中没有命中)')
  for (const c of scan.candidateSegments) lines.push(`${fmt(c.start)}–${fmt(c.end)} | ${c.category} | 关键词 ${c.keywords.join('、')} | 帧 ${c.frames.join(',')}`)
  lines.push('画面内容无法只靠OCR判断的，请看所附抽帧联系表。联系表文件: ' + scan.sheets.map(s => s.path).join(' ; '))
  if (final) {
    lines.push('--- 最终复核分类 ---')
    for (const s of final.segments) lines.push(`${fmt(s.start)}–${fmt(s.end)} | ${s.categories.join(' / ')} | 证据: ${s.evidence}${s.keywords?.length ? ' | 词表关键词: ' + s.keywords.join('、') : ''}`)
  } else {
    lines.push(`下一步：实际查看联系表后用 video_visual_submit 提交最终 labels（须用词表里的类别名；画面无文字的类别也必须靠视觉理解判），分类结果会写 ${join(dir, 'classification.json')} 与 ${join(dir, 'classification.md')}。`)
  }
  return lines.join('\n')
}
async function saveSheetRefs(ctx, scan) {
  const refs = []; const warnings = []
  for (const s of scan.sheets) {
    try { refs.push(await ctx.attachments.saveImage({ data: readFileSync(s.path), mediaType: 'image/jpeg', name: basename(s.path) })) }
    catch (e) { warnings.push(`联系表 ${s.path} 转附件失败: ${e?.message || e}`) }
  }
  return { refs, warnings }
}
function outputRender(args, v) { return [...(v.images || []).map(attachment => ({ type: 'image', attachment })), { type: 'text', text: v.text }] }
const OUTPUT = { type: 'object', additionalProperties: true, required: ['text'], properties: { text: { type: 'string' }, images: { type: 'array', items: { type: 'object' } } } }

export function apply(ctx) {
  const disposers = []
  const scanTool = {
    name: 'video_visual_scan',
    description: '给视频做视觉分类的第一步：本地视频/链接（优先抖音、哔哩哔哩）→抽帧→RapidOCR→词表关键词命中→生成带时间码的抽帧联系表图片。工具同时把联系表作为图片给主Agent，让主Agent主动看图理解；OCR命中只生成候选片段，最终类别必须由Agent查看后提交。',
    parameters: {
      type: 'object', additionalProperties: false, required: ['target'], properties: {
        target: { type: 'string', description: '本地视频绝对路径，或抖音/哔哩哔哩链接 / B站BV号。' },
        vocabularyPath: { type: 'string', description: '词表 JSON 文件的绝对路径。格式：[{"category":"战斗","keywords":["攻击","技能"],"description":"可选"}]，也接受 {"战斗":["攻击","技能"]}。与 vocabulary 二选一。' },
        vocabulary: { description: '也可以直接传词表对象或类别数组，格式同 vocabularyPath。' },
        intervalSeconds: { type: 'number', description: '可选：抽帧间隔秒。默认按时长/maxFrames 自动取；设置后也会保证不超过 maxFrames。' },
        maxFrames: { type: 'integer', description: '最大抽帧数，默认18，范围1–60。越多看得越细、联系表图片越多。' },
      },
    },
    output: { schema: OUTPUT, render: outputRender },
    async execute(args) {
      if (!args || typeof args.target !== 'string' || !args.target.trim()) throw new Error('target 必填')
      let vocabObj = args.vocabulary
      if (args.vocabularyPath) { if (!existsSync(args.vocabularyPath)) throw new Error('vocabularyPath 文件不存在: ' + args.vocabularyPath); vocabObj = JSON.parse(readFileSync(args.vocabularyPath, 'utf8')) }
      if (vocabObj === undefined || vocabObj === null) throw new Error('必须提供 vocabularyPath 或 vocabulary（词表决定分类标签）')
      mkdirSync(OUTPUT_ROOT, { recursive: true })
      const jobId = 'v' + new Date().toISOString().replace(/[-:.TZ]/g, '').slice(0, 14) + '-' + randomBytes(3).toString('hex')
      const dir = jobDir(jobId); mkdirSync(dir, { recursive: true })
      const vp = join(dir, 'input_vocabulary.json'); writeFileSync(vp, JSON.stringify(vocabObj, null, 2), 'utf8')
      const wargs = ['--target', args.target, '--job', dir, '--job-id', jobId, '--vocab', vp, '--max-frames', String(args.maxFrames || 18)]
      if (args.intervalSeconds && args.intervalSeconds > 0) wargs.push('--interval', String(args.intervalSeconds))
      const { result } = await runWorker(wargs)
      const scan = JSON.parse(readFileSync(join(dir, 'scan.json'), 'utf8'))
      const { refs, warnings } = await saveSheetRefs(ctx, scan)
      let text = scanText(scan, dir) + `\n输出目录: ${dir}`
      if (warnings.length) text += '\n附件警告: ' + warnings.join(' ; ')
      return { text, images: refs, jobId, status: 'pending', title: scan.source?.title || result.title, duration: scan.duration, frames: scan.frames.length }
    },
  }

  const readTool = {
    name: 'video_visual_read',
    description: '重新读取一个视觉分类任务的抽帧OCR、词表命中、候选片段与最终分类；会再次附上联系表图片供主Agent看图。',
    parameters: { type: 'object', additionalProperties: false, required: ['jobId'], properties: { jobId: { type: 'string', description: 'video_visual_scan 返回的 jobId。' } } },
    output: { schema: OUTPUT, render: outputRender },
    async execute(args) {
      if (!args || typeof args.jobId !== 'string') throw new Error('jobId 必填')
      const { dir, scan, final } = load(args.jobId)
      const { refs, warnings } = await saveSheetRefs(ctx, scan)
      let text = scanText(scan, dir, final)
      if (warnings.length) text += '\n附件警告: ' + warnings.join(' ; ')
      return { text, images: refs, jobId: args.jobId }
    },
  }

  const submitTool = {
    name: 'video_visual_submit',
    description: '主Agent查看联系表/OCR后提交最终视觉分类。按时间片段给类别名（必须来自词表）和你看图的证据说明；插件校验后写 classification.json/.md。没看过图不要提交。',
    parameters: {
      type: 'object', additionalProperties: false, required: ['jobId', 'segments'], properties: {
        jobId: { type: 'string', description: '扫描任务 id。' },
        notes: { type: 'string', description: '可选：整体判断说明（看了哪些联系表、视觉/OCR怎么对照词表）。' },
        segments: { type: 'array', description: '按时间排序的最终片段；每个片段至少1个词表类别。', items: { type: 'object', additionalProperties: false, required: ['start', 'end', 'categories', 'evidence'], properties: {
          start: { type: 'number', description: '片段开始秒。' }, end: { type: 'number', description: '片段结束秒。' },
          categories: { type: 'array', items: { type: 'string' }, description: '词表里的类别名；可多标签。' },
          evidence: { type: 'string', description: '主动视觉理解的证据：画面里看到什么/OCR读到了什么；不要写空话。' },
          keywords: { type: 'array', items: { type: 'string' }, description: '可选：实际依据的词表关键词（OCR/画面文字）。' },
          frames: { type: 'array', items: { type: 'integer' }, description: '可选：支持该片段的帧号。' },
        } } },
      },
    },
    output: { schema: OUTPUT, render: outputRender },
    async execute(args) {
      if (!args || typeof args.jobId !== 'string') throw new Error('jobId 必填')
      if (!Array.isArray(args.segments) || args.segments.length === 0) throw new Error('segments 必须是非空数组：至少一个带类别和时间范围的片段')
      const { dir, scan } = load(args.jobId)
      const validCats = new Set(scan.vocabulary.map(v => v.category)); const validFrames = new Set(scan.frames.map(f => f.index))
      const cleaned = []
      for (const [i, s] of args.segments.entries()) {
        if (!s || typeof s.start !== 'number' || typeof s.end !== 'number' || !Number.isFinite(s.start) || !Number.isFinite(s.end)) throw new Error(`segments[${i}] 需有数字 start/end`)
        if (s.end <= s.start) throw new Error(`segments[${i}] end 必须大于 start`)
        if (s.start < 0 || s.end > scan.duration + 0.25) throw new Error(`segments[${i}] 超出视频时长 ${scan.duration}s`)
        if (!Array.isArray(s.categories) || s.categories.length === 0) throw new Error(`segments[${i}] categories 必须是非空数组`)
        const cats = [...new Set(s.categories.map(x => String(x).trim()).filter(Boolean))]
        for (const c of cats) if (!validCats.has(c)) throw new Error(`segments[${i}] 用了词表里没有的类别: ${c}`)
        if (typeof s.evidence !== 'string' || !s.evidence.trim()) throw new Error(`segments[${i}] evidence 必须说明实际看到的画面/OCR证据`)
        let fr = undefined
        if (s.frames !== undefined) { if (!Array.isArray(s.frames) || s.frames.some(x => !Number.isInteger(x) || !validFrames.has(x))) throw new Error(`segments[${i}] frames 含无效帧号`); fr = [...new Set(s.frames)] }
        let kws = undefined
        if (s.keywords !== undefined) { if (!Array.isArray(s.keywords)) throw new Error(`segments[${i}] keywords 必须是数组`); kws = [...new Set(s.keywords.map(x => String(x).trim()).filter(Boolean))]; for (const k of kws) { if (!scan.vocabulary.some(v => cats.includes(v.category) && v.keywords.includes(k))) throw new Error(`segments[${i}] 关键词「${k}」不在所属类别的词表里`) } }
        const inRange = scan.frames.filter(f => f.time >= s.start && f.time <= s.end)
        const ocrHits = inRange.flatMap(f => (f.vocabHits || []).map(h => ({ frame: f.index, time: f.time, ...h })))
        cleaned.push({ start: +s.start.toFixed(3), end: +s.end.toFixed(3), categories: cats, evidence: s.evidence.trim(), ...(kws ? { keywords: kws } : {}), ...(fr ? { frames: fr } : {}), coveredFrames: inRange.map(f => f.index), ocrKeywordHits: ocrHits })
      }
      cleaned.sort((a, b) => a.start - b.start || a.end - b.end)
      const final = { schema_version: 1, job_id: args.jobId, status: 'reviewed', submitted_at: new Date().toISOString(), title: scan.source?.title || '', duration: scan.duration, vocabulary: scan.vocabulary, notes: typeof args.notes === 'string' ? args.notes.trim() : '', segments: cleaned, sourceOCRKeywordCandidateSegments: scan.candidateSegments }
      writeFileSync(join(dir, 'classification.json'), JSON.stringify(final, null, 2), 'utf8')
      const md = ['# 视频视觉分类结果', '', `- jobId: ${args.jobId}`, `- 标题: ${final.title || '(未知)'}`, `- 时长: ${fmt(scan.duration)}`, `- 词表: ${scan.vocabulary.map(v => v.category).join('、')}`, '', '| 起止 | 类别 | 视觉/OCR证据 | 关键词 |', '|---|---|---|---|', ...cleaned.map(s => `| ${fmt(s.start)}–${fmt(s.end)} | ${s.categories.join(' / ')} | ${s.evidence.replace(/\|/g, '\\|').replace(/\n/g, ' ')} | ${(s.keywords || []).join('、') || '—'} |`), '', `说明: ${final.notes || '(无)'}`, '']
      writeFileSync(join(dir, 'classification.md'), md.join('\n'), 'utf8')
      const text = `最终分类已保存 · jobId ${args.jobId} · 共 ${cleaned.length} 段\n` + cleaned.map(s => `${fmt(s.start)}–${fmt(s.end)} | ${s.categories.join(' / ')} | ${s.evidence}`).join('\n') + `\n文件: ${join(dir, 'classification.json')} / ${join(dir, 'classification.md')}`
      return { text, images: [], jobId: args.jobId, status: 'reviewed', segmentCount: cleaned.length, files: { json: join(dir, 'classification.json'), md: join(dir, 'classification.md') } }
    },
  }

  disposers.push(ctx.tools.register(scanTool), ctx.tools.register(readTool), ctx.tools.register(submitTool))
  return () => { for (const t of timers) clearTimeout(t); timers.clear(); for (const c of active) { try { c.kill() } catch {} } active.clear(); for (const d of disposers.reverse()) { try { d?.() } catch {} } }
}
