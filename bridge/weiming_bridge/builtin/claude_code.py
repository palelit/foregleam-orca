"""内置插件 claude-code：读 ~/.claude/projects/**/*.jsonl 里每次模型调用的 token。

Claude Code 流式输出时同一条消息会写入多次，同一消息 id 只算最完整的一份（账本按 id 取总数更大者）。
子代理的文件里会重复出现主会话的消息，同样按 id 去重。
移植自 herdr-quota 的 claude_record()（源自 Heeler，Apache-2.0，见 NOTICE）。
"""
from __future__ import annotations

import glob
import os

from . import dirs
from .common import complete_lines, count, new_stats, parse_line, parse_time, scan_file

ID = "claude-code"
TOOL = {"id": "claude-code", "name": "Claude Code", "short": "Claude", "color": "#E07A4F"}


def default_root() -> str:
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")


def files(roots=None) -> list:
    """默认目录和手动添加的目录（一个账号一个配置目录时）里的会话文件。"""
    out = []
    for root in roots or dirs.roots(ID, default_root()):
        out += glob.glob(os.path.join(root, "projects", "**", "*.jsonl"), recursive=True)
    return out


def record(line: dict):
    """一行 → usage 行（协议格式），或 None。"""
    if line.get("type") != "assistant":
        return None
    message = line.get("message")
    if not isinstance(message, dict) or message.get("model") == "<synthetic>":
        return None
    usage, message_id = message.get("usage"), message.get("id")
    if not isinstance(usage, dict) or not isinstance(message_id, str):
        return None
    ts = parse_time(line.get("timestamp"))
    if ts is None:
        return None
    split = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
    if "ephemeral_5m_input_tokens" in split or "ephemeral_1h_input_tokens" in split:
        write5m, write1h = count(split.get("ephemeral_5m_input_tokens")), count(split.get("ephemeral_1h_input_tokens"))
    else:
        write5m, write1h = count(usage.get("cache_creation_input_tokens")), 0
    return {"type": "usage", "id": "claude-code:" + message_id, "ts": ts, "tool": ID, "provider": "anthropic",
            "model": str(message.get("model") or "unknown"), "input": count(usage.get("input_tokens")),
            "output": count(usage.get("output_tokens")), "cacheRead": count(usage.get("cache_read_input_tokens")),
            "cacheWrite": write5m + write1h, "cacheWrite1h": write1h,
            "speed": "fast" if usage.get("speed") == "fast" else None}


def _reader(path, offset, state):
    lines = []
    for raw, offset in complete_lines(path, offset):
        if b'"usage"' in raw and b'"assistant"' in raw:
            line = parse_line(raw)
            rec = record(line) if line else None
            if rec:
                lines.append(rec)
    return lines, offset, state


def run(ctx) -> dict:
    stats = new_stats()
    for path in files():
        scan_file(ctx, path, stats, _reader)
    return stats
