"""Single-hop CONNECT tunnels. The caller must allow-list destinations and
perform or pass through their end-to-end TLS verification. An HTTPS proxy
also gets a separately verified TLS connection to the proxy itself.
"""

from __future__ import annotations

import asyncio
import base64
import errno
import ipaddress
import re
import socket
import ssl
import unicodedata
from contextlib import suppress
from functools import lru_cache


_TIMEOUT = 12
_HEADER_LIMIT = 16 * 1024
_FIELDS = {"kind", "ip", "port", "username", "password", "tls_name"}
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_LOCAL_SUFFIXES = {
    "alt", "arpa", "corp", "example", "home", "internal", "intranet",
    "invalid", "lan", "local", "localdomain", "localhost", "onion", "test",
}
_STATUS = re.compile(rb"HTTP/1\.[01] ([1-5][0-9]{2})(?: [\t -~\x80-\xff]*)?")
_HEADER = re.compile(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+:[\t -~\x80-\xff]*")


class ProxyError(ValueError):
    """Only a stable code may cross the boundary into logs or UI."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _public_ipv4(value: str) -> bool:
    if type(value) is not str or not 7 <= len(value) <= 15:
        return False
    try:
        ip = ipaddress.IPv4Address(value)
    except ValueError:
        return False
    return (
        str(ip) == value and ip.is_global and not ip.is_multicast
        and not ip.is_reserved and not ip.is_link_local and not ip.is_loopback
        and not value.startswith(("192.0.0.", "192.88.99."))
        and value != "168.63.129.16"  # Azure platform virtual address
    )


def _dns_name(value: str) -> bool:
    # ASCII wire names only, never resolve through the local DNS system.
    if type(value) is not str or not 3 <= len(value) <= 253 or not value.isascii():
        return False
    labels = value.lower().split(".")
    return (
        len(labels) > 1 and all(_LABEL.fullmatch(part) for part in labels)
        and labels[-1] not in _LOCAL_SUFFIXES
        and bool(re.fullmatch(r"[a-z]{2,63}|xn--[a-z0-9-]+", labels[-1]))
    )


def _credential(value: str) -> bool:
    if type(value) is not str or len(value) > 255:
        return False
    if any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") for c in value):
        return False
    return len(value.encode("utf-8")) <= 255


def validate_proxy(config: dict) -> dict:
    """Check a complete configuration and return a normalized, independent copy."""
    if type(config) is not dict or not config.keys() <= _FIELDS:
        raise ProxyError("proxy_fields")
    kind = config.get("kind")
    ip = config.get("ip")
    port = config.get("port")
    user = config.get("username", "")
    password = config.get("password", "")
    tls_name = config.get("tls_name", "")
    if (
        type(kind) is not str or kind not in ("http", "https", "socks5")
        or not _public_ipv4(ip)
        or type(port) is not int or not 1 <= port <= 65535
        or not _credential(user) or not _credential(password)
        or bool(user) != bool(password)
        or (kind != "socks5" and ":" in user)
        or type(tls_name) is not str
        or (tls_name and (kind != "https" or not _dns_name(tls_name)))
    ):
        raise ProxyError("proxy_fields")
    return dict(kind=kind, ip=ip, port=port, username=user, password=password,
                tls_name=tls_name.lower())


@lru_cache(maxsize=1)
def _tls_context() -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.hostname_checks_common_name = False
    ctx.load_default_certs()
    return ctx


async def _http_connect(reader, writer, config, host):
    authority = host.encode("ascii") + b":443"
    request = b"CONNECT " + authority + b" HTTP/1.1\r\nHost: " + authority + b"\r\n"
    if config["username"]:
        auth = (config["username"] + ":" + config["password"]).encode("utf-8")
        request += b"Proxy-Authorization: Basic " + base64.b64encode(auth) + b"\r\n"
    writer.write(request + b"\r\n")
    await writer.drain()
    response = await reader.readuntil(b"\r\n\r\n")
    status, *headers = response[:-4].split(b"\r\n")
    match = _STATUS.fullmatch(status)
    if not match or not all(_HEADER.fullmatch(h) for h in headers):
        raise ProxyError("proxy_protocol")
    code = int(match[1])
    if code == 407:
        raise ProxyError("proxy_auth")
    if not 200 <= code < 300:
        raise ProxyError("proxy_denied")


def _sized(value: str) -> bytes:
    payload = value.encode("utf-8")
    return bytes([len(payload)]) + payload


async def _socks_connect(reader, writer, config, host):
    # Offer exactly one authentication method. No downgrade when credentials exist.
    method = 2 if config["username"] else 0
    writer.write(bytes([5, 1, method]))
    await writer.drain()
    version, selected = await reader.readexactly(2)
    if version != 5:
        raise ProxyError("proxy_protocol")
    if selected != method:
        raise ProxyError("proxy_auth")
    if method == 2:
        writer.write(b"\x01" + _sized(config["username"]) + _sized(config["password"]))
        await writer.drain()
        version, status = await reader.readexactly(2)
        if version != 1:
            raise ProxyError("proxy_protocol")
        if status:
            raise ProxyError("proxy_auth")

    writer.write(b"\x05\x01\x00\x03" + _sized(host) + (443).to_bytes(2, "big"))
    await writer.drain()
    version, status, reserved, addr_type = await reader.readexactly(4)
    if version != 5 or reserved != 0:
        raise ProxyError("proxy_protocol")
    if status:
        raise ProxyError("proxy_denied")
    # Consume the exact BND.ADDR and BND.PORT. They never become a dial target.
    if addr_type == 3:
        size = (await reader.readexactly(1))[0]
    else:
        size = {1: 4, 4: 16}.get(addr_type, 0)
    if not size:
        raise ProxyError("proxy_protocol")
    await reader.readexactly(size + 2)


async def open_tunnel(
    config: dict, host: str, port: int = 443
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Dial only the pinned IPv4 proxy. Never retry, redirect or fall back."""
    config = validate_proxy(config)
    if type(port) is not int or port != 443 or not _dns_name(host):
        raise ProxyError("proxy_target")
    writer = None
    ready = False
    try:
        async with asyncio.timeout(_TIMEOUT):
            options = {}
            if config["kind"] == "https":
                options.update(
                    ssl=_tls_context(),
                    server_hostname=config["tls_name"] or config["ip"],
                    ssl_shutdown_timeout=3,
                )
            reader, writer = await asyncio.open_connection(
                config["ip"], config["port"], family=socket.AF_INET,
                flags=socket.AI_NUMERICHOST, limit=_HEADER_LIMIT, **options,
            )
            negotiate = _socks_connect if config["kind"] == "socks5" else _http_connect
            await negotiate(reader, writer, config, host.lower())
        ready = True
        return reader, writer
    except ProxyError as exc:
        code = exc.code
    except TimeoutError:
        code = "proxy_timeout" if writer is not None else "proxy_dial_timeout"
    except ssl.SSLCertVerificationError:
        code = "proxy_tls"
    except ssl.SSLError as exc:
        code = ("proxy_tls_mismatch" if getattr(exc, "reason", None) in {
            "WRONG_VERSION_NUMBER", "HTTP_REQUEST", "UNKNOWN_PROTOCOL"
        } else "proxy_tls_handshake")
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        code = "proxy_protocol"
    except OSError as exc:
        # No retries, no raw exception text, and no automatic protocol downgrade.
        terminal = exc.errno
        if isinstance(exc, ConnectionRefusedError) or terminal == errno.ECONNREFUSED:
            code = "proxy_refused"
        elif terminal in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN, errno.EHOSTDOWN):
            code = "proxy_route"
        elif isinstance(exc, PermissionError) or terminal in (errno.EACCES, errno.EPERM):
            code = "proxy_policy"
        elif isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)) or terminal in (errno.ECONNRESET, errno.ECONNABORTED, errno.EPIPE):
            code = "proxy_tls_closed" if config["kind"] == "https" and writer is None else "proxy_closed"
        elif terminal in (errno.EMFILE, errno.ENFILE, errno.ENOBUFS, errno.EADDRNOTAVAIL, errno.ENOMEM):
            code = "proxy_resources"
        else:
            code = "proxy_connect"
    except Exception:
        code = "proxy_internal"
    finally:
        if writer is not None and not ready:
            with suppress(Exception):
                writer.transport.abort()
    # Outside the except block so a proxy's response/exception cannot be chained.
    raise ProxyError(code)
