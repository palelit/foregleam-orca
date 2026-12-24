// worker 端到端：用假的 Orca API 激活 worker，真的起额度桥（临时目录、临时端口、本地假 WebDAV）。
// node --test test/worker.integration.test.mjs   （需要本机有装了 cryptography 和 qrcode 的 Python 3.9+）
import assert from 'node:assert/strict'
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { after, before, test } from 'node:test'
import { findPython } from '../worker/core.mjs'

// 状态栏文字按中文断言：固定宿主语言（worker 在动态 import 时读取），不看本机系统语言
process.env.WEIMING_HOST_LANG = 'zh'

const ROOT = mkdtempSync(join(tmpdir(), 'weiming-orca-it-'))
const files = new Map()
let dav
let davBase
const USER = 'me@example.com'
const PASSWORD = 'app-password-xyz'

function startDav() {
  return new Promise((resolve) => {
    dav = createServer((req, res) => {
      const want = 'Basic ' + Buffer.from(`${USER}:${PASSWORD}`).toString('base64')
      if (req.headers.authorization !== want) { res.writeHead(401).end(); return }
      const body = []
      req.on('data', (d) => body.push(d))
      req.on('end', () => {
        if (req.method === 'PROPFIND') res.writeHead(207).end('<multistatus/>')
        else if (req.method === 'MKCOL') res.writeHead(201).end()
        else if (req.method === 'PUT') { files.set(req.url, Buffer.concat(body)); res.writeHead(201).end() }
        else res.writeHead(405).end()
      })
    })
    dav.listen(0, '127.0.0.1', () => {
      davBase = `http://127.0.0.1:${dav.address().port}/dav/`
      resolve()
    })
  })
}

function freePort() {
  return new Promise((resolve) => {
    const s = createServer()
    s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => resolve(p)) })
  })
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

function fakeOrca(settings) {
  const store = new Map()
  const handlers = new Map()
  const bar = []
  const posts = []
  const logs = []
  const api = {
    api: { major: 1, minor: 10 },
    log: (m) => logs.push(m),
    host: {
      has: () => true,
      call: async (method, params) => {
        if (method === 'settings.get') return { settings: { ...settings } }
        if (method === 'storage.get') return { value: store.has(params.key) ? store.get(params.key) : null }
        if (method === 'storage.set') { store.set(params.key, params.value); return { ok: true } }
        if (method === 'statusBar.update') { bar.push(params); return { ok: true } }
        throw Object.assign(new Error('unknown'), { code: 'unknown_method' })
      }
    },
    panels: { handle: (name, fn) => { handlers.set(name, fn); return { dispose() {} } }, post: (name, data) => posts.push([name, data]) },
    commands: { register: (id, fn) => { handlers.set('command:' + id, fn); return { dispose() {} } } },
    events: { on: () => ({ dispose() {} }) }
  }
  return { api, store, handlers, bar, posts, logs }
}

let python = null
let worker = null
let fake = null
const settings = { pollSeconds: 30, keepRunningOnExit: true, autoRestart: true, lanEnabled: true }

before(async () => {
  python = await findPython()
  await startDav()
  settings.lanPort = await freePort()
  Object.assign(process.env, {
    WEIMING_HOME: join(ROOT, 'home'), WEIMING_BRIDGE_CONFIG: join(ROOT, 'bridge.json'),
    CLAUDE_CONFIG_DIR: join(ROOT, 'claude'), CODEX_HOME: join(ROOT, 'codex'), WEIMING_AGY_HOME: join(ROOT, 'agy'),
    WEIMING_ORCA_FILE: join(ROOT, 'none', 'orca.json'), WEIMING_HERDR_USAGE_FILE: join(ROOT, 'none', 'usage.json'),
    WEIMING_HERDR_LEDGER: join(ROOT, 'none', 'ledger.sqlite'), WEIMING_DAV_BASE: davBase
  })
  writeFileSync(join(ROOT, 'bridge.json'), JSON.stringify({ token: '135790' }))
})

