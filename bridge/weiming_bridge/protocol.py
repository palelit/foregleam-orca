"""插件 → 额度桥的行格式（PROTOCOL.md 第一部分）：解析、校验、字段白名单。

只保留协议列出的字段。提示词、路径、账号、邮箱等其他字段即使插件输出了也在这里丢掉，不会进账本，
更不会离开电脑。
"""
from __future__ import annotations

import hashlib
import json
import math
import re

from .accounts import clean_name
from .util import parse_ts

PLUGIN_ID = re.compile(r"^[a-z0-9-]{1,32}$")
TOOL_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
QUOTA_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")
CURRENCY = re.compile(r"^[A-Z]{3}$")
KINDS = ("window", "balance", "count")
MAX_LINE = 64 * 1024
MAX_TOKENS = 10 ** 12  # 单条记录的上限，防止异常值把汇总撑爆

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _text(value, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    value = _CONTROL.sub("", value).strip()
    return value[:limit] if value else None


def _count(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return int(min(value, MAX_TOKENS))


def _number(value, low=None, high=None) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    if low is not None:
        value = max(low, value)
    if high is not None:
        value = min(high, value)
    return float(value)


def _tool(value) -> str | None:
    text = _text(value, 32)
    return text.lower() if text and TOOL_ID.match(text.lower()) else None


def _provider(value) -> str | None:
    text = _text(value, 32)
    if not text:
        return None
    text = text.lower()
    return text if re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,31}", text) else None


def _currency(value) -> str | None:
    text = _text(value, 3)
    return text.upper() if text and CURRENCY.match(text.upper()) else None


def normalize_usage(line: dict, internal: bool = False) -> dict | None:
    rid = _text(line.get("id"), 512)
    ts = parse_ts(line.get("ts"))
    tool = _tool(line.get("tool"))
    model = _text(line.get("model"), 200)
    if not rid or ts is None or not tool or not model:
        return None
    rec = {"id": rid, "ts": ts, "tool": tool, "model": model, "provider": _provider(line.get("provider"))}
    split = {key: _count(line.get(src)) or 0 for key, src in
             (("input", "input"), ("output", "output"), ("cache_read", "cacheRead"), ("cache_write", "cacheWrite"))}
    total = _count(line.get("total")) or 0
    rec.update(split)
    rec["n"] = 0
    if not any(split.values()):
        rec["n"] = total  # 只报告了总量
    rec["total"] = sum(split.values()) + rec["n"]
    cost = _number(line.get("cost"), 0)
    currency = _currency(line.get("currency"))
    rec["cost"], rec["currency"] = (cost, currency) if cost is not None and currency else (None, None)
    rec["local"] = line.get("local") is True
    # 内置插件额外提供的计价细节（外部插件的这些字段按协议忽略）
    rec["cw1h"], rec["tier"], rec["speed"] = 0, None, None
    if internal:
        rec["cw1h"] = min(_count(line.get("cacheWrite1h")) or 0, rec["cache_write"])
        rec["tier"] = _text(line.get("tier"), 16)
        rec["speed"] = _text(line.get("speed"), 16)
        # 只有总数的历史记录（herdr-quota 账本）当时已算好的美元费用，和它是否为推算
        prior = _number(line.get("priorCost"), 0)
        if prior is not None and rec["n"]:
            rec["prior_cost"], rec["prior_est"] = prior, line.get("priorEstimated") is True
    if rec["total"] == 0 and rec["cost"] is None:
        return None
    return rec


def normalize_quota(line: dict) -> dict | None:
    qid = _text(line.get("id"), 64)
    tool = _tool(line.get("tool"))
    label = _text(line.get("label"), 24)
    kind = line.get("kind")
    read_at = parse_ts(line.get("readAt"))
    if not qid or not QUOTA_ID.match(qid) or not tool or not label or kind not in KINDS or read_at is None:
        return None
    q = {"id": qid, "tool": tool, "label": label, "kind": kind, "readAt": read_at}
    provider = _provider(line.get("provider"))
    if provider:
        q["provider"] = provider
    if kind == "window":
        used = _number(line.get("usedPercent"), 0, 100)
        if used is None:
            return None
        q["usedPercent"] = round(used, 2)
    elif kind == "balance":
        bal = line.get("balance") if isinstance(line.get("balance"), dict) else {}
        amount, currency = _number(bal.get("amount")), _currency(bal.get("currency"))
        if amount is None or not currency:
            return None
        q["balance"] = {"amount": amount, "currency": currency}
        total = _number(bal.get("total"))
        if total is not None:
            q["balance"]["total"] = total
    else:
        cnt = line.get("count") if isinstance(line.get("count"), dict) else {}
        used, limit = _number(cnt.get("used"), 0), _number(cnt.get("limit"), 0)
        if used is None or limit is None:  # App 要求两个都有，少一个整份数据都读不了
            return None
        q["count"] = {"used": used, "limit": limit}
    reset = parse_ts(line.get("resetAt"))
    if reset is not None:
        q["resetAt"] = reset
    window = _count(line.get("windowSeconds"))
    if window:
        q["windowSeconds"] = window
    plan = _text(line.get("plan"), 24)
    if plan:
        q["plan"] = plan
    if line.get("estimated") is True:
        q["estimated"] = True
    account = _text(line.get("account"), 512)
    if account and account.lower() != "default":  # 只留摘要：原文可能是邮箱或账号 id
        q["account"] = hashlib.sha256(f"{tool}\0{account}".encode("utf-8")).hexdigest()[:24]
    name = clean_name(line.get("accountName"))
    if name:
        q["accountName"] = name
    return q


def normalize_model(line: dict) -> dict | None:
    model = _text(line.get("model"), 200)
    if not model:
        return None
    out = {"model": model}
    for key, limit in (("name", 40), ("short", 12), ("tiny", 6)):
        text = _text(line.get(key), 200)
        if text and len(text) <= limit:
            out[key] = text
    if isinstance(line.get("local"), bool):
        out["local"] = line["local"]
    return out if len(out) > 1 else None


def normalize_price(line: dict) -> dict | None:
    model = _text(line.get("model"), 200)
    currency = _currency(line.get("currency"))
    per = line.get("perMTok") if isinstance(line.get("perMTok"), dict) else None
    if not model or not currency or not per:
        return None
    rates = {}
    for key in ("input", "output", "cacheRead", "cacheWrite"):
        value = _number(per.get(key))
        if value is not None and value >= 0:
            rates[key] = value
    if "input" not in rates:
        return None
    return {"model": model, "currency": currency, "perMTok": rates}


def normalize(line, internal: bool = False):
    """一行（已解析的 dict）→ (类型, 规范化后的 dict)；不认识或不合格返回 None。"""
    if not isinstance(line, dict):
        return None
    kind = line.get("type")
    if kind == "usage":
        value = normalize_usage(line, internal)
    elif kind == "quota":
        value = normalize_quota(line)
    elif kind == "model":
        value = normalize_model(line)
    elif kind == "price":
        value = normalize_price(line)
    else:
        return None  # 未知 type：忽略
    return (kind, value) if value else None


def parse_jsonl(data: bytes, internal: bool = False):
    """stdout / inbox 的字节 → [(类型, dict)]。坏行、超长行、未知类型跳过。返回 (结果, 坏行数)。"""
    out, bad = [], 0
    for raw in data.split(b"\n"):
        raw = raw.strip()
        if not raw:
            continue
        if len(raw) > MAX_LINE:
            bad += 1
            continue
        try:
            value = json.loads(raw.decode("utf-8", "replace"))
        except (ValueError, RecursionError):
            bad += 1
            continue
        item = normalize(value, internal)
        if item:
            out.append(item)
        elif not (isinstance(value, dict) and value.get("type") not in ("usage", "quota", "model", "price")):
            bad += 1
    return out, bad


def validate_manifest(data, dir_name: str) -> tuple[dict | None, str | None]:
    """weiming-plugin.json → (规范化的清单, 错误说明)。"""
    if not isinstance(data, dict):
        return None, "不是 JSON 对象"
    if data.get("protocol") != 1:
        return None, "protocol 必须是 1"
    pid = data.get("id")
    if not isinstance(pid, str) or not PLUGIN_ID.match(pid):
        return None, "id 不合格"
    if pid != dir_name:
        return None, "id 和目录名不一致"
    cmd = data.get("command")
    if not isinstance(cmd, list) or not cmd or not all(isinstance(c, str) and c for c in cmd):
        return None, "command 必须是非空字符串数组"
    provides = data.get("provides")
    if not isinstance(provides, list) or not provides or not set(provides) <= {"usage", "quota"}:
        return None, "provides 只能是 usage / quota"
    interval = data.get("interval", 60)
    if isinstance(interval, bool) or not isinstance(interval, (int, float)):
        interval = 60
    tools = []
    for tool in data.get("tools") or []:
        if not isinstance(tool, dict):
            continue
        tid = _tool(tool.get("id"))
        if not tid:
            continue
        entry = {"id": tid, "name": _text(tool.get("name"), 32) or tid}
        short = _text(tool.get("short"), 12)
        entry["short"] = short if short and len(short) <= 12 else entry["name"][:12]
        color = tool.get("color")
        if isinstance(color, str) and COLOR.match(color):
            entry["color"] = color.upper()
        tools.append(entry)
    manifest = {"protocol": 1, "id": pid, "name": _text(data.get("name"), 40) or pid,
                "version": _text(data.get("version"), 24) or "", "command": list(cmd),
                "interval": max(30, int(interval)), "provides": sorted(set(provides)), "tools": tools}
    return manifest, None
