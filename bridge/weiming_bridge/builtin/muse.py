"""内置插件 muse：读 Muse Code 每次模型调用的 token。

会话日志在 $XDG_DATA_HOME/muse/sessions，没设就是 ~/.local/share/muse/sessions（各系统一样）：
  <年>/<月>/<日>/<会话 id>/session.jsonl，子代理在 …/subagent/<id>/session.jsonl（可以再嵌套）。
每行一条记录 {payload_type, recorded_at(微秒), payload}，或 {children: [{record_json: …}]} 把几条包在一起；
payload 可能是对象，也可能是 JSON 文本。
  runtime.session，payload.event.kind == model_completed：一次模型调用，event.usage 里
    input_tokens（含缓存）、cached_tokens（或 cache_read_tokens）、output_tokens（含思考）、reasoning_tokens，
    event.model 没有就用当前模型
  runtime.session.metadata / run.model.configured / runtime.model_reconfigure.completed：当前模型
事件没有自己的 id：用 记录时间 + 各项 token 当 id，子代理文件里重复出现的同一事件因此只算一次。
字段对照 Orca 的 Muse 用量扫描（2026-12）；Muse 升级改格式时要跟着调整。
"""
from __future__ import annotations

import glob
import json
import os

from .common import complete_lines, count, new_stats, parse_line, scan_file

ID = "muse"
TOOL = {"id": "muse", "name": "Muse Code", "short": "Muse", "color": "#0A7CFF"}
MODEL_EVENTS = (b"model_completed", b"runtime.session.metadata", b"run.model.configured",
                b"runtime.model_reconfigure.completed")


def sessions_dir() -> str:
    if os.environ.get("WEIMING_MUSE_SESSIONS"):
        return os.environ["WEIMING_MUSE_SESSIONS"]
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "muse", "sessions")


def available() -> bool:
    """没装过 Muse 的电脑不显示这个来源。"""
    return os.path.isdir(sessions_dir())


def files() -> list:
    return sorted(glob.glob(os.path.join(sessions_dir(), "**", "session.jsonl"), recursive=True))


def _obj(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return None
        return value if isinstance(value, dict) else None
    return None


def events(line: dict, depth: int = 0):
    """一行 → 里面的记录（展开 children）。"""
    children = line.get("children")
    if isinstance(children, list) and depth < 8:
        for child in children:
            wrapper = _obj(child)
            inner = _obj(wrapper.get("record_json")) if wrapper else None
            if inner:
                yield from events(inner, depth + 1)
        return
    yield line


def _model(text):
    return text.strip() if isinstance(text, str) and text.strip() else None


def track_model(event: dict, state: dict) -> None:
    kind = event.get("payload_type")
    record = _obj((_obj(event.get("payload")) or {}).get("record"))
    if not record:
        return
    if kind == "runtime.session.metadata":
        state["model"] = state.get("model") or _model(record.get("model_id"))
    elif kind == "run.model.configured":
        state["model"] = _model(record.get("model_id")) or state.get("model")
    elif kind == "runtime.model_reconfigure.completed":
        state["model"] = _model((_obj(record.get("effective")) or {}).get("model_id")) or state.get("model")


def record(event: dict, state: dict):
    """一条记录 → usage 行，或 None。"""
    if event.get("payload_type") != "runtime.session":
        return None
    inner = _obj((_obj(event.get("payload")) or {}).get("event"))
    if not inner or inner.get("kind") != "model_completed":
        return None
    usage = _obj(inner.get("usage"))
    at = event.get("recorded_at")
    if not usage or not isinstance(at, (int, float)) or isinstance(at, bool) or at <= 0:
        return None
    total_in, out = count(usage.get("input_tokens")), count(usage.get("output_tokens"))
    cached = min(count(usage.get("cached_tokens")) or count(usage.get("cache_read_tokens")), total_in)
    reasoning = min(count(usage.get("reasoning_tokens")), out)
    if not (total_in + out):
        return None
    ts = int(at // 1000) if at >= 1e14 else int(at)  # 微秒；万一是毫秒也认
    key = ":".join(str(int(x)) for x in (at, total_in, cached, out, reasoning))
    return {"type": "usage", "id": "muse:" + key, "ts": ts, "tool": ID,
            "model": _model(inner.get("model")) or state.get("model") or "unknown",
            "input": total_in - cached, "cacheRead": cached, "output": out}


def _reader(path, offset, state):
    state = dict(state or {})
    lines = []
    for raw, offset in complete_lines(path, offset):
        if not any(word in raw for word in MODEL_EVENTS):
            continue
        line = parse_line(raw)
        if not line:
            continue
        for event in events(line):
            track_model(event, state)
            rec = record(event, state)
            if rec:
                lines.append(rec)
    return lines, offset, {"model": state["model"]} if state.get("model") else None


def run(ctx) -> dict:
    stats = new_stats()
    for path in files():
        scan_file(ctx, path, stats, _reader)
    return stats
