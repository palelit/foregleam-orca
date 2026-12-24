"""手动添加的数据目录。

同一个工具用多个账号、每个账号一个配置目录（CLAUDE_CONFIG_DIR=~/.claude-work、CODEX_HOME=~/.codex-2 这类）时，
默认目录之外的那几个要在这里登记，否则读不到。保存在 ~/.weiming-bridge.json 的 extraDirs：
    {"claude-code": ["D:/work/.claude"], "codex": [...], "antigravity": [...], "opencode": [...]}
扫描器每一轮都重新读一次，加了就生效，不用重启额度桥。同一次调用 id 相同，目录重复也不会重复计数。
"""
from __future__ import annotations

import os

from ..config import load_config, save_config
from ..i18n import L

# 工具 id → 名称、目录里应有的东西（有其中一个就算对）、提示
KINDS = {
    "claude-code": {"name": ("Claude Code", "Claude Code"), "markers": ("projects",),
                    "hint": ("Claude Code 的配置目录（CLAUDE_CONFIG_DIR），里面有 projects 文件夹",
                             "Claude Code's config folder (CLAUDE_CONFIG_DIR), the one with a projects folder")},
    "codex": {"name": ("Codex", "Codex"), "markers": ("sessions", "archived_sessions"),
              "hint": ("Codex 的配置目录（CODEX_HOME），里面有 sessions 文件夹",
                       "Codex's config folder (CODEX_HOME), the one with a sessions folder")},
    "antigravity": {"name": ("Gemini（Antigravity CLI）", "Gemini (Antigravity CLI)"), "markers": ("conversations",),
                    "hint": ("Antigravity CLI 的目录，里面有 conversations 文件夹",
                             "the Antigravity CLI folder, the one with a conversations folder")},
    "opencode": {"name": ("OpenCode", "OpenCode"), "markers": ("opencode.db", "storage"),
                 "hint": ("OpenCode 的数据目录，里面有 opencode.db", "OpenCode's data folder, the one with opencode.db")},
}


def name(tool: str) -> str:
    return L(*KINDS[tool]["name"])


def hint(tool: str) -> str:
    return L(*KINDS[tool]["hint"])


def tools() -> list:
    """给外壳：能添加目录的工具，名称和提示按当前语言。"""
    return [{"id": k, "name": name(k), "hint": hint(k)} for k in KINDS]
MAX_PER_TOOL = 20


def _key(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def extra(tool: str, cfg: dict | None = None) -> list:
    cfg = load_config() if cfg is None else cfg
    value = (cfg.get("extraDirs") or {}).get(tool) if isinstance(cfg.get("extraDirs"), dict) else None
    return [p for p in value if isinstance(p, str) and p] if isinstance(value, list) else []


def roots(tool: str, default: str) -> list:
    """默认目录 + 手动添加的，去掉重复（同一个目录换个写法也算重复）。"""
    out, seen = [], set()
    for path in [default] + extra(tool):
        key = _key(path)
        if key not in seen:
            seen.add(key)
            out.append(path)
    return out


def resolve(tool: str, path: str):
    """用户填的路径 → (规范路径, 错误)。选到 projects、sessions 这类子文件夹时自动退到上一层。"""
    kind = KINDS[tool]
    path = os.path.abspath(os.path.expanduser(os.path.expandvars(path.strip().strip('"'))))
    if not os.path.isdir(path):
        return None, L("这个目录不存在", "This folder does not exist")
    if not any(os.path.exists(os.path.join(path, m)) for m in kind["markers"]):
        parent = os.path.dirname(path)
        if os.path.basename(path).lower() in kind["markers"] and parent != path:
            path = parent
        else:
            return None, L(f"这里找不到 {' 或 '.join(kind['markers'])}，应该选{hint(tool)}",
                           f"No {' or '.join(kind['markers'])} here. Choose {hint(tool)}")
    return path, None


def count_files(tool: str, root: str) -> int:
    from . import antigravity, claude_code, codex, opencode
    if tool == "claude-code":
        return len(claude_code.files([root]))
    if tool == "codex":
        return len(codex.files([root]))
    if tool == "antigravity":
        return len(antigravity.files([root]))
    return len(opencode.databases([root])) + len(opencode.json_files([root]))


def defaults() -> dict:
    from . import antigravity, claude_code, codex, opencode
    return {"claude-code": claude_code.default_root(), "codex": codex.default_root(),
            "antigravity": antigravity.default_root(), "opencode": opencode.data_dir()}


def listing(cfg: dict | None = None) -> list:
    """给状态页：每个手动添加的目录、属于哪个工具、还在不在。"""
    cfg = load_config() if cfg is None else cfg
    return [{"tool": tool, "name": name(tool), "path": path, "exists": os.path.isdir(path)}
            for tool in KINDS for path in extra(tool, cfg)]


def add(tool: str, path: str) -> dict:
    if tool not in KINDS:
        return {"ok": False, "error": "bad-tool", "message": L("不支持这个工具", "This tool is not supported")}
    if not isinstance(path, str) or not path.strip():
        return {"ok": False, "error": "missing", "message": L("请填写目录", "Enter a folder")}
    root, error = resolve(tool, path)
    if error or not root:
        return {"ok": False, "error": "bad-dir", "message": error}
    path = root
    shown = name(tool)
    if _key(path) == _key(defaults()[tool]):
        return {"ok": False, "error": "default", "message": L(f"这是 {shown} 的默认目录，本来就会读", f"This is the default {shown} folder; it is already read")}
    cfg = load_config()
    current = extra(tool, cfg)
    if any(_key(p) == _key(path) for p in current):
        return {"ok": False, "error": "exists", "message": L("这个目录已经添加过了", "This folder has already been added")}
    if len(current) >= MAX_PER_TOOL:
        return {"ok": False, "error": "too-many", "message": L(f"每个工具最多添加 {MAX_PER_TOOL} 个目录", f"Up to {MAX_PER_TOOL} folders per tool")}
    found = count_files(tool, path)
    dirs = cfg.get("extraDirs") if isinstance(cfg.get("extraDirs"), dict) else {}
    dirs[tool] = current + [path]
    cfg["extraDirs"] = dirs
    save_config(cfg)
    return {"ok": True, "tool": tool, "path": path, "files": found,
            "message": L(f"已添加 {shown} 目录，找到 {found} 个记录文件，下一轮读取时计入", f"Added the {shown} folder with {found} session files; they are counted on the next read")}


def remove(tool: str, path: str) -> dict:
    cfg = load_config()
    current = extra(tool, cfg)
    if not isinstance(path, str) or not path.strip():
        return {"ok": False, "error": "missing", "message": L("请指定要移除的目录", "Choose a folder to remove")}
    target = os.path.abspath(os.path.expanduser(path.strip()))
    keep = [p for p in current if p != path and _key(p) != _key(target)]
    if len(keep) == len(current):
        return {"ok": False, "error": "not-found", "message": L("没有添加过这个目录", "This folder was not added")}
    dirs = cfg["extraDirs"]
    if keep:
        dirs[tool] = keep
    else:
        dirs.pop(tool, None)
    if not dirs:
        cfg.pop("extraDirs", None)
    save_config(cfg)
    return {"ok": True, "tool": tool, "path": path,
            "message": L("已移除。已经读到的记录会保留在账本里，以后不再读这个目录", "Removed. Records already read stay in the ledger; this folder is no longer read")}
