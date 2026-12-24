"""内置插件 herdr-usage（quota）：读 herdr-usage 插件的缓存
%LOCALAPPDATA%\\herdr\\plugins\\herdr-usage\\usage.json（比 Orca 更新得勤）。

只取数字：不读账号 id，也不读错误原文（里面可能有路径）。同一个额度 id 和 Orca 的重名，
额度桥取 readAt 更新的那份。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .common import plan_name

ID = "herdr-usage"
TOOLS = {"claude": ("claude-code", "anthropic"), "codex": ("codex", "openai"), "agy": ("antigravity", "google")}
GAUGES = {  # gauge key → (id 后缀, 标签, 窗口秒数)
    "5h": ("5h", "5 小时", 18000),
    "wk": ("week", "本周", 604800),
    "scoped:Fable": ("fable-week", "Fable 本周", 604800),
    "scoped:cg5h": ("3p-5h", "三方 5 小时", 18000),
    "scoped:cgwk": ("3p-week", "三方本周", 604800),
}


def cache_path() -> Path:
    if os.environ.get("WEIMING_HERDR_USAGE_FILE"):
        return Path(os.environ["WEIMING_HERDR_USAGE_FILE"])
    return Path(os.environ.get("LOCALAPPDATA", "")) / "herdr" / "plugins" / "herdr-usage" / "usage.json"


def available() -> bool:
    return cache_path().exists()


def lines_from(data: dict) -> list:
    out = []
    for name, (tool, provider) in TOOLS.items():
        entry = data.get(name)
        if not isinstance(entry, dict) or entry.get("error"):  # 这次没取到：不拿旧数字冒充新读数
            continue
        read_at = entry.get("fetched_at")
        plan = entry.get("plan")
        for gauge in entry.get("gauges") or []:
            if not isinstance(gauge, dict) or gauge.get("pct") is None:
                continue
            key = gauge.get("key")
            if key in GAUGES:
                suffix, label, window = GAUGES[key]
            elif isinstance(key, str) and key.startswith("scoped:"):
                suffix, label, window = key[7:].lower() + "-quota", str(gauge.get("label") or key[7:]), None
            else:
                continue
            if gauge.get("resets_at") is None and not gauge.get("pct") and key.startswith("scoped:"):
                continue  # 没用过的附加窗口（三方等）不显示；主窗口刚重置时的 0% 是有用的新读数
            line = {"type": "quota", "id": f"{tool}.{suffix}", "tool": tool, "provider": provider, "label": label,
                    "kind": "window", "usedPercent": gauge.get("pct"), "resetAt": gauge.get("resets_at"),
                    "readAt": read_at}
            if window:
                line["windowSeconds"] = window
            if isinstance(plan, str) and plan:
                line["plan"] = plan_name(plan)
            out.append(line)
    return out


def run(ctx) -> dict:
    path = cache_path()
    if not path.exists():
        raise FileNotFoundError("找不到 herdr-usage 的缓存")
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    lines = lines_from(data if isinstance(data, dict) else {})
    ctx.emit(lines)
    return {"records": len(lines)}
