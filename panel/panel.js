// 微明额度桥面板：只显示 worker 给的状态，按钮都交给 worker 去调额度桥。
// 中英双语：语言用额度桥算好的 status.lang.effective（用户设置 > 系统语言）；还没读到状态时按浏览器语言猜。
const orca = window.orca
const $ = (id) => document.getElementById(id)
let current = null
let busy = false
let davEditing = false

const T = {
  zh: {
    title: '微明额度桥', sync: '立即同步', start: '启动', stop: '停止', pair: '配对',
    pairTitle: '用微明扫码配对',
    pairHint: '微明：设置 › 扩展模块 › AI 额度 › 从电脑同步 › 扫码配对。二维码里有解密密钥（网盘的还有应用密码），不要截图发给别人。',
    pairHide: '收起二维码', syncTitle: '同步', davChange: '更换网盘或账号', davSetup: '设置网盘',
    davProvider: '网盘', davBase: 'WebDAV 地址', davPassword: '应用密码', davPath: '保存位置', davSave: '保存并验证',
    cancel: '取消', sourcesTitle: '数据来源', colSource: '来源', colState: '状态', colLast: '上次',
    dirsTitle: '其他账号的目录',
    dirsHint: '同一个工具用多个账号、每个账号一个配置目录时（比如 CLAUDE_CONFIG_DIR=~/.claude-work），把默认目录之外的那几个添加在这里。在同一个目录里切换登录不用添加。同一次调用只算一次，不会重复计数。',
    dirsTool: '工具', dirsPath: '目录', dirsPathPlaceholder: '目录的完整路径', dirsAddConfirm: '添加', dirsAdd: '添加目录',
    dirsRemove: '移除', dirsGone: '目录不在了',
    envTitle: '环境', langLabel: '界面语言', langAuto: '跟随系统',
    footer: '数据只传到你自己的网盘（Koofr / 坚果云等），或同一局域网里的手机，全程加密。插件不做任何统计。',
    checking: '检查中', noPython: '缺少 Python', noBridge: '找不到额度桥', running: '运行中', stopped: '已停止', notRunning: '未运行',
    busy: { sync: '同步中', stop: '停止中', start: '启动中', webdav: '设置网盘', dirs: '修改目录', lang: '切换语言' },
    noticeNoPython: (tried) => `没有找到 Python 3.9 以上（试过：${tried || '无'}）。请安装 Python（python.org 或 Microsoft Store），然后在本插件设置里填 Python 路径，或重启 Orca。`,
    noticeNoCrypto: (cmd) => `当前 Python（${cmd}）缺少 cryptography，额度桥无法加密上传。请在终端运行：${cmd} -m pip install cryptography qrcode`,
    noticeStart: (s, m) => `启动失败：${s}。${m}`, noticeLan: (e) => `局域网服务没开：${e}`,
    drive: '网盘', davUnset: '未设置', davWaiting: '已设置，等待首次上传', savePath: '保存位置',
    lan: '局域网', lanPort: (p) => `端口 ${p}`, lanOff: (e) => `没开：${e}`, lanDisabled: '已关闭', lanIdle: '未监听',
    addresses: '本机地址', uptime: '运行时间', uptimeText: (pid, when) => `pid ${pid}，${when}启动`,
    afterExit: 'Orca 关闭后', keepRunning: '继续运行', stopBridge: '停止额度桥',
    davCaption: (name) => `${name}（推荐，手机在哪都能同步）`, lanCaption: (port) => `同一 Wi-Fi（端口 ${port}）`,
    pairNoDav: '网盘还没设置，只能用局域网配对。', pairNoLan: '没有找到本机的局域网地址。',
    pairNoQr: '额度桥所用的 Python 缺少 qrcode 库，画不出二维码：pip install qrcode',
    ok: '正常', failed: '失败', notRun: '未运行', checked: (when) => `${when}检查`, noRuns: '还没有运行记录',
    quotas: (n) => `${n} 项额度`, noRecords: '还没有记录', records: (n, day) => `累计 ${n} 条 · 最近 ${day}`,
    today: (hm) => `今天 ${hm}`, monthDay: (m, d) => `${m}月${d}日`, fullDate: (y, m, d) => `${y}年${m}月${d}日`,
    justNow: '刚刚', minutesAgo: (n) => `${n} 分钟前`, hoursAgo: (n) => `${n} 小时前`, daysAgo: (n) => `${n} 天前`,
    uploaded: (when) => `✓ 已上传，${when}`,
    rateLimited: (at) => `⏳ 网盘暂时限流（请求太频繁），不是配置问题${at ? `，${at} 自动重试` : '，稍后自动重试'}`,
    authRejected: (http) => `✗ 账号或应用密码被拒绝（HTTP ${http}），点「更换网盘或账号」重新填写`,
    uploadFailed: (http, when) => `✗ 失败 HTTP ${http}，${when}`,
    env: { python: 'Python', notFound: '未找到', bridge: '额度桥', external: '外部路径', bundled: '插件自带', runningVersion: (v) => `，运行中 ${v}`, lastCheck: '上次检查' },
    pending: { sync: '正在同步（读取用量并上传）…', start: '正在启动…', stop: '正在停止…', pair: '正在生成二维码…', dirsAdd: '正在添加目录…', dirsRemove: '正在移除目录…', lang: '正在切换语言…', verify: (name) => `正在验证${name}…` },
    done: '完成', fail: '失败', error: (e) => `出错：${e}`, cantRead: (e) => `读不到状态：${e}`,
    dirsFill: (hint) => `填${hint}。`,
    davNote: ' 账号和密码只保存在这台电脑的额度桥配置里（~/.weiming-bridge.json），插件不保存。',
    providers: {
      koofr: { name: 'Koofr', option: 'Koofr（推荐，国内外都能用）', user: 'Koofr 账号', placeholder: '注册邮箱',
        hint: 'app.koofr.net › 右上角头像 › Preferences › Password › App passwords，填个名字（如 weiming）点 Generate，复制生成的密码（只显示一次）。不用装客户端。' },
      jianguoyun: { name: '坚果云', option: '坚果云', user: '坚果云账号', placeholder: '邮箱或手机号',
        hint: '网页版坚果云 › 右上角账户信息 › 安全选项 › 第三方应用管理 › 添加应用，生成一个应用密码。（第一次开启第三方应用可能要先装坚果云客户端）' },
      custom: { name: 'WebDAV', option: '其他 WebDAV', user: '用户名', placeholder: '',
        hint: '填 WebDAV 服务给的 https 地址、用户名和密码（最好是应用专用密码）。' }
    },
    plugins: { 'claude-code': 'Claude Code', codex: 'Codex', antigravity: 'Gemini（Antigravity CLI）', opencode: 'OpenCode', muse: 'Muse Code', 'herdr-history': 'herdr 历史账本', orca: 'Orca 额度', 'herdr-usage': 'herdr 额度', 'agy-plan': 'Gemini 套餐', inbox: 'inbox' }
  },
  en: {
    title: 'Foregleam quota bridge', sync: 'Sync now', start: 'Start', stop: 'Stop', pair: 'Pair',
    pairTitle: 'Scan with Foregleam to pair',
    pairHint: 'In Foregleam: Settings › Extensions › AI Quota › Sync from Computer › Scan to pair. The code holds the decryption key (and the drive app password); don\'t share screenshots of it.',
    pairHide: 'Hide codes', syncTitle: 'Sync', davChange: 'Change drive or account', davSetup: 'Set up a cloud drive',
    davProvider: 'Drive', davBase: 'WebDAV address', davPassword: 'App password', davPath: 'Save location', davSave: 'Save and verify',
    cancel: 'Cancel', sourcesTitle: 'Data sources', colSource: 'Source', colState: 'Status', colLast: 'Last',
    dirsTitle: 'Other accounts\' folders',
    dirsHint: 'If you use several accounts of one tool, each with its own config folder (for example CLAUDE_CONFIG_DIR=~/.claude-work), add the folders other than the default here. Switching accounts inside one folder needs nothing. Each call is counted once.',
    dirsTool: 'Tool', dirsPath: 'Folder', dirsPathPlaceholder: 'Full path of the folder', dirsAddConfirm: 'Add', dirsAdd: 'Add folder',
    dirsRemove: 'Remove', dirsGone: 'folder is gone',
    envTitle: 'Environment', langLabel: 'Language', langAuto: 'Follow the system',
    footer: 'Data goes only to your own cloud drive (Koofr, Jianguoyun, …) or a phone on the same network, encrypted end to end. The plugin collects no analytics.',
    checking: 'Checking', noPython: 'Python missing', noBridge: 'Bridge missing', running: 'Running', stopped: 'Stopped', notRunning: 'Not running',
    busy: { sync: 'Syncing', stop: 'Stopping', start: 'Starting', webdav: 'Setting up drive', dirs: 'Updating folders', lang: 'Switching language' },
    noticeNoPython: (tried) => `Python 3.9 or later was not found (tried: ${tried || 'none'}). Install Python (python.org or the Microsoft Store), then set the Python path in this plugin's settings or restart Orca.`,
    noticeNoCrypto: (cmd) => `This Python (${cmd}) lacks cryptography, so the bridge can't encrypt uploads. Run in a terminal: ${cmd} -m pip install cryptography qrcode`,
    noticeStart: (s, m) => `Failed to start: ${s}. ${m}`, noticeLan: (e) => `LAN service is off: ${e}`,
    drive: 'Cloud drive', davUnset: 'Not set up', davWaiting: 'Set up, waiting for the first upload', savePath: 'Save location',
    lan: 'LAN', lanPort: (p) => `Port ${p}`, lanOff: (e) => `Off: ${e}`, lanDisabled: 'Turned off', lanIdle: 'Not listening',
    addresses: 'Addresses', uptime: 'Running', uptimeText: (pid, when) => `pid ${pid}, started ${when}`,
    afterExit: 'When Orca quits', keepRunning: 'Keep running', stopBridge: 'Stop the bridge',
    davCaption: (name) => `${name} (recommended, syncs anywhere)`, lanCaption: (port) => `Same Wi-Fi (port ${port})`,
    pairNoDav: 'No cloud drive yet; only LAN pairing is available.', pairNoLan: 'No LAN address found on this computer.',
    pairNoQr: 'The bridge\'s Python lacks the qrcode library, so no code can be drawn: pip install qrcode',
    ok: 'OK', failed: 'Failed', notRun: 'Not run', checked: (when) => `checked ${when}`, noRuns: 'No runs yet',
    quotas: (n) => `${n} quotas`, noRecords: 'No records yet', records: (n, day) => `${n} records · latest ${day}`,
    today: (hm) => `today ${hm}`, monthDay: (m, d) => new Date(2000, m - 1, d).toLocaleDateString('en', { month: 'short', day: 'numeric' }),
    fullDate: (y, m, d) => new Date(y, m - 1, d).toLocaleDateString('en', { year: 'numeric', month: 'short', day: 'numeric' }),
    justNow: 'just now', minutesAgo: (n) => `${n} min ago`, hoursAgo: (n) => `${n} h ago`, daysAgo: (n) => `${n} d ago`,
    uploaded: (when) => `✓ Uploaded ${when}`,
    rateLimited: (at) => `⏳ The drive is rate limiting (too many requests); your settings are fine. ${at ? `Retrying at ${at}` : 'Retrying shortly'}`,
    authRejected: (http) => `✗ Account or app password rejected (HTTP ${http}); click "Change drive or account" to enter them again`,
    uploadFailed: (http, when) => `✗ Failed, HTTP ${http}, ${when}`,
    env: { python: 'Python', notFound: 'Not found', bridge: 'Bridge', external: 'External path', bundled: 'Bundled', runningVersion: (v) => `, running ${v}`, lastCheck: 'Last check' },
    pending: { sync: 'Syncing (reading usage and uploading)…', start: 'Starting…', stop: 'Stopping…', pair: 'Making pairing codes…', dirsAdd: 'Adding folder…', dirsRemove: 'Removing folder…', lang: 'Switching language…', verify: (name) => `Verifying ${name}…` },
    done: 'Done', fail: 'Failed', error: (e) => `Error: ${e}`, cantRead: (e) => `Can't read the status: ${e}`,
    dirsFill: (hint) => `Enter ${hint}.`,
    davNote: ' The account and password are stored only in this computer\'s bridge config (~/.weiming-bridge.json), not by the plugin.',
    providers: {
      koofr: { name: 'Koofr', option: 'Koofr (recommended, works worldwide)', user: 'Koofr account', placeholder: 'Sign-up email',
        hint: 'app.koofr.net › avatar (top right) › Preferences › Password › App passwords: enter a name (e.g. weiming), click Generate and copy the password (shown once). No app to install.' },
      jianguoyun: { name: 'Jianguoyun (Nutstore)', option: 'Jianguoyun (Nutstore)', user: 'Jianguoyun account', placeholder: 'Email or phone number',
        hint: 'Jianguoyun web app › account info (top right) › Security › Third-party apps › Add app, to create an app password. (Turning on third-party apps may first need the Jianguoyun desktop client.)' },
      custom: { name: 'WebDAV', option: 'Other WebDAV', user: 'Username', placeholder: '',
        hint: 'Enter the https address, username and password your WebDAV service gives you (an app-specific password is best).' }
    },
    plugins: { 'claude-code': 'Claude Code', codex: 'Codex', antigravity: 'Gemini (Antigravity CLI)', opencode: 'OpenCode', muse: 'Muse Code', 'herdr-history': 'herdr history ledger', orca: 'Orca quotas', 'herdr-usage': 'herdr quotas', 'agy-plan': 'Gemini plan', inbox: 'inbox' }
  }
}

