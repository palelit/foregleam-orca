// 微明额度桥 Orca 插件 worker：启动、监看、配对。采集和上传都由额度桥（Python）自己做。
//
// - 激活时检查额度桥是否在跑，没跑就用 `start --json` 拉起（额度桥自己脱离父进程运行）。
// - 每 30–60 秒调一次 `status --json`，更新状态栏；停了就按设置自动拉起（只在 Orca 运行期间）。
// - 面板通过 plugin.request 调这里的处理函数。坚果云密码只经 stdin 交给额度桥，不记日志、不进 storage。

import { spawn } from 'node:child_process'
import { dirname } from 'node:path'
import * as core from './core.mjs'

const ROOT = core.pluginRootFrom(import.meta.url)
const PYTHON_RETRY_MS = 5 * 60 * 1000
// Orca 没有自己的语言设置：把系统语言交给额度桥（WEIMING_HOST_LANG），它再看用户在面板里选的语言
const HOST_LOCALE = process.env.WEIMING_HOST_LANG || core.systemLocale()

/** @type {any} */
let orca = null
let timer = null
let polling = null
let shuttingDown = false

const state = {
  python: null, pythonKey: null, pythonCheckedAt: 0,
  bridge: null, status: null, startError: null, userStopped: false, settings: {},
  checkedAt: null, busy: null, failures: 0, lastAttemptAt: 0, first: true, upgradeTried: null
}

/** 界面语言：额度桥给的 status.lang.effective；还没读到时看系统语言。 */
function lang() {
  return core.uiLang(state.status, HOST_LOCALE)
}
const L = (zh, en) => (lang() === 'en' ? en : zh)
const BUSY = {
  sync: ['同步中', 'Syncing'], stop: ['停止中', 'Stopping'], start: ['启动中', 'Starting'],
  webdav: ['设置网盘', 'Setting up drive'], dirs: ['修改目录', 'Updating folders'], lang: ['切换语言', 'Switching language']
}

function log(message) {
  try { orca?.log(String(message)) } catch {}
}

async function call(method, params) {
  try { return await orca.host.call(method, params) } catch (error) {
    if (error?.code !== 'unavailable') log(`${method} 失败：${error?.code || error}`)
    return null
  }
}

async function readSettings() {
  return (await call('settings.get', {}))?.settings || {}
}

async function storageGet(key) {
  return (await call('storage.get', { key }))?.value ?? null
}

async function storageSet(key, value) {
  await call('storage.set', { key, value })
}

async function ensurePython(settings) {
  const key = settings.pythonPath || ''
  const stale = !state.python?.found && Date.now() - state.pythonCheckedAt > PYTHON_RETRY_MS
  if (state.python && key === state.pythonKey && !stale) return
  state.python = await core.findPython({ configured: key })
  state.pythonKey = key
  state.pythonCheckedAt = Date.now()
  log(state.python.found ? `Python：${state.python.cmd} ${state.python.version?.join('.')}` : 'Python：没找到')
}

/** 调额度桥的一个子命令，返回它的 JSON。input 走 stdin（不进命令行参数，也不记日志）。 */
async function bridge(args, { timeout = 30000, input = null } = {}) {
  if (!state.python?.found || !state.bridge?.exists) return { ok: false, error: 'not-ready', message: L('没有 Python 或额度桥', 'Python or the bridge is missing') }
  const res = await core.runProcess(state.python.exe, [state.bridge.entry, ...args, '--json'],
    { timeout, input, cwd: dirname(state.bridge.entry), env: { WEIMING_HOST_LANG: HOST_LOCALE } })
  if (res.error === 'timeout') return { ok: false, error: 'timeout', message: L(`${args[0]} 超时`, `${args[0]} timed out`) }
  try {
    return core.parseJsonOutput(res.stdout)
  } catch {
    const tail = (res.stderr || '').trim().split('\n').pop() || ''
    return { ok: false, error: 'bad-output', message: tail.slice(0, 200) || L(`退出码 ${res.code}`, `exit code ${res.code}`) }
  }
}

