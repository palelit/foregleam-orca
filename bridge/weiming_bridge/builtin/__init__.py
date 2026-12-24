"""内置插件：和外部插件输出同样格式的行，只是在额度桥进程里运行。

usage：claude-code、codex、antigravity、opencode、muse，以及 herdr-history（导入 herdr-quota 账本里的历史）。
quota：orca、herdr-usage，以及 agy-plan（给 Gemini 额度补套餐名）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from . import agy_plan, antigravity, claude_code, codex, herdr_ledger, herdr_usage, muse, opencode, orca


@dataclass
class BuiltinPlugin:
    id: str
    name: str
    provides: list
    interval: int
    run: Callable
    available: Callable = lambda: True
    tools: list = field(default_factory=list)


def builtins() -> list:
    return [
        BuiltinPlugin("claude-code", "Claude Code", ["usage"], 60, claude_code.run, tools=[claude_code.TOOL]),
        BuiltinPlugin("codex", "Codex", ["usage"], 60, codex.run, tools=[codex.TOOL]),
        BuiltinPlugin("antigravity", "Antigravity CLI", ["usage"], 120, antigravity.run, tools=[antigravity.TOOL]),
        BuiltinPlugin("opencode", "OpenCode", ["usage"], 60, opencode.run, opencode.available, tools=[opencode.TOOL]),
        BuiltinPlugin("muse", "Muse Code", ["usage"], 60, muse.run, muse.available, tools=[muse.TOOL]),
        BuiltinPlugin("herdr-history", "herdr-quota 历史账本", ["usage"], 3600, herdr_ledger.run, herdr_ledger.available),
        BuiltinPlugin("orca", "Orca", ["quota"], 60, orca.run, orca.available),
        BuiltinPlugin("herdr-usage", "herdr-usage", ["quota"], 60, herdr_usage.run, herdr_usage.available),
        BuiltinPlugin("agy-plan", "Gemini 套餐", ["quota"], 600, agy_plan.run, agy_plan.available),
    ]


TOOLS = {t["id"]: t for t in (claude_code.TOOL, codex.TOOL, antigravity.TOOL, opencode.TOOL, muse.TOOL)}
