"""常驻服务和外壳命令（start / stop / status / pair / watchdog）。

- 服务在 ~/.weiming/bridge.pid 写 pid 和心跳（每 15 秒），外壳靠它判断是否在跑。
- stop：写 ~/.weiming/bridge.stop，服务看到后自己退出；15 秒还没退才结束进程。
- 上次上传结果存在账本的 meta 表里，status 从账本读，不需要连到服务。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import VERSION, accounts, payload as v2
from .builtin import dirs
from .i18n import L, info as lang_info
from .config import lan_payload, load_config, pairing_payload, private_ips
from .ledger import Ledger
from .legacy_v1 import iso, read_quota
from .plugins import Engine
from .transport import dav_put, parse_retry_after, serve_lan, upload_reason
from .util import config_path, iso_local, log, now_ms, weiming_home

HEARTBEAT_UPLOAD = 30 * 60   # 内容没变时，30 分钟也传一次，让手机知道电脑还在
HEARTBEAT_PID = 15
STALE_PID = 90
FIRST_ROUND_WAIT = 600       # 第一轮插件没跑完前不上传 v2（避免传半截数据），最多等 10 分钟
DETACHED_PROCESS, CREATE_NO_WINDOW, CREATE_BREAKAWAY_FROM_JOB, CREATE_NEW_PROCESS_GROUP = 0x8, 0x08000000, 0x01000000, 0x200


def pid_path(home: Path) -> Path:
    return Path(home) / "bridge.pid"


def stop_path(home: Path) -> Path:
    return Path(home) / "bridge.stop"


def sync_path(home: Path) -> Path:
    return Path(home) / "bridge.sync"


RATE_BACKOFF_FIRST = 600   # 第一次被限流等 10 分钟
RATE_BACKOFF_MAX = 3600    # 最长等 1 小时


def log_path(home: Path) -> Path:
    return Path(home) / "bridge.log"


class Service:
    def __init__(self, cfg: dict, home: Path | None = None, port: int = 4188, interval: int = 120,
                 lan: bool = True, dav_format: str = "v2", include_builtins: bool = True):
        self.cfg, self.home = cfg, Path(home or weiming_home())
        self.home.mkdir(parents=True, exist_ok=True)
        self.port, self.interval, self.lan, self.dav_format = port, max(10, interval), lan, dav_format
        self.ledger = Ledger(self.home / "ledger.sqlite")
        self.engine = Engine(self.ledger, self.home, cfg, include_builtins)
        self.lock = threading.Lock()
        self._push_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.started = time.time()
        self._payload, self._built_at, self._built_version = None, 0.0, -1
        self._blob, self._blob_for = None, None
        self._last_digest, self._last_upload = None, 0.0
        self.lan_error = None
        self.server = None
        self._config_mtime = None
        # 网盘限流（HTTP 429）：退避到 _retry_at 之前不再上传，连续被限流就把间隔加长
        self._retry_at, self._rate_strikes = self._restore_rate_limit(), 0
        # 网盘账号密码被拒（401 / 403）：停掉定时上传，直到改了配置或手动同步。
        # 用错密码一直试，Koofr 会当成撞库把整个账号限流
        self._auth_failed = self._restore_auth_failed()

    # ---------------------------------------------------------------- 载荷

    def payload(self, max_age: float = 60) -> dict:
        with self.lock:
            stale = time.time() - self._built_at > max_age
            if self._payload is None or stale or self.ledger.version != self._built_version:
                version = self.ledger.version
                self._payload = v2.build(self.ledger, self.home, self.engine.tools())
                self._built_at, self._built_version = time.time(), version
            return self._payload

    def key(self) -> bytes | None:
        if not self.cfg.get("key"):  # 服务启动后才用 pair / --qr 生成的密钥
            fresh = load_config().get("key")
            if fresh:
                self.cfg["key"] = fresh
        key = self.cfg.get("key")
        return v2.key_bytes(key) if key else None

    def blob(self) -> bytes | None:
        key = self.key()
        if key is None:
            return None
        body = self.payload()
        with self.lock:
            if self._blob_for is not body:
                self._blob, self._blob_for = v2.encode(body, key), body
            return self._blob

    def ready(self) -> bool:
        return self.engine.first_round_done() or time.time() - self.started > FIRST_ROUND_WAIT

    @staticmethod
    def stable_digest(body: dict) -> str:
        """内容摘要：去掉生成时间和插件运行时间，这些每分钟都在变。"""
        trimmed = dict(body)
        usage = dict(trimmed.get("usage") or {})
        usage["sources"] = [{k: v for k, v in s.items() if k != "lastRun"} for s in usage.get("sources") or []]
        trimmed["usage"] = usage
        return v2.digest(trimmed)

    # ---------------------------------------------------------------- 坚果云

    def _restore_rate_limit(self) -> float:
        """重启后接着守上次的限流退避，免得一启动就又去撞。"""
        try:
            u = json.loads(self.ledger.meta("upload") or "null") or {}
        except ValueError:
            return 0.0
        return u.get("retryAt", 0) / 1000 if u.get("reason") == "rate" else 0.0

    def _dav_fingerprint(self) -> str:
        """当前网盘配置的摘要（不存密码本身），用来判断密码被拒之后有没有改过配置。"""
        dav = json.dumps(self.cfg.get("dav") or {}, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(dav.encode("utf-8")).hexdigest()[:16]

    def _restore_auth_failed(self) -> bool:
        """重启后：上次是密码被拒、而且配置没改过，就接着停着，免得一启动又去撞。"""
        try:
            u = json.loads(self.ledger.meta("upload") or "null") or {}
        except ValueError:
            return False
        return u.get("reason") == "auth" and u.get("dav") == self._dav_fingerprint()

    def _record_upload(self, ok: bool, code: int | None, nbytes: int | None, **extra) -> None:
        self.ledger.set_meta("upload", json.dumps({"at": now_ms(), "ok": ok, "code": code, "format": self.dav_format,
                                                   "bytes": nbytes, "reason": upload_reason(code),
                                                   "dav": self._dav_fingerprint(), **extra}))

    def push_once(self, force: bool = False) -> bool:
        # 定时上传和「立即同步」在不同线程里：排队上传，同一个文件同时 PUT 两次网盘会回 423（Locked）
        with self._push_lock:
            return self._push_once(force)

    def _push_once(self, force: bool) -> bool:
        if not self.cfg.get("dav") or not self.cfg.get("key"):
            return False
        now = time.time()
        if now < self._retry_at:
            # 限流中：手动同步也不发请求，只把「还在限流」记下来让面板马上能显示
            if force:
                self._record_upload(False, 429, None, retryAt=int(self._retry_at * 1000), skipped=True)
            return False
        if self._auth_failed and not force:
            # 密码被拒过：定时上传不再发请求；「立即同步」照常试一次
            return False
        if self.dav_format == "v1":
            body = read_quota()
            digest = v2.digest({"items": body.get("items"), "error": body.get("error")})
            make = lambda: v2.encrypt(json.dumps({**body, "servedAt": iso(now)}, ensure_ascii=False)
                                      .encode("utf-8"), self.key())
        else:
            if not force and not self.ready():
                return False
            body = self.payload()
            digest = self.stable_digest(body)
            make = self.blob
        if not force and digest == self._last_digest and now - self._last_upload < HEARTBEAT_UPLOAD:
            return True
        blob = make()
        info: dict = {}
        code = dav_put(self.cfg, blob, info)
        ok = code in (200, 201, 204)
        name = _provider(self.cfg)[1] or "网盘"
        extra = {}
        if code == 429:
            self._rate_strikes += 1
            wait = parse_retry_after(info.get("retryAfter"))
            if wait is None:  # 没给 Retry-After：10、20、40 分钟，最多 1 小时
                wait = min(RATE_BACKOFF_MAX, RATE_BACKOFF_FIRST * 2 ** (self._rate_strikes - 1))
            wait = max(wait, float(self.interval))
            self._retry_at = time.time() + wait
            extra["retryAt"] = int(self._retry_at * 1000)
        else:
            self._rate_strikes, self._retry_at = 0, 0.0
        self._auth_failed = upload_reason(code) == "auth"
        self._record_upload(ok, code, len(blob), **extra)
        if ok:
            self._last_digest, self._last_upload = digest, now
            log(f"已上传{name}（{self.dav_format}，{len(blob)} 字节）")
        elif code == 429:
            log(f"{name}暂时限流（HTTP 429），{int(wait // 60)} 分钟后再试")
        elif self._auth_failed:
            log(f"{name}拒绝了账号或密码（HTTP {code}），已暂停自动上传；重新配对或改好配置后恢复")
        else:
            log(f"上传{name}失败：HTTP {code}")
        return ok

    def push_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                self.push_once()
            except Exception as exc:  # 网络抖动之类，下一轮再试
                log(f"上传出错：{type(exc).__name__}: {exc}")
            self.stop_event.wait(self.interval)

    # ---------------------------------------------------------------- 常驻

    def _write_pid(self) -> None:
        info = {"pid": os.getpid(), "version": VERSION, "build": build_info(),
                "startedAt": int(self.started * 1000), "heartbeat": now_ms(),
                "port": self.port if self.server else None, "lan": bool(self.server), "lanError": self.lan_error,
                "davFormat": self.dav_format, "interval": self.interval}
        tmp = pid_path(self.home).with_suffix(".tmp")
        tmp.write_text(json.dumps(info), encoding="utf-8")
        os.replace(tmp, pid_path(self.home))

    def sync_now(self) -> None:
        """「立即同步」：所有插件马上跑一遍，然后强制上传一次。"""
        try:
            self.engine.run_all()
            if self.cfg.get("dav"):
                self.push_once(force=True)
        except Exception as exc:
            log(f"立即同步出错：{type(exc).__name__}: {exc}")

    def _reload_config(self) -> None:
        """外壳（如 Orca 插件的坚果云表单）改了配置：重新读，必要时开始上传。"""
        try:
            mtime = config_path().stat().st_mtime
        except OSError:
            return
        if self._config_mtime is None:
            self._config_mtime = mtime
            return
        if mtime == self._config_mtime:
            return
        self._config_mtime = mtime
        fresh = load_config()
        if not fresh:
            return
        had_dav = bool(self.cfg.get("dav"))
        if fresh.get("dav") != self.cfg.get("dav"):  # 换了网盘或账号：旧的限流、密码被拒都不再算数
            self._retry_at, self._rate_strikes, self._auth_failed = 0.0, 0, False
        self.cfg.clear()
        self.cfg.update(fresh)
        log("配置已更新")
        if self.cfg.get("dav") and not had_dav:
            threading.Thread(target=self.push_loop, daemon=True, name="webdav").start()

    def heartbeat_loop(self) -> None:
        while not self.stop_event.is_set():
            self._reload_config()
            if sync_path(self.home).exists():
                try:
                    sync_path(self.home).unlink()
                except OSError:
                    pass
                threading.Thread(target=self.sync_now, daemon=True, name="sync").start()
            if stop_path(self.home).exists():
                log("收到停止请求")
                try:
                    stop_path(self.home).unlink()
                except OSError:
                    pass
                self.shutdown()
                return
            try:
                self._write_pid()
            except OSError:
                pass
            self.stop_event.wait(HEARTBEAT_PID / 3)

    def shutdown(self) -> None:
        self.stop_event.set()
        if self.server:
            threading.Thread(target=self.server.shutdown, daemon=True).start()

    def run_forever(self, token: str) -> None:
        try:
            stop_path(self.home).unlink()
        except OSError:
            pass
        if self.lan:
            try:
                self.server = serve_lan(self.port, token, self.blob)
            except OSError as exc:
                self.lan_error = L(f"端口 {self.port} 打不开：{exc.strerror or exc}", f"Port {self.port} unavailable: {exc.strerror or exc}")
                log(f"局域网服务没开：{self.lan_error}")
        self._write_pid()
        threading.Thread(target=self.engine.loop, args=(self.stop_event,), daemon=True, name="plugins").start()
        threading.Thread(target=self.heartbeat_loop, daemon=True, name="heartbeat").start()
        if self.cfg.get("dav"):
            threading.Thread(target=self.push_loop, daemon=True, name="webdav").start()
        try:
            if self.server:
                self.server.serve_forever(poll_interval=0.5)
            while not self.stop_event.is_set():
                self.stop_event.wait(1)
        except KeyboardInterrupt:
            pass
        finally:
            self.stop_event.set()
            try:
                info = json.loads(pid_path(self.home).read_text(encoding="utf-8"))
                if info.get("pid") == os.getpid():
                    pid_path(self.home).unlink()
            except (OSError, ValueError):
                pass
            log("额度桥已退出")


# ------------------------------------------------------------------ 外壳命令


def read_pid(home: Path) -> dict | None:
    try:
        info = json.loads(pid_path(home).read_text(encoding="utf-8"))
        return info if isinstance(info, dict) else None
    except (OSError, ValueError):
        return None


def process_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def running_info(home: Path) -> dict | None:
    info = read_pid(home)
    if not info or not process_alive(info.get("pid")):
        return None
    if now_ms() - int(info.get("heartbeat") or 0) > STALE_PID * 1000:
        return None
    return info


_BUILD: dict | None = None


def build_info() -> dict:
    """这份额度桥的指纹：代码和价格表的内容摘要 + 时间。Orca、Paseo 各带一份，靠它判断谁更新。
    打包副本用 BUNDLE.json 里的打包时间：从 GitHub 装的文件，修改时间是下载那一刻，说明不了新旧。
    开发目录没有 BUNDLE.json，用最新的文件时间。
    data/ 里的 JSON 也要算：只更新价格表时，正在跑的旧额度桥也得换掉。"""
    global _BUILD
    if _BUILD is None:
        root = Path(__file__).resolve().parent
        h, newest = hashlib.sha256(), 0.0
        for p in sorted([*root.rglob("*.py"), *root.rglob("*.json")], key=lambda p: p.relative_to(root).as_posix()):
            if "__pycache__" in p.parts:
                continue
            h.update(p.relative_to(root).as_posix().encode() + b"\0" + p.read_bytes() + b"\0")
            newest = max(newest, p.stat().st_mtime)
        try:
            stamp = json.loads((root.parent / "BUNDLE.json").read_text(encoding="utf-8"))["bundledAt"]
            newest = dt.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S%z").timestamp()
        except (OSError, ValueError, KeyError, TypeError):
            pass
        _BUILD = {"version": VERSION, "sha": h.hexdigest()[:16], "at": int(newest)}
    return _BUILD


def _version_key(v) -> tuple:
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return ()


def is_newer(ours: dict, theirs: dict | None) -> bool:
    """ours 比正在跑的 theirs 新吗？内容相同就不算；旧版额度桥没有 build 字段，算旧。"""
    if not isinstance(theirs, dict) or not theirs.get("sha"):
        return True
    if ours.get("sha") == theirs.get("sha"):
        return False
    a, b = _version_key(ours.get("version")), _version_key(theirs.get("version"))
    if a != b:
        return a > b
    return int(ours.get("at") or 0) > int(theirs.get("at") or 0)


def port_in_use(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), 0.3):
            return True
    except OSError:
        return False


def start(home: Path, entry: Path, serve_args: list, lan: bool, port: int, upgrade: bool = False) -> dict:
    """upgrade=True：已经在跑的额度桥比这份代码旧时，先停掉它再用这份启动。"""
    home = Path(home)
    info = running_info(home)
    upgraded = None
    if info:
        if not (upgrade and is_newer(build_info(), info.get("build"))):
            return {"ok": True, "started": False, "running": True, "pid": info["pid"], "message": L("已经在运行", "Already running")}
        old = info.get("build") or {"version": info.get("version")}
        stopped = stop(home)
        if stopped.get("running"):
            return {"ok": False, "started": False, "running": True, "pid": info["pid"], "error": "upgrade-failed",
                    "message": L("旧版额度桥停不下来，没法换成新版", "The old bridge would not stop, so it could not be replaced")}
        upgraded = {"from": old, "to": build_info()}
        for _ in range(30):  # 等旧进程放开局域网端口
            if not (lan and port_in_use(port)):
                break
            time.sleep(0.1)
    result = _spawn(home, entry, serve_args, lan, port)
    if upgraded:
        result["upgraded"] = upgraded
        if result.get("ok"):
            result["message"] = L("已换成新版额度桥", "Switched to the newer bridge")
    return result


def _outside_command(home: Path, inner: str, environ) -> str:
    """WMI 起的进程拿不到当前的环境变量：把 WEIMING_* 都用 cmd 设好再运行 inner。
    少带一个 WEIMING_BRIDGE_CONFIG，额度桥就会去读默认的那份配置。"""
    env = {k: v for k, v in environ.items() if k.upper().startswith("WEIMING_") and not set(v) & set('"\r\n')}
    env.update(WEIMING_HOME=str(home), PYTHONIOENCODING="utf-8", WEIMING_NO_WMI="1")
    return 'cmd /d /s /c "' + "".join(f'set "{k}={v}"&& ' for k, v in env.items()) + inner + '"'


def _spawn_outside_job(home: Path, entry: Path, serve_args: list, exe: Path) -> dict | None:
    """Windows：用 WMI（Win32_Process.Create）在当前作业对象外面跑一次 `quota_bridge.py start`，
    由它按正常方式拉起常驻进程。WEIMING_NO_WMI 防止再绕一圈。
    WMI 不可用返回 None（调用方退回老办法）。"""
    started = time.time()
    inner = subprocess.list2cmdline([str(exe), str(entry), "start"] + list(serve_args))
    cmd = _outside_command(home, inner, os.environ)
    script = ("$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
              "-Arguments @{CommandLine=$env:WM_CMD; CurrentDirectory=$env:WM_CWD}; exit [int]$r.ReturnValue")
    try:
        rc = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                            env=dict(os.environ, WM_CMD=cmd, WM_CWD=str(entry.parent)), capture_output=True,
                            timeout=30, creationflags=CREATE_NO_WINDOW).returncode
    except (OSError, subprocess.TimeoutExpired):
        return None
    if rc != 0:
        return None
    for _ in range(200):  # start 自己最多等 10 秒，这里多留一些
        info = read_pid(home)
        if info and int(info.get("startedAt") or 0) / 1000 >= started - 1 and process_alive(info.get("pid")):
            return {"ok": True, "started": True, "running": True, "pid": info["pid"], "message": L("已启动", "Started"),
                    "lan": info.get("lan"), "lanError": info.get("lanError")}
        time.sleep(0.1)
    return {"ok": False, "started": False, "running": False, "error": "not-started",
            "message": L(f"没有启动起来，见 {log_path(home)}", f"Did not start; see {log_path(home)}")}


def _spawn(home: Path, entry: Path, serve_args: list, lan: bool, port: int) -> dict:
    if lan and port_in_use(port):
        return {"ok": False, "started": False, "running": False, "error": "port-in-use",
                "message": L(f"端口 {port} 被别的程序占用（旧版额度桥？）。换 --port 或加 --no-lan。", f"Port {port} is in use by another program (an old bridge?). Use another --port or add --no-lan.")}
    home.mkdir(parents=True, exist_ok=True)
    logfile = log_path(home)
    if logfile.exists() and logfile.stat().st_size > 1_000_000:
        os.replace(logfile, logfile.with_suffix(".log.1"))
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        exe = exe.parent / "python.exe"  # 防火墙按程序放行，用 python.exe
    args = [str(exe), str(entry), "serve"] + serve_args
    env = dict(os.environ, PYTHONIOENCODING="utf-8", WEIMING_HOME=str(home))
    out = open(logfile, "ab")
    try:
        if sys.platform == "win32":
            for flags in (DETACHED_PROCESS | CREATE_NO_WINDOW | CREATE_BREAKAWAY_FROM_JOB | CREATE_NEW_PROCESS_GROUP,
                          DETACHED_PROCESS | CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP):
                try:
                    proc = subprocess.Popen(args, cwd=str(entry.parent), stdin=subprocess.DEVNULL, stdout=out,
                                            stderr=out, env=env, creationflags=flags, close_fds=True)
                    break
                except PermissionError:  # 所在的作业对象不允许脱离
                    # herdr 跑插件命令（顶栏 bar、动作）时就是这样：留在作业里的子进程会在这条命令结束时被一起关掉，
                    # 外壳每次检查都会再拉一个，桥就一直起不来（2026-12-21 实测）。改由 WMI 在作业外面启动
                    if os.environ.get("WEIMING_NO_WMI") != "1":
                        out.close()
                        result = _spawn_outside_job(home, entry, serve_args, exe)
                        if result is not None:
                            return result
                        out = open(logfile, "ab")
                    continue
            else:
                return {"ok": False, "started": False, "running": False, "error": "spawn-failed", "message": L("启动失败", "Failed to start")}
        else:
            proc = subprocess.Popen(args, cwd=str(entry.parent), stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                    env=env, start_new_session=True, close_fds=True)
    finally:
        out.close()
    for _ in range(100):
        info = read_pid(home)
        if info and info.get("pid") == proc.pid:
            return {"ok": True, "started": True, "running": True, "pid": proc.pid, "message": L("已启动", "Started"),
                    "lan": info.get("lan"), "lanError": info.get("lanError")}
        if proc.poll() is not None:
            break
        time.sleep(0.1)
    return {"ok": False, "started": False, "running": False, "error": "not-started",
            "message": L(f"没有启动起来，见 {logfile}", f"Did not start; see {logfile}")}


def stop(home: Path, wait: float = 15) -> dict:
    home = Path(home)
    info = running_info(home)
    if not info:
        return {"ok": True, "stopped": False, "running": False, "message": L("没有在运行", "Not running")}
    stop_path(home).write_text(str(info["pid"]), encoding="utf-8")
    deadline = time.time() + wait
    while time.time() < deadline:
        if not process_alive(info["pid"]):
            return {"ok": True, "stopped": True, "running": False, "message": L("已停止", "Stopped")}
        time.sleep(0.2)
    try:  # 没响应：结束进程（pid 文件心跳是新的，确认是额度桥自己）
        import signal
        os.kill(info["pid"], signal.SIGTERM)
    except OSError:
        pass
    time.sleep(0.5)
    alive = process_alive(info["pid"])
    if not alive:
        try:
            pid_path(home).unlink()
        except OSError:
            pass
    return {"ok": not alive, "stopped": not alive, "running": alive,
            "message": L("已强制结束", "Force stopped") if not alive else L("停不下来", "Could not stop it")}


def status(home: Path, cfg: dict | None = None) -> dict:
    """是否在跑、各插件上次运行结果、上次上传、坚果云 / 局域网是否已配置。不含密码、密钥和配对码。"""
    home = Path(home)
    cfg = load_config() if cfg is None else cfg
    info = running_info(home)
    result = {"version": VERSION, "build": build_info(), "runningBuild": info.get("build") if info else None,
              "running": bool(info), "pid": info.get("pid") if info else None,
              "startedAt": iso_local(info.get("startedAt")) if info else None,
              "heartbeat": iso_local(info.get("heartbeat")) if info else None,
              "home": str(home),
              "webdav": {"configured": bool(cfg.get("dav")), "path": (cfg.get("dav") or {}).get("path"),
                         "provider": _provider(cfg)[0], "providerName": _provider(cfg)[1],
                         "format": info.get("davFormat") if info else None, "lastUpload": None},
              "lan": {"configured": bool(cfg.get("token")), "listening": bool(info and info.get("lan")),
                      "port": info.get("port") if info else None, "error": info.get("lanError") if info else None,
                      "addresses": private_ips()},
              "encryption": {"configured": bool(cfg.get("key"))},
              # 手动添加的数据目录（一个账号一个配置目录时）和能添加目录的工具
              "extraDirs": dirs.listing(cfg),
              "dirTools": dirs.tools(),
              # 有额度的账号（每个工具的主账号是 1）；改名用 accounts 命令
              "accounts": [],
              # 界面语言：setting 是用户选的（auto / zh / en），effective 是实际用的
              "lang": lang_info(cfg),
              "plugins": []}
    ledger_file = home / "ledger.sqlite"
    if ledger_file.exists():
        ledger = Ledger(ledger_file)
        try:
            upload = ledger.meta("upload")
            if upload:
                u = json.loads(upload)
                result["webdav"]["lastUpload"] = _upload_view(u)
            runs = ledger.plugin_runs()
            totals = ledger.plugin_totals()
            result["accounts"] = accounts.listing(ledger)
            engine = Engine(ledger, home, cfg)
            known = {p.id: p for p in engine.plugins()}
            for pid in list(known) + sorted(set(runs) - set(known)):
                run = runs.get(pid) or {}
                p = known.get(pid)
                total = totals.get(pid) or {}
                # message 是这一轮新读到的行数（增量读取，没有新调用就是 0）；records / quotas 是账本里的累计
                result["plugins"].append({"id": pid, "kind": p.kind if p else run.get("kind"),
                                          "provides": p.provides if p else [], "enabled": bool(p) or pid == "inbox",
                                          "ok": run.get("ok"), "lastRun": iso_local(run.get("lastRun")),
                                          "lastOk": iso_local(run.get("lastOk")), "message": run.get("message"),
                                          "records": total.get("records", 0), "latest": iso_local(total.get("latest")),
                                          "quotas": total.get("quotas", 0)})
        finally:
            ledger.close()
    return result


def qr_svg(text: str | None) -> str | None:
    """二维码 SVG（需要 qrcode 库；没有就返回 None，外壳自己画或提示安装）。"""
    if not text:
        return None
    try:
        import io
        import qrcode
        import qrcode.image.svg
    except ImportError:
        return None
    img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue().decode("utf-8")


def qr_matrix(text: str | None) -> list | None:
    """二维码点阵：每行一个 "0101…" 字符串（含 2 格白边）。给不能显示 SVG 的外壳（Herdr 桌面 App）自己画方块。"""
    if not text:
        return None
    try:
        import qrcode
    except ImportError:
        return None
    qr = qrcode.QRCode(border=2)
    qr.add_data(text)
    qr.make(fit=True)
    return ["".join("1" if cell else "0" for cell in row) for row in qr.get_matrix()]


def pair_info(cfg: dict, token: str, port: int, svg: bool = False, matrix: bool = False) -> dict:
    """配对信息。二维码内容字符串由外壳自己渲染；svg=True 时另给 SVG。
    注意：webdav.qr 里有坚果云应用密码和解密密钥，lan.qr 的 k= 也是解密密钥。"""
    result = {"webdav": {"configured": bool(cfg.get("dav") and cfg.get("key")), "qr": None},
              "lan": {"qr": lan_payload(token, port, cfg.get("key")), "port": port, "addresses": private_ips()}}
    if result["webdav"]["configured"]:
        result["webdav"]["qr"] = pairing_payload(cfg)
    if svg:
        for part in ("webdav", "lan"):
            result[part]["svg"] = qr_svg(result[part]["qr"])
    if matrix:
        for part in ("webdav", "lan"):
            result[part]["matrix"] = qr_matrix(result[part]["qr"])
    return result


def request_sync(home: Path, wait: float = 90) -> dict:
    """让后台服务马上跑一遍插件并强制上传；有坚果云时等上传结果（最多 wait 秒）。"""
    import json as _json
    home = Path(home)
    if not running_info(home):
        return {"ok": False, "requested": False, "error": "not-running", "message": L("额度桥没有在运行", "The bridge is not running")}
    asked = now_ms()
    sync_path(home).write_text(str(asked), encoding="utf-8")
    if not load_config().get("dav") or wait <= 0:
        return {"ok": True, "requested": True, "message": L("已请求同步", "Sync requested")}
    deadline = time.time() + wait
    ledger_file = home / "ledger.sqlite"
    while time.time() < deadline:
        time.sleep(1)
        if not ledger_file.exists():
            continue
        ledger = Ledger(ledger_file)
        try:
            raw = ledger.meta("upload")
        finally:
            ledger.close()
        upload = _json.loads(raw) if raw else None
        if upload and upload.get("at", 0) >= asked:
            view = _upload_view(upload)
            return {"ok": bool(upload.get("ok")), "requested": True, "error": view["reason"],
                    "message": L("已上传", "Uploaded") if upload.get("ok") else view["message"], "upload": view}
    return {"ok": False, "requested": True, "error": "timeout", "message": L(f"{int(wait)} 秒内没有上传完成", f"Upload did not finish within {int(wait)} seconds")}


def _upload_view(u: dict) -> dict:
    """账本里的上传记录 → 给外壳看的样子。reason：rate 限流 / auth 账号 / http 其他；message 可直接显示。"""
    from .transport import upload_reason
    name = _provider(load_config())[1] or L("网盘", "cloud drive")
    code = u.get("code")
    reason = u.get("reason", upload_reason(code)) if not u.get("ok") else None
    retry_at = u.get("retryAt") if reason == "rate" else None
    if u.get("ok"):
        message = L(f"已上传{name}", f"Uploaded to {name}")
    elif reason == "rate":
        when = time.strftime("%H:%M", time.localtime(retry_at / 1000)) if retry_at else None
        later = when and retry_at > now_ms()
        message = L(f"{name}暂时限流（请求太频繁），不是配置问题" + (f"，{when} 后自动重试" if later else "，稍后自动重试"),
                    f"{name} is rate limiting (too many requests); your settings are fine. "
                    + (f"Retrying at {when}" if later else "Retrying shortly"))
    elif reason == "auth":
        message = L(f"{name}拒绝了账号或应用密码（HTTP {code}），请重新填写", f"{name} rejected the account or app password (HTTP {code}); please enter them again")
    else:
        message = L(f"上传{name}失败（HTTP {code}）", f"Upload to {name} failed (HTTP {code})")
    return {"at": iso_local(u.get("at")), "ok": u.get("ok"), "http": code, "format": u.get("format"),
            "bytes": u.get("bytes"), "reason": reason, "retryAt": iso_local(retry_at) if retry_at else None,
            "message": message}


def _provider(cfg: dict) -> tuple:
    from .transport import provider_of
    dav = cfg.get("dav") or {}
    return provider_of(dav.get("base")) if dav else (None, None)


def setup_webdav_from(data: dict, base: str | None, default_path: str) -> dict:
    """非交互设置 WebDAV 网盘（外壳表单用）：data = {"provider"?, "base"?, "user", "password", "path"?}，
    从 stdin 读进来，不经过命令行参数。provider：koofr（默认）/ jianguoyun / custom（base 填 https 地址）。
    base 参数非空时强制用它（只给测试用的本地假 WebDAV）。只返回结果，不回显账号密码。"""
    from .config import ensure_key, save_config
    from .transport import dav_request, provider_of, resolve_base
    url, name = resolve_base(str(data.get("provider") or "koofr"), str(data.get("base") or ""))
    if base:
        url = base
    if not url:
        return {"ok": False, "error": "bad-url", "message": L("WebDAV 地址要以 https:// 开头", "The WebDAV address must start with https://")}
    user = str(data.get("user") or "").strip()
    password = str(data.get("password") or "").strip()
    path = str(data.get("path") or "").strip().lstrip("/") or default_path
    if path.lower().endswith(".bin"):  # Koofr 下载不了 .bin（只回头不回内容），一律换成 .dat
        path = path[:-4] + ".dat"
    if not user or not password:
        return {"ok": False, "error": "missing", "message": L(f"请填写{name}账号和应用密码", f"Enter your {name} account and app password")}
    if ".." in path.split("/") or len(path) > 200:
        return {"ok": False, "error": "bad-path", "message": L("保存位置不合法", "Invalid save location")}
    cfg = load_config()
    trial = {**cfg, "dav": {"base": url, "user": user, "password": password, "path": path}}
    try:
        code = dav_request(trial, "PROPFIND", "")
    except OSError as exc:
        return {"ok": False, "error": "network", "message": L(f"连不上{name}：{type(exc).__name__}", f"Could not reach {name}: {type(exc).__name__}")}
    if code in (401, 403):
        return {"ok": False, "error": "auth", "http": code, "message": L(f"{name}拒绝了这个账号或应用密码", f"{name} rejected this account or app password")}
    if code == 429:
        return {"ok": False, "error": "rate", "http": code, "message": L(f"{name}暂时限制了登录（HTTP 429），过一会儿再试", f"{name} is temporarily limiting sign-ins (HTTP 429); try again in a while")}
    if code >= 400:
        return {"ok": False, "error": "http", "http": code, "message": L(f"连不上{name}（HTTP {code}）", f"Could not reach {name} (HTTP {code})")}
    save_config(trial)
    ensure_key()
    pid, shown = provider_of(url)
    return {"ok": True, "configured": True, "path": path, "provider": pid, "providerName": shown,
            "message": L(f"{shown}已设置", f"{shown} is set up")}
