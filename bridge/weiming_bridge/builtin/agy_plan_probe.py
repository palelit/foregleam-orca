"""独立小程序：问 Antigravity CLI（agy）当前账号的套餐名，打印一行（如 Google AI Ultra）。

agy 查额度的命令（agy usage）不返回套餐，只把它放在交给自定义状态栏脚本的 JSON 里（plan_tier）。
所以在看不见的终端里开一个临时交互会话，用 --settings 把状态栏指到本文件（只对这个会话有效，
不改用户的设置文件），拿到套餐名就关掉。不发提示词，不消耗额度。
状态栏的 JSON 里还有邮箱、目录等，这里只取套餐名，其他的不保存。

    python -I agy_plan_probe.py --probe <agy> [参数…]   打印套餐名；没拿到时退出码 1
    python -I agy_plan_probe.py --line <文件>            由 agy 调用：从 stdin 的 JSON 取套餐名写进文件

单独一个进程、自己计时收尾：额度桥中途退出也不会留下看不见的 agy。
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

DEADLINE = 25
CREATE_NO_WINDOW = 0x08000000
# 外壳给自己面板里的 agent 设的环境变量：不带进去，免得外壳把这个临时会话当成用户开的
HOST_ENV = ("ORCA_", "HERDR_", "PASEO_")


def line(out_path: str) -> int:
    plan = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace")).get("plan_tier")
    if isinstance(plan, str) and plan.strip():
        tmp = out_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(plan.strip())
        os.replace(tmp, out_path)
    return 0


def child_env() -> dict:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(HOST_ENV)}
    env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    return env


def session_settings(out_path: str) -> str:
    args = [sys.executable, "-I", os.path.abspath(__file__), "--line", out_path]
    command = subprocess.list2cmdline(args) if sys.platform == "win32" else " ".join(shlex.quote(a) for a in args)
    return json.dumps({"statusLine": {"type": "command", "command": command, "enabled": True},
                       "title": {"type": "", "command": ""}})


def start(args: list, cwd: str):
    """在看不见的终端里启动，返回 (进程, 收尾函数)。"""
    if sys.platform == "win32":
        proc = subprocess.Popen(args, cwd=cwd, env=child_env(), creationflags=CREATE_NO_WINDOW)

        def stop():
            if proc.poll() is None:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
        return proc, stop

    import fcntl
    import pty
    import struct
    import termios
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
    env = child_env()
    env.setdefault("TERM", "xterm-256color")
    proc = subprocess.Popen(args, cwd=cwd, env=env, stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
    os.close(slave)

    def drain():  # 画面输出要一直读掉，不然 agy 会卡住
        try:
            while os.read(master, 65536):
                pass
        except OSError:
            pass
    threading.Thread(target=drain, daemon=True).start()

    def stop():
        for sig, wait in ((signal.SIGTERM, 3), (signal.SIGKILL, 3)):
            try:
                os.killpg(proc.pid, sig)
            except OSError:
                break
            try:
                proc.wait(timeout=wait)
            except subprocess.TimeoutExpired:
                pass
    return proc, stop


def probe(agy: list, deadline: float = DEADLINE) -> str:
    work = tempfile.mkdtemp(prefix="weiming-agy-")
    try:
        out_path = os.path.join(work, "plan.txt")
        proc, stop = start([*agy, "--no-server", "--settings", session_settings(out_path),
                            "--log-file", os.path.join(work, "agy.log")], tempfile.gettempdir())
        plan, end = "", time.time() + deadline
        try:
            while time.time() < end and not plan:
                ended = proc.poll() is not None
                if os.path.exists(out_path):
                    with open(out_path, encoding="utf-8") as fh:
                        plan = fh.read().strip()
                elif ended:  # 没登录、版本太旧不认识参数等
                    break
                else:
                    time.sleep(0.3)
        finally:
            stop()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        return plan
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main(argv: list) -> int:
    if len(argv) == 2 and argv[0] == "--line":
        return line(argv[1])
    if len(argv) >= 2 and argv[0] == "--probe":
        plan = probe(argv[1:])
        if plan:
            sys.stdout.buffer.write(plan.encode("utf-8") + b"\n")
        return 0 if plan else 1
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