function lang() {
  const eff = current?.status?.lang?.effective
  if (eff === 'zh' || eff === 'en') return eff
  return String(navigator.language || '').toLowerCase().startsWith('zh') ? 'zh' : 'en'
}
const t = () => T[lang()]

function el(tag, text, cls) {
  const node = document.createElement(tag)
  if (text != null) node.textContent = text
  if (cls) node.className = cls
  return node
}

function hm(d) {
  return d.toTimeString().slice(0, 5)
}

function rel(iso) {
  const ms = Date.parse(iso || '')
  if (!Number.isFinite(ms)) return '—'
  const s = Math.max(0, Math.round((Date.now() - ms) / 1000))
  const x = t()
  if (s < 60) return x.justNow
  if (s < 3600) return x.minutesAgo(Math.floor(s / 60))
  if (s < 86400) return x.hoursAgo(Math.floor(s / 3600))
  return x.daysAgo(Math.floor(s / 86400))
}

// 上传结果：限流（429）单独说清楚不是配置问题；旧版额度桥没有 reason/message，就退回状态码
function uploadText(up) {
  const x = t()
  if (up.ok) return x.uploaded(rel(up.at))
  if (up.reason === 'rate' || up.http === 429) {
    const ms = Date.parse(up.retryAt || '')
    return x.rateLimited(Number.isFinite(ms) && ms > Date.now() ? hm(new Date(ms)) : null)
  }
  if (up.reason === 'auth') return x.authRejected(up.http)
  return x.uploadFailed(up.http ?? '?', rel(up.at))
}

