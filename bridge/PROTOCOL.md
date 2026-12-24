# Foregleam quota bridge protocol

[简体中文](PROTOCOL.zh-CN.md)

To connect your own tool or editor, start with the [integration guide](https://github.com/palelit/foregleam-bridge/blob/main/docs/integration.md), which has steps and examples. This page is the full reference.

| Part | Who needs it | Stability |
|---|---|---|
| 1. Tool → bridge (protocol 1) | Authors of AI tools | **Stable.** Optional fields may be added; existing ones are not changed or removed. An incompatible change gets a new protocol number |
| 2. Bridge → app (payload v2) | Anyone who wants to know what is sent | Public, but **may change**. Integrate through part 1 |
| 3. Model names | Anyone who wonders where names come from | Rules change as new models appear |
| 4. Command line | Authors of editor plugins | **Stable.** Commands and returned fields may be added; ignore fields you don't know |

The bridge (`quota_bridge.py`) is a standalone program that doesn't depend on any IDE. It collects usage and quotas of AI coding tools from **plugins**, removes duplicates, estimates costs, sums everything up, encrypts it and sends it to Foregleam on your phone, through your own WebDAV drive (such as Koofr or Jianguoyun) or the same Wi-Fi.

```
tools' local records ─► plugins (built-in / third-party / your own) ─ JSONL ─► bridge ─► encrypted ─► drive / LAN ─► Foregleam app
```

- A plugin only translates one tool's records into the common format. Duplicates, prices, totals, currencies, encryption and uploads are the bridge's job.
- The app knows no specific tool and only shows the generic fields below, so a new tool needs no app update.
- Plugins run on the computer. The app only receives data; it never downloads or runs code.

---

## Part 1: Tool → bridge

### 1. Plugin folder

```
~/.weiming/plugins/<plugin-id>/
  weiming-plugin.json
  (the plugin's own files)
```

`weiming-plugin.json`:

```json
{
  "protocol": 1,
  "id": "crush",
  "name": "crush",
  "version": "0.1.0",
  "command": ["python", "main.py"],
  "interval": 60,
  "provides": ["usage", "quota"],
  "tools": [
    {"id": "crush", "name": "crush", "short": "crush", "color": "#6C72D9"}
  ]
}
```

| Field | Required | Description |
|---|---|---|
| `protocol` | Yes | Always `1` |
| `id` | Yes | `[a-z0-9-]{1,32}`, same as the folder name. Must not be a built-in plugin's id (`claude-code`, `codex`, `antigravity`, `opencode`, `muse`, `herdr-history`, `orca`, `herdr-usage`, `agy-plan`) |
| `command` | Yes | The command to run in the plugin folder (an array, no shell) |
| `interval` | No | Seconds between runs. Default 60, minimum 30 |
| `provides` | Yes | `usage`, `quota` or both |
| `tools` | No | How to display the tools this plugin reports. `color` is `#RRGGBB` |

### 2. How it is run

The bridge runs `command` every `interval` seconds in the plugin folder, with these environment variables:

| Variable | Meaning |
|---|---|
| `WEIMING_PROTOCOL` | `1` |
| `WEIMING_STATE_DIR` | A private folder the plugin can write to, for example to remember file offsets |
| `WEIMING_SINCE` | A hint: only records after this time (ISO 8601) are needed. 35 days ago on the first run |

- Write results to **stdout, one JSON object per line** (JSONL, UTF-8). Write logs to stderr.
- The time limit is 60 seconds. A non-zero exit code marks the run as failed, but lines already printed are kept.
- Printing the same record again is fine: the bridge removes duplicates by `id`.

Programs that **don't want to be a plugin** can append the same lines to `~/.weiming/inbox/<any name>.jsonl`. The bridge reads what is new.

### 3. Line types

Every line has a `type`. Unknown types and unknown fields are ignored.

#### `usage`: tokens of one model call

```json
{"type":"usage","id":"crush:ses_01:msg_07","ts":"2026-12-17T13:04:00+08:00",
 "tool":"crush","provider":"deepseek","model":"deepseek-v4.1-flash",
 "input":1200,"output":340,"cacheRead":56000,"cacheWrite":0}
```

| Field | Required | Description |
|---|---|---|
| `id` | Yes | Globally unique and stable (suggested: `plugin-id:session:message`). If an `id` appears again, the line with the larger token total wins, because streaming writes the same message several times |
| `ts` | Yes | ISO 8601 or Unix seconds |
| `tool` | Yes | Tool id, such as `claude-code`, `codex` or `opencode` |
| `provider` | No | Model provider, such as `anthropic`, `openai`, `deepseek`, `moonshot`, `zhipu`, `qwen` or `ollama`. Inferred from the model name if missing |
| `model` | Yes | The model name exactly as the tool recorded it. Don't shorten it |
| `input` / `output` / `cacheRead` / `cacheWrite` | No | Non-negative integers, default 0. Count reasoning tokens in `output` |
| `total` | No | Use this when only a total is known, with no split. It is marked as "total only" |
| `cost` + `currency` | No | The actual cost the tool reported (such as `0.0123`, `"USD"`). It replaces the estimate |
| `local` | No | `true` for a local model: tokens are counted, cost is not |

#### `quota`: one limit

```json
{"type":"quota","id":"claude-code.5h","tool":"claude-code","provider":"anthropic",
 "label":"5h","kind":"window","usedPercent":40,"resetAt":"2026-12-17T16:00:00+08:00",
 "windowSeconds":18000,"plan":"Max","readAt":"2026-12-17T13:04:00+08:00"}
```

| Field | Required | Description |
|---|---|---|
| `id` | Yes | Stable id. The app remembers the user's selection and order by it |
| `tool` / `provider` | Yes / No | As above |
| `label` | Yes | Short name, such as "5h", "week", "Fable week" or "Balance". The app rewrites the window word (`5h` / `5 hours` / `5 小时`, `week` / `weekly` / `本周`) in its own language and keeps the name in front of it (such as Fable), so English and Chinese both work. The window itself is taken from `windowSeconds` and the id suffix (`.5h` / `.week`), not from this text |
| `kind` | Yes | `window` (percentage of a time window), `balance` or `count` |
| `usedPercent` | For `window` | 0–100 |
| `resetAt` / `windowSeconds` | No | Next reset / window length in seconds. The app currently knows two windows, "5 hours" and "week": up to 6 hours is shown as 5 hours, anything longer as a week |
| `balance` | For `balance` | `{"amount":23.5,"currency":"CNY"}`, optionally with `"total"`. The app currently shows only balances that have a `total` |
| `count` | For `count` | `{"used":30,"limit":100}`, both required |
| `account` / `accountName` | No | For several accounts of the same tool, see below |
| `plan` | No | Plan name, such as `Max` or `Pro` |
| `readAt` | Yes | When this number was read (not when the plugin ran) |
| `estimated` | No | `true` if the number is an estimate, for example a count derived from local records |

If several sources report the same `id`, the one with the latest `readAt` is used. Quotas without a new reading for 14 days are no longer sent to the phone.

**Several accounts.** When two accounts are signed in to the same tool, their quotas have the same `id`. Tell them apart with `account`:

```json
{"type":"quota","id":"claude-code.5h","tool":"claude-code","label":"5h","kind":"window","usedPercent":22,"readAt":1797500000}
{"type":"quota","id":"claude-code.5h","tool":"claude-code","label":"5h","kind":"window","usedPercent":52,"readAt":1797500000,
 "account":"acct_8f2c","accountName":"Work"}
```

- **Leave `account` out for the main account** (`"default"` also means the main account). That is the one signed in to the tool's default config folder. This is what lets readings from different sources merge.
- `account` is a stable, unique identifier of up to 512 characters, such as the tool's internal account id. The bridge keeps only a hash of it; the original is neither stored nor uploaded.
- `accountName` is a short name **the user chose**, up to 12 characters, shown on the phone. Names containing `@` are dropped. Don't use email addresses or real names.
- The bridge numbers the accounts of each tool: the main one is 1, others start at 2. The second line above reaches the phone as `claude-code.2.5h` and is shown as "Claude Work 5h", or "Claude Acct2 5h" without a name.
- Users can rename accounts with `python quota_bridge.py accounts --tool claude-code --account 2 --name Work`. That takes precedence over `accountName`.
- Up to 20 accounts per tool. `usage` lines have no account; usage from all accounts is counted together.

#### `model`: model display name (optional)

```json
{"type":"model","model":"qwen3-coder:30b-a3b-q4_K_M","name":"Qwen3 Coder 30B","short":"Qwen3 Coder","tiny":"Q3C","local":true}
```

Without it, the bridge generates the names (see part 3).

#### `price`: price (optional)

```json
{"type":"price","model":"deepseek-v4.1-flash","currency":"CNY","perMTok":{"input":1,"output":4,"cacheRead":0.1,"cacheWrite":1}}
```

Prices are per million tokens. Order of precedence: `cost` on the record > prices the user set in the bridge > prices from plugins > the built-in price list. With none of these, the model is marked "unpriced": tokens are counted, and it is not treated as free.

### 4. Privacy

The bridge keeps only the fields listed here. Anything else a plugin prints (prompts, paths, email addresses and so on) is dropped and never leaves the computer. Only a hash of `account` is kept. `label`, `plan`, `accountName` and model names go to the phone as they are, so don't put personal information in them.

---

## Part 2: Bridge → app (payload v2)

The format is public, but only you can read your data: it is encrypted with your own key, which exists only on this computer and the phones you paired. `python quota_bridge.py payload` prints your own payload unencrypted, and [samples/payload-v2.sample.json](https://github.com/palelit/foregleam-bridge/blob/main/samples/payload-v2.sample.json) is a complete made-up sample.

### Transport

- Plain JSON → raw deflate (`zlib`, `wbits=-15`) → 3-byte prefix `WM2` → AES-256-GCM, laid out as `nonce(12) || ciphertext || tag(16)` (CryptoKit's `SealedBox(combined:)`).
- After decryption, `WM2` at the start means v2; `{` means the old v1 (quotas only).
- Cloud drive: the file path is `path` in the pairing code. LAN: `GET /v2/payload` with `Authorization: Bearer <pairing code>` returns the same encrypted bytes.
- Key: 32 bytes in base64url, shared by cloud drive and LAN. It is `k=` in the cloud drive code. The LAN code `weiming-quota:1?lan=<address>:<port>&t=<pairing code>` also ends with an optional `&k=<key>` (old app versions ignore it), so phones that only use the LAN can decrypt v2. If the config has no key yet, showing a pairing code (`pair` / `--qr`) creates and saves one.

### Structure

```json
{
  "v": 2,
  "generatedAt": "2026-12-17T13:06:00+08:00",
  "bridge": {"version": "2.0.0"},
  "tz": "Asia/Shanghai",
  "tools": [
    {"id":"claude-code","name":"Claude Code","short":"Claude","color":"#E07A4F"}
  ],
  "providers": [
    {"id":"anthropic","name":"Anthropic"}
  ],
  "models": [
    {"id":"claude-opus-5-5","raw":["claude-opus-5-5-20261101"],"provider":"anthropic",
     "name":"Opus 5.5","short":"Opus 5.5","tiny":"O5.5","local":false,"priced":true}
  ],
  "quotas": [
    {"id":"claude-code.5h","tool":"claude-code","provider":"anthropic","label":"5 小时","kind":"window",
     "usedPercent":40,"resetAt":"…","windowSeconds":18000,"plan":"Max","readAt":"…","source":"orca"}
  ],
  "usage": {
    "pricingVersion": "2026-10-30",
    "days": [
      {"d":"2026-12-17","rows":[
        {"t":0,"m":0,"in":39194,"out":19796887,"cr":6245813707,"cw":82514181,"n":0,
         "cost":2162.49,"cur":"USD","est":0}
      ]}
    ],
    "today": {"d":"2026-12-17","hours":[ {"h":6,"t":0,"tok":1234567,"cost":2.68,"cur":"USD"} ]},
    "sources": [ {"plugin":"claude-code","ok":true,"lastRun":"…","records":12345} ]
  }
}
```

- `quotas[].account`: `{"n":2,"name":"Work"}`, only with several accounts. `n` is the number; `name` is the user's name for it and is missing if there is none. The account name is already part of `label`.
- `days`: the last 35 days in local time. Each row is one tool × one model for that day. `t` and `m` are indexes into `tools` and `models`.
- `n`: tokens reported only as a total, with no split (not included in `in/out/cr/cw`). A row's total is `in+out+cr+cw+n`.
- `cost` + `cur`: the row's cost in its original currency (Chinese models may be in `CNY`); `null` means unpriced. `est` is the part of it that is estimated. Local models have `cost` `0` and `local: true` on the model.
- The app converts to the currency the user chose (UnionPay rates), groups by tool or provider, and sums up today / 7 days / 30 days.
- Size: about 3–6 KB compressed for 35 days and a dozen models.

---

## Part 3: Model names (done by the bridge)

1. Clean up: remove routing prefixes (`openrouter/`, `anthropic/`, `bedrock/`…), dates (`-20261101`, `@2026-11-01`), `-latest`, `-preview`, `:free`, and local quantization tags (`-q4_K_M`, `:q8_0`, `-gguf`).
2. Look it up in the built-in table (`claude-opus-5-5` → Opus 5.5, `gpt-6.2-astra` → GPT-6.2 Astra). `model` lines from plugins come first.
3. If it isn't there, build a name from family + version + size: `qwen3-coder-480b-a35b-instruct` → Qwen3 Coder 480B.
4. Three lengths: `name` (full), `short` (≤ 12 characters, for lists and medium widgets) and `tiny` (≤ 6 characters, for small widgets and Live Activities). For circular Lock Screen widgets the app takes 2–3 characters from `tiny`.
5. If two `short` or `tiny` names in one payload are the same, one more part of the name is kept to tell them apart.
6. Users can long-press to rename a model in the app. Their name wins and is stored on the phone.

---

## Part 4: Command line

Hosts such as Orca, Paseo and herdr control the bridge only through its command line and never read its files. Add `--json` to every command: stdout is then a single JSON object (UTF-8), logs go to stderr, and exit code 0 means `ok: true`.

```
python quota_bridge.py <command> --json [--port 4188] [--no-lan] [--interval 120] [--dav-format v2|v1]
```

| Command | What it does |
|---|---|
| `start [--upgrade]` | Starts the background service, unless it is already running. With `--upgrade`, a running copy older than this one is replaced. The pid is in `~/.weiming/bridge.pid`, the log in `~/.weiming/bridge.log` |
| `stop` | Stops the service (writes `~/.weiming/bridge.stop` so it exits by itself, and ends the process after 15 seconds if it doesn't) |
| `status` | Whether it is running, each plugin's last result, the last upload, and whether cloud drive / LAN are set up. No passwords, keys or pairing codes |
| `pair [--svg] [--matrix]` | Pairing information: the QR code's text (the host draws it) and LAN addresses. Without `--json` it draws the code in the terminal (same as `--qr`) |
| `watchdog` | Starts the service if it isn't running, otherwise does nothing. For schedulers and host timers; the bridge never installs a scheduled task itself |
| `sync [--wait seconds]` | Makes the service run every plugin now and upload ("Sync now"). With a cloud drive it waits for the upload, up to 90 seconds by default; `--wait 0` doesn't wait |
| `webdav-setup` | Sets up a WebDAV drive without prompts. Reads `{"provider": "jianguoyun\|koofr\|custom", "base": "(https address, for custom)", "user": "...", "password": "...", "path": "weiming/quota.dat"}` from **stdin**. `path` is optional and defaults to `weiming/quota.dat`; `.bin` is changed to `.dat` because Koofr can't download .bin files. The settings are checked with PROPFIND and saved only if that works, and a key is created if there is none. Credentials are never command-line arguments (visible in process lists) and are never echoed back. A running service picks up the new settings within seconds. Hosts that can't write to stdin can use `--input-file file`, which is deleted right after reading |
| `dirs [--tool tool --add folder \| --remove folder]` | Extra data folders. When one tool has a config folder per account, add the ones other than the default so their **usage** is read. Tools: `claude-code`, `codex`, `antigravity`, `opencode`; up to 20 folders each |
| `accounts [--tool tool --account number --name name \| --forget]` | Accounts that have **quotas**: list, name (an empty name restores the default) or remove |
| `lang [--set auto\|zh\|en]` | Language of messages. `auto` uses the host's `WEIMING_HOST_LANG` environment variable, then the system language |

The older flags (`--setup-webdav`, `--once`, `--qr`, `--no-lan`, or no command to run in the foreground) still work. `--setup-webdav` asks for a password interactively, so hosts should open a terminal for it.

### Results

`start` / `watchdog`:

```json
{"ok": true, "started": true, "running": true, "pid": 12345, "message": "Started", "lan": true, "lanError": null}
```

- Already running: `"started": false`.
- Failed: `"ok": false`, with `error` set to `port-in-use` (the LAN port is taken; use another `--port` or add `--no-lan`), `not-started` or `spawn-failed`.

`stop`: `{"ok": true, "stopped": true, "running": false, "message": "Stopped"}`. If it wasn't running, `"stopped": false`.

`sync`: `{"ok": true, "requested": true, "message": "Uploaded", "upload": {"at": "…", "ok": true, "http": 201, "bytes": 4380}}`. `error` is `not-running` if the service isn't running, `timeout` if no upload result arrived in time, or the reason the upload failed (`rate`, `auth`, `http`).

`webdav-setup`: `{"ok": true, "configured": true, "path": "weiming/quota.dat", "provider": "koofr", "providerName": "Koofr", "message": "Koofr is set up"}`. On failure `error` is `missing` (a field is empty), `auth` (wrong account or app password, with `http`), `rate` (the drive is rate limiting), `http`, `network`, `bad-url` or `bad-path`.

`dirs`: `{"ok": true, "dirs": [{"tool": "claude-code", "name": "Claude Code", "path": "…", "exists": true}], "tools": [{"id": "claude-code", "name": "Claude Code", "hint": "…"}]}`. Adding returns `path` (choosing a subfolder such as `projects` moves up one level) and `files`, the number of record files found. On failure `error` is `bad-tool`, `missing`, `bad-dir`, `default` (already read), `exists`, `too-many` or `not-found`.

`accounts`: `{"ok": true, "accounts": [{"tool": "claude-code", "toolName": "Claude", "account": 2, "main": false, "name": "Work", "shownName": "Work", "quotas": 3}]}`. `name` is `null` if there is none. On failure `error` is `bad-name` (contains `@`) or `not-found`.

`lang`: `{"ok": true, "setting": "auto", "effective": "en"}`.

`status`:

```json
{
  "version": "2.0.0", "build": {…}, "runningBuild": {…}, "running": true, "pid": 12345,
  "startedAt": "2026-12-17T13:00:00+08:00", "heartbeat": "2026-12-17T13:06:00+08:00",
  "home": "C:\\Users\\…\\.weiming",
  "webdav": {"configured": true, "path": "weiming/quota.dat", "provider": "koofr", "providerName": "Koofr", "format": "v2",
             "lastUpload": {"at": "2026-12-17T13:04:00+08:00", "ok": true, "http": 201, "format": "v2", "bytes": 4380,
                            "reason": null, "retryAt": null, "message": "Uploaded to Koofr"}},
  "lan": {"configured": true, "listening": true, "port": 4188, "error": null, "addresses": ["192.168.1.20"]},
  "encryption": {"configured": true},
  "extraDirs": [], "dirTools": [{"id": "claude-code", "name": "Claude Code", "hint": "…"}],
  "accounts": [{"tool": "claude-code", "toolName": "Claude", "account": 1, "main": true, "name": null, "shownName": "Main account", "quotas": 3}],
  "lang": {"setting": "auto", "effective": "en"},
  "plugins": [
    {"id": "claude-code", "kind": "builtin", "provides": ["usage"], "enabled": true, "ok": true,
     "lastRun": "2026-12-17T13:05:00+08:00", "lastOk": "2026-12-17T13:05:00+08:00", "message": "12 lines",
     "records": 12345, "latest": "2026-12-17T13:04:50+08:00", "quotas": 0}
  ]
}
```

- `build` describes this copy of the code, `runningBuild` the one that is running. If they differ, another copy is running; `start --upgrade` replaces it if it is older.
- `webdav.lastUpload.reason` says why an upload failed: `rate` (rate limited; retried after `retryAt`), `auth` (account or password rejected; automatic uploads pause until the settings change or the user syncs manually) or `http`.
- `extraDirs`, `dirTools` and `accounts` are the same as in the `dirs` and `accounts` commands. `extraDirs[].path` is a local path; don't send it anywhere.
- `plugins[].records` and `quotas` are totals in the ledger; `latest` is the time of the newest usage record.
- `running` is true if the process in the pid file is alive and its heartbeat (every 15 seconds) is less than 90 seconds old.
- `plugins[].kind` is `builtin`, `external` or `inbox`. `ok: null` means it hasn't run yet. `message` is for people; don't parse it.
- `lan.error` says why the LAN port isn't open although the service is running. Cloud drive uploads still work.

`pair` (`--svg` adds `svg` to `webdav` and `lan`, the QR code as SVG text, which needs Python's `qrcode` package and is `null` without it; `--matrix` adds `matrix`, the code as rows of `0`/`1`, for hosts that can't show SVG):

```json
{"webdav": {"configured": true, "qr": "weiming-quota:1?dav=…&path=…&u=…&p=…&k=…"},
 "lan": {"qr": "weiming-quota:1?lan=192.168.1.20:4188&t=123456", "port": 4188, "addresses": ["192.168.1.20"]}}
```

`webdav.qr` contains the drive's app password and the decryption key, and `&k=` at the end of `lan.qr` is the decryption key too. Hosts may only draw them as QR codes for the user to scan: never log or upload them. `webdav.qr` is `null` if no cloud drive is set up. If the config has no key yet, `pair` creates and saves one, shared by cloud drive and LAN. Without a key the service answers `/v2/payload` with 503.

### Other commands

- `payload [--out file]`: runs every plugin and prints the plain v2 payload, for debugging and app development. It is not encrypted but contains only the fields listed here.
- `serve`: runs the service in the foreground (this is what `start` runs in the background).

### Appendix: extra fields of built-in plugins

Built-in plugins run inside the bridge, and their `usage` lines may carry a few more pricing details. They are ignored if an external plugin sends them: `cacheWrite1h` (the part of `cacheWrite` in the 1-hour cache, priced at twice the input price), `tier` (`standard` / `fast` / `flex`, Codex service tier), `speed` (`fast`), and `priorCost` + `priorEstimated` (the USD cost already calculated for old total-only records imported from the herdr-quota ledger).
