"""v1 额度读数（只有额度，来自 Orca），给旧版 App 的 GET /v1/quota 用。和 v1 额度桥的输出完全一致。"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from .builtin.orca import readings_path as orca_readings_path

# series key 形如 "local|claude|default|session"：agent | 窗口
SERIES_MAP = {
    ("claude", "session"): ("Claude", "C", "fiveHours"),
    ("claude", "weekly"): ("Claude", "C", "week"),
    ("claude", "fableWeekly"): ("Claude Fable", "F", "week"),
    ("codex", "session"): ("Codex", "X", "fiveHours"),
    ("codex", "weekly"): ("Codex", "X", "week"),
    ("antigravity", "gemini-5h"): ("Gemini", "G", "fiveHours"),
    ("antigravity", "gemini-weekly"): ("Gemini", "G", "week"),
    ("antigravity", "3p-5h"): ("Gemini 三方", "G", "fiveHours"),
    ("antigravity", "3p-weekly"): ("Gemini 三方", "G", "week"),
}


def iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def read_quota() -> dict:
    path = orca_readings_path()
    out: dict = {"version": 1, "source": "orca", "items": [], "fileUpdatedAt": None}
    if not path.exists():
        out["error"] = "找不到 Orca 的用量文件"
        return out
    out["fileUpdatedAt"] = iso(path.stat().st_mtime)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        out["error"] = "Orca 的用量文件读不了"
        return out
    order, seen = 0, set()
    # v1 没有账号的概念：每个窗口只给一份，优先 default（系统里登录的那个）
    ordered = sorted((data.get("series") or {}).items(), key=lambda kv: "|default|" not in kv[0])
    for key, series in ordered:
        parts = key.split("|")
        if len(parts) < 4:
            continue
        agent, window = parts[1], parts[3]
        mapped = SERIES_MAP.get((agent, window))
        points = series.get("points") or []
        if not mapped or not points:
            continue
        read_at, used, reset_at = (points[-1] + [None, None, None])[:3]
        if reset_at is None:  # 没有重置时间的窗口（没用过）跳过
            continue
        if (agent, window) in seen:
            continue
        seen.add((agent, window))
        service, abbr, win = mapped
        out["items"].append({
            "id": f"{agent}.{window}",
            "service": service,
            "abbreviation": abbr,
            "window": win,
            "usedPercent": max(0, min(100, float(used or 0))),
            "resetAt": iso(reset_at),
            "readAt": iso(read_at),
            "order": order,
        })
        order += 1
    return out