function fill(dl, rows) {
  dl.replaceChildren()
  for (const [k, v] of rows) {
    dl.append(el('dt', k), el('dd', v))
  }
}

function dayText(iso) {
  const ms = Date.parse(iso || '')
  if (!Number.isFinite(ms)) return ''
  const d = new Date(ms)
  const now = new Date()
  const x = t()
  if (d.toDateString() === now.toDateString()) return x.today(hm(d))
  if (d.getFullYear() === now.getFullYear()) return x.monthDay(d.getMonth() + 1, d.getDate())
  return x.fullDate(d.getFullYear(), d.getMonth() + 1, d.getDate())
}

// 账本里累计多少条、最近一条是什么时候。额度桥的「N 行」是这一轮新读到的行数，常为 0，只在失败时显示
function sourceText(p) {
  const x = t()
  if (p.ok === false) return p.message || ''
  if (p.quotas) return x.quotas(p.quotas)
  if (typeof p.records !== 'number') return p.message || ''
  if (!p.records) return x.noRecords
  return x.records(p.records.toLocaleString(lang() === 'zh' ? 'zh-CN' : 'en'), dayText(p.latest))
}

/** 静态文字：data-t → 文字，data-tp → 占位符。 */
function applyStatic() {
  const x = t()
  document.documentElement.lang = lang() === 'zh' ? 'zh-CN' : 'en'
  for (const node of document.querySelectorAll('[data-t]')) node.textContent = x[node.dataset.t] ?? ''
  for (const node of document.querySelectorAll('[data-tp]')) node.placeholder = x[node.dataset.tp] ?? ''
  for (const option of $('dav-provider').options) option.textContent = x.providers[option.value]?.option ?? option.value
  $('lang').options[0].textContent = x.langAuto
  $('qr-webdav').querySelector('img').alt = x.davCaption(x.drive)
  $('qr-lan').querySelector('img').alt = x.lanCaption('')
  syncProvider()
}

