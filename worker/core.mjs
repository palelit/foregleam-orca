// 微明额度桥 Orca 插件：不依赖 Orca 的纯逻辑（找 Python、调用额度桥、解析状态、watchdog 判断）。
// 有单元测试：node --test test/

import { spawn } from 'node:child_process'
import { existsSync, readFileSync, statSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

export const MIN_PYTHON = [3, 9]

/** 各平台依次尝试的 Python 命令。 */
export function pythonCandidates(platform = process.platform, configured = '') {
  const list = []
  if (configured && configured.trim()) list.push([configured.trim()])
  if (platform === 'win32') list.push(['py', '-3'], ['python'], ['python3'])
  else list.push(['python3'], ['python'])
  return list
}

const PROBE = [
  'import importlib.util as u, json, sys',
  'print(json.dumps({"exe": sys.executable, "version": list(sys.version_info[:3]),',
  ' "crypto": u.find_spec("cryptography") is not None, "qrcode": u.find_spec("qrcode") is not None}))'
].join('\n')

/** 运行一个进程，收集输出。不经过 shell。timeout 毫秒。 */
export function runProcess(cmd, args, { timeout = 30000, input = null, env = {}, cwd } = {}) {
  return new Promise((resolvePromise) => {
    let child
    try {
      child = spawn(cmd, args, {
        cwd,
        windowsHide: true,
        stdio: ['pipe', 'pipe', 'pipe'],
        env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1', PYTHONIOENCODING: 'utf-8', ...env }
      })
    } catch (error) {
      resolvePromise({ code: -1, stdout: '', stderr: String(error?.message || error), error: 'spawn' })
      return
    }
    const out = []
    const err = []
    let done = false
    const finish = (result) => {
      if (done) return
      done = true
      clearTimeout(timer)
      resolvePromise(result)
    }
    const timer = setTimeout(() => {
      try { child.kill() } catch {}
      finish({ code: -1, stdout: Buffer.concat(out).toString('utf8'), stderr: Buffer.concat(err).toString('utf8'), error: 'timeout' })
    }, timeout)
    child.stdout.on('data', (d) => out.push(d))
    child.stderr.on('data', (d) => err.push(d))
    child.on('error', (e) => finish({ code: -1, stdout: '', stderr: String(e?.message || e), error: e?.code === 'ENOENT' ? 'not-found' : 'spawn' }))
    child.on('close', (code) => finish({ code, stdout: Buffer.concat(out).toString('utf8'), stderr: Buffer.concat(err).toString('utf8') }))
    child.stdin.on('error', () => {})
    if (input != null) child.stdin.end(input)
    else child.stdin.end()
  })
}

export function versionOk(version, min = MIN_PYTHON) {
  if (!Array.isArray(version)) return false
  const [a = 0, b = 0] = version
  return a > min[0] || (a === min[0] && b >= min[1])
}

/** 依次试候选命令。优先装了 cryptography 的；都没有就返回第一个版本够的（面板提示装依赖）。 */
export async function findPython({ configured = '', platform = process.platform, run = runProcess } = {}) {
  const tried = []
  let fallback = null
  for (const cand of pythonCandidates(platform, configured)) {
    const [cmd, ...pre] = cand
    const res = await run(cmd, [...pre, '-c', PROBE], { timeout: 15000 })
    let info = null
    if (res.code === 0) {
      try { info = parseJsonOutput(res.stdout) } catch {}
    }
    if (!info || !info.exe) {
      tried.push({ cmd: cand.join(' '), ok: false })
      continue
    }
    const entry = { cmd: cand.join(' '), ok: versionOk(info.version), exe: info.exe, version: info.version, crypto: !!info.crypto, qrcode: !!info.qrcode }
    tried.push(entry)
    if (!entry.ok) continue
    if (entry.crypto) return { ...entry, found: true, tried }
    fallback = fallback || entry
  }
  if (fallback) return { ...fallback, found: true, tried }
  return { found: false, ok: false, tried }
}

/** 额度桥输出一个 JSON 对象；取最后一个以 { 开头的完整对象。 */
export function parseJsonOutput(stdout) {
  const text = String(stdout || '').trim()
  if (!text) throw new Error('empty output')
  try { return JSON.parse(text) } catch {}
  const start = text.lastIndexOf('\n{')
  if (start >= 0) return JSON.parse(text.slice(start + 1))
  throw new Error('no json in output')
}

/** 插件自带的额度桥，或设置里指定的外部路径（文件或文件夹）。 */
export function resolveBridge(pluginRoot, configured = '') {
  if (configured && configured.trim()) {
    let p = resolve(configured.trim())
    try {
      if (statSync(p).isDirectory()) p = join(p, 'quota_bridge.py')
    } catch {}
    return { entry: p, external: true, exists: existsSync(p), version: null }
  }
  const entry = join(pluginRoot, 'bridge', 'quota_bridge.py')
  let version = null
  try { version = JSON.parse(readFileSync(join(pluginRoot, 'bridge', 'BUNDLE.json'), 'utf8')).version || null } catch {}
  return { entry, external: false, exists: existsSync(entry), version }
}

/** start / watchdog 要带的参数。 */
export function serveArgs(settings = {}) {
  const port = Number.isInteger(settings.lanPort) ? settings.lanPort : 4188
  const args = ['--port', String(port)]
  if (settings.lanEnabled === false) args.push('--no-lan')
  return args
}

// ---------------------------------------------------------------- 语言
// 额度桥算好的 status.lang.effective 为准（用户设置 > WEIMING_HOST_LANG > 系统语言）；还没读到状态时看系统语言。

/** 语言标记 → 'zh' / 'en'；空的或认不出返回 null。zh 开头（含繁体）都算中文。 */
export function normalizeLang(tag) {
  if (typeof tag !== 'string' || !tag.trim()) return null
  const t = tag.trim().toLowerCase().replace(/_/g, '-')
  if (['c', 'posix', 'auto'].includes(t)) return null
  return t.startsWith('zh') ? 'zh' : 'en'
}

/** 系统语言标记（Orca 没有自己的语言设置，用系统的）。 */
export function systemLocale() {
  try { return Intl.DateTimeFormat().resolvedOptions().locale || '' } catch { return '' }
}

/** 界面用的语言。 */
export function uiLang(status, fallbackTag = systemLocale()) {
  const effective = status?.lang?.effective
  if (effective === 'zh' || effective === 'en') return effective
  return normalizeLang(fallbackTag) || 'en'
}

const pick = (lang, zh, en) => (lang === 'en' ? en : zh)

export function relativeTime(iso, now = Date.now(), lang = 'zh') {
  const t = Date.parse(iso || '')
  if (!Number.isFinite(t)) return ''
  const s = Math.max(0, Math.round((now - t) / 1000))
  if (s < 60) return pick(lang, '刚刚', 'just now')
  if (s < 3600) return pick(lang, `${Math.floor(s / 60)}分钟前`, `${Math.floor(s / 60)} min ago`)
  if (s < 86400) return pick(lang, `${Math.floor(s / 3600)}小时前`, `${Math.floor(s / 3600)} h ago`)
  return pick(lang, `${Math.floor(s / 86400)}天前`, `${Math.floor(s / 86400)} d ago`)
}

const STALE_UPLOAD_MS = 45 * 60 * 1000 // 30 分钟心跳 + 余量

function clock(iso) {
  const t = Date.parse(iso || '')
  if (!Number.isFinite(t)) return ''
  const d = new Date(t)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

/**
 * 状态栏文字。返回 { text, tone, icon, tooltip, level }，level: ok / warn / error / off。
 * ctx: { python, bridge, startError, userStopped }；lang: 'zh' / 'en'
 */
export function summarize(status, ctx = {}, now = Date.now(), lang = 'zh') {
  const { python, bridge, startError, userStopped } = ctx
  const L = (zh, en) => pick(lang, zh, en)
  const brand = L('微明', 'Foregleam')
  const item = (level, text, tone, tooltip, icon = 'cloud') => ({ level, text: `${brand} ${text}`, tone, icon, tooltip })
  if (python && !python.found) return item('error', L('⚠ 未找到 Python', '⚠ Python not found'), 'danger', L('需要 Python 3.9 以上，打开微明面板查看', 'Needs Python 3.9 or later; open the Foregleam panel'))
  if (bridge && !bridge.exists) return item('error', L('⚠ 找不到额度桥', '⚠ Bridge missing'), 'danger', L('插件里没有 bridge/，或外部路径不对', 'The plugin has no bridge/, or the external path is wrong'))
  if (!status) return item('warn', '…', 'neutral', L('正在检查额度桥', 'Checking the bridge'))
  if (!status.running) {
    if (userStopped) return item('off', L('已停止', 'stopped'), 'neutral', L('在微明面板里点「启动」', 'Click Start in the Foregleam panel'), 'pause')
    if (startError) return item('error', `⚠ ${startError.short || L('启动失败', 'failed to start')}`, 'danger', startError.message || L('额度桥启动失败', 'The bridge failed to start'))
    return item('warn', L('未运行', 'not running'), 'warning', L('额度桥没有在运行', 'The bridge is not running'))
  }
  const dav = status.webdav || {}
  const lan = status.lan || {}
  const up = dav.lastUpload
  const name = dav.providerName || L('网盘', 'cloud drive')
  const failing = (status.plugins || []).filter((p) => p.enabled && p.ok === false).map((p) => p.id)
  const extra = failing.length ? L(`；读取失败：${failing.join('、')}`, `; failed to read: ${failing.join(', ')}`) : ''
  if (dav.configured) {
    if (!up) return item('warn', L('↻ 等待首次同步', '↻ waiting for first sync'), 'neutral', L('第一轮读取完成后上传', 'Uploads after the first read') + extra)
    if (!up.ok) {
      if (up.reason === 'rate' || up.http === 429) {
        const at = clock(up.retryAt)
        return item('warn', L('⏳ 网盘限流', '⏳ drive rate limited'), 'warning',
          L(`${name}暂时限流，不是配置问题，${at ? at + ' ' : '稍后'}自动重试`, `${name} is rate limiting; your settings are fine. Retrying ${at ? 'at ' + at : 'shortly'}`))
      }
      if (up.reason === 'auth') return item('error', L('⚠ 账号被拒绝', '⚠ account rejected'), 'danger', L(`${name}拒绝了账号或应用密码（HTTP ${up.http}）`, `${name} rejected the account or app password (HTTP ${up.http})`))
      return item('error', L('⚠ 上传失败', '⚠ upload failed'), 'danger', L(`${name}返回 HTTP ${up.http ?? '?'}，${relativeTime(up.at, now, lang)}`, `${name} returned HTTP ${up.http ?? '?'}, ${relativeTime(up.at, now, lang)}`) + extra)
    }
    const age = now - Date.parse(up.at)
    const when = relativeTime(up.at, now, lang)
    if (Number.isFinite(age) && age > STALE_UPLOAD_MS) return item('warn', L(`⚠ ${when}同步`, `⚠ synced ${when}`), 'warning', L('很久没有上传了', 'No upload for a long time') + extra)
    if (failing.length) return item('warn', L(`✓ ${when}同步`, `✓ synced ${when}`), 'warning', L('已同步', 'Synced') + extra)
    return item('ok', L(`✓ ${when}同步`, `✓ synced ${when}`), 'success', L(`已同步到${name}（${when}）`, `Synced to ${name} (${when})`))
  }
  if (lan.listening) return item(failing.length ? 'warn' : 'ok', L('✓ 局域网', '✓ LAN'), failing.length ? 'warning' : 'success', L(`局域网端口 ${lan.port}，网盘未设置`, `LAN port ${lan.port}, no cloud drive set up`) + extra)
  if (lan.error) return item('error', L('⚠ 局域网没开', '⚠ LAN off'), 'danger', lan.error)
  return item('warn', L('未配对', 'not paired'), 'warning', L('网盘和局域网都没开，打开微明面板设置', 'Neither a cloud drive nor the LAN is on; open the Foregleam panel to set one up'))
}

/** 把 start 失败的 JSON 变成状态栏短句。 */
export function describeStartError(result, settings = {}, lang = 'zh') {
  if (!result) return { short: pick(lang, '启动失败', 'failed to start'), message: pick(lang, '没有输出', 'no output') }
  if (result.error === 'port-in-use') return { short: pick(lang, `端口 ${settings.lanPort ?? 4188} 被占用`, `port ${settings.lanPort ?? 4188} in use`), message: result.message || '' }
  return { short: pick(lang, '启动失败', 'failed to start'), message: result.message || result.error || '' }
}

export const BACKOFF_BASE_MS = 30 * 1000
export const BACKOFF_MAX_MS = 5 * 60 * 1000

/**
 * watchdog：要不要拉起额度桥。
 * { status, autoRestart, userStopped, pythonFound, bridgeExists, first, failures, lastAttemptAt, now }
 * first：插件刚激活的第一次检查（不看 autoRestart，总是确保在跑，除非用户点过停止）。
 */
export function decideWatchdog({ status, autoRestart = true, userStopped = false, pythonFound = true, bridgeExists = true,
  first = false, failures = 0, lastAttemptAt = 0, now = Date.now() }) {
  if (!pythonFound) return { action: 'none', reason: 'no-python' }
  if (!bridgeExists) return { action: 'none', reason: 'no-bridge' }
  if (!status) return { action: 'none', reason: 'unknown' }
  if (status.running) return { action: 'none', reason: 'running' }
  if (userStopped) return { action: 'none', reason: 'user-stopped' }
  if (!first && !autoRestart) return { action: 'none', reason: 'auto-restart-off' }
  if (failures > 0) {
    const wait = Math.min(BACKOFF_MAX_MS, BACKOFF_BASE_MS * 2 ** (failures - 1))
    if (now - lastAttemptAt < wait) return { action: 'wait', reason: 'backoff', retryAt: lastAttemptAt + wait }
  }
  return { action: 'start', reason: first ? 'activate' : 'watchdog' }
}

/** 给面板的状态：去掉不需要的字段（status 本身已不含密码、密钥、配对码）。 */
export function publicState({ python, bridge, status, startError, userStopped, settings, checkedAt, busy }) {
  return {
    python: python ? { found: !!python.found, ok: !!python.ok, cmd: python.cmd || null, version: python.version || null, crypto: !!python.crypto, qrcode: !!python.qrcode, tried: (python.tried || []).map((t) => t.cmd) } : null,
    bridge: bridge ? { external: bridge.external, exists: bridge.exists, version: bridge.version } : null,
    status: status || null,
    startError: startError || null,
    userStopped: !!userStopped,
    settings: settings ? { keepRunningOnExit: settings.keepRunningOnExit !== false, autoRestart: settings.autoRestart !== false, lanEnabled: settings.lanEnabled !== false, lanPort: settings.lanPort ?? 4188 } : null,
    checkedAt: checkedAt || null,
    busy: busy || null
  }
}

export function pluginRootFrom(metaUrl) {
  // worker/main.mjs → 插件根目录
  return dirname(dirname(fileURLToPath(metaUrl)))
}
