"""内置插件 orca（quota）：读 Orca 的 orca-usage-readings.json，输出 quota 行。"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ID = "orca"

# series key 形如 "local|claude|default|session"：主机 | agent | 账号 | 窗口。
# 账号是 default（系统里登录的那个）或 Orca 的内部账号 id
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


def main_accounts(series: dict, known: dict) -> dict:
    """每个 agent 哪个账号算主账号：有 default 就是它，没有就用最近读过的那个。定下来就不再变，免得手机上的额度换位置。"""
    latest: dict = {}
    for key, value in series.items():
        parts = key.split("|")
        points = value.get("points") if isinstance(value, dict) else None
        if len(parts) < 4 or (parts[1], parts[3]) not in SERIES or not points or not isinstance(points[-1], list):
            continue
        at = points[-1][0] if points[-1] and isinstance(points[-1][0], (int, float)) else 0
        seen = latest.setdefault(parts[1], {})
        seen[parts[2]] = max(at, seen.get(parts[2], 0))
    out = dict(known)
    for agent, seen in latest.items():
        if agent not in out:
            out[agent] = "default" if "default" in seen else max(seen, key=lambda a: (seen[a], a))
    return out


def lines_from(data: dict, mains: dict | None = None) -> list:
    out = []
    all_series = data.get("series") or {}
    mains = main_accounts(all_series, {}) if mains is None else mains
    for key, series in all_series.items():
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
        line = {"type": "quota", "id": f"{tool}.{suffix}", "tool": tool, "provider": provider, "label": label,
                "kind": "window", "usedPercent": used or 0, "resetAt": reset_at, "windowSeconds": window,
                "readAt": read_at}
        if parts[2] != mains.get(parts[1]):
            line["account"] = "orca:" + parts[2]
        out.append(line)
    return out


def run(ctx) -> dict:
    path = readings_path()
    if not path.exists():
        raise FileNotFoundError("找不到 Orca 的用量文件")
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    data = data if isinstance(data, dict) else {}
    try:
        known = json.loads(ctx.get_state("mains") or "{}")
    except ValueError:
        known = {}
    mains = main_accounts(data.get("series") or {}, known)
    if mains != known:
        ctx.set_state("mains", json.dumps(mains, sort_keys=True))
    lines = lines_from(data, mains)
    ctx.emit(lines)
    return {"records": len(lines)}