function show(state) {
  current = state
  const x = t()
  applyStatic()
  const st = state.status
  const pill = $('state')
  let label = x.checking
  let tone = ''
  if (state.python && !state.python.found) { label = x.noPython; tone = 'error' }
  else if (state.bridge && !state.bridge.exists) { label = x.noBridge; tone = 'error' }
  else if (st?.running) { label = x.running; tone = 'ok' }
  else if (state.userStopped) { label = x.stopped; tone = '' }
  else if (st) { label = x.notRunning; tone = 'warn' }
  if (state.busy) label = x.busy[state.busy] ?? state.busy
  pill.textContent = label
  pill.className = `pill ${tone}`

  // 提示
  const notice = $('notice')
  let msg = ''
  if (state.python && !state.python.found) msg = x.noticeNoPython(state.python.tried.join(', '))
  else if (state.python && !state.python.crypto) msg = x.noticeNoCrypto(state.python.cmd)
  else if (state.startError && !st?.running) msg = x.noticeStart(state.startError.short, state.startError.message || '')
  else if (st?.lan?.error) msg = x.noticeLan(st.lan.error)
  notice.hidden = !msg
  notice.textContent = msg

  const running = !!st?.running
  $('sync').disabled = busy || !running
  $('stop').disabled = busy || !running
  $('start').disabled = busy || running || !state.python?.found
  $('pair').disabled = busy || !state.python?.found

  // 同步
  const rows = []
  const dav = st?.webdav
  if (dav) {
    const up = dav.lastUpload
    rows.push([dav.providerName || x.drive, dav.configured ? (up ? uploadText(up) : x.davWaiting) : x.davUnset])
    if (dav.configured && dav.path) rows.push([x.savePath, dav.path])
  }
  const lan = st?.lan
  if (lan) {
    rows.push([x.lan, lan.listening ? x.lanPort(lan.port) : (lan.error ? x.lanOff(lan.error) : (state.settings?.lanEnabled === false ? x.lanDisabled : x.lanIdle))])
    if (lan.listening && lan.addresses?.length) rows.push([x.addresses, lan.addresses.join(', ')])
  }
  if (st?.running) rows.push([x.uptime, x.uptimeText(st.pid, rel(st.startedAt))])
  rows.push([x.afterExit, state.settings?.keepRunningOnExit === false ? x.stopBridge : x.keepRunning])
  fill($('sync-info'), rows)

  // 没设置过：直接给表单；设置过：给「更换网盘或账号」按钮，点了才展开表单
  const davConfigured = !!dav?.configured
  if (!davConfigured) davEditing = false
  $('webdav-form-card').hidden = !(st && dav && (!davConfigured || davEditing))
  $('dav-edit').hidden = !(st && davConfigured) || davEditing
  $('dav-cancel').hidden = !davConfigured
  $('dav-title').textContent = davConfigured ? x.davChange : x.davSetup
  $('dav-caption').textContent = x.davCaption(davConfigured && dav.providerName ? dav.providerName : x.drive)

  // 数据来源
  const body = $('plugins')
  body.replaceChildren()
  for (const p of st?.plugins || []) {
    const tr = document.createElement('tr')
    const name = el('td', x.plugins[p.id] || p.id)
    const ok = p.ok == null ? '—' : p.ok ? x.ok : x.failed
    const stateCell = el('td', ok, p.ok == null ? '' : p.ok ? 'ok' : 'bad')
    const detail = sourceText(p)
    if (detail) stateCell.append(el('small', detail))
    tr.append(name, stateCell, el('td', p.lastRun ? x.checked(rel(p.lastRun)) : x.notRun))
    body.append(tr)
  }
  if (!body.children.length) {
    const tr = document.createElement('tr')
    const td = el('td', st ? x.noRuns : '—')
    td.colSpan = 3
    tr.append(td)
    body.append(tr)
  }

  // 其他账号的目录
  showDirs(st)

  // 环境
  const env = []
  if (state.python) env.push([x.env.python, state.python.found ? `${state.python.cmd} (${(state.python.version || []).join('.')})` : x.env.notFound])
  if (state.bridge) env.push([x.env.bridge, `${state.bridge.external ? x.env.external : x.env.bundled}${state.bridge.version ? ' ' + state.bridge.version : ''}${st?.version ? x.env.runningVersion(st.version) : ''}`])
  if (state.checkedAt) env.push([x.env.lastCheck, rel(state.checkedAt)])
  fill($('env-info'), env)
  const langSelect = $('lang')
  if (document.activeElement !== langSelect) langSelect.value = st?.lang?.setting || 'auto'
  langSelect.disabled = busy || !st
}

