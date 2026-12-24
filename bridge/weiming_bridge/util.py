"""路径、时间、日志等小工具。"""
from __future__ import annotations

import datetime as dt
import os
import re
import sys
import time
from pathlib import Path

DAY_MS = 86_400_000


def weiming_home() -> Path:
    """~/.weiming（测试和样例可用 WEIMING_HOME 改到别处）。"""
    return Path(os.environ.get("WEIMING_HOME") or (Path.home() / ".weiming"))


def config_path() -> Path:
    """旧版就在用的配置文件：配对码、坚果云账号、密钥。"""
    return Path(os.environ.get("WEIMING_BRIDGE_CONFIG") or (Path.home() / ".weiming-bridge.json"))


def now_ms() -> int:
    return int(time.time() * 1000)


def parse_ts(value) -> int | None:
    """ISO 8601 或 Unix 秒（也容忍毫秒）→ 毫秒；不认识返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if value != value or value <= 0:  # NaN / 非正
            return None
        return int(value if value > 1e11 else value * 1000)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if re.fullmatch(r"\d+(\.\d+)?", text):
            return parse_ts(float(text))
        try:
            parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:  # 没写时区：按本地时间
            parsed = parsed.astimezone()
        return int(parsed.timestamp() * 1000)
    return None


def iso_local(ms: int | float | None) -> str | None:
    """毫秒 → 带本地偏移的 ISO 字符串，如 2026-12-17T13:06:00+08:00。"""
    if ms is None:
        return None
    return dt.datetime.fromtimestamp(ms / 1000).astimezone().replace(microsecond=0).isoformat()


def local_day(ms: int) -> str:
    return dt.datetime.fromtimestamp(ms / 1000).date().isoformat()


def local_hour(ms: int) -> int:
    return dt.datetime.fromtimestamp(ms / 1000).hour


# Windows 时区名 → IANA（只收常见的；查不到时用 Etc/GMT±N）
_WINDOWS_TZ = {
    "China Standard Time": "Asia/Shanghai", "Taipei Standard Time": "Asia/Taipei",
    "Tokyo Standard Time": "Asia/Tokyo", "Korea Standard Time": "Asia/Seoul",
    "Singapore Standard Time": "Asia/Singapore", "W. Europe Standard Time": "Europe/Berlin",
    "GMT Standard Time": "Europe/London", "Romance Standard Time": "Europe/Paris",
    "Pacific Standard Time": "America/Los_Angeles", "Mountain Standard Time": "America/Denver",
    "Central Standard Time": "America/Chicago", "Eastern Standard Time": "America/New_York",
    "UTC": "Etc/UTC", "AUS Eastern Standard Time": "Australia/Sydney",
    "India Standard Time": "Asia/Kolkata", "Russian Standard Time": "Europe/Moscow",
}


def local_tz_name() -> str:
    """本机时区的 IANA 名称（App 用它按同样的方式分天）。"""
    env = os.environ.get("WEIMING_TZ") or os.environ.get("TZ")
    if env and "/" in env:
        return env
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"SYSTEM\CurrentControlSet\Control\TimeZoneInformation") as key:
                name = winreg.QueryValueEx(key, "TimeZoneKeyName")[0]
            if name in _WINDOWS_TZ:
                return _WINDOWS_TZ[name]
        except OSError:
            pass
    else:
        try:
            target = os.path.realpath("/etc/localtime")
            if "zoneinfo/" in target:
                return target.split("zoneinfo/", 1)[1]
        except OSError:
            pass
    offset = dt.datetime.now().astimezone().utcoffset() or dt.timedelta()
    hours = int(offset.total_seconds() // 3600)
    return "Etc/UTC" if hours == 0 else f"Etc/GMT{'-' if hours > 0 else '+'}{abs(hours)}"


def log(message: str) -> None:
    try:
        sys.stderr.write(f"{time.strftime('%H:%M:%S')}  {message}\n")
        sys.stderr.flush()
    except (OSError, ValueError):
        pass
