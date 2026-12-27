"""Yundu 3.2. Private CONNECT forwarder. No direct internet path from Studio.

Only the console can open the private control socket. The Google session and
model body stay inside the browser/client TLS stream, never parsed here.
"""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
import os
import re
import secrets
import ssl
import stat
import time
from contextlib import suppress
from pathlib import Path

import httpx
import uvicorn
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from route_lock import Routes, PUBLIC
from proxy_transport import validate_proxy, open_tunnel, ProxyError

SOCKET = "/control/egress.sock"
DATA = Path("/egress-state/primary.enc")
AAD = b"Yundu.Egress.v1"
OPS = {"egress_test", "egress_save", "egress_check", "egress_clear"}
ERRORS = {
    "route_missing", "route_limit", "route_unknown", "route_busy", "route_in_use",
    "proxy_fields",
    "proxy_target",
    "proxy_connect",
    "proxy_dial_timeout",
    "proxy_refused",
    "proxy_route",
    "proxy_policy",
    "proxy_tls_closed",
    "proxy_closed",
    "proxy_resources",
    "proxy_internal",
    "proxy_tls_mismatch",
    "proxy_tls_handshake",
    "proxy_timeout",
    "proxy_tls",
    "proxy_auth",
    "proxy_denied",
    "proxy_protocol",
    "probe_failed",
    "proxy_changed",
    "egress_empty",
    "egress_changed",
    "egress_busy",
    "egress_offline",
}
# Browser, Gemini/AI Studio, Google login and signed-in content. Optional browser
# setup assets and upstream geolocation are also sent through the selected proxy.
SUFFIXES = (
    "google.com",
    "googleapis.com",
    "googleusercontent.com",
    "gstatic.com",
    "ggpht.com",
    "googlevideo.com",
    "googleapis.cn",
    "google.co.uk",
    "googleadservices.com",
    "google.dev",
    "google-analytics.com",
    "recaptcha.net",
    "googlezip.net",
    "googleusercontent.cn",
    "google",
    "youtube.com",
    "ytimg.com",
    "googleblog.com",
    "googletagmanager.com",
    "usercontent.goog",
    "googleweblight.com",
)
EXACT = {
    "api.github.com",
    "github.com",
    "raw.githubusercontent.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "github-releases.githubusercontent.com",
    "ipinfo.io",
    "ipapi.co",
    "ipwho.is",
    "api.ip.sb",
    "api.ipify.org",
    "api64.ipify.org",
}


# Exact account hosts from Google's supported_domains snapshot (2026-12-24).
# Only the broker uses these destinations. They never grant input permissions.
LOGIN_HOSTS = frozenset({"accounts.google.com"} | {
    "accounts.google." + suffix for suffix in """
ad ae al am as at az ba be bf bg bi bj bs bt by ca cat cd cf cg ch ci cl
cm cn co.ao co.bw co.ck co.cr co.id co.il co.in co.jp co.ke co.kr co.ls co.ma co.mz co.nz co.th co.tz co.ug co.uk co.uz co.ve co.vi co.za
co.zm co.zw com.af com.ag com.ar com.au com.bd com.bh com.bn com.bo com.br com.bz com.co com.cu com.cy com.do com.ec com.eg com.et com.fj com.gh com.gi com.gt com.hk
com.jm com.kh com.kw com.lb com.ly com.mm com.mt com.mx com.my com.na com.ng com.ni com.np com.om com.pa com.pe com.pg com.ph com.pk com.pr com.py com.qa com.sa com.sb
com.sg com.sl com.sv com.tj com.tr com.tw com.ua com.uy com.vc com.vn cv cz de dj dk dm dz ee es fi fm fr ga ge
gg gl gm gr gy hn hr ht hu ie im iq is it je jo kg ki kz la li lk lt lu
lv md me mg mk ml mn mu mv mw ne nl no nr nu pl pn ps pt ro rs ru rw sc
se sh si sk sm sn so sr st td tg tl tm tn to tt vu ws
""".split()
})


