"""坚果云 WebDAV 推送和局域网服务。

局域网：
  GET /v1/ping                  （不用配对码）
  GET /v1/quota                 v1 明文额度（旧版 App）
  GET /v2/payload               v2 加密载荷（和坚果云上的文件一样的二进制）
后两个要带 Authorization: Bearer <配对码>。
"""
from __future__ import annotations

import base64
import json
import secrets
import socketserver
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import VERSION
from .legacy_v1 import iso, read_quota

JIANGUOYUN = "https://dav.jianguoyun.com/dav/"
KOOFR = "https://app.koofr.net/dav/Koofr/"
# 内置的 WebDAV 网盘：id → (显示名, 地址)。别的 WebDAV 用 custom，自己填 https 地址。
PROVIDERS = {"koofr": ("Koofr", KOOFR), "jianguoyun": ("坚果云", JIANGUOYUN)}
PROVIDER_EN = {"坚果云": "Jianguoyun (Nutstore)"}  # 英文界面里的显示名


def display_name(name: str) -> str:
    from .i18n import L
    return L(name, PROVIDER_EN.get(name, name))


def provider_of(base: str | None) -> tuple[str, str]:
    """由地址认出是哪家：返回 (id, 显示名)；认不出就是 ("custom", 主机名)。"""
    b = (base or "").rstrip("/") + "/"
    for pid, (name, url) in PROVIDERS.items():
        if b == url:
            return pid, display_name(name)
    host = urllib.parse.urlsplit(base or "").hostname or "WebDAV"
    return "custom", host


def resolve_base(provider: str | None, custom: str | None) -> tuple[str | None, str]:
    """表单里的选择 → (地址, 显示名)。地址为 None 表示自定义地址不合法（必须 https）。"""
    if provider in PROVIDERS:
        name, url = PROVIDERS[provider]
        return url, display_name(name)
    if provider == "custom":
        url = (custom or "").strip()
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            return None, "WebDAV"
        return (url if url.endswith("/") else url + "/"), parts.hostname
    name, url = PROVIDERS["koofr"]
    return url, display_name(name)
# 不用 .bin：Koofr 的 WebDAV 下载 .bin 文件时只回响应头不给内容（2026-12 实测，.dat/.json/无后缀都正常）
DEFAULT_PATH = "weiming/quota.dat"


def parse_retry_after(value: str | None, now: float | None = None) -> float | None:
    """Retry-After 头 → 还要等几秒。支持秒数和 HTTP 日期两种写法；认不出返回 None。"""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    from email.utils import parsedate_to_datetime
    try:
        when = parsedate_to_datetime(value).timestamp()
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    return max(0.0, when - (time.time() if now is None else now))


def dav_request(cfg: dict, method: str, path: str, data: bytes | None = None, info: dict | None = None) -> int:
    """info：传一个 dict 进来，失败时会写入 retryAfter（Retry-After 头原文）。"""
    dav = cfg["dav"]
    url = dav["base"].rstrip("/") + "/" + urllib.parse.quote(path.lstrip("/"))
    req = urllib.request.Request(url, data=data, method=method)
    cred = base64.b64encode(f"{dav['user']}:{dav['password']}".encode()).decode()
    req.add_header("Authorization", "Basic " + cred)
    req.add_header("User-Agent", "WeimingBridge/2")
    if data is not None:
        req.add_header("Content-Type", "application/octet-stream")
    if method == "PROPFIND":
        req.add_header("Depth", "0")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status
    except urllib.error.HTTPError as e:
        if info is not None:
            info["retryAfter"] = e.headers.get("Retry-After") if e.headers else None
        return e.code


def dav_put(cfg: dict, blob: bytes, info: dict | None = None) -> int:
    path = cfg["dav"]["path"]
    code = dav_request(cfg, "PUT", path, blob, info)
    if code in (404, 409) and "/" in path:  # 文件夹还不存在
        dav_request(cfg, "MKCOL", path.rsplit("/", 1)[0] + "/", info=info)
        code = dav_request(cfg, "PUT", path, blob, info)
    return code


def upload_reason(code: int | None) -> str | None:
    """上传结果分类：None 成功；rate 被限流（不是配置问题）；auth 账号或密码不对；http 其他。"""
    if code in (200, 201, 204):
        return None
    if code == 429:
        return "rate"
    if code in (401, 403):
        return "auth"
    return "http"


def make_handler(token: str, v2_blob=None):
    """v2_blob()：返回当前加密载荷（bytes），没有密钥时返回 None。"""

    class Handler(BaseHTTPRequestHandler):
        server_version = "WeimingBridge/2"
        sys_version = ""

        def _send(self, code: int, body: dict) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self._raw(code, raw, "application/json; charset=utf-8")

        def _raw(self, code: int, raw: bytes, kind: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _authorized(self) -> bool:
            auth = self.headers.get("Authorization", "")
            return secrets.compare_digest(auth.encode("utf-8", "replace"), f"Bearer {token}".encode())

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?")[0]
            if path == "/v1/ping":
                self._send(200, {"ok": True, "app": "weiming-bridge", "version": 1, "v2": True, "bridge": VERSION})
                return
            if path not in ("/v1/quota", "/v2/payload"):
                self._send(404, {"error": "not found"})
                return
            if not self._authorized():
                self._send(401, {"error": "配对码不对"})
                return
            if path == "/v1/quota":
                body = read_quota()
                body["servedAt"] = iso(time.time())
                self._send(200, body)
                return
            blob = v2_blob() if v2_blob else None
            if blob is None:
                self._send(503, {"error": "no-key", "message": "还没有加密密钥，先运行 pair 或 --qr 重新配对"})
                return
            self._raw(200, blob, "application/octet-stream")

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            sys.stderr.write("%s  %s\n" % (time.strftime("%H:%M:%S"), format % args))

    return Handler


class LanServer(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self) -> None:
        """自带的实现会用 getfqdn 反查主机名：有些网络下（常见于 macOS）要卡几十秒，额度桥就像启动失败。
        查到的名字这里用不到，跳过。"""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def serve_lan(port: int, token: str, v2_blob=None, host: str = "0.0.0.0") -> ThreadingHTTPServer:
    return LanServer((host, port), make_handler(token, v2_blob))
