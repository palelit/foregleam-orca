// node --test test/core.test.mjs   （在 hosts/orca 目录下运行，不需要 Orca，也不联网）
import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import * as core from '../worker/core.mjs'

const NOW = Date.parse('2026-12-17T13:10:00+08:00')

function fakeRun(table) {
  const calls = []
  const run = async (cmd, args) => {
    calls.push([cmd, ...args.slice(0, -2)].join(' '))
    const hit = table[[cmd, ...args.slice(0, -2)].join(' ')]
    if (!hit) return { code: -1, stdout: '', stderr: 'not found', error: 'not-found' }
    return { code: hit.code ?? 0, stdout: typeof hit === 'string' ? hit : JSON.stringify(hit.out), stderr: '' }
  }
  return { run, calls }
}

const py = (exe, version, crypto = true, qrcode = true) => ({ out: { exe, version, crypto, qrcode } })

test('candidates per platform, configured path first', () => {
  assert.deepEqual(core.pythonCandidates('win32'), [['py', '-3'], ['python'], ['python3']])
  assert.deepEqual(core.pythonCandidates('darwin'), [['python3'], ['python']])
  assert.deepEqual(core.pythonCandidates('win32', ' D:\\Py\\python.exe ')[0], ['D:\\Py\\python.exe'])
})

test('findPython takes the first one with cryptography', async () => {
  const { run, calls } = fakeRun({
    'py -3': py('C:\\py311\\python.exe', [3, 11, 7], false),
    python: py('D:\\Anaconda\\python.exe', [3, 11, 7], true)
  })
  const found = await core.findPython({ platform: 'win32', run })
  assert.equal(found.found, true)
  assert.equal(found.exe, 'D:\\Anaconda\\python.exe')
  assert.equal(found.cmd, 'python')
  assert.deepEqual(calls, ['py -3', 'python'])
})

test('findPython falls back to a good version without cryptography', async () => {
  const { run } = fakeRun({ 'py -3': py('C:\\py\\python.exe', [3, 12, 0], false), python3: py('x', [3, 7, 1]) })
  const found = await core.findPython({ platform: 'win32', run })
  assert.equal(found.exe, 'C:\\py\\python.exe')
  assert.equal(found.crypto, false)
})

test('findPython rejects old versions, store stubs and garbage', async () => {
  const { run } = fakeRun({
    'py -3': py('old', [3, 8, 10]),
    python: { code: 9009, out: {} }, // Windows 应用商店的占位 python
    python3: 'Python was not found; run without arguments to install from the Microsoft Store'
  })
  const found = await core.findPython({ platform: 'win32', run })
  assert.equal(found.found, false)
  assert.deepEqual(found.tried.map((t) => t.cmd), ['py -3', 'python', 'python3'])
})

test('findPython on this machine (real processes)', { skip: !!process.env.CI }, async () => {
  const found = await core.findPython()
  if (!found.found) return // 本机没有 Python 时只保证不抛错
  assert.ok(core.versionOk(found.version))
  assert.ok(found.exe)
})

test('parseJsonOutput tolerates a log line before the JSON', () => {
  assert.deepEqual(core.parseJsonOutput('{"ok": true}\n'), { ok: true })
  assert.deepEqual(core.parseJsonOutput('warning: x\n{\n "running": false\n}\n'), { running: false })
  assert.throws(() => core.parseJsonOutput(''))
  assert.throws(() => core.parseJsonOutput('Traceback (most recent call last):'))
})

const baseStatus = (over = {}) => ({
  version: '2.0.0', running: true, pid: 42,
  webdav: { configured: true, path: 'weiming/quota.dat', lastUpload: { at: '2026-12-17T13:08:00+08:00', ok: true, http: 201 } },
  lan: { configured: true, listening: true, port: 4188, error: null, addresses: ['192.168.1.9'] },
  plugins: [{ id: 'claude-code', enabled: true, ok: true }, { id: 'codex', enabled: true, ok: true }],
  ...over
})

test('summarize: synced two minutes ago', () => {
  const s = core.summarize(baseStatus(), {}, NOW)
  assert.equal(s.text, '微明 ✓ 2分钟前同步')
  assert.equal(s.tone, 'success')
  assert.equal(s.level, 'ok')
})