def permitted(host):
    return (
        len(host) <= 253
        and all(
            re.fullmatch("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", x)
            for x in host.split(".")
        )
        and (
            host in LOGIN_HOSTS or host in EXACT or any(host == s or host.endswith("." + s) for s in SUFFIXES)
        )
    )


async def probe(config):
    """Report the peer observed by a fixed independently TLS-verified site."""
    host = "api.ipify.org"
    writer = None
    try:
        async with asyncio.timeout(20):
            reader, writer = await open_tunnel(config, host)
            ctx = ssl.create_default_context()
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            await writer.start_tls(ctx, server_hostname=host)
            writer.write(
                b"GET / HTTP/1.0\r\nHost: api.ipify.org\r\nAccept: text/plain\r\nConnection: close\r\n\r\n"
            )
            await writer.drain()
            header = await reader.readuntil(b"\r\n\r\n")
            if (
                len(header) > 8192
                or not re.match(rb"HTTP/1\.[01] 200 ", header)
                or b"transfer-encoding:" in header.lower()
            ):
                raise ValueError
            body = bytearray()
            while part := await reader.read(128):
                body.extend(part)
                if len(body) > 64:
                    raise ValueError
            ip = ipaddress.IPv4Address(body.strip().decode("ascii"))
            if not ip.is_global or ip.is_multicast or ip.is_reserved:
                raise ValueError
            return str(ip)
    except ProxyError:
        raise
    except Exception:
        raise ProxyError("probe_failed") from None
    finally:
        if writer:
            writer.close()


class Store:
    def __init__(self, path, master):
        if len(master) != 32:
            raise RuntimeError("Bad network key")
        self.path = path
        self.label = self.host = ""
        self.cipher = AESGCM(hmac.digest(master, AAD, "sha256"))

    def load(self):
        if self.path.is_symlink():
            raise RuntimeError("Unsafe state")
        if not self.path.exists():
            return None, "", secrets.token_hex(16)
        try:
            raw = self.path.read_bytes()
            obj = json.loads(self.cipher.decrypt(raw[:12], raw[12:], AAD))
            self.label, self.host = obj.get("label", ""), obj.get("host", "")
            return (
                validate_proxy(obj["proxy"]) if obj["proxy"] is not None else None,
                obj["expected"],
                obj["revision"],
            )
        except Exception:
            raise RuntimeError(
                "Cannot decrypt egress state. Restore original key and backup."
            ) from None

    def save(self, config, expected, revision, *, label="", host=""):
        raw = json.dumps(
            dict(proxy=config, expected=expected, revision=revision, label=label, host=host)
        ).encode()
        nonce = secrets.token_bytes(12)
        blob = nonce + self.cipher.encrypt(nonce, raw, AAD)
        tmp = self.path.with_name("." + secrets.token_hex(16))
        try:
            with tmp.open("xb") as f:
                os.fchmod(f.fileno(), 0o600)
                f.write(blob)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            self.label, self.host = label, host
        finally:
            tmp.unlink(missing_ok=True)


