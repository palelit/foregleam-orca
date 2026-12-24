"""配置（~/.weiming-bridge.json，和 v1 共用）：配对码 token、坚果云 dav、密钥 key。

配对二维码格式和 v1 完全一样。
"""
from __future__ import annotations

import base64
import json
import os
import secrets
import socket
import threading
import urllib.parse

from .util import config_path


def load_config() -> dict:
    try:
        cfg = json.loads(config_path().read_text(encoding="utf-8"))
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(cfg: dict) -> None:
    path = config_path()
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def load_token() -> str:
    cfg = load_config()
    if cfg.get("token"):
        return cfg["token"]
    cfg["token"] = f"{secrets.randbelow(10**6):06d}"
    save_config(cfg)
    return cfg["token"]


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def pairing_payload(cfg: dict) -> str:
    dav = cfg["dav"]
    q = urllib.parse.urlencode({
        "dav": dav["base"], "path": dav["path"], "u": dav["user"], "p": dav["password"], "k": cfg["key"],
    }, quote_via=urllib.parse.quote)
    return "weiming-quota:1?" + q


def lan_ips() -> list[str]:
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))  # 不会真的发包，只用来取本机出口地址
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    # 再按主机名找其他网卡的地址。有些网络下（常见于 macOS）解析本机名要卡几十秒，最多等 1 秒，等不到就只用上面那个
    more: list[str] = []

    def resolve() -> None:
        try:
            more.extend(info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET))
        except OSError:
            pass

    t = threading.Thread(target=resolve, daemon=True)
    t.start()
    t.join(1)
    ips.update(more)
    return sorted(ip for ip in ips if not ip.startswith("127."))


def private_ips() -> list[str]:
    return [ip for ip in lan_ips() if ip.startswith(("192.168.", "10.")) or ip.startswith("172.")]


def ensure_key() -> str:
    """载荷加密密钥（base64url 的 32 字节，坚果云和局域网共用同一把）；没有就生成并存进配置。"""
    cfg = load_config()
    if not cfg.get("key"):
        cfg["key"] = b64url(secrets.token_bytes(32))
        save_config(cfg)
    return cfg["key"]


def lan_payload(token: str, port: int, key: str | None = None) -> str | None:
    """局域网配对二维码。k= 是追加的可选参数（v2 解密密钥），旧版 App 会忽略它。"""
    ips = private_ips()
    if not ips:
        return None
    return f"weiming-quota:1?lan={ips[-1]}:{port}&t={token}" + (f"&k={key}" if key else "")


def show_qr(payload: str, title: str) -> None:
    print(title)
    try:
        import qrcode
        qr = qrcode.QRCode(border=1)
        qr.add_data(payload)
        qr.make(fit=True)
        qr.print_ascii(invert=True)
    except ImportError:
        from .i18n import L
        print(L("（没装 qrcode，pip install qrcode 之后再运行 --qr 就能显示二维码）", "(qrcode is not installed; run pip install qrcode, then --qr shows the code)"))
