"""内置插件共用：增量读文件、按文件提交进度。

增量读取和「文件变短就从头重计」的做法移植自 herdr-quota（源自 Heeler，Apache-2.0，见 NOTICE）。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3


def count(value) -> int:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else 0


def parse_time(text):
    """毫秒，或 None。"""
    if not isinstance(text, str):
        return None
    try:
        return int(dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None


def complete_lines(path: str, offset: int):
    """(行, 行尾偏移)；最后一行还没写完就留到下次。"""
    with open(path, "rb") as fh:
        fh.seek(offset)
        for raw in fh:
            if not raw.endswith(b"\n"):
                return
            offset += len(raw)
            yield raw, offset


def parse_line(raw: bytes):
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def scan_file(ctx, path: str, stats: dict, reader) -> None:
    """reader(path, offset, state) -> (lines, offset, state)。没变化的文件跳过。"""
    stats["files"] += 1
    try:
        info = os.stat(path)
        row = ctx.file_row(path)
        if row and row[0] == info.st_size and row[1] == info.st_mtime:
            state = json.loads(row[3]) if row[3] else None
            # 只有「开头那一阵还没结束」的 Codex 会话需要再看一次
            if not (state and not state.get("leadingClosed") and state.get("pending")):
                return
        offset, state = (row[2], json.loads(row[3]) if row[3] else None) if row else (0, None)
        reset = False
        if info.st_size < offset:  # 被改写了：从头重新计
            offset, state, reset = 0, None, True
        lines, offset, state = reader(path, offset, state)
        stats["records"] += ctx.commit_file(path, lines, info.st_size, info.st_mtime, offset, state, reset)
        stats["read"] += 1
    except (OSError, sqlite3.Error, ValueError) as exc:
        stats["errors"] += 1
        stats["lastError"] = f"{os.path.basename(path)}: {type(exc).__name__}"


def new_stats() -> dict:
    return {"files": 0, "read": 0, "errors": 0, "records": 0}


def plan_name(plan: str) -> str:
    """Gemini 的套餐名是全称（Google AI Ultra），旁边已经写了工具名，去掉前缀和 Claude、Codex 的写法对齐。"""
    plan = plan.strip()
    short = plan.removeprefix("Google AI ").strip() or plan
    return short[:1].upper() + short[1:]