function setResult(text, bad = false) {
  const r = $('result')
  r.textContent = text || ''
  r.className = bad ? 'result bad' : 'result'
}

async function request(name, input = {}, timeoutMs = 30000) {
  return orca.plugin.request(name, input, { timeoutMs })
}

async function action(name, pending, timeoutMs, input) {
  busy = true
  setResult(pending)
  if (current) show(current)
  try {
    const res = await request(name, input || {}, timeoutMs)
    setResult(res?.message || (res?.ok ? t().done : t().fail), !res?.ok)
    return res
  } catch (error) {
    setResult(t().error(`${error?.code || ''} ${error?.message || error}`), true)
    return null
  } finally {
    busy = false
    try { show(await request('state.get')) } catch {}
  }
}

function svgUrl(svg) {
  return 'data:image/svg+xml;base64,' + btoa(unescape(encodeURIComponent(svg)))
}

async function showPairing() {
  const res = await action('pair.get', t().pending.pair, 40000)
  if (!res?.ok) return
  const x = t()
  setResult('')
  const web = $('qr-webdav')
  const lanFig = $('qr-lan')
  web.hidden = !res.webdav.svg
  if (res.webdav.svg) web.querySelector('img').src = svgUrl(res.webdav.svg)
  lanFig.hidden = !res.lan.svg
  if (res.lan.svg) {
    lanFig.querySelector('img').src = svgUrl(res.lan.svg)
    $('lan-caption').textContent = x.lanCaption(res.lan.port)
  }
  const notes = []
  if (!res.webdav.configured) notes.push(x.pairNoDav)
  if (!res.lan.hasQr) notes.push(x.pairNoLan)
  if (res.qrcodeMissing) notes.push(x.pairNoQr)
  $('pair-note').textContent = notes.join(' ')
  $('pairing').hidden = false
}

