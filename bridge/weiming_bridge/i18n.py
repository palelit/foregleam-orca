"""界面语言：简体中文或英文。

决定顺序（所有外壳共用同一套）：
1. 用户手动选的：~/.weiming-bridge.json 的 "lang"（"zh" / "en"；"auto" 或没有就往下看）
2. 宿主软件的语言：外壳调用额度桥时放在环境变量 WEIMING_HOST_LANG（如 Paseo 的界面语言）
3. 系统语言：Windows 的界面语言、macOS 的首选语言、Linux 的 LANGUAGE / LC_ALL / LC_MESSAGES / LANG
以 zh 开头的（zh-CN、zh-Hans、zh-TW 等，繁体暂时也显示简体）→ zh，其余 → en。

用法：L("已停止", "Stopped")，按当前语言返回其中一个。
"""
from __future__ import annotations

import os
import subprocess
import sys

SETTINGS = ("auto", "zh", "en")
_system_cache: str | None = None


def normalize(tag) -> str | None:
    """语言标记 → "zh" / "en"；空的或认不出返回 None。"""
    if not isinstance(tag, str) or not tag.strip():
        return None
    tag = tag.strip().replace("_", "-").lower()
    if tag in ("c", "posix", "c.utf-8", "auto"):
        return None
    return "zh" if tag.startswith("zh") else "en"


def system_tag() -> str | None:
    """系统界面语言的原始标记，如 zh_CN、en-US。"""
    if sys.platform == "win32":
        try:
            import ctypes
            import locale
            lcid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            return locale.windows_locale.get(lcid) or None
        except (AttributeError, OSError):
            return None
    if sys.platform == "darwin":
        try:
            out = subprocess.run(["defaults", "read", "-g", "AppleLanguages"], capture_output=True, text=True,
                                 timeout=3).stdout
            first = next((part.strip(' "\n,()') for part in out.split("\n") if part.strip(' "\n,()')), "")
            if first:
                return first
        except (OSError, subprocess.SubprocessError):
            pass
    for key in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(key, "").split(":")[0].split(".")[0]
        if value and value not in ("C", "POSIX"):
            return value
    return None


def system_lang() -> str:
    global _system_cache
    if _system_cache is None:
        _system_cache = normalize(system_tag()) or "en"
    return _system_cache


def setting(cfg: dict | None = None) -> str:
    """用户在设置里选的：auto / zh / en。"""
    if cfg is None:
        from .config import load_config
        cfg = load_config()
    value = cfg.get("lang")
    return value if value in SETTINGS else "auto"


def current(cfg: dict | None = None) -> str:
    chosen = setting(cfg)
    if chosen != "auto":
        return chosen
    return normalize(os.environ.get("WEIMING_HOST_LANG")) or system_lang()


def L(zh: str, en: str) -> str:
    return zh if current() == "zh" else en


def info(cfg: dict | None = None) -> dict:
    """给外壳：用户选的、实际用的、系统的。"""
    return {"setting": setting(cfg), "effective": current(cfg), "system": system_lang()}


def set_lang(value: str) -> dict:
    from .config import load_config, save_config
    if value not in SETTINGS:
        return {"ok": False, "error": "bad-lang", "message": "lang: auto | zh | en"}
    cfg = load_config()
    if value == "auto":
        cfg.pop("lang", None)
    else:
        cfg["lang"] = value
    save_config(cfg)
    result = {"ok": True, **info(cfg)}
    result["message"] = L({"auto": "界面语言：跟随系统", "zh": "界面语言：中文", "en": "界面语言：英文"}[value],
                          {"auto": "Language: follow the system", "zh": "Language: Chinese", "en": "Language: English"}[value])
    return result
