# 微明额度桥协议

[English](PROTOCOL.md)

想接入自己的工具或编辑器，先看[接入指南](https://github.com/palelit/foregleam-bridge/blob/main/docs/integration.zh-CN.md)，里面有步骤和示例；这里是完整的字段说明。

| 部分 | 谁会用到 | 稳定性 |
|---|---|---|
| 一、工具 → 额度桥（协议 1） | AI 工具作者 | **稳定。** 只会增加可选字段，不改也不删现有字段；有不兼容的改动会升协议号 |
| 二、额度桥 → App（载荷 v2） | 想了解传了什么的人 | 公开但**可能调整**。要接入请用第一部分 |
| 三、模型名 | 想知道名字怎么来的人 | 规则会随新模型更新 |
| 四、命令行 | 编辑器插件作者 | **稳定。** 只会增加命令和返回字段，请忽略不认识的字段 |

额度桥（`quota_bridge.py`）是独立程序，不依赖任何 IDE。它从**插件**收集 AI 编程工具的用量和额度，去重、估价、汇总后加密，传给手机上的微明（你自己的 WebDAV 网盘，如 Koofr、坚果云，或同一 Wi-Fi）。

```
各工具的本地记录 ──► 插件（内置 / 第三方 / 用户自写）── JSONL ──► 额度桥 ──► 加密 ──► 网盘 / 局域网 ──► 微明 App
```

- 插件只负责「把某个工具的记录翻译成统一格式」。去重、价格、汇总、货币、加密、上传都由额度桥做。
- App 不认识任何具体工具，只按本协议的通用字段显示。新工具接入不需要更新 App。
- 插件运行在电脑上。App 只接收数据，不下载、不执行代码。

---

## 第一部分：插件 → 额度桥

### 1. 插件目录

```
~/.weiming/plugins/<plugin-id>/
  weiming-plugin.json
  （插件自己的程序文件）
```

`weiming-plugin.json`：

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

| 字段 | 必填 | 说明 |
|---|---|---|
| `protocol` | 是 | 固定 `1` |
| `id` | 是 | `[a-z0-9-]{1,32}`，和目录名一致；不能和内置插件重名（`claude-code`、`codex`、`antigravity`、`opencode`、`muse`、`herdr-history`、`orca`、`herdr-usage`、`agy-plan`） |
| `command` | 是 | 在插件目录里执行的命令（数组，不经过 shell） |
| `interval` | 否 | 调用间隔秒数，默认 60，最小 30 |
| `provides` | 是 | `usage`、`quota` 中的一个或两个 |
| `tools` | 否 | 该插件产出的工具的显示信息；`color` 为 `#RRGGBB` |

### 2. 调用方式

额度桥按 `interval` 调用 `command`，工作目录是插件目录。环境变量：

| 变量 | 含义 |
|---|---|
| `WEIMING_PROTOCOL` | `1` |
| `WEIMING_STATE_DIR` | 插件可写的私有目录，用来存读取进度（文件偏移等） |
| `WEIMING_SINCE` | 建议只输出这个时间（ISO 8601）之后的记录；首次运行为 35 天前 |

- 插件把结果写到 **stdout，每行一个 JSON 对象**（JSONL，UTF-8）。日志写 stderr。
- 超时 60 秒；非 0 退出码视为本次失败，已输出的行仍然采用。
- 同一条记录重复输出没关系：额度桥按 `id` 去重。

**不想写插件**的程序，也可以直接把同样格式的行追加到 `~/.weiming/inbox/<任意名>.jsonl`，额度桥会读取新增部分。

### 3. 行类型

每行都有 `type`。未知 `type` 和未知字段一律忽略。

#### `usage`：一次模型调用的 token

```json
{"type":"usage","id":"crush:ses_01:msg_07","ts":"2026-12-17T13:04:00+08:00",
 "tool":"crush","provider":"deepseek","model":"deepseek-v4.1-flash",
 "input":1200,"output":340,"cacheRead":56000,"cacheWrite":0}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | 是 | 全局稳定唯一（建议 `插件id:会话:消息`）。同一 `id` 再次出现时，token 总数更大的那条生效（流式写入会多次输出同一条消息） |
| `ts` | 是 | ISO 8601 或 Unix 秒 |
| `tool` | 是 | 工具 id，如 `claude-code`、`codex`、`opencode` |
| `provider` | 否 | 模型厂商，如 `anthropic`、`openai`、`deepseek`、`moonshot`、`zhipu`、`qwen`、`ollama`。缺省时额度桥按模型名推断 |
| `model` | 是 | 工具记录里的原始模型名，原样给出，不要自己缩写 |
| `input` / `output` / `cacheRead` / `cacheWrite` | 否 | 非负整数，缺省为 0。推理 token 算进 `output` |
| `total` | 否 | 只有总数、没有拆分时填这个（会被标为「只报告了总量」） |
| `cost` + `currency` | 否 | 工具自己报告的实际费用（如 `0.0123`, `"USD"`）。给了就以它为准，不再按价格表估 |
| `local` | 否 | `true` 表示本地模型，只计 token 不计费用 |

#### `quota`：一个额度

```json
{"type":"quota","id":"claude-code.5h","tool":"claude-code","provider":"anthropic",
 "label":"5 小时","kind":"window","usedPercent":40,"resetAt":"2026-12-17T16:00:00+08:00",
 "windowSeconds":18000,"plan":"Max","readAt":"2026-12-17T13:04:00+08:00"}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | 是 | 稳定 id，用户在 App 里的选择和排序靠它记住 |
| `tool` / `provider` | 是 / 否 | 同上 |
| `label` | 是 | 短名称，如「5 小时」「本周」「Fable 本周」「余额」。App 会按自己的界面语言重写其中的窗口词（「5 小时 / 5h / 5 hours」「本周 / week / weekly」），只保留前面的名字（如 Fable），所以中文、英文都可以；窗口长短以 `windowSeconds` 和 id 后缀（`.5h` / `.week`）为准，不看这里的文字 |
| `kind` | 是 | `window`（时间窗口百分比）、`balance`（余额）、`count`（次数） |
| `usedPercent` | window 必填 | 0–100 |
| `resetAt` / `windowSeconds` | 否 | 下次重置时间 / 窗口长度（秒）。App 目前只有「5 小时」和「周」两种窗口：不超过 6 小时的显示成 5 小时，更长的显示成周 |
| `balance` | balance 必填 | `{"amount":23.5,"currency":"CNY"}`，可加 `"total"`。App 目前只显示有 `total` 的余额 |
| `count` | count 必填 | `{"used":30,"limit":100}`，两个都要有 |
| `account` / `accountName` | 否 | 同一工具有多个账号时用，见下 |
| `plan` | 否 | 套餐名，如 `Max`、`Pro` |
| `readAt` | 是 | 这个数字是什么时候读到的（不是插件运行时间） |
| `estimated` | 否 | `true` 表示是估算值（如按本地记录推算的次数） |

同一个 `id` 有多个来源时，取 `readAt` 最新的那份。超过 14 天没有新读数的额度不再发给手机。

**多账号。** 同一个工具登录了两个账号时，两边的额度 `id` 相同，用 `account` 区分：

```json
{"type":"quota","id":"claude-code.5h","tool":"claude-code","label":"5 小时","kind":"window","usedPercent":22,"readAt":1797500000}
{"type":"quota","id":"claude-code.5h","tool":"claude-code","label":"5 小时","kind":"window","usedPercent":52,"readAt":1797500000,
 "account":"acct_8f2c","accountName":"工作"}
```

- **主账号不要带 `account`**（写 `"default"` 也算主账号）。主账号是这个工具在默认配置目录里登录的那个，这样才能和其他来源的读数合到一起。
- `account` 是稳定、唯一的标识，最多 512 个字符，用工具内部的账号 id 就行。额度桥只存它的摘要，原文不保存、不上传。
- `accountName` 是用户**自己起**的短名，最多 12 个字，会显示在手机上。带 `@` 的会被丢掉。不要用邮箱或真实姓名。
- 额度桥给每个工具的账号排号，主账号是 1，其他从 2 开始。上面第二行到手机上是 `claude-code.2.5h`，显示为「Claude 工作 5 小时」；没有名字时显示「Claude 账号2 5 小时」。
- 用户可以改名：`python quota_bridge.py accounts --tool claude-code --account 2 --name 工作`，优先于 `accountName`。
- 每个工具最多 20 个账号。`usage` 行没有账号，所有账号的用量合并统计。

#### `model`：模型显示名（可选）

```json
{"type":"model","model":"qwen3-coder:30b-a3b-q4_K_M","name":"Qwen3 Coder 30B","short":"Qwen3 Coder","tiny":"Q3C","local":true}
```

不提供时由额度桥自动生成（见第三部分）。

#### `price`：价格（可选）

```json
{"type":"price","model":"deepseek-v4.1-flash","currency":"CNY","perMTok":{"input":1,"output":4,"cacheRead":0.1,"cacheWrite":1}}
```

单位是每百万 token。优先级：记录自带 `cost` > 用户在额度桥里设置的价格 > 插件提供的价格 > 内置价格表。都没有时记为「未定价」，只统计 token，不当作免费。

### 4. 隐私

额度桥只保留本协议列出的字段，其他字段（提示词、路径、邮箱等）即使插件输出了也会丢弃，不会离开电脑。`account` 只留摘要。`label`、`plan`、`accountName` 和模型名会原样传到手机，不要在里面放个人信息。

---

## 第二部分：额度桥 → App（载荷 v2）

格式公开，数据仍然只有你能看：内容用你自己的密钥加密，密钥只在这台电脑和配对的手机上。可以用 `python quota_bridge.py payload` 看自己的明文载荷，编造的完整样例在 [samples/payload-v2.sample.json](https://github.com/palelit/foregleam-bridge/blob/main/samples/payload-v2.sample.json)。

### 传输

- 明文 JSON → `zlib` 原始 deflate（`wbits=-15`）→ 前面加 3 字节 `WM2` → AES-256-GCM 加密，格式 `nonce(12) || 密文 || tag(16)`（即 CryptoKit `SealedBox(combined:)`）。
- 解密后以 `WM2` 开头的是 v2；以 `{` 开头的是旧版 v1（只有额度）。
- 网盘：文件路径同配对二维码里的 `path`。局域网：`GET /v2/payload`，`Authorization: Bearer <配对码>`，返回同样的加密二进制。
- 密钥：base64url 编码的 32 字节，网盘和局域网共用同一把。网盘二维码里是 `k=`；局域网二维码 `weiming-quota:1?lan=<地址>:<端口>&t=<配对码>` 末尾也追加可选参数 `&k=<密钥>`（旧版 App 忽略它），只用局域网的手机也能解 v2。配置里没有密钥时，显示配对二维码（`pair` / `--qr`）会生成一把并保存。

### 结构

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

- `quotas[].account`：`{"n":2,"name":"工作"}`，多账号时才有；`n` 是编号，`name` 是用户起的名字（没起就没有）。账号名已经写进 `label`。
- `days`：最近 35 天，按本地时区分天；每行是「某工具 × 某模型」当天的合计。`t` / `m` 是 `tools` / `models` 的下标。
- `n`：只报告了总量、没有拆分的 token 数（不含在 `in/out/cr/cw` 里）。行的总 token = `in+out+cr+cw+n`。
- `cost` + `cur`：该行费用及其原始货币（国产模型可能是 `CNY`）；`null` = 未定价。`est`：其中属于推算的部分。本地模型 `cost` 为 `0`，模型上 `local: true`。
- App 负责按用户选的货币和银联汇率换算、按工具或按厂商分组、算今天 / 7 天 / 30 天。
- 体积：35 天、十来个模型时，压缩后约 3–6 KB。

---

## 第三部分：模型名归一和缩写（额度桥负责）

1. 清洗：去掉路由前缀（`openrouter/`、`anthropic/`、`bedrock/`…）、日期戳（`-20261101`、`@2026-11-01`）、`-latest`、`-preview`、`:free`、本地量化标记（`-q4_K_M`、`:q8_0`、`-gguf`）。
2. 查内置别名表（如 `claude-opus-5-5` → Opus 5.5，`gpt-6.2-astra` → GPT-6.2 Astra）；插件的 `model` 行优先。
3. 查不到时按「系列 + 版本 + 尺寸」生成，例如 `qwen3-coder-480b-a35b-instruct` → Qwen3 Coder 480B。
4. 三档长度：`name`（完整）、`short`（≤ 12 字符，列表和中号组件）、`tiny`（≤ 6 字符，小组件和实时卡片）。锁屏圆形组件由 App 从 `tiny` 取 2–3 个字符。
5. 同一份载荷里 `short` 或 `tiny` 重名时，自动多保留一段区分。
6. App 里用户可以长按改名，以用户的名字为准（保存在手机上）。

---

## 第四部分：外壳插件调用约定

Orca、Paseo、herdr 等外壳只通过命令行驱动额度桥，不直接读它的文件。所有命令都加 `--json`，stdout 只输出一个 JSON 对象（UTF-8），日志在 stderr；退出码 0 = `ok: true`。

```
python quota_bridge.py <命令> --json [--port 4188] [--no-lan] [--interval 120] [--dav-format v2|v1]
```

| 命令 | 作用 |
|---|---|
| `start [--upgrade]` | 后台启动常驻服务。已在运行就不重复启动；加 `--upgrade` 时，在跑的那份比这份旧就换成这份。pid 写在 `~/.weiming/bridge.pid`，日志在 `~/.weiming/bridge.log` |
| `stop` | 停止后台服务（写 `~/.weiming/bridge.stop` 让它自己退出，15 秒不退再结束进程） |
| `status` | 是否在运行、各插件上次运行结果、上次上传、网盘 / 局域网是否已配置。不含密码、密钥和配对码 |
| `pair [--svg] [--matrix]` | 配对信息：二维码内容字符串（外壳自己渲染）和局域网地址。不加 `--json` 时在终端画二维码（同 `--qr`） |
| `watchdog` | 服务不在就拉起，在就什么都不做。给计划任务 / 外壳定时调用；额度桥自己不安装计划任务 |
| `sync [--wait 秒]` | 让后台服务马上把所有插件跑一遍并强制上传（「立即同步」）。设置了网盘时等上传结果，默认最多 90 秒，`--wait 0` 不等 |
| `webdav-setup` | 非交互设置 WebDAV 网盘：从 **stdin** 读 `{"provider": "jianguoyun|koofr|custom", "base": "（custom 时的 https 地址）", "user": "...", "password": "...", "path": "weiming/quota.dat"}`（`path` 可省，默认 `weiming/quota.dat`；以 `.bin` 结尾会自动改成 `.dat`，因为 Koofr 下载不了 .bin），先用 PROPFIND 验证，通过才写进配置，没有密钥就生成一把。账号密码不放命令行参数（进程列表看得到），返回值里也不回显。正在运行的服务会在几秒内读到新配置并开始上传。没法写 stdin 的外壳可以用 `--input-file 文件`，读完立刻删除 |
| `dirs [--tool 工具 --add 目录 \| --remove 目录]` | 手动添加的数据目录：同一工具每个账号一个配置目录时，把默认目录之外的登记进来，**用量**才读得到。工具：`claude-code`、`codex`、`antigravity`、`opencode`，每个最多 20 个目录 |
| `accounts [--tool 工具 --account 编号 --name 名字 \| --forget]` | 有**额度**的账号：列出、起名（名字留空恢复默认）、删除 |
| `lang [--set auto\|zh\|en]` | 提示文字的语言。`auto` 先看外壳给的环境变量 `WEIMING_HOST_LANG`，再看系统语言 |

旧的参数形式（`--setup-webdav`、`--once`、`--qr`、`--no-lan`、不带命令时前台运行）继续可用。`--setup-webdav` 要输入密码，是交互式的，外壳应打开一个终端运行它。

### 返回结构

`start` / `watchdog`：

```json
{"ok": true, "started": true, "running": true, "pid": 12345, "message": "已启动", "lan": true, "lanError": null}
```

- 已在运行：`"started": false, "message": "已经在运行"`（`watchdog` 是 `"在运行，什么都不做"`）。
- 失败：`"ok": false`，`error` 取值 `port-in-use`（局域网端口被占用，换 `--port` 或加 `--no-lan`）、`not-started`、`spawn-failed`。

`stop`：`{"ok": true, "stopped": true, "running": false, "message": "已停止"}`；本来就没运行时 `"stopped": false`。

`sync`：`{"ok": true, "requested": true, "message": "已上传", "upload": {"at": "…", "ok": true, "http": 201, "bytes": 4380}}`；服务没在跑时 `"error": "not-running"`，等不到上传结果时 `"error": "timeout"`，上传失败时是失败原因（`rate`、`auth`、`http`）。

`webdav-setup`：`{"ok": true, "configured": true, "path": "weiming/quota.dat", "provider": "koofr", "providerName": "Koofr", "message": "Koofr已设置"}`；失败时 `error` 取值 `missing`（没填）、`auth`（账号或应用密码不对，带 `http`）、`rate`（网盘限流）、`http`、`network`、`bad-url`、`bad-path`。

`dirs`：`{"ok": true, "dirs": [{"tool": "claude-code", "name": "Claude Code", "path": "…", "exists": true}], "tools": [{"id": "claude-code", "name": "Claude Code", "hint": "…"}]}`。添加成功返回 `path`（选到 `projects` 这类子文件夹时会退到上一层）和找到的文件数 `files`；失败时 `error` 取值 `bad-tool`、`missing`、`bad-dir`、`default`（本来就会读）、`exists`、`too-many`、`not-found`。

`accounts`：`{"ok": true, "accounts": [{"tool": "claude-code", "toolName": "Claude", "account": 2, "main": false, "name": "工作", "shownName": "工作", "quotas": 3}]}`。`name` 为 `null` 表示没起名；失败时 `error` 取值 `bad-name`（带 `@`）、`not-found`。

`lang`：`{"ok": true, "setting": "auto", "effective": "zh"}`。

`status`：

```json
{
  "version": "2.0.0", "build": {…}, "runningBuild": {…}, "running": true, "pid": 12345,
  "startedAt": "2026-12-17T13:00:00+08:00", "heartbeat": "2026-12-17T13:06:00+08:00",
  "home": "C:\\Users\\…\\.weiming",
  "webdav": {"configured": true, "path": "weiming/quota.dat", "provider": "koofr", "providerName": "Koofr", "format": "v2",
             "lastUpload": {"at": "2026-12-17T13:04:00+08:00", "ok": true, "http": 201, "format": "v2", "bytes": 4380,
                            "reason": null, "retryAt": null, "message": "已上传Koofr"}},
  "lan": {"configured": true, "listening": true, "port": 4188, "error": null, "addresses": ["192.168.1.20"]},
  "encryption": {"configured": true},
  "extraDirs": [], "dirTools": [{"id": "claude-code", "name": "Claude Code", "hint": "…"}],
  "accounts": [{"tool": "claude-code", "toolName": "Claude", "account": 1, "main": true, "name": null, "shownName": "主账号", "quotas": 3}],
  "lang": {"setting": "auto", "effective": "zh"},
  "plugins": [
    {"id": "claude-code", "kind": "builtin", "provides": ["usage"], "enabled": true, "ok": true,
     "lastRun": "2026-12-17T13:05:00+08:00", "lastOk": "2026-12-17T13:05:00+08:00", "message": "12 行",
     "records": 12345, "latest": "2026-12-17T13:04:50+08:00", "quotas": 0}
  ]
}
```

- `build` 是这份代码的版本信息，`runningBuild` 是正在运行的那份；两者不同说明在跑的是另一份，`start --upgrade` 会在它更旧时换掉它。
- `webdav.lastUpload.reason`：失败原因，`rate`（限流，`retryAt` 之后自动重试）、`auth`（账号或密码被拒，停止自动上传，改配置或手动同步后恢复）、`http`。
- `extraDirs`、`dirTools`、`accounts` 的内容同 `dirs`、`accounts` 命令。`extraDirs[].path` 是本机路径，不要传到别处。
- `plugins[].records` / `quotas` 是账本里的累计条数，`latest` 是最新一条用量的时间。
- `running` 由 pid 文件里的进程是否存活、心跳（每 15 秒）是否在 90 秒内共同判断。
- `plugins[].kind`：`builtin` / `external` / `inbox`；`ok: null` 表示还没运行过。`message` 是给人看的简短说明，不要解析。
- `lan.error`：服务在跑但局域网端口没打开时的原因（这时网盘上传照常）。

`pair`（加 `--svg` 时 `webdav` 和 `lan` 里各多一个 `svg` 字段，是二维码的 SVG 文本，需要 Python 装了 `qrcode`，否则为 `null`；加 `--matrix` 时多一个 `matrix`，是二维码点阵，每行一个 `0`/`1` 字符串，给显示不了 SVG 的外壳自己画）：

```json
{"webdav": {"configured": true, "qr": "weiming-quota:1?dav=…&path=…&u=…&p=…&k=…"},
 "lan": {"qr": "weiming-quota:1?lan=192.168.1.20:4188&t=123456", "port": 4188, "addresses": ["192.168.1.20"]}}
```

`webdav.qr` 里有网盘应用密码和解密密钥，`lan.qr` 末尾的 `&k=` 也是解密密钥：外壳只能把它们画成二维码给用户扫，不要写进日志、不要上传。没设置网盘时 `webdav.qr` 为 `null`。配置里还没有密钥时，`pair` 会生成一把并保存（网盘和局域网共用）；服务端 `/v2/payload` 在没有密钥时返回 503。

### 其他命令

- `payload [--out 文件]`：把所有插件跑一遍，输出 v2 明文载荷（调试和 App 开发用，不加密，但同样只含白名单字段）。
- `serve`：前台运行常驻服务（`start` 在后台运行的就是它）。

### 附：内置插件额外字段

内置插件（进程内运行）的 `usage` 行可以多带几个计价细节，外部插件给了也会被忽略：`cacheWrite1h`（`cacheWrite` 里属于 1 小时缓存的部分，按输入价 2 倍计）、`tier`（`standard` / `fast` / `flex`，Codex 服务档位）、`speed`（`fast`）、`priorCost` + `priorEstimated`（从 herdr-quota 账本导入的只有总数的旧记录当时已算好的美元费用）。
