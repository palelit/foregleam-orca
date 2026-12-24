"""内置插件 herdr-history（usage）：从 herdr-quota 的账本导入历史记录（只读）。

为什么需要：对话记录被清理后，herdr-quota 账本里仍保留着当时统计的 token（例如已删除的 Codex
rollout）。额度桥自己的扫描器读不到这些，导入后 35 天的统计才完整。

- 记录 id 和内置扫描器一致（claude: → claude-code:，agy: → antigravity:，codex: 不变），
  同一条记录两边都有时按账本规则去重。
- 有拆分的行按拆分导入，按当前价格表重算；只有总数的旧行（2026-12-09 之前、文件已删）按 total 导入，
  并带上 herdr-quota 当时算好的费用（它标为推算的，这边也计入 est），和 herdr-quota 小组件的数字一致。
  没有费用的旧行由额度桥按同模型的平均单价推算。
- 首次全量导入，之后只导入新增的行和最近两天的行。
"""
from __future__ import annotations

import os
import sqlite3
import time
import urllib.request
from pathlib import Path

ID = "herdr-history"
PROGRAMS = {"claude": "claude-code", "codex": "codex", "agy": "antigravity"}
PREFIX = {"claude:": "claude-code:", "agy:": "antigravity:"}


def ledger_path() -> Path:
    if os.environ.get("WEIMING_HERDR_LEDGER"):
        return Path(os.environ["WEIMING_HERDR_LEDGER"])
    return Path(os.environ.get("LOCALAPPDATA", "")) / "herdr" / "plugins" / "herdr-quota" / "ledger.sqlite"


def available() -> bool:
    return ledger_path().exists()


def _key(key: str) -> str:
    for old, new in PREFIX.items():
        if key.startswith(old):
            return new + key[len(old):]
    return key


def run(ctx) -> dict:
    path = ledger_path()
    uri = "file:" + urllib.request.pathname2url(os.path.abspath(path)) + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=10)
    try:
        have = {row[1] for row in con.execute("PRAGMA table_info(records)")}
        split = all(c in have for c in ("input", "cache_read", "cache_write", "write1h", "output"))
        extra = ", cost, estimated" if {"cost", "estimated"} <= have else ", NULL, NULL"
        cols = "rowid, key, program, model, ts, total" + extra + (", input, cache_read, cache_write, write1h, output, tier, speed"
                                                          if split else "")
        last = int(ctx.get_state("rowid") or 0)
        recent = int((time.time() - 2 * 86400) * 1000)
        rows = con.execute(f"SELECT {cols} FROM records WHERE rowid > ? OR ts >= ?", (last, recent)).fetchall()
    finally:
        con.close()
    lines, top = [], last
    for row in rows:
        rowid, key, program, model, ts, total, cost, estimated = row[:8]
        top = max(top, rowid)
        if program not in PROGRAMS or not isinstance(key, str) or not ts:
            continue
        line = {"type": "usage", "id": _key(key), "ts": ts, "tool": PROGRAMS[program], "model": model or "unknown"}
        if split and row[8] is not None:
            inp, read, write, write1h, out, tier, speed = row[8:15]
            line.update(input=inp or 0, cacheRead=read or 0, cacheWrite=write or 0, cacheWrite1h=write1h or 0,
                        output=out or 0, tier=tier, speed=speed)
        else:
            line["total"] = total or 0
            if cost is not None:  # herdr-quota 当时按价格表算好的（estimated=1 的是推算）
                line["priorCost"], line["priorEstimated"] = cost, bool(estimated)
        lines.append(line)
    ctx.emit(lines)
    ctx.set_state("rowid", str(top))
    return {"records": len(lines)}
