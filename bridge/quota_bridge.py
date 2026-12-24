#!/usr/bin/env python3
"""微明 · AI 额度桥 v2

从插件收集 AI 编程工具的 token 用量和额度，去重、估价、汇总后加密，交给手机上的微明。
内置插件：claude-code、codex、antigravity、herdr-history（用量），orca、herdr-usage（额度），agy-plan（Gemini 套餐名）。
第三方插件放在 ~/.weiming/plugins/<id>/，也可以把行追加到 ~/.weiming/inbox/*.jsonl。协议见 PROTOCOL.md。

两种传输方式，可以同时开：
1. 坚果云（推荐）：加密后上传到你自己的坚果云，手机下载解密。
       python quota_bridge.py --setup-webdav   # 第一次：填坚果云账号和应用密码，显示配对二维码
       python quota_bridge.py                  # 之后每次启动（前台）
2. 同一 Wi-Fi：手机直接从电脑读。
       GET /v2/payload（v2 加密载荷）、GET /v1/quota（旧版 App），头部 Authorization: Bearer <配对码>

    python quota_bridge.py --qr       # 再显示一次配对二维码
    python quota_bridge.py --once     # 只打印一次 v1 额度读数
    python quota_bridge.py --no-lan   # 只上传坚果云，不开局域网服务

外壳插件用的子命令（加 --json 输出机器可读 JSON）：
    start | stop | status | pair [--svg] | watchdog | sync | webdav-setup（账号密码从 stdin 或 --input-file 读 JSON）
    pair --json [--svg] [--matrix]   # 二维码内容；--matrix 给出点阵
    dirs [--tool 工具 --add 目录 | --remove 目录]   # 手动添加的数据目录（一个账号一个配置目录时用）
    accounts [--tool 工具 --account 编号 --name 名字 | --forget]   # 同一工具多个账号的额度：列出、起名、删除
    lang [--set auto|zh|en]   # 界面语言（auto：外壳给的 WEIMING_HOST_LANG，再看系统语言）
其他：
    payload [--out 文件]   # 跑一遍插件，打印 / 保存 v2 明文载荷
    serve                  # 前台运行（start 在后台运行的就是它）

上传前用 AES-256-GCM 加密，密钥只在配对二维码里，坚果云上看到的是一串乱码。
配置（配对码、坚果云账号、密钥）保存在 ~/.weiming-bridge.json，账本和插件在 ~/.weiming/。
需要：pip install cryptography qrcode
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I 时也能找到 weiming_bridge

from weiming_bridge import VERSION, service  # noqa: E402
from weiming_bridge.i18n import L, set_lang  # noqa: E402
from weiming_bridge.i18n import info as lang_info  # noqa: E402
from weiming_bridge.builtin.orca import readings_path as orca_readings_path  # noqa: E402
from weiming_bridge.config import (b64url, ensure_key, lan_ips, lan_payload, load_config, load_token,  # noqa: E402
                                   pairing_payload, save_config, show_qr)
from weiming_bridge.legacy_v1 import read_quota  # noqa: E402
from weiming_bridge.transport import DEFAULT_PATH, dav_request, resolve_base  # noqa: E402
from weiming_bridge.util import weiming_home  # noqa: E402

ENTRY = Path(__file__).resolve()
COMMANDS = ("serve", "start", "stop", "status", "pair", "watchdog", "payload", "sync", "webdav-setup", "dirs", "accounts", "lang")


def emit(obj: dict, as_json: bool, text: str | None = None) -> None:
    if as_json:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False, indent=1) + "\n")
    else:
        print(text if text is not None else obj.get("message", ""))


def setup_webdav(args) -> None:
    try:
        import cryptography  # noqa: F401
    except ImportError:
        sys.exit(L("需要先安装：pip install cryptography qrcode", "Install first: pip install cryptography qrcode"))
    cfg = load_config()
    choice = input(L("用哪个网盘？1 Koofr（默认）  2 坚果云  3 其他 WebDAV：",
                     "Which drive? 1 Koofr (default)  2 Jianguoyun (Nutstore)  3 Other WebDAV: ")).strip()
    provider = {"2": "jianguoyun", "3": "custom"}.get(choice, "koofr")
    custom = input(L("WebDAV 地址（https://…）：", "WebDAV address (https://…): ")).strip() if provider == "custom" else ""
    base, name = resolve_base(provider, custom)
    if not base:
        sys.exit(L("WebDAV 地址要以 https:// 开头。", "The WebDAV address must start with https://."))
    if provider == "jianguoyun":
        print(L("坚果云设置：网页版坚果云 > 右上角账户信息 > 安全选项 > 第三方应用管理 > 添加应用，生成一个应用密码。",
                "Jianguoyun: web app > account info (top right) > Security > Third-party apps > Add app, to create an app password."))
    elif provider == "koofr":
        print(L("Koofr 设置：app.koofr.net > 右上角头像 > Preferences > Password > App passwords，填个名字点 Generate。",
                "Koofr: app.koofr.net > avatar (top right) > Preferences > Password > App passwords, enter a name and click Generate."))
    user = input(L(f"{name}账号（邮箱{'或手机号' if provider == 'jianguoyun' else ''}）：", f"{name} account (email): ")).strip()
    password = getpass.getpass(L("应用密码（输入时不显示）：", "App password (hidden while typing): ")).strip()
    path = input(L(f"保存位置（直接回车用 {DEFAULT_PATH}）：", f"Save location (Enter for {DEFAULT_PATH}): ")).strip() or DEFAULT_PATH
    if path.lower().endswith(".bin"):  # Koofr 下载不了 .bin
        path = path[:-4] + ".dat"
    cfg["dav"] = {"base": base, "user": user, "password": password, "path": path}
    cfg.setdefault("key", b64url(secrets.token_bytes(32)))
    code = dav_request(cfg, "PROPFIND", "")
    if code in (401, 403):
        sys.exit(L(f"{name}拒绝了这个账号或应用密码，请检查后重试。", f"{name} rejected this account or app password. Check them and try again."))
    if code >= 400:
        sys.exit(L(f"连不上{name}（HTTP {code}），稍后再试。", f"Could not reach {name} (HTTP {code}). Try again later."))
    save_config(cfg)
    print(L("正在读取用量（第一次可能要一两分钟）…", "Reading usage (the first time can take a minute or two)…"))
    svc = service.Service(cfg, port=args.port, interval=args.interval, lan=False, dav_format=args.dav_format)
    svc.engine.run_all()
    ok = svc.push_once(force=True)
    print(L("已上传一次读数。", "Uploaded once.") if ok else
          L("配置已保存，但第一次上传没成功，启动后会自动重试。", "Settings saved, but the first upload failed; it retries after start."))
    show_qr(pairing_payload(cfg), L("\n用微明扫这个二维码：设置 > 扩展模块 > AI 额度 > 从电脑同步 > 扫码配对",
                                    "\nScan this code in Foregleam: Settings > Extensions > AI Quota > Sync from Computer > Scan to pair"))
    print(L(f"二维码里有{name}应用密码和解密密钥，不要截图发给别人。不想用了就在{name}删掉这个应用密码。",
            f"The code contains your {name} app password and the decryption key; don't share screenshots of it. "
            f"To revoke access, delete this app password in {name}."))


def show_pairing(args, token: str) -> None:
    cfg = load_config()
    if cfg.get("dav"):
        show_qr(pairing_payload(cfg), L("网盘配对二维码：", "Cloud drive pairing code:"))
    lan = lan_payload(token, args.port, ensure_key())
    if lan:
        show_qr(lan, L("同一 Wi-Fi 配对二维码：", "Same Wi-Fi pairing code:"))


def run_foreground(args, token: str, banner: bool) -> None:
    home = weiming_home()
    if service.running_info(home):
        info = service.running_info(home)
        sys.exit(L(f"额度桥已经在后台运行（pid {info['pid']}）。要前台运行请先 stop。",
                   f"The bridge is already running in the background (pid {info['pid']}). Run stop first to run it in the foreground."))
    cfg = load_config()
    svc = service.Service(cfg, home, port=args.port, interval=args.interval, lan=not args.no_lan,
                          dav_format=args.dav_format)
    if banner:
        print(L(f"微明 AI 额度桥 {VERSION} 已启动", f"Foregleam quota bridge {VERSION} started"))
        print(L("  插件：", "  Plugins: ") + (", ".join(p.id for p in svc.engine.plugins()) or L("无", "none")))
        print(L("  额度也读 Orca：", "  Also reads Orca quotas: ") + str(orca_readings_path()))
        if cfg.get("dav"):
            print(L(f"  网盘：每 {args.interval} 秒检查一次，有变化才上传（{args.dav_format}），到 {cfg['dav']['path']}",
                    f"  Cloud drive: checks every {args.interval} s, uploads only on change ({args.dav_format}) to {cfg['dav']['path']}"))
        else:
            print(L("  网盘：未设置（运行 --setup-webdav 设置）", "  Cloud drive: not set up (run --setup-webdav)"))
        if not args.no_lan:
            for ip in lan_ips() or [L("<本机局域网地址>", "<this computer's LAN address>")]:
                print(L(f"  局域网地址：{ip}:{args.port}", f"  LAN address: {ip}:{args.port}"))
            print(L(f"  局域网配对码：{token}", f"  LAN pairing code: {token}"))
        print(L("运行 --qr 可以显示配对二维码。按 Ctrl+C 退出。", "Run --qr to show the pairing code. Press Ctrl+C to quit."))
    svc.run_forever(token)


def serve_args(args) -> list:
    out = ["--port", str(args.port), "--interval", str(args.interval), "--dav-format", args.dav_format]
    if args.no_lan:
        out.append("--no-lan")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=L("微明 AI 额度桥", "Foregleam quota bridge"))
    ap.add_argument("command", nargs="?", choices=COMMANDS, help=L("子命令（不写就是前台运行）", "subcommand (none: run in the foreground)"))
    ap.add_argument("--port", type=int, default=4188)
    ap.add_argument("--once", action="store_true", help=L("只打印一次 v1 额度读数", "print the v1 quota readings once"))
    ap.add_argument("--setup-webdav", action="store_true", help=L("设置网盘并显示配对二维码", "set up the cloud drive and show the pairing code"))
    ap.add_argument("--qr", action="store_true", help=L("再显示一次配对二维码", "show the pairing code again"))
    ap.add_argument("--no-lan", action="store_true", help=L("不开局域网服务", "no LAN service"))
    ap.add_argument("--interval", type=int, default=120, help=L("检查是否要上传的间隔秒数（只有变化才上传）", "seconds between upload checks (uploads only on change)"))
    ap.add_argument("--dav-format", choices=("v2", "v1"), default="v2", help=L("网盘上传的格式（v1 给旧版 App）", "upload format (v1 for the old app)"))
    ap.add_argument("--json", action="store_true", help=L("外壳命令输出 JSON", "JSON output for host commands"))
    ap.add_argument("--out", help=L("payload：把明文载荷写到这个文件", "payload: write the plain payload to this file"))
    ap.add_argument("--svg", action="store_true", help=L("pair --json：同时给出二维码 SVG", "pair --json: include QR SVGs"))
    ap.add_argument("--matrix", action="store_true", help=L("pair --json：同时给出二维码点阵（每行一个 0/1 字符串）", "pair --json: include QR matrices (one 0/1 string per row)"))
    ap.add_argument("--input-file", help=L("webdav-setup：从这个 JSON 文件读账号密码（读完立刻删除），给没法写 stdin 的外壳用", "webdav-setup: read credentials from this JSON file (deleted right after), for hosts that cannot write stdin"))
    ap.add_argument("--wait", type=float, default=90, help=L("sync：等上传结果的秒数（0 = 不等）", "sync: seconds to wait for the upload (0 = don't wait)"))
    ap.add_argument("--upgrade", action="store_true", help=L("start：在跑的额度桥比这份代码旧就换成这份", "start: replace a running bridge that is older than this copy"))
    ap.add_argument("--tool", help=L("dirs、accounts：工具 id，如 claude-code", "dirs, accounts: tool id, such as claude-code"))
    ap.add_argument("--account", type=int, metavar="N", help=L("accounts：账号编号（1 是主账号）", "accounts: account number (1 is the main account)"))
    ap.add_argument("--name", help=L("accounts：给账号起名，会显示在手机上；留空恢复默认", "accounts: name the account, shown on your phone; empty restores the default"))
    ap.add_argument("--forget", action="store_true", help=L("accounts：删除这个账号的额度和名字", "accounts: remove this account's quotas and name"))
    ap.add_argument("--add", metavar="DIR", help=L("dirs：添加一个数据目录", "dirs: add a data folder"))
    ap.add_argument("--set", choices=("auto", "zh", "en"), help=L("lang：设置界面语言", "lang: set the interface language"))
    ap.add_argument("--remove", metavar="DIR", help=L("dirs：移除一个手动添加的目录", "dirs: remove an added folder"))
    args = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):  # Windows 控制台可能是 GBK
        try:
            stream.reconfigure(errors="replace")
        except AttributeError:
            pass
    if args.json:
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except AttributeError:
            pass

    if args.once:
        print(json.dumps(read_quota(), ensure_ascii=False, indent=2))
        return
    if args.setup_webdav:
        setup_webdav(args)
        return

    home = weiming_home()
    cmd = args.command
    if cmd == "start":
        result = service.start(home, ENTRY, serve_args(args), not args.no_lan, args.port, upgrade=args.upgrade)
        emit(result, args.json)
        sys.exit(0 if result["ok"] else 1)
    if cmd == "stop":
        result = service.stop(home)
        emit(result, args.json)
        sys.exit(0 if result["ok"] else 1)
    if cmd == "watchdog":
        if service.running_info(home):
            emit({"ok": True, "started": False, "running": True, "message": L("在运行，什么都不做", "Running; nothing to do")}, args.json)
            return
        result = service.start(home, ENTRY, serve_args(args), not args.no_lan, args.port)
        result["watchdog"] = True
        emit(result, args.json)
        sys.exit(0 if result["ok"] else 1)
    if cmd == "sync":
        result = service.request_sync(home, args.wait)
        emit(result, args.json)
        sys.exit(0 if result["ok"] else 1)
    if cmd == "webdav-setup":  # 账号和应用密码从 stdin 的 JSON 读，不放在命令行参数里
        try:
            if args.input_file:  # Herdr 桌面 App 的 exec 写不了 stdin：经临时文件传，读完马上删
                try:
                    raw = Path(args.input_file).read_bytes()
                finally:
                    try:
                        os.remove(args.input_file)
                    except OSError:
                        pass
            else:
                raw = sys.stdin.buffer.read()
            data = json.loads(raw.decode("utf-8") or "{}")
        except (OSError, ValueError):
            data = {}
        base = os.environ.get("WEIMING_DAV_BASE")  # 只给测试用（本地假 WebDAV）；平时按表单里的 provider
        result = service.setup_webdav_from(data if isinstance(data, dict) else {}, base, DEFAULT_PATH)
        emit(result, args.json)
        sys.exit(0 if result["ok"] else 1)
    if cmd == "dirs":
        from weiming_bridge.builtin import dirs
        if args.add or args.remove:
            result = dirs.add(args.tool, args.add) if args.add else dirs.remove(args.tool, args.remove)
        else:
            result = {"ok": True, "dirs": dirs.listing(), "tools": dirs.tools()}
            result["message"] = L(f"手动添加了 {len(result['dirs'])} 个目录", f"{len(result['dirs'])} added folders")
        if args.json:
            emit(result, True)
        else:
            print(result["message"])
            for d in result.get("dirs", []):
                print(f"  {d['name']}: {d['path']}" + ("" if d["exists"] else L("（目录不在了）", " (folder is gone)")))
        sys.exit(0 if result["ok"] else 1)
    if cmd == "accounts":
        from weiming_bridge import accounts
        from weiming_bridge.ledger import Ledger
        ledger = Ledger(home / "ledger.sqlite")
        try:
            if args.forget:
                result = accounts.forget(ledger, args.tool, args.account)
            elif args.name is not None:
                result = accounts.rename(ledger, args.tool, args.account, args.name)
            else:
                result = {"ok": True, "accounts": accounts.listing(ledger)}
                result["message"] = L(f"{len(result['accounts'])} 个账号", f"{len(result['accounts'])} accounts")
        finally:
            ledger.close()
        if args.json:
            emit(result, True)
        else:
            print(result["message"])
            for a in result.get("accounts", []):
                print(f"  {a['tool']} {a['account']}: {a['shownName']}" + L(f"，{a['quotas']} 项额度", f", {a['quotas']} quotas"))
        sys.exit(0 if result["ok"] else 1)
    if cmd == "lang":
        result = set_lang(args.set) if args.set else {"ok": True, **lang_info()}
        result.setdefault("message", f"{result.get('setting')} → {result.get('effective')}")
        emit(result, args.json)
        sys.exit(0 if result["ok"] else 1)
    if cmd == "status":
        result = service.status(home)
        if args.json:
            emit(result, True)
        else:
            run_text = L(f"运行中，pid {result['pid']}", f"running, pid {result['pid']}") if result["running"] else L("没有运行", "not running")
            print(L(f"额度桥 {VERSION}：", f"Bridge {VERSION}: ") + run_text)
            web = result["webdav"]
            up = web["lastUpload"]
            print(L("  网盘：", "  Cloud drive: ") + (L("已设置", "set up") if web["configured"] else L("未设置", "not set up"))
                  + (L(f"，上次上传 {up['at']}（{'成功' if up['ok'] else '失败 HTTP ' + str(up['http'])}）",
                       f", last upload {up['at']} ({'ok' if up['ok'] else 'failed HTTP ' + str(up['http'])})") if up else ""))
            print(L("  局域网：", "  LAN: ") + (L(f"监听端口 {result['lan']['port']}", f"listening on port {result['lan']['port']}")
                                              if result["lan"]["listening"] else L("未监听", "not listening")))
            for p in result["plugins"]:
                state = "—" if p["ok"] is None else (L("正常", "ok") if p["ok"] else L("失败", "failed"))
                print(f"  {p['id']}: {state}, {p['lastRun'] or L('未运行', 'not run')}, {p['message'] or ''}")
        return
    token = load_token()
    if cmd == "pair" or args.qr:
        if args.json:
            ensure_key()
            emit(service.pair_info(load_config(), token, args.port, svg=args.svg, matrix=args.matrix), True)
        else:
            show_pairing(args, token)
        return
    if cmd == "payload":
        svc = service.Service(load_config(), home, lan=False)
        svc.engine.run_all()
        body = svc.payload(max_age=0)
        text = json.dumps(body, ensure_ascii=False, indent=1)
        if args.out:
            Path(args.out).write_text(text + "\n", encoding="utf-8")
            print(L(f"已写入 {args.out}", f"Wrote {args.out}"), file=sys.stderr)
        else:
            sys.stdout.buffer.write((text + "\n").encode("utf-8"))
        return
    run_foreground(args, token, banner=(cmd != "serve"))


if __name__ == "__main__":
    main()