class Broker:
    def __init__(self, store):
        self.store = store
        self.cfg, self.expected, self.rev = store.load()
        self.state = "failed" if self.cfg else "empty"
        self.checked = 0
        self.exit = ""
        self.lock = asyncio.Lock()
        self.tunnels = set()
        self.last_check = 0.0
        self.model_receipt = None
        self.totals = {"login": 0, "google": 0, "assets": 0}
        self.blocked = 0

    def summary(self):
        cfg = self.cfg or {}
        return dict(
            configured=bool(cfg),
            active=self.state == "ready",
            status=self.state,
            kind=cfg.get("kind", "https"),
            ip=cfg.get("ip", ""),
            port=cfg.get("port", 0),
            tls_name=cfg.get("tls_name", ""),
            has_auth=bool(cfg.get("username")),
            exit_ip=self.exit,
            expected_ip=self.expected,
            checked_at=self.checked,
            revision=self.rev,
            tunnels=dict(self.totals),
            denied=self.blocked,
        )

    def close_all(self):
        self.model_receipt = None
        for t in list(self.tunnels):
            if t is not asyncio.current_task():
                t.cancel()

    async def action(self, op, form, *, expected="", label="", host=""):
        if op not in OPS or type(form) is not dict:
            raise ProxyError("proxy_fields")
        if self.lock.locked():
            raise ProxyError("egress_busy")
        async with self.lock:
            # An explicit, periodic or login check always starts from scratch.
            # Only a successful, scoped model preflight may grant reuse.
            self.model_receipt = None
            params = form.copy()
            if op in ("egress_save", "egress_clear"):
                if params.pop("revision", None) != self.rev:
                    raise ProxyError("egress_changed")
            if op == "egress_clear":
                if set(params) != {"confirm"} or params["confirm"] is not True:
                    raise ProxyError("proxy_fields")
                cfg = None
                observed = ""
            elif op == "egress_check":
                if params:
                    raise ProxyError("proxy_fields")
                if not self.cfg:
                    raise ProxyError("egress_empty")
                try:
                    self.exit = await probe(self.cfg)
                    if self.exit != self.expected:
                        raise ProxyError("proxy_changed")
                except BaseException as exc:
                    self.close_all()
                    self.state = "failed"
                    if not isinstance(exc, ProxyError) or exc.code != "proxy_changed":
                        self.exit = ""
                    raise
                finally:
                    self.checked = int(time.time())
                    self.last_check = time.monotonic()
                self.state = "ready"
                return dict(ok=True, exit_ip=self.exit, checked_at=self.checked)
            else:
                cfg = validate_proxy(params)
                observed = await probe(cfg)
                if expected and not hmac.compare_digest(expected, observed):
                    raise ProxyError("proxy_changed")
                if op == "egress_test":
                    return dict(ok=True, exit_ip=observed, checked_at=int(time.time()))
            rev = secrets.token_hex(16)
            self.store.save(cfg, observed, rev, label=label, host=host)
            self.close_all()
            self.cfg, self.rev, self.exit, self.expected = cfg, rev, observed, observed
            self.state = "ready" if cfg else "empty"
            self.checked = int(time.time()) if cfg else 0
            self.last_check = time.monotonic()
            self.totals = dict.fromkeys(self.totals, 0)
            self.blocked = 0
            return dict(ok=True, exit_ip=observed, checked_at=self.checked)

    async def verify(self):
        if self.cfg:
            with suppress(ProxyError):
                await self.action("egress_check", {})

    async def periodic(self):
        while True:
            await asyncio.sleep(10)
            if self.state == "ready" and time.monotonic() - self.last_check >= 300:
                await self.verify()

    async def handle(self, reader, writer):
        task = asyncio.current_task()
        peer = None
        connected = False
        try:
            if len(self.tunnels) >= 128:
                raise ValueError
            self.tunnels.add(task)
            async with asyncio.timeout(6):
                data = await reader.readuntil(b"\r\n\r\n")
                line = data.split(b"\r\n", 1)[0]
                match = re.fullmatch(
                    rb"CONNECT ([a-zA-Z0-9.-]{1,253}):443 HTTP/1\.[01]", line
                )
                if len(data) > 16384 or not match:
                    raise ValueError
                host = match[1].decode("ascii").lower()
                if not permitted(host) or self.state != "ready":
                    raise ValueError
            rev = self.rev
            remote, peer = await open_tunnel(self.cfg, host)
            if rev != self.rev or self.state != "ready":
                raise ValueError
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            connected = True
            group = (
                "login"
                if host in LOGIN_HOSTS
                else "assets"
                if host in EXACT
                else "google"
            )
            self.totals[group] += 1
            async with asyncio.TaskGroup() as tg:
                pair = {
                    tg.create_task(pump(reader, peer)),
                    tg.create_task(pump(remote, writer)),
                }
                _, pending = await asyncio.wait(
                    pair, return_when=asyncio.FIRST_COMPLETED
                )
                for p in pending:
                    p.cancel()
        except asyncio.IncompleteReadError:
            pass  # Studio may probe the proxy port and close without sending a request.
        except Exception:
            self.model_receipt = None
            if not connected:
                self.blocked += 1
                with suppress(Exception):
                    writer.write(
                        b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"
                    )
        finally:
            self.tunnels.discard(task)
            if peer:
                peer.close()
            writer.close()


