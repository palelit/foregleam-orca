"""插件框架（PROTOCOL.md 第一部分）。

- 外部插件：~/.weiming/plugins/<id>/weiming-plugin.json，按 interval 在插件目录里执行 command
  （数组，不经过 shell），读 stdout 的 JSONL；超时 60 秒；非 0 退出码视为失败，已输出的行仍然采用。
- inbox：~/.weiming/inbox/*.jsonl，只读新增的完整行。
- 内置插件：同样的行格式，在进程内运行（见 builtin/）。
所有行都经过 protocol.normalize（字段白名单）再进账本。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .i18n import L

from . import accounts, protocol
from .builtin import TOOLS as BUILTIN_TOOLS, builtins
from .ledger import Ledger
from .util import DAY_MS, iso_local, log, now_ms

TIMEOUT = 60
MAX_STDOUT = 64 * 1024 * 1024
FIRST_SINCE_DAYS = 35
CREATE_NO_WINDOW = 0x08000000


@dataclass
class Plugin:
    id: str
    name: str
    provides: list
    interval: int
    kind: str                      # builtin / external
    tools: list = field(default_factory=list)
    run: object = None             # 内置插件的函数
    available: object = None
    command: list = field(default_factory=list)
    directory: Path | None = None


class BuiltinContext:
    """内置插件看到的接口：写记录、存文件进度和小状态。"""

    def __init__(self, engine: "Engine", plugin_id: str):
        self.engine, self.plugin_id = engine, plugin_id
        self.now_ms = now_ms()
        self.accepted = 0

    def file_row(self, path: str):
        return self.engine.ledger.file_row(self.plugin_id, path)

    def commit_file(self, path, lines, size, mtime, offset, state, reset=False) -> int:
        recs = []
        for line in lines:
            item = protocol.normalize(line, internal=True)
            if item and item[0] == "usage":
                recs.append(item[1])
        self.accepted += len(recs)
        return self.engine.ledger.commit_file(self.plugin_id, path, recs, size, mtime, offset, state, reset)

    def emit(self, lines) -> int:
        items = [x for x in (protocol.normalize(line, internal=True) for line in lines) if x]
        self.accepted += len(items)
        self.engine.ingest(items, self.plugin_id)
        return len(items)

    def get_state(self, name: str):
        return self.engine.ledger.meta(f"plugin:{self.plugin_id}:{name}")

    def set_state(self, name: str, value: str) -> None:
        self.engine.ledger.set_meta(f"plugin:{self.plugin_id}:{name}", value)


class Engine:
    def __init__(self, ledger: Ledger, home: Path, cfg: dict | None = None, include_builtins: bool = True):
        self.ledger, self.home, self.cfg = ledger, Path(home), cfg or {}
        self.include_builtins = include_builtins
        self.lock = threading.Lock()
        self.running: set = set()
        self.ran: set = set()            # 本次启动后跑过至少一次的插件
        self.next_due: dict = {}
        self.started_at = time.time()
        self._plugins: list = []
        self._scanned_at = 0.0
        self.refresh_plugins()

    # ---------------------------------------------------------------- 发现插件

    @property
    def plugin_dir(self) -> Path:
        return self.home / "plugins"

    @property
    def inbox_dir(self) -> Path:
        return self.home / "inbox"

    def disabled(self) -> set:
        return set(self.cfg.get("disabledPlugins") or [])

    def refresh_plugins(self) -> list:
        plugins = []
        if self.include_builtins:
            for b in builtins():
                if b.id in self.disabled():
                    continue
                try:
                    if not b.available():
                        continue
                except OSError:
                    continue
                plugins.append(Plugin(b.id, b.name, b.provides, b.interval, "builtin", b.tools, b.run, b.available))
        taken = {p.id for p in plugins} | {b.id for b in builtins()}
        if self.plugin_dir.is_dir():
            for manifest_path in sorted(self.plugin_dir.glob("*/weiming-plugin.json")):
                directory = manifest_path.parent
                try:
                    with open(manifest_path, encoding="utf-8") as fh:
                        data = json.load(fh)
                except (OSError, ValueError):
                    log(f"插件 {directory.name}：weiming-plugin.json 读不了")
                    continue
                manifest, error = protocol.validate_manifest(data, directory.name)
                if error:
                    log(f"插件 {directory.name}：{error}")
                    continue
                if manifest["id"] in taken or manifest["id"] in self.disabled():
                    continue
                plugins.append(Plugin(manifest["id"], manifest["name"], manifest["provides"], manifest["interval"],
                                      "external", manifest["tools"], command=manifest["command"], directory=directory))
        self._plugins = plugins
        self._scanned_at = time.time()
        return plugins

    def plugins(self) -> list:
        if time.time() - self._scanned_at > 60:
            self.refresh_plugins()
        return list(self._plugins)

    def tools(self) -> dict:
        """工具 id → 显示信息（内置的 + 插件清单里声明的）。"""
        result = dict(BUILTIN_TOOLS)
        for p in self._plugins:
            for tool in p.tools:
                result.setdefault(tool["id"], tool)
        return result

    # ---------------------------------------------------------------- 写入

    def ingest(self, items, plugin_id: str) -> None:
        usage = [v for k, v in items if k == "usage"]
        quotas = [v for k, v in items if k == "quota"]
        names = [v for k, v in items if k == "model"]
        prices = [v for k, v in items if k == "price"]
        if usage:
            self.ledger.add_records(usage, plugin_id)
        if quotas:
            placed = [accounts.place(self.ledger, q) for q in quotas]
            self.ledger.put_quotas([q for q in placed if q], plugin_id)
        if names:
            self.ledger.put_model_names(names, plugin_id)
        if prices:
            self.ledger.put_prices(prices, plugin_id, now_ms())

    # ---------------------------------------------------------------- 运行

    def run_plugin(self, plugin: Plugin) -> bool:
        with self.lock:
            if plugin.id in self.running:
                return False
            self.running.add(plugin.id)
        start = now_ms()
        try:
            if plugin.kind == "builtin":
                ok, message, since = self._run_builtin(plugin)
            else:
                ok, message, since = self._run_external(plugin, start)
        except Exception as exc:  # 插件出错不能拖垮额度桥
            ok, message, since = False, f"{type(exc).__name__}: {exc}"[:300], None
        finally:
            with self.lock:
                self.running.discard(plugin.id)
                self.ran.add(plugin.id)
                self.next_due[plugin.id] = time.time() + plugin.interval
        self.ledger.save_run(plugin.id, ok, start, since if ok else None, message, plugin.kind)
        if not ok:
            log(f"插件 {plugin.id} 失败：{message}")
        return ok

    def _run_builtin(self, plugin: Plugin):
        ctx = BuiltinContext(self, plugin.id)
        stats = plugin.run(ctx) or {}
        errors = stats.get("errors", 0)
        message = L(f"{ctx.accepted} 行" + (f"，{errors} 个文件出错（{stats.get('lastError', '')}）" if errors else ""),
                    f"{ctx.accepted} lines" + (f", {errors} files failed ({stats.get('lastError', '')})" if errors else ""))
        return True, message, ctx.now_ms

    def _since(self, plugin_id: str, start: int) -> int:
        row = self.ledger.plugin_run(plugin_id)
        if row and row[3]:
            return max(row[3] - 10 * 60 * 1000, start - FIRST_SINCE_DAYS * DAY_MS)
        return start - FIRST_SINCE_DAYS * DAY_MS

    def _command(self, plugin: Plugin) -> list:
        cmd = list(plugin.command)
        exe = cmd[0]
        if exe in ("python", "python3", "py"):
            cmd[0] = sys.executable  # 用额度桥自己的 Python
        elif any(sep in exe for sep in ("/", "\\")) or (plugin.directory / exe).exists():
            candidate = (plugin.directory / exe).resolve()
            if not str(candidate).startswith(str(plugin.directory.resolve())):
                raise ValueError("command 指向插件目录之外")
            cmd[0] = str(candidate)
        else:
            cmd[0] = shutil.which(exe) or exe
        return cmd

    def _run_external(self, plugin: Plugin, start: int):
        state_dir = self.home / "state" / plugin.id
        state_dir.mkdir(parents=True, exist_ok=True)
        since = self._since(plugin.id, start)
        env = dict(os.environ)
        env.update(WEIMING_PROTOCOL="1", WEIMING_STATE_DIR=str(state_dir), WEIMING_SINCE=iso_local(since),
                   PYTHONIOENCODING="utf-8")
        kwargs = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = CREATE_NO_WINDOW
        proc = subprocess.Popen(self._command(plugin), cwd=str(plugin.directory), env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)
        timed_out = False
        try:
            out, err = proc.communicate(timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate()
            timed_out = True
        out = (out or b"")[:MAX_STDOUT]
        if timed_out and not out.endswith(b"\n"):  # 超时：最后半行不要
            out = out[:out.rfind(b"\n") + 1]
        items, bad = protocol.parse_jsonl(out)
        items = [(k, v) for k, v in items if self._allowed(plugin, k)]
        self.ingest(items, plugin.id)
        stderr_tail = (err or b"").decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
        message = L(f"{len(items)} 行" + (f"，{bad} 行无效" if bad else ""), f"{len(items)} lines" + (f", {bad} invalid" if bad else ""))
        if timed_out:
            return False, L(f"超时（{TIMEOUT} 秒），已采用 {message}", f"Timed out ({TIMEOUT} s), kept {message}"), None
        if proc.returncode != 0:
            return False, L(f"退出码 {proc.returncode}，已采用 {message}；{stderr_tail[0][:120]}", f"Exit code {proc.returncode}, kept {message}; {stderr_tail[0][:120]}"), None
        return True, message, start

    @staticmethod
    def _allowed(plugin: Plugin, kind: str) -> bool:
        if kind in ("usage", "price"):
            return "usage" in plugin.provides
        if kind == "quota":
            return "quota" in plugin.provides
        return True

    # ---------------------------------------------------------------- inbox

    def read_inbox(self) -> int:
        if not self.inbox_dir.is_dir():
            return 0
        total, bad_total, failed = 0, 0, ""
        for path in sorted(self.inbox_dir.glob("*.jsonl")):
            key = str(path)
            try:
                size = path.stat().st_size
                row = self.ledger.inbox_row(key)
                offset = row[1] if row else 0
                if size < offset:  # 被截断或重写：从头读
                    offset = 0
                if size == offset:
                    continue
                with open(path, "rb") as fh:
                    fh.seek(offset)
                    chunk = fh.read(min(size - offset, MAX_STDOUT))
                end = chunk.rfind(b"\n") + 1  # 只读完整的行
                if end == 0:
                    continue
                items, bad = protocol.parse_jsonl(chunk[:end])
                self.ingest(items, "inbox")
                self.ledger.save_inbox(key, size, offset + end)
                total += len(items)
                bad_total += bad
            except OSError as exc:
                failed = f"{path.name}: {type(exc).__name__}"
        self.ledger.save_run("inbox", not failed, now_ms(), now_ms(),
                             failed or (f"{total} 行" + (f"，{bad_total} 行无效" if bad_total else "")), "inbox")
        return total

    # ---------------------------------------------------------------- 调度

    def run_all(self, parallel: bool = True) -> None:
        """每个插件跑一次（命令行 --payload、生成样例时用）。"""
        plugins = self.plugins()
        if parallel:
            threads = [threading.Thread(target=self.run_plugin, args=(p,), daemon=True) for p in plugins]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        else:
            for p in plugins:
                self.run_plugin(p)
        self.read_inbox()

    def first_round_done(self) -> bool:
        return all(p.id in self.ran for p in self._plugins)

    def loop(self, stop: threading.Event, tick: float = 5.0) -> None:
        next_inbox = 0.0
        while not stop.is_set():
            now = time.time()
            for plugin in self.plugins():
                if now >= self.next_due.get(plugin.id, 0) and plugin.id not in self.running:
                    self.next_due[plugin.id] = now + plugin.interval
                    threading.Thread(target=self.run_plugin, args=(plugin,), daemon=True,
                                     name=f"plugin-{plugin.id}").start()
            if now >= next_inbox:
                try:
                    self.read_inbox()
                except Exception as exc:
                    log(f"inbox 读取出错：{exc}")
                next_inbox = now + 30
            stop.wait(tick)