function hidePairing() {
  $('pairing').hidden = true
  for (const id of ['qr-webdav', 'qr-lan']) {
    const fig = $(id)
    fig.hidden = true
    fig.querySelector('img').removeAttribute('src')
  }
}

$('sync').onclick = () => action('bridge.sync', t().pending.sync, 120000)
$('start').onclick = () => action('bridge.start', t().pending.start, 60000)
$('stop').onclick = () => action('bridge.stop', t().pending.stop, 60000)
$('pair').onclick = () => showPairing()
$('pair-hide').onclick = () => hidePairing()
$('webdav-form').onsubmit = async (event) => {
  event.preventDefault()
  const user = $('dav-user').value.trim()
  const passwordInput = $('dav-password')
  const password = passwordInput.value
  const path = $('dav-path').value.trim()
  const provider = $('dav-provider').value
  const base = $('dav-base').value.trim()
  passwordInput.value = '' // 不留在页面里
  const res = await action('webdav.setup', t().pending.verify(t().providers[provider].name), 60000, { provider, base, user, password, path })
  if (res?.ok) {
    $('dav-user').value = ''
    $('dav-path').value = ''
    davEditing = false
    if (current) show(current)
  }
}

function syncProvider() {
  const x = t()
  const p = x.providers[$('dav-provider').value] || x.providers.koofr
  $('dav-hint').textContent = p.hint + x.davNote
  $('dav-user-label').textContent = p.user
  $('dav-user').placeholder = p.placeholder
  const custom = $('dav-provider').value === 'custom'
  $('dav-base-row').hidden = !custom
  $('dav-base').required = custom
}
$('dav-provider').onchange = syncProvider