async def pump(reader, writer):
    while True:
        async with asyncio.timeout(660):
            data = await reader.read(65536)
            if not data:
                return
            writer.write(data)
            await writer.drain()


def api(broker):
    async def status(_):
        return JSONResponse(broker.summary())

    async def change(req):
        try:
            raw = await req.body()
            if len(raw) > 8192:
                raise ProxyError("proxy_fields")
            return JSONResponse(
                await broker.action(req.path_params["op"], json.loads(raw))
            )
        except ProxyError as exc:
            return JSONResponse({"error": exc.code}, status_code=409)
        except Exception:
            return JSONResponse({"error": "egress_offline"}, status_code=503)

    return Starlette(
        routes=[Route("/status", status), Route("/{op}", change, methods=["POST"])]
    )


class Control:
    """The control plane never listens on a TCP port."""

    def __init__(self, transport=None):
        self.transport = transport

    async def call(self, op="", body=None):
        try:
            async with httpx.AsyncClient(
                base_url="http://egress",
                trust_env=False,
                transport=self.transport
                or httpx.AsyncHTTPTransport(uds=SOCKET, trust_env=False),
                timeout=30 if op else 2,
            ) as client:
                resp = (
                    await client.post("/" + op, json=body)
                    if op
                    else await client.get("/status")
                )
                result = resp.json()
                if resp.status_code != 200:
                    code = result.get("error")
                    raise ProxyError(code if code in ERRORS else "egress_offline")
                if type(result) is not dict:
                    raise ValueError
                if op:
                    names = ("ok","exit_ip","checked_at","route")
                    if op == "route_guard":
                        names += ("cached",)
                    return {k: result[k] for k in names if k in result}
                def safe(item):
                    view = {k:item[k] for k in PUBLIC if k in item}
                    if "tunnels" in view:
                        view["tunnels"] = {k:v for k,v in item["tunnels"].items()
                                           if k in ("login","google","assets") and type(v) is int}
                    return view
                summary = safe(result)
                if "routes" in result:
                    summary["routes"] = [safe(item) for item in result["routes"]]
                return summary
        except ProxyError:
            raise
        except Exception:
            raise ProxyError("egress_offline") from None

    async def snapshot(self):
        try:
            return await self.call()
        except ProxyError:
            return dict(configured=False, active=False, status="offline", revision="")


async def main():
    os.umask(0o077)
    sock = Path(SOCKET)
    if sock.exists() and stat.S_ISSOCK(sock.lstat().st_mode):
        sock.unlink()
    if os.path.lexists(sock):
        raise RuntimeError("Unsafe socket path")
    broker = Routes(DATA, Path("/run/secrets/network").read_bytes(), Broker, Store)
    cfg = uvicorn.Config(
        api(broker),
        uds=SOCKET,
        proxy_headers=False,
        server_header=False,
        access_log=False,
        log_level="critical",
        limit_concurrency=32,
    )
    server = uvicorn.Server(cfg)
    try:
        await broker.start()
        check = asyncio.create_task(broker.periodic())
        try:
            await server.serve()
        finally:
            check.cancel()
            with suppress(asyncio.CancelledError):
                await check
    finally:
        await broker.close()


if __name__ == "__main__":
    asyncio.run(main())
