"""内置插件 antigravity：读 Antigravity CLI（agy）的对话库 ~/.gemini/antigravity-cli/conversations/*.db。

agy 把每个对话存成 SQLite（WAL）。gen_metadata 每行是一次模型调用的 protobuf；格式没有公开文档，
字段号是对照真实记录推出来的（agy 升级后可能要调整）：
  record.1 = generation：.4 usage，.19 模型 id，.20 map 项（key .1，value .2）
  usage：.2 未缓存输入，.3 输出（= .9 思考 + .10 回答），.4 缓存写，.5 缓存读，.7 response id
  steps.metadata.1.1 = 步骤创建时间（Unix 秒）；map 键 last_step_index 指向步骤。
桌面版的对话（~/.gemini/antigravity 下的 .pb）是加密的，不计。
agy 的模型 id 带档位后缀（gemini-4-neon-r、gemini-4-hydrogen-tiered-high），按最长前缀对应到 API 名称。

移植自 herdr-quota（见 NOTICE）。
"""
from __future__ import annotations

import glob
import os
import sqlite3
import urllib.request

from .. import pricing
from . import dirs
from .common import new_stats

ID = "antigravity"
TOOL = {"id": "antigravity", "name": "Gemini", "short": "Gemini", "color": "#4C8BF5"}


def default_root() -> str:
    return (os.environ.get("WEIMING_AGY_HOME") or os.environ.get("HERDR_QUOTA_AGY_HOME")
            or os.path.join(os.path.expanduser("~"), ".gemini", "antigravity-cli"))


def files(roots=None) -> list:
    out = []
    for root in roots or dirs.roots(ID, default_root()):
        out += glob.glob(os.path.join(root, "conversations", "*.db"))
    return out


def _varint(data: bytes, i: int):
    value = shift = 0
    while True:
        if i >= len(data) or shift > 63:
            raise ValueError("bad varint")
        byte = data[i]
        i += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return value, i


def pb_fields(data: bytes) -> dict:
    """protobuf 顶层字段 {字段号: [值]}；不是 protobuf 时抛 ValueError。"""
    fields, i = {}, 0
    while i < len(data):
        key, i = _varint(data, i)
        number, wire = key >> 3, key & 7
        if wire == 0:
            value, i = _varint(data, i)
        elif wire == 1:
            value, i = int.from_bytes(data[i:i + 8], "little"), i + 8
        elif wire == 5:
            value, i = int.from_bytes(data[i:i + 4], "little"), i + 4
        elif wire == 2:
            size, i = _varint(data, i)
            value, i = data[i:i + size], i + size
        else:
            raise ValueError("unsupported wire type")
        if number == 0 or i > len(data):
            raise ValueError("bad field")
        fields.setdefault(number, []).append(value)
    return fields


def _pb(fields: dict, number: int, default=None):
    values = fields.get(number)
    return values[0] if values else default


def model_name(name: str) -> str:
    """去掉 agy 的档位后缀，对应到已定价的 API 名称。"""
    table = pricing.BUILTIN_USD
    if name in table:
        return name
    best = ""
    for priced in table:
        if name.startswith(priced + "-") and len(priced) > len(best):
            best = priced
    return best or name or "unknown"


def record(blob: bytes, step_time):
    gen = pb_fields(_pb(pb_fields(blob), 1, b""))
    usage_blob = _pb(gen, 4)
    if not isinstance(usage_blob, bytes):
        return None
    usage = pb_fields(usage_blob)
    meta = {}
    for entry in gen.get(20, []):
        if isinstance(entry, bytes):
            pair = pb_fields(entry)
            meta[bytes(_pb(pair, 1, b"")).decode("utf-8", "replace")] = bytes(_pb(pair, 2, b"")).decode("utf-8", "replace")
    ident = bytes(_pb(usage, 7, b"")).decode("utf-8", "replace") or meta.get("request_id")
    if not ident:
        return None

    def number(n):
        value = _pb(usage, n, 0)
        return value if isinstance(value, int) else 0

    rec = {"type": "usage", "id": "antigravity:" + ident, "ts": None, "tool": ID,
           "model": model_name(bytes(_pb(gen, 19, b"")).decode("utf-8", "replace")),
           "input": number(2), "cacheRead": number(5), "cacheWrite": number(4), "output": number(3)}
    if not (rec["input"] + rec["cacheRead"] + rec["cacheWrite"] + rec["output"]):
        return None
    try:
        rec["ts"] = step_time(int(meta.get("last_step_index", "")))
    except ValueError:
        pass
    return rec


def _scan(ctx, path: str, stats: dict) -> None:
    """行可能在创建之后才补全，所以变化过的文件整个重读，靠 id 去重。"""
    stats["files"] += 1
    try:
        parts = [os.stat(p) for p in (path, path + "-wal") if os.path.exists(p)]
        size, mtime = sum(p.st_size for p in parts), max(p.st_mtime for p in parts)
        row = ctx.file_row(path)
        if row and row[0] == size and row[1] == mtime:
            return
        uri = "file:" + urllib.request.pathname2url(os.path.abspath(path)) + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=5)
        lines = []
        try:
            def step_time(idx):
                found = con.execute("SELECT metadata FROM steps WHERE idx=?", (idx,)).fetchone()
                if not found or not found[0]:
                    return None
                seconds = _pb(pb_fields(_pb(pb_fields(found[0]), 1, b"")), 1)
                return seconds * 1000 if isinstance(seconds, int) and seconds > 0 else None

            for (blob,) in con.execute("SELECT data FROM gen_metadata ORDER BY idx").fetchall():
                try:
                    rec = record(blob, step_time) if blob else None
                except ValueError:
                    continue
                if rec:
                    rec["ts"] = rec["ts"] or int(mtime * 1000)
                    lines.append(rec)
        finally:
            con.close()
        stats["records"] += ctx.commit_file(path, lines, size, mtime, 0, None, False)
        stats["read"] += 1
    except (OSError, sqlite3.Error, ValueError) as exc:
        stats["errors"] += 1
        stats["lastError"] = f"{os.path.basename(path)}: {type(exc).__name__}"


def run(ctx) -> dict:
    stats = new_stats()
    for path in files():
        _scan(ctx, path, stats)
    return stats
