"""内置插件 opencode：读 OpenCode 每次模型调用的 token。

数据目录是 $XDG_DATA_HOME/opencode，没设就是 ~/.local/share/opencode（Windows、macOS、Linux 都一样）。
三代存法，消息 id（msg_…）一致，账本按 id 去重：
  新版  opencode.db（还有预览渠道的 opencode-*.db）的 session_message 表，type='assistant'，
        data.model.{providerID,id}、data.tokens、data.cost、data.time.created
  过渡  同一个库里的 message 表，data.role='assistant'，data.providerID / data.modelID
  旧版  storage/message/<会话>/<消息>.json，字段同 message 表
tokens：input 不含缓存；cache.read / cache.write 单独给；reasoning 不在 output 里（按输出计价，这里并进 output）。
cost 是 OpenCode 自己算的美元，> 0 才用；0 多半是订阅或免费渠道，交给定价表按模型估。
字段对照 OpenCode 源码和 Orca 的 OpenCode 用量扫描（2026-12）。
"""
from __future__ import annotations

import glob
import json
import os
import sqlite3
import urllib.request

from . import dirs
from .common import count, new_stats, scan_file

ID = "opencode"
TOOL = {"id": "opencode", "name": "OpenCode", "short": "OpenCode", "color": "#7A8699"}

# 库里的 time_updated 偶尔会比真实写入早一点（时钟、批量写），往回多看一会儿，重复的靠 id 去重
SLACK_MS = 10 * 60 * 1000


def data_dir() -> str:
    if os.environ.get("WEIMING_OPENCODE_HOME"):
        return os.environ["WEIMING_OPENCODE_HOME"]
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "opencode")


def roots() -> list:
    """默认数据目录和手动添加的目录。"""
    return dirs.roots(ID, data_dir())


def available() -> bool:
    """没装过 OpenCode 的电脑不显示这个来源。"""
    return any(os.path.isdir(root) for root in roots())


def databases(root_list=None) -> list:
    found = []
    for root in root_list or roots():
        found += glob.glob(os.path.join(root, "opencode.db")) + glob.glob(os.path.join(root, "opencode-*.db"))
    return sorted(p for p in found if not p.endswith(("-wal", "-shm")))


def json_files(root_list=None) -> list:
    out = []
    for root in root_list or roots():
        out += glob.glob(os.path.join(root, "storage", "message", "*", "*.json"))
    return out


def _ms(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return int(value * 1000) if value < 1e10 else int(value)  # 秒或毫秒
    return None


def record(message_id, provider, model, tokens, cost, created, fallback_ts=None):
    """一条助手消息 → usage 行，或 None。tokens 可以是 dict 或 JSON 文本。"""
    if isinstance(tokens, str):
        try:
            tokens = json.loads(tokens)
        except ValueError:
            return None
    if not isinstance(tokens, dict) or not isinstance(message_id, str) or not message_id:
        return None
    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
    rec = {"type": "usage", "id": "opencode:" + message_id, "tool": ID, "ts": _ms(created) or _ms(fallback_ts),
           "provider": provider if isinstance(provider, str) and provider else None,
           "model": model if isinstance(model, str) and model else "unknown",
           "input": count(tokens.get("input")), "cacheRead": count(cache.get("read")),
           "cacheWrite": count(cache.get("write")),
           "output": count(tokens.get("output")) + count(tokens.get("reasoning"))}
    if rec["ts"] is None or not (rec["input"] + rec["cacheRead"] + rec["cacheWrite"] + rec["output"]):
        return None
    if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost > 0:
        rec["cost"], rec["currency"] = float(cost), "USD"
    return rec


QUERIES = {
    "v2": ("session_message",
           "SELECT id, time_updated, json_extract(data,'$.model.providerID'), json_extract(data,'$.model.id'), "
           "json_extract(data,'$.tokens'), json_extract(data,'$.cost'), json_extract(data,'$.time.created'), time_created "
           "FROM session_message WHERE type='assistant' AND time_updated > ?"),
    "v1": ("message",
           "SELECT id, time_updated, json_extract(data,'$.providerID'), json_extract(data,'$.modelID'), "
           "json_extract(data,'$.tokens'), json_extract(data,'$.cost'), json_extract(data,'$.time.created'), time_created "
           "FROM message WHERE time_updated > ? AND json_extract(data,'$.role')='assistant'"),
}


def _scan_db(ctx, path: str, stats: dict) -> None:
    """库会被改写（消息补全、压缩），所以按 time_updated 水位增量读，水位存在进度里。"""
    stats["files"] += 1
    try:
        parts = [os.stat(p) for p in (path, path + "-wal") if os.path.exists(p)]
        size, mtime = sum(p.st_size for p in parts), max(p.st_mtime for p in parts)
        row = ctx.file_row(path)
        if row and row[0] == size and row[1] == mtime:
            return
        marks = json.loads(row[3]) if row and row[3] else {}
        uri = "file:" + urllib.request.pathname2url(os.path.abspath(path)) + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=5)
        lines = []
        try:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for key, (table, sql) in QUERIES.items():
                if table not in tables:
                    continue
                since = max(0, int(marks.get(key, 0)) - SLACK_MS) if marks.get(key) else 0
                newest = int(marks.get(key, 0))
                for mid, updated, provider, model, tokens, cost, created, row_created in con.execute(sql, (since,)):
                    newest = max(newest, updated or 0)
                    rec = record(mid, provider, model, tokens, cost, created, row_created)
                    if rec:
                        lines.append(rec)
                marks[key] = newest
        finally:
            con.close()
        stats["records"] += ctx.commit_file(path, lines, size, mtime, 0, marks, False)
        stats["read"] += 1
    except (OSError, sqlite3.Error, ValueError) as exc:
        stats["errors"] += 1
        stats["lastError"] = f"{os.path.basename(path)}: {type(exc).__name__}"


def _json_reader(path, offset, state):
    """旧版一条消息一个文件，写完后可能再补全：整文件重读（文件小）。"""
    with open(path, "rb") as fh:
        raw = fh.read()
    try:
        data = json.loads(raw)
    except ValueError:
        return [], 0, None
    lines = []
    if isinstance(data, dict) and data.get("role") == "assistant":
        when = data.get("time") if isinstance(data.get("time"), dict) else {}
        rec = record(data.get("id"), data.get("providerID"), data.get("modelID"), data.get("tokens"),
                     data.get("cost"), when.get("created"), when.get("completed"))
        if rec:
            lines.append(rec)
    return lines, 0, None


def run(ctx) -> dict:
    stats = new_stats()
    for path in databases():
        _scan_db(ctx, path, stats)
    for path in json_files():
        scan_file(ctx, path, stats, _json_reader)
    return stats