test('summarize: errors and warnings', () => {
  assert.equal(core.summarize(null, { python: { found: false } }, NOW).text, '微明 ⚠ 未找到 Python')
  assert.equal(core.summarize(null, { python: { found: true }, bridge: { exists: false } }, NOW).level, 'error')
  assert.equal(core.summarize(baseStatus({ running: false }), {}, NOW).text, '微明 未运行')
  assert.equal(core.summarize(baseStatus({ running: false }), { userStopped: true }, NOW).text, '微明 已停止')
  const portBusy = core.summarize(baseStatus({ running: false }), { startError: core.describeStartError({ ok: false, error: 'port-in-use', message: 'x' }, { lanPort: 4188 }) }, NOW)
  assert.equal(portBusy.text, '微明 ⚠ 端口 4188 被占用')
  const failed = baseStatus({ webdav: { configured: true, lastUpload: { at: '2026-12-17T13:00:00+08:00', ok: false, http: 401 } } })
  assert.equal(core.summarize(failed, {}, NOW).text, '微明 ⚠ 上传失败')
  assert.match(core.summarize(failed, {}, NOW).tooltip, /401/)
  const stale = baseStatus({ webdav: { configured: true, lastUpload: { at: '2026-12-17T11:00:00+08:00', ok: true } } })
  assert.equal(core.summarize(stale, {}, NOW).text, '微明 ⚠ 2小时前同步')
  const first = baseStatus({ webdav: { configured: true, lastUpload: null } })
  assert.equal(core.summarize(first, {}, NOW).text, '微明 ↻ 等待首次同步')
  const pluginDown = baseStatus({ plugins: [{ id: 'codex', enabled: true, ok: false }] })
  assert.equal(core.summarize(pluginDown, {}, NOW).tone, 'warning')
  assert.match(core.summarize(pluginDown, {}, NOW).tooltip, /codex/)
  const lanOnly = baseStatus({ webdav: { configured: false, lastUpload: null } })
  assert.equal(core.summarize(lanOnly, {}, NOW).text, '微明 ✓ 局域网')
  const nothing = baseStatus({ webdav: { configured: false }, lan: { listening: false, error: null } })
  assert.equal(core.summarize(nothing, {}, NOW).text, '微明 未配对')
})

test('relativeTime', () => {
  assert.equal(core.relativeTime('2026-12-17T13:09:40+08:00', NOW), '刚刚')
  assert.equal(core.relativeTime('2026-12-17T12:10:00+08:00', NOW), '1小时前')
  assert.equal(core.relativeTime('2026-12-15T13:10:00+08:00', NOW), '2天前')
  assert.equal(core.relativeTime('nonsense', NOW), '')
})

test('watchdog: starts on activate and when it dies, not when stopped by the person', () => {
  const down = { running: false }
  assert.equal(core.decideWatchdog({ status: { running: true }, now: NOW }).action, 'none')
  assert.equal(core.decideWatchdog({ status: down, first: true, autoRestart: false, now: NOW }).action, 'start')
  assert.equal(core.decideWatchdog({ status: down, autoRestart: true, now: NOW }).action, 'start')
  assert.equal(core.decideWatchdog({ status: down, autoRestart: false, now: NOW }).reason, 'auto-restart-off')
  assert.equal(core.decideWatchdog({ status: down, userStopped: true, first: true, now: NOW }).reason, 'user-stopped')
  assert.equal(core.decideWatchdog({ status: down, pythonFound: false, now: NOW }).reason, 'no-python')
  assert.equal(core.decideWatchdog({ status: down, bridgeExists: false, now: NOW }).reason, 'no-bridge')
  assert.equal(core.decideWatchdog({ status: null, now: NOW }).action, 'none')
})

test('watchdog: backs off after failed starts, up to five minutes', () => {
  const down = { running: false }
  const wait1 = core.decideWatchdog({ status: down, failures: 1, lastAttemptAt: NOW - 10_000, now: NOW })
  assert.equal(wait1.action, 'wait')
  assert.equal(wait1.retryAt, NOW - 10_000 + 30_000)
  assert.equal(core.decideWatchdog({ status: down, failures: 1, lastAttemptAt: NOW - 31_000, now: NOW }).action, 'start')
  assert.equal(core.decideWatchdog({ status: down, failures: 3, lastAttemptAt: NOW - 100_000, now: NOW }).action, 'wait')
  assert.equal(core.decideWatchdog({ status: down, failures: 3, lastAttemptAt: NOW - 121_000, now: NOW }).action, 'start')
  assert.equal(core.decideWatchdog({ status: down, failures: 20, lastAttemptAt: NOW - 299_000, now: NOW }).action, 'wait')
  assert.equal(core.decideWatchdog({ status: down, failures: 20, lastAttemptAt: NOW - 301_000, now: NOW }).action, 'start')
})