async function startBridge(settings) {
  state.lastAttemptAt = Date.now()
  const result = await bridge(['start', '--upgrade', ...core.serveArgs(settings)], { timeout: 45000 })
  if (result.ok) {
    state.failures = 0
    state.startError = null
    log(result.upgraded ? `已换成插件自带的新版额度桥（pid ${result.pid}）`
      : result.started ? `额度桥已启动（pid ${result.pid}）` : '额度桥已经在运行')
  } else {
    state.failures += 1
    state.startError = core.describeStartError(result, settings, lang())
    log(`额度桥启动失败：${result.error || ''} ${result.message || ''}`)
  }
  return result
}

async function render() {
  const busyText = state.busy ? L(...(BUSY[state.busy] || [state.busy, state.busy])) : null
  const s = busyText
    ? { text: `${L('微明', 'Foregleam')} ↻ ${busyText}`, tone: 'neutral', icon: 'refresh', tooltip: busyText }
    : core.summarize(state.status, state, Date.now(), lang())
  await call('statusBar.update', { id: 'weiming', text: s.text, tone: s.tone, icon: s.icon, tooltip: s.tooltip, visible: true })
  try { orca.panels.post('state.changed', snapshot()) } catch {}
}

function snapshot() {
  return core.publicState(state)
}

async function pollOnce() {
  const settings = await readSettings()
  state.settings = settings
  state.userStopped = (await storageGet('userStopped')) === true
  await ensurePython(settings)
  state.bridge = core.resolveBridge(ROOT, settings.bridgePath)
  if (state.python.found && state.bridge.exists) {
    const status = await bridge(['status'], { timeout: 30000 })
    state.status = typeof status.running === 'boolean' ? status : null
    const decision = core.decideWatchdog({
      status: state.status, autoRestart: settings.autoRestart !== false, userStopped: state.userStopped,
      pythonFound: true, bridgeExists: true, first: state.first, failures: state.failures,
      lastAttemptAt: state.lastAttemptAt, now: Date.now()
    })
    // 正在跑的是另一份额度桥（比如 Paseo 插件带的）：交给 start --upgrade 判断谁新，每个版本只试一次
    // 旧版额度桥没有 build 指纹，记作 legacy（额度桥那边也把它当作更旧的）
    const running = state.status?.runningBuild?.sha || 'legacy'
    if (state.status?.running && state.status.build?.sha && running !== state.status.build.sha && state.upgradeTried !== running && !shuttingDown) {
      state.upgradeTried = running
      await startBridge(settings)
      const again = await bridge(['status'], { timeout: 30000 })
      state.status = typeof again.running === 'boolean' ? again : state.status
    } else if (decision.action === 'start' && !shuttingDown) {
      await startBridge(settings)
      const again = await bridge(['status'], { timeout: 30000 })
      state.status = typeof again.running === 'boolean' ? again : state.status
    }
  } else {
    state.status = null
  }
  state.first = false
  state.checkedAt = new Date().toISOString()
  await render()
}

function poll() {
  if (!polling) {
    polling = pollOnce().catch((error) => log(`检查出错：${error?.message || error}`)).finally(() => { polling = null })
  }
  return polling
}

function schedule() {
  if (shuttingDown) return
  const seconds = Math.min(60, Math.max(30, Number(state.settings.pollSeconds) || 45))
  timer = setTimeout(async () => {
    await poll()
    schedule()
  }, seconds * 1000)
}

async function withBusy(label, fn) {
  state.busy = label
  await render()
  try { return await fn() } finally {
    state.busy = null
    await poll()
  }
}

async function syncNow() {
  if (!state.status?.running) {
    await poll()
    if (!state.status?.running) return { ok: false, error: 'not-running', message: L('额度桥没有在运行', 'The bridge is not running') }
  }
  return withBusy('sync', () => bridge(['sync', '--wait', '90'], { timeout: 110000 }))
}

function cleanText(value, max) {
  return typeof value === 'string' ? value.trim().slice(0, max) : ''
}

