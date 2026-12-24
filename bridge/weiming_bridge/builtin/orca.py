"""内置插件 orca（quota）：读 Orca 的 orca-usage-readings.json，输出 quota 行。"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ID = "orca"

# series key 形如 "local|claude|default|session"：agent | 窗口
SERIES = {
    ("claude", "session"): ("claude-code", "anthropic", "5h", "5 小时", 18000),
    ("claude", "weekly"): ("claude-code", "anthropic", "week", "本周", 604800),
    ("claude", "fableWeekly"): ("claude-code", "anthropic", "fable-week", "Fable 本周", 604800),
    ("codex", "session"): ("codex", "openai", "5h", "5 小时", 18000),
    ("codex", "weekly"): ("codex", "openai", "week", "本周", 604800),
    ("antigravity", "gemini-5h"): ("antigravity", "google", "5h", "5 小时", 18000),
    ("antigravity", "gemini-weekly"): ("antigravity", "google", "week", "本周", 604800),
    ("antigravity", "3p-5h"): ("antigravity", "google", "3p-5h", "三方 5 小时", 18000),
    ("antigravity", "3p-weekly"): ("antigravity", "google", "3p-week", "三方本周", 604800),
}


def readings_path() -> Path:
    if os.environ.get("WEIMING_ORCA_FILE"):
        return Path(os.environ["WEIMING_ORCA_FILE"])
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "orca" / "orca-usage-readings.json"


def available() -> bool:
    return readings_path().exists()


def lines_from(data: dict) -> list:
    out = []
    for key, series in (data.get("series") or {}).items():
        parts = key.split("|")
        if len(parts) < 4 or not isinstance(series, dict):
            continue
        mapped = SERIES.get((parts[1], parts[3]))
        points = series.get("points") or []
        if not mapped or not points or not isinstance(points[-1], list):
            continue
        read_at, used, reset_at = (points[-1] + [None, None, None])[:3]
        if reset_at is None or read_at is None:  # 没有重置时间的窗口（没用过）跳过
            continue
        tool, provider, suffix, label, window = mapped
        out.append({"type": "quota", "id": f"{tool}.{suffix}", "tool": tool, "provider": provider, "label": label,
                    "kind": "window", "usedPercent": used or 0, "resetAt": reset_at, "windowSeconds": window,
                    "readAt": read_at})
    return out


def run(ctx) -> dict:
    path = readings_path()
    if not path.exists():
        raise FileNotFoundError("找不到 Orca 的用量文件")
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    lines = lines_from(data if isinstance(data, dict) else {})
    ctx.emit(lines)
    return {"records": len(lines)}