after(async () => {
  try {
    if (worker && python?.found) {
      const { runProcess, resolveBridge, pluginRootFrom } = await import('../worker/core.mjs')
      const b = resolveBridge(pluginRootFrom(new URL('../worker/main.mjs', import.meta.url).href))
      await runProcess(python.exe, [b.entry, 'stop', '--json'])
    }
  } finally {
    dav?.close()
    await sleep(500)
    try { rmSync(ROOT, { recursive: true, force: true }) } catch {}
  }
})

async function until(fn, ms = 30000) {
  const end = Date.now() + ms
  while (Date.now() < end) {
    const v = await fn()
    if (v) return v
    await sleep(300)
  }
  return null
}

test('worker starts, configures WebDAV, syncs, pairs, stops and restarts the bridge', { timeout: 240000 }, async (t) => {
  if (!python.found || !python.crypto || !python.qrcode) { t.skip('需要装了 cryptography 和 qrcode 的 Python'); return }
  worker = await import('../worker/main.mjs')
  fake = fakeOrca(settings)
  await worker.default(fake.api)
  const call = (name, input = {}) => fake.handlers.get(name)(input, { panel: 'p', signal: new AbortController().signal })

  // 激活：没在跑 → 自动拉起
  const running = await until(async () => (await call('bridge.refresh')).status?.running)
  assert.ok(running, JSON.stringify(fake.logs))
  assert.ok(fake.bar.some((b) => b.id === 'weiming'))
  let state = await call('state.get')
  assert.equal(state.status.webdav.configured, false)
  assert.equal(state.status.lan.port, settings.lanPort)

  // 坚果云表单：密码不出现在返回值和日志里
  const bad = await call('webdav.setup', { user: USER, password: 'wrong' })
  assert.equal(bad.ok, false)
  const ok = await call('webdav.setup', { user: USER, password: PASSWORD, path: 'weiming/quota.dat' })
  assert.equal(ok.ok, true, ok.message)
  assert.ok(!JSON.stringify([bad, ok, fake.logs, fake.posts]).includes(PASSWORD))

  // 立即同步：运行中的服务读到新配置并上传
  const synced = await call('bridge.sync')
  assert.equal(synced.ok, true, JSON.stringify(synced))
  assert.ok(files.has('/dav/weiming/quota.dat'))
  state = await call('state.get')
  assert.equal(state.status.webdav.lastUpload.ok, true)
  assert.match(fake.bar.at(-1).text, /^微明 ✓ (刚刚|1分钟前)同步$/)

  // 配对：只拿到 SVG，没有明文
  const pair = await call('pair.get')
  assert.equal(pair.ok, true)
  assert.match(pair.webdav.svg, /<svg/)
  assert.ok(!JSON.stringify(pair).includes(PASSWORD))

  // 停止：用户停止后 watchdog 不拉起
  await call('bridge.stop')
  state = await call('bridge.refresh')
  assert.equal(state.status.running, false)
  assert.equal(state.userStopped, true)
  assert.equal(fake.bar.at(-1).text, '微明 已停止')

  // 启动
  await call('bridge.start')
  state = await call('state.get')
  assert.equal(state.status.running, true)
  assert.equal(state.userStopped, false)

  // 额度桥被外部停掉 → 下一次检查自动拉起
  const { runProcess } = await import('../worker/core.mjs')
  const entry = join(new URL('..', import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1'), 'bridge', 'quota_bridge.py')
  await runProcess(python.exe, [entry, 'stop', '--json'], { timeout: 30000 })
  state = await call('bridge.refresh')
  assert.equal(state.status.running, true)

  // Orca 退出且设置为不继续运行 → deactivate 让额度桥退出
  settings.keepRunningOnExit = false
  await call('bridge.refresh')
  await worker.deactivate()
  const stopped = await until(async () => {
    const r = await runProcess(python.exe, [entry, 'status', '--json'])
    return JSON.parse(r.stdout).running === false
  })
  assert.ok(stopped)
})
