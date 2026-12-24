"""内置插件 codex：读 ~/.codex/{sessions,archived_sessions}/**/rollout-*.jsonl。

- token_usage_record（有 response_id）直接计；token_count 事件用 last_token_usage（没有时用总数之差）。
- 分叉会话（forked_from_id）开头会重放父会话的计数：和父会话的总数序列逐条比对，相同的不重复计。
- 子代理会话（session_id 不同）开头继承的部分，直到触发它的那一轮之前都不计。
- 同一个 response 出现在两个文件里只计一次（id 相同）。

整段逻辑原样移植自 herdr-quota（源自 Heeler 的 codex-scanner.js，Apache-2.0，见 NOTICE），
herdr-quota 已用 Heeler 原始 JS 对同一批真实记录对账，条数、token、费用一致。
"""
from __future__ import annotations

import glob
import json
import os
import re

from . import dirs
from .common import complete_lines, count, new_stats, parse_line, parse_time, scan_file

ID = "codex"
TOOL = {"id": "codex", "name": "Codex", "short": "Codex", "color": "#3B8F6E"}
USAGE_FIELDS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens", "reasoning_output_tokens")
# 开头那一阵结束后，只有这些行可能改变结果；rollout 里可能有上 GB 的图片和工具输出，其余的不解析。
CODEX_LINE = re.compile(rb'"(?:token_count|token_usage_record|turn_context|thread_settings_applied|inter_agent_communication(?:_metadata)?)"')


def default_root() -> str:
    return os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")


def files(roots=None) -> list:
    """默认目录和手动添加的目录里的 rollout；同名文件（同一会话）只读一份。"""
    found = {}
    for root in roots or dirs.roots(ID, default_root()):
        for folder in ("archived_sessions", "sessions"):  # 活动副本覆盖归档副本
            for path in glob.glob(os.path.join(root, folder, "**", "rollout-*.jsonl"), recursive=True):
                found[os.path.basename(path)] = path
    return list(found.values())


def normalized_usage(usage) -> dict:
    usage = usage if isinstance(usage, dict) else {}
    return {key: count(usage.get(key)) for key in USAGE_FIELDS}


def total_signature(usage) -> str:
    return json.dumps(normalized_usage(usage), sort_keys=True)


def new_state(path: str) -> dict:
    return {"path": path, "threadId": None, "model": "unknown", "tier": "standard", "previousTotal": None,
            "recordSinceAdvance": False, "inheritance": None, "parentId": None, "parentCursor": 0,
            "inheritedEnded": True, "leadingClosed": False, "leadingLastTime": None, "pending": []}


def _accept(state, event, parent):
    if state["inheritedEnded"]:
        return [event["candidate"]] if event.get("candidate") else []
    if state["inheritance"] == "fork" and parent:
        cursor = state["parentCursor"]
        if cursor < len(parent) and event.get("signature") == parent[cursor]:
            state["parentCursor"] += 1
            return []
        state["inheritedEnded"] = True
        return [event["candidate"]] if event.get("candidate") else []
    return []


def _end_leading(state, parent):
    state["leadingClosed"] = True
    result = []
    for event in state["pending"]:
        if event.get("trigger"):
            if state["inheritance"] == "subagent":
                state["inheritedEnded"] = True
        else:
            result.extend(_accept(state, event, parent))
    state["pending"] = []
    if state["inheritance"] == "fork" and not parent:
        state["inheritedEnded"] = True
    return result


def finish(state, now_ms, parent):
    last = state["leadingLastTime"]
    if not state["leadingClosed"] and last is not None and now_ms - last > 1000:
        return _end_leading(state, parent)
    return []


def _record(state, raw, ts, key):
    if ts is None:
        return None
    usage = normalized_usage(raw)
    cache_read, cache_write, output = usage["cached_input_tokens"], usage["cache_write_input_tokens"], usage["output_tokens"]
    rec = {"type": "usage", "id": key, "ts": ts, "tool": ID, "model": state["model"],
           "input": max(0, usage["input_tokens"] - cache_read - cache_write), "cacheRead": cache_read,
           "cacheWrite": cache_write, "output": output, "tier": state["tier"]}
    return rec if rec["input"] + cache_read + cache_write + output else None


