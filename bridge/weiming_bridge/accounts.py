"""同一个工具的多个账号（PROTOCOL.md 第一部分「多账号」）。

额度行可以带 account（区分账号用的稳定标识）和 accountName（用户自己起的名字）。不带 account 就是主账号。
- 行里 account 的原文不保存、不上传：在 protocol.py 里就换成摘要，只用来认出「还是上次那个账号」。
- 每个工具给账号排号：主账号是 1，其他从 2 开始，排定后不变。额度 id 插入编号：claude-code.5h → claude-code.2.5h。
- 显示名在出载荷时拼进 label（「Claude 工作 5 小时」），App 不用认识账号也能分开显示。
"""
from __future__ import annotations

import re

from .i18n import L

MAIN = 1
MAX_NAME = 12
MAX_PER_TOOL = 20  # 防止写错的插件每次给不同的 account

# 和 App 的 QuotaLabel.swift 认的窗口词一致：App 会去掉这些词，按自己的语言重写
_WINDOW = re.compile(r"5\s*小[时時]|(?<![A-Za-z0-9])5(?: hours|-hour| hour|hr|h)(?![A-Za-z0-9])|"
                     r"(?<![A-Za-z0-9])(?:this week|weekly|week)(?![A-Za-z0-9])|[本每]?[周週]", re.IGNORECASE)


def quota_id(qid: str, n: int) -> str:
    """编号插在最后一段前面：App 靠 .5h / .week 后缀认窗口。"""
    if n == MAIN:
        return qid
    head, dot, tail = qid.rpartition(".")
    return f"{head}.{n}.{tail}" if dot else f"{qid}.{n}"


def shown_name(n: int, name: str | None) -> str:
    """没起名的主账号没有显示名（和只有一个账号时一样）。"""
    return name or ("" if n == MAIN else L(f"账号 {n}", f"Acct {n}"))


def label(base: str, tool_short: str, n: int, name: str | None) -> str:
    """「5 小时」→「Claude 工作 5 小时」，「Fable 本周」→「Fable 工作 本周」，「余额」→「Claude 工作 余额」。"""
    shown = shown_name(n, name).replace(" ", "") if not name else name  # 没起名的用「账号2」：锁屏卡片很窄
    if not shown:
        return base
    found = _WINDOW.search(base)
    if found:
        prefix = " ".join((base[:found.start()] + " " + base[found.end():]).split()).strip("·-–—:：/ ")
        return f"{prefix or tool_short} {shown} {found.group(0).strip()}"
    if base[0].isascii() and base[0].isalpha():  # 自带名字的额度
        return f"{base} {shown}"
    return f"{tool_short} {shown} {base}"


def clean_name(value) -> str | None:
    """用户起的名字：去掉控制字符，最多 12 个字。带 @ 的当作邮箱，不要。"""
    if not isinstance(value, str):
        return None
    value = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", value).split())
    return value[:MAX_NAME].strip() if value and "@" not in value else None


def place(ledger, q: dict) -> dict | None:
    """额度行入库前：认出账号、换成带编号的 id。账号太多时返回 None（丢掉这一行）。"""
    q = dict(q)
    key, name = q.pop("account", None), q.pop("accountName", None)
    if not key and not name:
        return q
    n = ledger.place_account(q["tool"], key or "", name, MAX_PER_TOOL)
    if n is None:
        return None
    if n != MAIN:
        q["id"], q["acct"] = quota_id(q["id"], n), n
    return q


def listing(ledger) -> list:
    """给 accounts 命令和状态：每个账号的编号、名字、有几项额度。不含 account 原文和摘要。"""
    from .builtin import TOOLS
    names, counts = ledger.accounts(), {}
    for qid, _, q in ledger.quotas():
        counts.setdefault((q["tool"], q.get("acct", MAIN)), set()).add(qid)
    out = []
    for tool, n in sorted(set(names) | set(counts)):
        info = TOOLS.get(tool) or {}
        out.append({"tool": tool, "toolName": info.get("short") or tool, "account": n, "main": n == MAIN,
                    "name": names.get((tool, n)),
                    "shownName": shown_name(n, names.get((tool, n))) or L("主账号", "Main account"),
                    "quotas": len(counts.get((tool, n), ()))})
    return out


def rename(ledger, tool: str | None, n: int | None, name: str) -> dict:
    """name 为空就恢复默认名。"""
    wanted = name.strip()
    clean = clean_name(wanted)
    if wanted and not clean:
        return {"ok": False, "error": "bad-name", "message": L("名字里不能有 @：名字会传到手机，不要用邮箱",
                                                              "The name cannot contain @: it is sent to your phone, so don't use an email address")}
    if not any(a["tool"] == tool and a["account"] == n for a in listing(ledger)):
        return _missing()
    ledger.name_account(tool, n, clean)
    shown = shown_name(n, ledger.accounts().get((tool, n))) or L("主账号", "Main account")
    return {"ok": True, "tool": tool, "account": n, "shownName": shown,
            "message": L(f"已改名为「{shown}」，下次同步后手机上更新", f"Renamed to \"{shown}\"; your phone shows it after the next sync")}


def forget(ledger, tool: str | None, n: int | None) -> dict:
    if not any(a["tool"] == tool and a["account"] == n for a in listing(ledger)):
        return _missing()
    ledger.forget_account(tool, n)
    return {"ok": True, "tool": tool, "account": n,
            "message": L("已删除这个账号的额度和名字。来源还在报告它的话，下一轮会再出现",
                         "Removed this account's quotas and name. If a source still reports it, it comes back on the next read")}


def _missing() -> dict:
    return {"ok": False, "error": "not-found", "message": L("没有这个账号，先用 accounts 看一下工具和编号",
                                                            "No such account. Run accounts to see tools and numbers")}
