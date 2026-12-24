"""内置插件 agy-plan（quota）：给 Gemini 的额度补上套餐名（Ultra、Pro…）。

Orca 等来源只有百分比，没有套餐。已经有 Gemini 额度、又没有别的来源给出套餐时，每天运行一次用户自己装的
agy 问套餐名（见 agy_plan_probe.py），再把最近的 Gemini 额度带上套餐重新登记一遍；读数时间不变，
额度桥合并时会把套餐借给更新的读数。读不到时 6 小时后再试，额度照常显示。
不想用：在 ~/.weiming-bridge.json 的 disabledPlugins 里加 "agy-plan"。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from ..util import DAY_MS
from .common import plan_name

ID = "agy-plan"
TOOL_ID = "antigravity"
RETRY_MS = 6 * 3600 * 1000
FRESH_MS = 14 * DAY_MS  # 和 payload 里额度的有效期一致
TIMEOUT = 45


def agy_path() -> str | None:
    own = os.environ.get("WEIMING_AGY_BIN")
    if own:
        return own if os.path.isfile(own) else None
    if sys.platform == "win32":
        known = Path(os.environ.get("LOCALAPPDATA", "")) / "agy" / "bin" / "agy.exe"
    else:  # 从桌面启动的程序 PATH 里常常没有 ~/.local/bin
        known = Path.home() / ".local" / "bin" / "agy"
    return str(known) if known.is_file() else shutil.which("agy")


def available() -> bool:
    return agy_path() is not None


def ask(agy: list) -> str:
    probe = Path(__file__).with_name("agy_plan_probe.py")
    kwargs = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
    try:
        done = subprocess.run([sys.executable, "-I", str(probe), "--probe", *agy], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=TIMEOUT, **kwargs)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.decode("utf-8", "replace").strip() if done.returncode == 0 else ""


def _state(ctx) -> dict:
    try:
        state = json.loads(ctx.get_state("plan") or "{}")
        return state if isinstance(state, dict) else {}
    except ValueError:
        return {}


def run(ctx, ask=ask) -> dict:
    newest = {}
    for qid, plugin, q in ctx.engine.ledger.quotas():
        if q.get("tool") != TOOL_ID or plugin == ID or ctx.now_ms - q["readAt"] > FRESH_MS:
            continue
        if q.get("acct"):  # agy 只知道它自己登录的那个（主账号），别的账号不套用
            continue
        if q.get("plan"):  # 别的来源已经知道套餐，不用再问
            return {}
        if qid not in newest or newest[qid]["readAt"] < q["readAt"]:
            newest[qid] = q
    if not newest:
        return {}
    state = _state(ctx)
    if ctx.now_ms - state.get("readAt", 0) >= DAY_MS and ctx.now_ms - state.get("triedAt", 0) >= RETRY_MS:
        state["triedAt"] = ctx.now_ms  # 先记下，中途退出也不会反复启动 agy
        ctx.set_state("plan", json.dumps(state, ensure_ascii=False))
        agy = agy_path()
        plan = ask([agy]) if agy else ""
        if plan:
            state.update(plan=plan_name(plan), readAt=ctx.now_ms)
            ctx.set_state("plan", json.dumps(state, ensure_ascii=False))
    if state.get("plan"):
        ctx.emit([{**q, "type": "quota", "plan": state["plan"]} for q in newest.values()])
    return {}