$('dav-edit').onclick = () => {
  davEditing = true
  if (current) show(current)
  $('dav-user').focus()
}
$('dav-cancel').onclick = () => {
  davEditing = false
  $('dav-user').value = ''
  $('dav-password').value = ''
  $('dav-path').value = ''
  if (current) show(current)
}

// 其他账号的目录：工具名和提示用额度桥按当前语言给的 dirTools
let dirsAdding = false

function dirTools(st) {
  return st?.dirTools || []
}

function showDirs(st) {
  const x = t()
  $('dirs-card').hidden = !st
  if (!st) return
  const body = $('dirs')
  body.replaceChildren()
  for (const d of st.extraDirs || []) {
    const tr = document.createElement('tr')
    const pathCell = el('td', d.path)
    if (!d.exists) pathCell.append(el('small', x.dirsGone))
    const btn = el('button', x.dirsRemove, 'secondary')
    btn.type = 'button'
    btn.disabled = busy
    btn.onclick = () => action('dirs.change', t().pending.dirsRemove, 70000, { action: 'remove', tool: d.tool, path: d.path })
    const last = document.createElement('td')
    last.append(btn)
    tr.append(el('td', d.name), pathCell, last)
    body.append(tr)
  }
  $('dirs-table').hidden = !body.children.length
  const select = $('dirs-tool')
  const tools = dirTools(st)
  const chosen = select.value
  select.replaceChildren(...tools.map((tool) => { const o = document.createElement('option'); o.value = tool.id; o.textContent = tool.name; return o }))
  if (tools.some((tool) => tool.id === chosen)) select.value = chosen
  syncDirHint()
  $('dirs-form').hidden = !dirsAdding
  $('dirs-add').hidden = dirsAdding
  $('dirs-add').disabled = busy
}

function syncDirHint() {
  const tool = dirTools(current?.status).find((d) => d.id === $('dirs-tool').value)
  $('dirs-hint').textContent = tool ? t().dirsFill(tool.hint) : ''
}
$('dirs-tool').onchange = syncDirHint
$('dirs-add').onclick = () => {
  dirsAdding = true
  if (current) show(current)
  $('dirs-path').focus()
}
$('dirs-cancel').onclick = () => {
  dirsAdding = false
  $('dirs-path').value = ''
  if (current) show(current)
}
$('dirs-form').onsubmit = async (event) => {
  event.preventDefault()
  const path = $('dirs-path').value.trim()
  if (!path) return
  const res = await action('dirs.change', t().pending.dirsAdd, 70000, { action: 'add', tool: $('dirs-tool').value, path })
  if (res?.ok) {
    dirsAdding = false
    $('dirs-path').value = ''
    if (current) show(current)
  }
}

// 界面语言：存在额度桥配置里，所有外壳共用
$('lang').onchange = () => action('lang.set', t().pending.lang, 30000, { value: $('lang').value })

orca.plugin.on('state.changed', (state) => {
  if (!busy) show(state)
})

applyStatic()
setResult(t().checking + '…')
request('state.get', {}, 60000).then((state) => { setResult(''); show(state) }).catch((error) => setResult(t().cantRead(error?.message || error), true))