def consume(state, line, offset, parent):
    payload = line.get("payload") if isinstance(line, dict) else None
    if not isinstance(payload, dict):
        return []
    kind, ts = line.get("type"), parse_time(line.get("timestamp"))
    result = []
    if kind == "session_meta" and not state["threadId"]:
        if not isinstance(payload.get("id"), str):
            return []
        state["threadId"] = payload["id"]
        if not payload.get("history_base"):
            session_id, forked = payload.get("session_id"), payload.get("forked_from_id")
            state["inheritance"] = ("subagent" if isinstance(session_id, str) and session_id != payload["id"]
                                    else "fork" if isinstance(forked, str) else None)
            state["parentId"] = forked or None
            state["inheritedEnded"] = state["inheritance"] is None
    if not state["threadId"]:
        return []
    if ts is not None and not state["leadingClosed"]:
        last = state["leadingLastTime"]
        if last is not None and ts - last > 1000:
            result.extend(_end_leading(state, parent))
        else:
            state["leadingLastTime"] = ts
    if kind == "turn_context" and isinstance(payload.get("model"), str):
        state["model"] = payload["model"]
    if kind == "event_msg" and payload.get("type") == "thread_settings_applied":
        settings = payload.get("thread_settings") if isinstance(payload.get("thread_settings"), dict) else {}
        if isinstance(settings.get("model"), str):
            state["model"] = settings["model"]
        tier = settings.get("service_tier")
        state["tier"] = ("standard" if tier in (None, "default", "standard") else "fast" if tier in ("priority", "fast")
                         else "flex" if tier == "flex" else "unknown")
        if not state["leadingClosed"] and payload.get("thread_id") == state["threadId"]:
            state["pending"] = []
            state["inheritedEnded"] = True
    if kind in ("inter_agent_communication_metadata", "inter_agent_communication") and payload.get("trigger_turn") is True:
        if state["leadingClosed"] and state["inheritance"] == "subagent":
            state["inheritedEnded"] = True
        elif not state["inheritedEnded"]:
            state["pending"].append({"trigger": True})
    if (kind == "token_usage_record" and payload.get("thread_id") == state["threadId"]
            and isinstance(payload.get("response_id"), str) and payload.get("usage")):
        state["recordSinceAdvance"] = True
        rec = _record(state, payload["usage"], ts, "codex:response:" + payload["response_id"])
        return result + ([rec] if rec else [])
    info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
    if kind != "event_msg" or payload.get("type") != "token_count" or not info.get("total_token_usage"):
        return result
    total = normalized_usage(info["total_token_usage"])
    previous = state["previousTotal"]
    repeated = previous is not None and total == previous
    if info.get("last_token_usage"):
        delta = info["last_token_usage"]
    else:
        delta = {key: max(0, total[key] - ((previous or {}).get(key) or 0)) for key in USAGE_FIELDS}
    counted = state["recordSinceAdvance"]
    if not repeated:
        state["previousTotal"] = total
        state["recordSinceAdvance"] = False
    candidate = None
    if not repeated and not counted:
        candidate = _record(state, delta, ts, f"codex:event:{state['threadId']}:{state['path']}:{offset}")
    event = {"signature": total_signature(total), "candidate": candidate}
    if not state["inheritedEnded"] and not state["leadingClosed"]:
        state["pending"].append(event)
    else:
        result.extend(_accept(state, event, parent))
    return result


def run(ctx) -> dict:
    stats = new_stats()
    now_ms = ctx.now_ms
    threads = {}
    paths = files()
    for path in paths:
        row = ctx.file_row(path)
        thread = json.loads(row[3]).get("threadId") if row and row[3] else None
        if not thread:
            try:
                first = next(complete_lines(path, 0), (None, 0))[0]
                line = parse_line(first) if first else None
                if line and line.get("type") == "session_meta" and isinstance((line.get("payload") or {}).get("id"), str):
                    thread = line["payload"]["id"]
            except OSError:
                pass
        if thread:
            threads.setdefault(thread, path)
    parents = {}

    def parent_totals(thread_id):
        if not thread_id or thread_id not in threads:
            return None
        if thread_id not in parents:
            totals = []
            try:
                for raw, _ in complete_lines(threads[thread_id], 0):
                    if b'"token_count"' not in raw:
                        continue
                    line = parse_line(raw) or {}
                    payload = line.get("payload") if isinstance(line.get("payload"), dict) else {}
                    info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
                    if line.get("type") == "event_msg" and payload.get("type") == "token_count" and info.get("total_token_usage"):
                        totals.append(total_signature(info["total_token_usage"]))
                parents[thread_id] = totals
            except OSError:
                parents[thread_id] = None
        return parents[thread_id]

    def reader(path, offset, state):
        state = state or new_state(path)
        lines = []

        def parent():
            needs = state["inheritance"] == "fork" and not state["inheritedEnded"]
            return parent_totals(state["parentId"]) if needs else None

        for raw, offset in complete_lines(path, offset):
            if state["leadingClosed"] and not CODEX_LINE.search(raw):
                continue
            line = parse_line(raw)
            if line is None:
                continue
            lines.extend(consume(state, line, offset, parent()))
        lines.extend(finish(state, now_ms, parent()))
        return lines, offset, state

    for path in paths:
        scan_file(ctx, path, stats, reader)
    return stats