test('serveArgs and resolveBridge', () => {
  assert.deepEqual(core.serveArgs({}), ['--port', '4188'])
  assert.deepEqual(core.serveArgs({ lanPort: 5000, lanEnabled: false }), ['--port', '5000', '--no-lan'])
  const root = mkdtempSync(join(tmpdir(), 'weiming-orca-'))
  mkdirSync(join(root, 'bridge'))
  writeFileSync(join(root, 'bridge', 'quota_bridge.py'), '')
  writeFileSync(join(root, 'bridge', 'BUNDLE.json'), '{"version":"2.0.0"}')
  assert.deepEqual(core.resolveBridge(root), { entry: join(root, 'bridge', 'quota_bridge.py'), external: false, exists: true, version: '2.0.0' })
  const ext = core.resolveBridge(root, join(root, 'bridge'))
  assert.equal(ext.entry, join(root, 'bridge', 'quota_bridge.py'))
  assert.equal(ext.external, true)
  assert.equal(core.resolveBridge(root, join(root, 'nope.py')).exists, false)
})

test('publicState carries no secrets and keeps the panel fields', () => {
  const s = core.publicState({ python: { found: true, ok: true, cmd: 'python', exe: 'D:\\x\\python.exe', version: [3, 11, 7], crypto: true, tried: [{ cmd: 'py -3' }] },
    bridge: { external: false, exists: true, version: '2.0.0', entry: 'C:\\secret\\path' }, status: baseStatus(), userStopped: false, settings: { lanPort: 4188, pythonPath: 'x' } })
  const text = JSON.stringify(s)
  assert.ok(!text.includes('secret'))
  assert.equal(s.python.tried[0], 'py -3')
  assert.equal(s.settings.keepRunningOnExit, true)
})

test('runProcess passes stdin and reports a missing command', async () => {
  const echo = await core.runProcess(process.execPath, ['-e', 'process.stdin.pipe(process.stdout)'], { input: '{"a":1}' })
  assert.equal(echo.code, 0)
  assert.equal(echo.stdout, '{"a":1}')
  const missing = await core.runProcess('definitely-not-a-command-weiming', [], { timeout: 5000 })
  assert.equal(missing.code, -1)
  const slow = await core.runProcess(process.execPath, ['-e', 'setTimeout(()=>{}, 10000)'], { timeout: 300 })
  assert.equal(slow.error, 'timeout')
})

test('language: normalize, status first, then system', () => {
  assert.equal(core.normalizeLang('zh_CN'), 'zh')
  assert.equal(core.normalizeLang('zh-Hant-TW'), 'zh')
  assert.equal(core.normalizeLang('en-US'), 'en')
  assert.equal(core.normalizeLang('de'), 'en')
  assert.equal(core.normalizeLang(''), null)
  assert.equal(core.uiLang({ lang: { effective: 'en' } }, 'zh-CN'), 'en')
  assert.equal(core.uiLang(null, 'zh-CN'), 'zh')
  assert.equal(core.uiLang(null, 'fr-FR'), 'en')
})

test('summarize and times in English', () => {
  const s = core.summarize(baseStatus(), {}, NOW, 'en')
  assert.equal(s.text, 'Foregleam ✓ synced 2 min ago')
  assert.equal(s.level, 'ok')
  assert.equal(core.summarize(baseStatus({ running: false }), { userStopped: true }, NOW, 'en').text, 'Foregleam stopped')
  const rate = baseStatus({ webdav: { configured: true, providerName: 'Koofr', lastUpload: { at: '2026-12-17T13:08:00+08:00', ok: false, http: 429, reason: 'rate' } } })
  assert.equal(core.summarize(rate, {}, NOW, 'en').text, 'Foregleam ⏳ drive rate limited')
  assert.match(core.summarize(rate, {}, NOW, 'en').tooltip, /Koofr/)
  assert.equal(core.summarize(rate, {}, NOW).text, '微明 ⏳ 网盘限流')
  assert.equal(core.describeStartError({ ok: false, error: 'port-in-use' }, { lanPort: 4188 }, 'en').short, 'port 4188 in use')
  assert.equal(core.relativeTime('2026-12-17T12:10:00+08:00', NOW, 'en'), '1 h ago')
})
