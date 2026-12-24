"""价格表和估价。

优先级（PROTOCOL.md 第一部分 §3 price）：记录自带 cost > 用户设置的价格 > 插件提供的价格 > 内置价格表。
内置价格表：国产模型人民币表（data/prices-cny.json）优先，其次 LiteLLM 美元表（data/pricing.json）。
都没有时记为「未定价」，只统计 token，不当作免费。

估价算法（长上下文档、fast / flex 档、Claude 1 小时缓存写入按输入价 2 倍）移植自 herdr-quota 的
price()，它源自 Heeler（Apache-2.0），见 NOTICE。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"
RATE_KEYS = ("input", "output", "cacheRead", "cacheWrite")


def _load(name: str) -> dict:
    with open(DATA / name, encoding="utf-8") as fh:
        return json.load(fh)


LITELLM = _load("pricing.json")
CNY = _load("prices-cny.json")


def litellm_version() -> str:
    dates = [LITELLM.get("pricingVersion") or ""]
    dates += [a.get("date") or "" for a in LITELLM.get("laterAdditions") or []]
    return max(d for d in dates if d) if any(dates) else ""


def _per_token(per_mtok: dict) -> dict | None:
    """perMTok → 每 token；input 必须有。"""
    if not isinstance(per_mtok, dict):
        return None
    rates = {}
    for key in RATE_KEYS:
        value = per_mtok.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
            rates[key] = value / 1e6
    if "input" not in rates:
        return None
    rates.setdefault("output", rates["input"])
    return rates


def price_from_line(line: dict, source: str) -> dict | None:
    """一条 price 行（或用户价格表的一项）→ 内部价格结构。"""
    currency = line.get("currency")
    rates = _per_token(line.get("perMTok"))
    if not isinstance(currency, str) or not rates:
        return None
    return {"currency": currency.upper()[:3], "source": source, "base": rates}


def _cny_entry(entry: dict) -> dict | None:
    price = {"currency": "CNY", "source": "builtin-cny"}
    if entry.get("tiers"):
        tiers = []
        for tier in entry["tiers"]:
            rates = _per_token(tier)
            if rates and isinstance(tier.get("upTo"), (int, float)):
                tiers.append({"upTo": tier["upTo"], "base": rates})
        if not tiers:
            return None
        price["tiers"] = sorted(tiers, key=lambda t: t["upTo"])
        price["base"] = price["tiers"][0]["base"]
    else:
        rates = _per_token(entry.get("perMTok"))
        if not rates:
            return None
        price["base"] = rates
    if isinstance(entry.get("offPeak"), dict):
        price["offPeak"] = entry["offPeak"]
    return price


def _build_cny() -> dict:
    table = {}
    for model, entry in (CNY.get("models") or {}).items():
        price = _cny_entry(entry)
        if not price:
            continue
        for name in [model] + list(entry.get("aliases") or []):
            table[name.lower()] = price
    return table


def _build_litellm() -> dict:
    table = {}
    for model, entry in (LITELLM.get("models") or {}).items():
        table[model.lower()] = {"currency": "USD", "source": "builtin-litellm", **entry}
    return table


BUILTIN_CNY = _build_cny()
BUILTIN_USD = _build_litellm()


class PriceBook:
    """按优先级查价。user / plugin 是 {模型名小写: 价格}。"""

    def __init__(self, user: dict | None = None, plugin: dict | None = None,
                 cny: dict | None = None, usd: dict | None = None):
        self.user = user or {}
        self.plugin = plugin or {}
        self.cny = BUILTIN_CNY if cny is None else cny
        self.usd = BUILTIN_USD if usd is None else usd
        self._cache = {}

    def fingerprint(self) -> str:
        blob = json.dumps([self.user, self.plugin, sorted(self.cny), sorted(self.usd)], sort_keys=True, default=str)
        return hashlib.sha256(blob.encode()).hexdigest()[:16]

    def lookup(self, raw: str, model_id: str) -> dict | None:
        key = (raw, model_id)
        if key not in self._cache:
            self._cache[key] = self._lookup(raw, model_id)
        return self._cache[key]

    def _lookup(self, raw: str, model_id: str) -> dict | None:
        names = []
        for name in (raw, (raw or "").lower(), model_id):
            if name and name not in names:
                names.append(name)
        for table in (self.user, self.plugin, self.cny, self.usd):
            for name in names:
                if name.lower() in table:
                    return table[name.lower()]
        # 档位后缀（gemini-4-neon-r、gpt-x-fast…）：最长的已定价前缀，只查内置表
        for table in (self.cny, self.usd):
            best = ""
            for name in names:
                low = name.lower()
                for priced in table:
                    if low.startswith(priced + "-") and len(priced) > len(best):
                        best = priced
            if best:
                return table[best]
        return None


def _off_peak(price: dict, ts_ms: int | None) -> float:
    rule = price.get("offPeak")
    if not rule or not ts_ms:
        return 1.0
    try:
        from zoneinfo import ZoneInfo
        when = dt.datetime.fromtimestamp(ts_ms / 1000, ZoneInfo(rule.get("tz") or "Asia/Shanghai"))
    except Exception:  # 没有 tz 数据库（Windows 上没装 tzdata）：北京时间固定 +8
        when = dt.datetime.fromtimestamp(ts_ms / 1000, dt.timezone(dt.timedelta(hours=8)))
    if when.weekday() in rule.get("peakWeekdays", []):
        minutes = when.hour * 60 + when.minute
        for start, end in rule.get("peakHours", []):
            if start * 60 <= minutes < end * 60:
                return 1.0
    return float(rule.get("factor", 1.0))


def cost_of(rec: dict, price: dict | None) -> float | None:
    """一条有拆分的记录按价格估算的费用（价格自己的货币）；算不了返回 None。

    rec: input / output / cache_read / cache_write / cw1h / tier / speed / ts
    """
    if not price:
        return None
    inp, out = rec.get("input") or 0, rec.get("output") or 0
    read, write, write1h = rec.get("cache_read") or 0, rec.get("cache_write") or 0, rec.get("cw1h") or 0
    context = inp + read + write
    table = price
    long_context = price.get("longContext")
    if long_context and context > long_context["threshold"]:
        table = long_context
    if price.get("tiers"):
        tiers = price["tiers"]
        table = next((t for t in tiers if context <= t["upTo"]), tiers[-1])
    speed, service = rec.get("speed"), rec.get("tier")
    if speed == "fast" or service in ("priority", "fast"):
        mode = "fast"
    elif service == "flex":
        mode = "flex"
    elif service in (None, "", "standard"):
        mode = "base"
    else:
        return None
    rates = table.get(mode)
    if not rates:
        return None
    read_rate = rates.get("cacheRead", rates["input"])
    write_rate = rates.get("cacheWrite", rates["input"])
    writes = max(0, write - write1h) * write_rate + write1h * rates["input"] * 2
    total = inp * rates["input"] + read * read_rate + writes + out * rates["output"]
    return total * _off_peak(price, rec.get("ts"))


def base_rates(price: dict | None) -> dict | None:
    if not price:
        return None
    if price.get("tiers"):
        return price["tiers"][0]["base"]
    return price.get("base")


def load_user_prices(path: Path) -> dict:
    """~/.weiming/prices.json：{"models": {"模型名": {"currency": "CNY", "perMTok": {...}}}}，
    或者直接是 price 行的数组。"""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    items = []
    if isinstance(data, dict):
        for model, entry in (data.get("models") or {}).items():
            if isinstance(entry, dict):
                items.append({**entry, "model": model})
    elif isinstance(data, list):
        items = [x for x in data if isinstance(x, dict)]
    table = {}
    for item in items:
        model = item.get("model")
        price = price_from_line(item, "user")
        if isinstance(model, str) and price:
            table[model.lower()] = price
    return table


def version() -> str:
    """载荷里的 pricingVersion：所有内置表里最新的日期。"""
    return max(filter(None, [litellm_version(), CNY.get("checked") or ""]))