export default async function activate(api) {
  orca = api

  orca.panels.handle('state.get', async () => {
    if (!state.checkedAt) await poll()
    return snapshot()
  })
  orca.panels.handle('bridge.refresh', async () => {
    await poll()
    return snapshot()
  })
  orca.panels.handle('bridge.sync', async () => syncNow())
  orca.panels.handle('bridge.stop', async () => {
    await storageSet('userStopped', true)
    state.userStopped = true
    return withBusy('stop', () => bridge(['stop'], { timeout: 30000 }))
  })
  orca.panels.handle('bridge.start', async () => {
    await storageSet('userStopped', false)
    state.userStopped = false
    state.failures = 0
    return withBusy('start', () => startBridge(state.settings))
  })
  orca.panels.handle('pair.get', async () => {
    const port = core.serveArgs(state.settings)
    const info = await bridge(['pair', '--svg', ...port], { timeout: 30000 })
    if (!info.webdav) return { ok: false, message: info.message || L('读不到配对信息', "Can't read the pairing info") }
    // 只把二维码图片交给面板；二维码里的明文（含应用密码和密钥）不传
    return {
      ok: true,
      webdav: { configured: !!info.webdav.configured, svg: info.webdav.svg || null, hasQr: !!info.webdav.qr },
      lan: { svg: info.lan?.svg || null, hasQr: !!info.lan?.qr, port: info.lan?.port, addresses: info.lan?.addresses || [] },
      qrcodeMissing: (!!info.webdav.qr && !info.webdav.svg) || (!!info.lan?.qr && !info.lan?.svg)
    }
  })
  orca.panels.handle('webdav.setup', async (input) => {
    const user = cleanText(input?.user, 200)
    const password = cleanText(input?.password, 200)
    const path = cleanText(input?.path, 200)
    const provider = ['koofr', 'jianguoyun', 'custom'].includes(input?.provider) ? input.provider : 'koofr'
    const base = provider === 'custom' ? cleanText(input?.base, 300) : ''
    if (!user || !password) return { ok: false, error: 'missing', message: L('请填写账号和应用密码', 'Enter the account and app password') }
    if (provider === 'custom' && !/^https:\/\//i.test(base)) return { ok: false, error: 'bad-url', message: L('WebDAV 地址要以 https:// 开头', 'The WebDAV address must start with https://') }
    const result = await withBusy('webdav', () =>
      bridge(['webdav-setup'], { timeout: 45000, input: JSON.stringify({ provider, base, user, password, path }) }))
    return { ok: !!result.ok, error: result.error || null, message: result.message || '' }
  })

  // 手动添加的数据目录（同一个工具一个账号一个配置目录时）
  orca.panels.handle('dirs.change', async (input) => {
    const tool = ['claude-code', 'codex', 'antigravity', 'opencode'].includes(input?.tool) ? input.tool : null
    const path = cleanText(input?.path, 1000)
    if (!tool) return { ok: false, error: 'bad-tool', message: L('不支持这个工具', 'This tool is not supported') }
    if (!path) return { ok: false, error: 'missing', message: L('请填写目录', 'Enter a folder') }
    // --add=路径 的写法：路径以 - 开头也不会被当成参数
    const flag = input?.action === 'remove' ? `--remove=${path}` : `--add=${path}`
    const result = await withBusy('dirs', () =>
      bridge(['dirs', '--tool', tool, flag], { timeout: 60000 }))
    return { ok: !!result.ok, error: result.error || null, message: result.message || '' }
  })

  // 界面语言：auto / zh / en，存在额度桥配置里，所有外壳共用
  orca.panels.handle('lang.set', async (input) => {
    const value = ['auto', 'zh', 'en'].includes(input?.value) ? input.value : null
    if (!value) return { ok: false, error: 'bad-lang', message: 'auto | zh | en' }
    const result = await withBusy('lang', () => bridge(['lang', '--set', value], { timeout: 30000 }))
    return { ok: !!result.ok, error: result.error || null, message: result.message || '' }
  })

  orca.commands.register('weiming.syncNow', async () => {
    const result = await syncNow()
    return result.message || (result.ok ? L('已同步', 'Synced') : L('同步失败', 'Sync failed'))
  })

  await call('statusBar.update', { id: 'weiming', text: L('微明 …', 'Foregleam …'), tone: 'neutral', icon: 'cloud', tooltip: L('正在检查额度桥', 'Checking the bridge'), visible: true })
  poll().finally(schedule)
}

export async function deactivate() {
  shuttingDown = true
  if (timer) clearTimeout(timer)
  // 设置为「Orca 关闭后不继续运行」时，让额度桥自己退出（不等结果，deactivate 只有 2 秒）
  if (state.settings.keepRunningOnExit === false && state.python?.found && state.bridge?.exists) {
    try {
      const child = spawn(state.python.exe, [state.bridge.entry, 'stop', '--json'], {
        detached: true, stdio: 'ignore', windowsHide: true,
        env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' }
      })
      child.unref()
    } catch {}
  }
}
