"""载荷 v2（PROTOCOL.md 第二部分）：汇总、估价、压缩、加密。

传输格式：明文 JSON → zlib 原始 deflate（wbits=-15）→ 前面加 b"WM2" → AES-256-GCM，
nonce(12) || 密文 || tag(16)（即 CryptoKit 的 SealedBox(combined:)）。

只有总数的旧记录（文件已删、没有拆分）按「同工具同模型已有记录的平均单价」推算；该模型没有可参照的
记录时，按同一工具的 token 构成乘以该模型的价格推算。推算部分计入 est。移植自 herdr-quota 的
Ledger._rate()（见 NOTICE）。
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import re
import secrets
import zlib
from pathlib import Path

from . import VERSION, accounts, models, pricing
from .ledger import RECORD_COLUMNS, Ledger
from .util import DAY_MS, iso_local, local_tz_name, now_ms

DAYS = 35
QUOTA_MAX_AGE_MS = 14 * DAY_MS
MAGIC = b"WM2"

PROVIDERS = {
    "anthropic": "Anthropic", "openai": "OpenAI", "google": "Google", "deepseek": "DeepSeek",
    "moonshot": "月之暗面", "zhipu": "智谱", "qwen": "通义千问", "minimax": "MiniMax", "bytedance": "字节跳动",
    "baidu": "百度", "tencent": "腾讯", "stepfun": "阶跃星辰", "01ai": "零一万物", "baichuan": "百川",
    "shlab": "上海 AI 实验室", "meta": "Meta", "mistral": "Mistral", "microsoft": "Microsoft", "xai": "xAI",
    "cohere": "Cohere", "ibm": "IBM", "ollama": "Ollama", "openrouter": "OpenRouter",
}
TOOL_ORDER = ["claude-code", "codex", "antigravity"]
TOOL_PROVIDER = {"claude-code": "anthropic", "codex": "openai", "antigravity": "google"}

_UNSAFE_RAW = re.compile(r"[\\]|^[/~.]|^[A-Za-z]:|@[\w-]+\.[A-Za-z]{2,}|\s")


def safe_raw(raw: str, model_id: str) -> str:
    """模型原名里可能有本地路径或邮箱（本地模型文件名之类），这种只给规范 id。"""
    return model_id if _UNSAFE_RAW.search(raw or "") else raw


# ------------------------------------------------------------------ 加解密

def raw_deflate(data: bytes) -> bytes:
    comp = zlib.compressobj(9, zlib.DEFLATED, -15)
    return comp.compress(data) + comp.flush()


def raw_inflate(data: bytes) -> bytes:
    return zlib.decompress(data, -15)


def key_bytes(key: str) -> bytes:
    raw = base64.urlsafe_b64decode(key + "=" * (-len(key) % 4))
    if len(raw) != 32:
        raise ValueError("密钥长度不对")
    return raw


def encrypt(plain: bytes, key: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(key).encrypt(nonce, plain, None)


def decrypt(blob: bytes, key: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    return AESGCM(key).decrypt(blob[:12], blob[12:], None)


def plaintext(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def encode(payload: dict, key: bytes) -> bytes:
    return encrypt(MAGIC + raw_deflate(plaintext(payload)), key)


def decode(blob: bytes, key: bytes) -> dict:
    """解密；v2 返回载荷，旧版 v1（以 { 开头）原样返回。"""
    plain = decrypt(blob, key)
    if plain.startswith(MAGIC):
        return json.loads(raw_inflate(plain[3:]))
    if plain[:1] == b"{":
        return json.loads(plain)
    raise ValueError("不认识的载荷")


def digest(payload: dict) -> str:
    """内容摘要（不含 generatedAt），用来判断有没有变化。"""
    body = {k: v for k, v in payload.items() if k != "generatedAt"}
    return hashlib.sha256(plaintext(body)).hexdigest()


# ------------------------------------------------------------------ 汇总

def _plugin_price_table(ledger: Ledger) -> dict:
    table = {}
    for plugin, line in ledger.plugin_prices():  # 旧的在前，新的覆盖
        price = pricing.price_from_line(line, f"plugin:{plugin}")
        if price:
            table[line["model"].lower()] = price
    return table


def price_book(ledger: Ledger, home: Path) -> pricing.PriceBook:
    return pricing.PriceBook(user=pricing.load_user_prices(Path(home) / "prices.json"),
                             plugin=_plugin_price_table(ledger))


class _Row:
    __slots__ = RECORD_COLUMNS

    def __init__(self, values):
        for name, value in zip(RECORD_COLUMNS, values):
            setattr(self, name, value)

    def as_rec(self) -> dict:
        return {"input": self.input, "output": self.output, "cache_read": self.cache_read,
                "cache_write": self.cache_write, "cw1h": self.cw1h, "tier": self.tier, "speed": self.speed, "ts": self.ts}


def _priced(rows, book: pricing.PriceBook, mid_of) -> list:
    """每条记录 → (row, 模型 id, 费用, 货币, 推算部分)。"""
    out, pending = [], []
    # 推算用：同工具同模型的平均单价，以及同工具的 token 构成
    avg, mix = {}, {}
    for r in rows:
        mid = mid_of(r.model)
        if r.local:
            out.append((r, mid, 0.0, "USD", 0.0))
            continue
        if r.cost is not None and r.currency:  # 工具自己报告的费用为准
            out.append((r, mid, float(r.cost), r.currency, 0.0))
            continue
        price = book.lookup(r.model, mid)
        if r.n:
            pending.append((r, mid, price))
            continue
        m = mix.setdefault(r.tool, [0, 0, 0, 0, 0])
        m[0] += r.input; m[1] += r.cache_read; m[2] += r.cache_write; m[3] += r.output; m[4] += r.total
        cost = pricing.cost_of(r.as_rec(), price)
        if cost is None:
            out.append((r, mid, None, None, 0.0))
            continue
        a = avg.setdefault((r.tool, mid, price["currency"]), [0.0, 0])
        a[0] += cost
        a[1] += r.total
        out.append((r, mid, cost, price["currency"], 0.0))
    for r, mid, price in pending:
        if r.prior_cost is not None:  # 导入的历史记录：沿用当时算好的美元费用
            out.append((r, mid, float(r.prior_cost), "USD", float(r.prior_cost) if r.prior_est else 0.0))
            continue
        rate = None
        if price:
            a = avg.get((r.tool, mid, price["currency"]))
            if a and a[1]:
                rate = a[0] / a[1]
            else:
                rates, m = pricing.base_rates(price), mix.get(r.tool)
                if rates and m and m[4]:
                    read, write = rates.get("cacheRead", rates["input"]), rates.get("cacheWrite", rates["input"])
                    rate = (m[0] * rates["input"] + m[1] * read + m[2] * write + m[3] * rates["output"]) / m[4]
        part = r.n * rate if rate is not None else None
        split_cost = pricing.cost_of(r.as_rec(), price) if (r.input or r.output or r.cache_read or r.cache_write) else 0.0
        if part is None or split_cost is None:
            out.append((r, mid, None, None, 0.0))
        else:
            out.append((r, mid, split_cost + part, price["currency"], part))
    return out


def _round(value):
    return None if value is None else round(value, 4)


def build(ledger: Ledger, home: Path, tools_info: dict | None = None, now: int | None = None,
          book: pricing.PriceBook | None = None) -> dict:
    now = now or now_ms()
    book = book or price_book(ledger, home)
    today = dt.datetime.fromtimestamp(now / 1000).date()
    days = [today - dt.timedelta(days=DAYS - 1 - i) for i in range(DAYS)]
    first_ms = int(dt.datetime.combine(days[0], dt.time()).timestamp() * 1000)
    end_ms = int(dt.datetime.combine(today + dt.timedelta(days=1), dt.time()).timestamp() * 1000)

    ids = {}

    def mid_of(raw: str) -> str:
        if raw not in ids:
            ids[raw] = models.clean_id(raw) or raw.lower()
        return ids[raw]

    rows = [_Row(v) for v in ledger.all_records()]
    priced = _priced(rows, book, mid_of)

    day_keys = {d.isoformat() for d in days}
    today_key = today.isoformat()
    groups, hours = {}, {}
    model_stats, tool_tokens = {}, {}
    for r, mid, cost, cur, est in priced:
        if not (first_ms <= r.ts < end_ms):
            continue
        when = dt.datetime.fromtimestamp(r.ts / 1000)
        day = when.date().isoformat()
        if day not in day_keys:
            continue
        g = groups.setdefault((day, r.tool, mid, cur), [0, 0, 0, 0, 0, 0.0, 0.0])
        g[0] += r.input; g[1] += r.output; g[2] += r.cache_read; g[3] += r.cache_write; g[4] += r.n
        if cost is not None:
            g[5] += cost
            g[6] += est
        s = model_stats.setdefault(mid, {"raw": {}, "providers": {}, "tools": {}, "local": True, "priced": False,
                                         "tokens": 0})
        s["tools"][r.tool] = s["tools"].get(r.tool, 0) + r.total
        s["raw"][r.model] = s["raw"].get(r.model, 0) + r.total
        if r.provider:
            s["providers"][r.provider] = s["providers"].get(r.provider, 0) + r.total
        s["local"] = s["local"] and bool(r.local)
        s["priced"] = s["priced"] or (cost is not None and not r.local)
        s["tokens"] += r.total
        tool_tokens[r.tool] = tool_tokens.get(r.tool, 0) + r.total
        if day == today_key:
            h = hours.setdefault((when.hour, r.tool, cur), [0, 0.0])
            h[0] += r.total
            if cost is not None:
                h[1] += cost

    # ---- 模型表
    overrides = ledger.model_names()
    model_ids = sorted(model_stats, key=lambda m: (-model_stats[m]["tokens"], m))
    model_entries = []
    for mid in model_ids:
        s = model_stats[mid]
        raws = sorted(s["raw"], key=lambda x: (-s["raw"][x], x))
        override = next((overrides[x] for x in raws if x in overrides), None)
        info = models.describe(mid, override)
        provider = (max(s["providers"], key=s["providers"].get) if s["providers"]
                    else models.infer_provider(raws[0], mid))
        if not provider:  # 认不出厂商：按主要使用它的工具
            provider = TOOL_PROVIDER.get(max(s["tools"], key=s["tools"].get), "unknown")
        local = s["local"] or bool(override and override.get("local"))
        model_entries.append({"id": mid, "raw": sorted({safe_raw(x, mid) for x in raws}), "provider": provider,
                              **info, "local": local, "priced": s["priced"] or local})
    models.dedupe(model_entries)
    model_index = {e["id"]: i for i, e in enumerate(model_entries)}

    # ---- 额度
    quotas = _merge_quotas(ledger, now)

    # ---- 工具
    tools_info = tools_info or {}
    used_tools = set(tool_tokens) | {q["tool"] for q in quotas}
    tool_ids = sorted(used_tools, key=lambda t: (TOOL_ORDER.index(t) if t in TOOL_ORDER else 99, -tool_tokens.get(t, 0), t))
    tools = []
    for tid in tool_ids:
        info = tools_info.get(tid) or {}
        name = info.get("name") or tid.replace("-", " ").title()
        entry = {"id": tid, "name": name, "short": info.get("short") or name[:12]}
        if info.get("color"):
            entry["color"] = info["color"]
        tools.append(entry)
    tool_index = {t["id"]: i for i, t in enumerate(tools)}

    # ---- 多账号：账号名拼进额度名
    account_names, shorts = ledger.accounts(), {t["id"]: t["short"] for t in tools}
    for q in quotas:
        n = q.get("acct", accounts.MAIN)
        q["accountName"] = account_names.get((q["tool"], n))
        q["label"] = accounts.label(q["label"], shorts[q["tool"]], n, q["accountName"])

    # ---- 按天
    day_rows = {d.isoformat(): [] for d in days}
    for (day, tool, mid, cur), g in sorted(groups.items(), key=lambda kv: (kv[0][0], tool_index[kv[0][1]],
                                                                           model_index[kv[0][2]], kv[0][3] or "")):
        day_rows[day].append({"t": tool_index[tool], "m": model_index[mid], "in": g[0], "out": g[1], "cr": g[2],
                              "cw": g[3], "n": g[4], "cost": _round(g[5]) if cur else None, "cur": cur,
                              "est": _round(g[6]) if cur else 0})
    hour_rows = [{"h": h, "t": tool_index[tool], "tok": v[0], "cost": _round(v[1]) if cur else None, "cur": cur}
                 for (h, tool, cur), v in sorted(hours.items(), key=lambda kv: (kv[0][0], tool_index[kv[0][1]], kv[0][2] or ""))]

    # ---- 厂商
    provider_ids = []
    for pid in [e["provider"] for e in model_entries] + [q.get("provider") for q in quotas]:
        if pid and pid not in provider_ids:
            provider_ids.append(pid)
    providers = [{"id": p, "name": PROVIDERS.get(p, p.replace("-", " ").title())} for p in provider_ids]

    # ---- 来源
    counts = ledger.count_by_plugin(first_ms)
    quota_counts = {}
    for q in quotas:
        quota_counts[q["source"]] = quota_counts.get(q["source"], 0) + 1
    sources = []
    for plugin, run in sorted(ledger.plugin_runs().items()):
        sources.append({"plugin": plugin, "ok": run["ok"], "lastRun": iso_local(run["lastRun"]),
                        "records": counts.get(plugin, 0) + quota_counts.get(plugin, 0)})

    for e in model_entries:  # 内部字段不出门
        e.pop("autoShort", None)
        e.pop("autoTiny", None)
    return {
        "v": 2,
        "generatedAt": iso_local(now),
        "bridge": {"version": VERSION},
        "tz": local_tz_name(),
        "tools": tools,
        "providers": providers,
        "models": model_entries,
        "quotas": [_quota_out(q) for q in quotas],
        "usage": {
            "pricingVersion": pricing.version(),
            "days": [{"d": d.isoformat(), "rows": day_rows[d.isoformat()]} for d in days],
            "today": {"d": today_key, "hours": hour_rows},
            "sources": sources,
        },
    }


def _merge_quotas(ledger: Ledger, now: int) -> list:
    """同一个额度 id 有多个来源时取 readAt 最新的；新的没有套餐名就借旧的。"""
    best, plans = {}, {}
    for qid, plugin, q in ledger.quotas():
        if now - q["readAt"] > QUOTA_MAX_AGE_MS:
            continue
        q = {**q, "source": plugin}
        if q.get("plan"):
            prev = plans.get(qid)
            if not prev or prev[0] < q["readAt"]:
                plans[qid] = (q["readAt"], q["plan"])
        if qid not in best or best[qid]["readAt"] < q["readAt"]:
            best[qid] = q
    out = []
    for qid, q in best.items():
        if not q.get("plan") and qid in plans:
            q["plan"] = plans[qid][1]
        out.append(q)
    order = {t: i for i, t in enumerate(TOOL_ORDER)}
    out.sort(key=lambda q: (order.get(q["tool"], 99), q["tool"], q.get("acct", accounts.MAIN), q.get("windowSeconds") or 10 ** 9, q["id"]))
    return out


def _quota_out(q: dict) -> dict:
    out = {"id": q["id"], "tool": q["tool"]}
    if q.get("provider"):
        out["provider"] = q["provider"]
    out["label"], out["kind"] = q["label"], q["kind"]
    for key in ("usedPercent", "balance", "count"):
        if key in q:
            out[key] = q[key]
    if q.get("resetAt"):
        out["resetAt"] = iso_local(q["resetAt"])
    if q.get("windowSeconds"):
        out["windowSeconds"] = q["windowSeconds"]
    if q.get("plan"):
        out["plan"] = q["plan"]
    if q.get("acct") or q.get("accountName"):
        out["account"] = {"n": q.get("acct", accounts.MAIN)}
        if q.get("accountName"):
            out["account"]["name"] = q["accountName"]
    out["readAt"] = iso_local(q["readAt"])
    if q.get("estimated"):
        out["estimated"] = True
    out["source"] = q["source"]
    return out
