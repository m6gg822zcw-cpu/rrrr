"""Read-only connectivity canaries for operator-approved network paths.

Only the offline operator CLI enrolls endpoints. No URL, headers, chat data
or user session can be supplied by a browser. The canary is independent of
the authentication and chat clients and cannot alter their network routing.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

CANARY = "https://www.cloudflare.com/cdn-cgi/trace"
INTERVAL = 300
DEDUP = 10
MAX_PROFILES = 16
_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,23}")
_ALIAS = re.compile(r"[A-Za-z0-9\u3400-\u9fff_ .·()-]{1,32}")
_EARLY = "该线路未登记或未启用"
_BAD = "线路参数不正确"
_URL_ERROR = "请使用带明确端口的公网 IP，认证信息仅限 HTTPS 代理"
_UNREADABLE = "诊断凭据无法读取，请联系管理员"
_UNREACHABLE = "无法建立安全连接"
_UNSUPPORTED = "当前环境未安装所需的代理依赖"
_INVALID = "诊断站点未返回有效结果"
_TIMEOUT = "诊断请求超时"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS lines(
 id TEXT PRIMARY KEY, kind TEXT NOT NULL,
 blob BLOB NOT NULL, name TEXT, rev BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS checks(
 id TEXT NOT NULL REFERENCES lines(id) ON DELETE CASCADE,
 t INTEGER NOT NULL, ms INTEGER, ip TEXT NOT NULL,
 region TEXT NOT NULL, error TEXT NOT NULL, PRIMARY KEY(id,t)
);
"""


def _valid_id(code):
    if not isinstance(code, str) or not _ID.fullmatch(code):
        raise ValueError(_BAD)
    return code


def _public(value):
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    return (
        ip.is_global
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
        and not ip.is_loopback
        and not ip.is_link_local
        and "%" not in value
        and getattr(ip, "ipv4_mapped", None) is None
        and getattr(ip, "sixtofour", None) is None
        and getattr(ip, "teredo", None) is None
    )


def _kind(url: str) -> str:
    # One canonical public IP literal and explicit port. No name lookup on
    # caller-controlled hostnames or redirects, even after a valid first hop.
    try:
        if not isinstance(url, str) or not 0 < len(url) <= 2048 or not url.isascii():
            raise ValueError
        if re.search(r"[\x00-\x20\x7F?#\\]|%(?![0-9a-fA-F]{2})", url):
            raise ValueError
        u = urlsplit(url)
        if (
            u.scheme not in ("http", "https", "socks5")
            or not u.port
            or not u.hostname
            or not _public(u.hostname)
            or u.path not in ("", "/")
            or u.netloc.count("@") > 1
        ):
            raise ValueError
        if "@" in u.netloc:
            if not u.username or not u.password or u.scheme != "https":
                raise ValueError
        # Verify that the actual HTTP client and the validator interpret
        # the authority identically, including bracketed IPv6 addresses.
        parsed = httpx.URL(url)
        default = {"http": 80, "https": 443}.get(u.scheme)
        if (
            u.scheme != parsed.scheme
            or u.hostname != parsed.host
            or u.port != (parsed.port or default)
        ):
            raise ValueError
        return u.scheme.upper()
    except (TypeError, ValueError, UnicodeError, httpx.InvalidURL):
        raise ValueError(_URL_ERROR) from None


def _trace(blob):
    if not blob or len(blob) > 8192:
        raise ValueError(_INVALID)
    try:
        rows = {}
        for field in blob.decode("ascii").splitlines():
            k, sep, v = field.partition("=")
            if not sep or not k or k in rows:
                raise ValueError
            rows[k] = v
        if not _public(rows.get("ip", "")):
            raise ValueError
        region = rows.get("loc") or ""
        if not re.fullmatch("[A-Z]{2}", region):
            region = ""
        return str(ipaddress.ip_address(rows["ip"])), region
    except (ValueError, UnicodeError):
        raise ValueError(_INVALID) from None


async def _check(proxy):
    # No cookies or environmental proxies, including for 'direct'. Never
    # reuse a transport across paths; never retry using a different line.
    start = time.perf_counter()
    try:
        async with (
            asyncio.timeout(8),
            httpx.AsyncClient(
                proxy=proxy,
                timeout=httpx.Timeout(5, connect=4),
                trust_env=False,
                follow_redirects=False,
                verify=True,
                headers={"Accept-Encoding": "identity"},
            ) as client,
        ):
            async with client.stream("GET", CANARY) as res:
                if (
                    res.status_code != 200
                    or res.headers.get("content-encoding", "identity").lower()
                    != "identity"
                ):
                    return None, "", "", _INVALID
                body = bytearray()
                async for chunk in res.aiter_bytes():
                    if len(chunk) + len(body) > 8192:
                        return None, "", "", _INVALID
                    body.extend(chunk)
                ip, region = _trace(bytes(body))
        return max(1, round((time.perf_counter() - start) * 1000)), ip, region, ""
    except (TimeoutError, httpx.TimeoutException):
        return None, "", "", _TIMEOUT
    except ImportError:
        return None, "", "", _UNSUPPORTED
    except (ValueError, UnicodeError):
        return None, "", "", _INVALID
    except Exception:
        # Library exceptions may carry embedded proxy credentials.
        return None, "", "", _UNREACHABLE


class NetChecks:
    def __init__(self, directory: Path, secret: bytes):
        if not isinstance(secret, bytes) or len(secret) != 32:
            raise ValueError("网络诊断需要独立的 32 字节密钥")
        self._aead = AESGCM(secret)
        directory.mkdir(mode=0o700, exist_ok=True, parents=True)
        self._db = directory / "network.sqlite3"
        self._db.touch(mode=0o600, exist_ok=True)
        self._busy = set()
        self._gate = asyncio.Semaphore(2)
        with self._connection() as db:
            db.executescript(_SCHEMA)
            db.execute(
                "INSERT OR IGNORE INTO lines VALUES(?,?,?,?,?)",
                ("direct", "DIRECT", b"", "服务器直连", os.urandom(16)),
            )

    @contextmanager
    def _connection(self):
        db = sqlite3.connect(self._db, timeout=2)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                yield db
        finally:
            db.close()

    def _enroll(self, code, url):
        # Only network_setup.py calls this administrative function. The
        # public edit() accepts identifiers and labels, never endpoints.
        _valid_id(code)
        if code.lower() == "direct":
            raise ValueError(_BAD)
        kind = _kind(url)
        nonce = os.urandom(12)
        blob = nonce + self._aead.encrypt(
            nonce, url.encode("ascii"), code.encode("ascii")
        )
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT COUNT(*) FROM lines").fetchone()[0] > MAX_PROFILES:
                raise ValueError("已达到线路上限")
            if db.execute(
                "SELECT 1 FROM lines WHERE id = ? COLLATE NOCASE", (code,)
            ).fetchone():
                raise ValueError("线路编号已存在，未覆盖")
            db.execute(
                "INSERT INTO lines VALUES(?,?,?,?,?)",
                (code, kind, blob, None, os.urandom(16)),
            )

    def _remove(self, code):
        _valid_id(code)
        with self._connection() as db:
            if (
                code == "direct"
                or db.execute("DELETE FROM lines WHERE id=?", (code,)).rowcount != 1
            ):
                raise ValueError("没有可移除的登记线路")

    def edit(self, obj):
        if not isinstance(obj, dict):
            raise ValueError(_BAD)
        code = _valid_id(obj.get("id"))
        op = obj.get("op")
        if code == "direct" or op not in ("add", "rename", "delete"):
            raise ValueError(_BAD)
        if op == "delete":
            if set(obj) != {"op", "id"}:
                raise ValueError(_BAD)
            with self._connection() as db:
                if (
                    db.execute(
                        "UPDATE lines SET name=NULL, rev=? WHERE id=? AND name IS NOT NULL",
                        (os.urandom(16), code),
                    ).rowcount
                    != 1
                ):
                    raise ValueError(_EARLY)
                db.execute("DELETE FROM checks WHERE id=?", (code,))
        else:
            name = obj.get("name")
            if (
                set(obj) != {"op", "id", "name"}
                or not isinstance(name, str)
                or not _ALIAS.fullmatch(name.strip())
            ):
                raise ValueError(_BAD)
            query = (
                "UPDATE lines SET name=? WHERE id=? AND name IS NULL"
                if op == "add"
                else "UPDATE lines SET name=? WHERE id=? AND name IS NOT NULL"
            )
            with self._connection() as db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute(
                    "SELECT 1 FROM lines WHERE name=? COLLATE NOCASE AND id<>?",
                    (name.strip(), code),
                ).fetchone():
                    raise ValueError("请换一个线路名称")
                if db.execute(query, (name.strip(), code)).rowcount != 1:
                    raise ValueError(_BAD)
        return self.snapshot()

    def due(self):
        now = int(time.time())
        with self._connection() as db:
            rows = db.execute("""SELECT l.id, MAX(c.t) AS last FROM lines l
               LEFT JOIN checks c ON c.id=l.id WHERE name IS NOT NULL
               GROUP BY l.id ORDER BY last ASC,l.id ASC""").fetchall()
        return [
            r["id"]
            for r in rows
            if r["id"] not in self._busy
            and (r["last"] is None or not 0 <= now - r["last"] < INTERVAL)
        ]

    def _view(self, db, row, now):
        key = row["id"]
        result = {
            "id": key,
            "name": row["name"],
            "kind": row["kind"],
            "ok": None,
            "ms": None,
            "ip": "",
            "region": "",
            "at": None,
            "error": "",
            "history": [],
            "busy": key in self._busy,
        }
        # Group by elapsed-hour windows ending NOW, not by local clock time.
        data = db.execute(
            """SELECT * FROM checks WHERE id=? AND t>? AND t<=?
                             ORDER BY t DESC""",
            (key, now - 86400, now),
        ).fetchall()
        if not data:
            return result
        last = data[0]
        result.update(
            at=last["t"],
            ok=not last["error"],
            ms=last["ms"],
            ip=last["ip"],
            region=last["region"],
            error=last["error"],
        )
        if now - last["t"] > INTERVAL * 2:
            result.update(ok=None, ms=None, ip="", region="", error="监测结果已过期")
        hours = {}
        for check in data:
            h = (now - check["t"]) // 3600
            bucket = hours.setdefault(h, [check["t"], [], True])
            if check["error"]:
                bucket[2] = False
            else:
                bucket[1].append(check["ms"])
        result["history"] = [
            {
                "at": when,
                "ms": round(sum(points) / len(points)) if points else None,
                "ok": ok,
            }
            for when, points, ok in reversed(list(hours.values()))
        ]
        return result

    def snapshot(self):
        now = int(time.time())
        with self._connection() as db:
            db.execute("BEGIN")
            rows = db.execute(
                "SELECT id,name,kind FROM lines ORDER BY id<>'direct',id"
            ).fetchall()
            choices = [
                {"id": r["id"], "kind": r["kind"]} for r in rows if r["name"] is None
            ]
            profiles = [self._view(db, r, now) for r in rows if r["name"] is not None]
        return {"profiles": profiles, "choices": choices, "interval": INTERVAL}

    async def probe(self, code):
        _valid_id(code)
        if code in self._busy:
            raise ValueError("该线路正在检测，请稍后刷新")
        self._busy.add(code)
        try:
            async with self._gate:
                with self._connection() as db:
                    line = db.execute(
                        "SELECT * FROM lines WHERE id=? AND name IS NOT NULL", (code,)
                    ).fetchone()
                    if not line:
                        raise ValueError(_EARLY)
                    now = int(time.time())
                    cached = self._view(db, line, now)
                    if cached["at"] and 0 <= now - cached["at"] < DEDUP:
                        cached["busy"] = False
                        return cached
                try:
                    proxy = None
                    if code != "direct":
                        data = line["blob"]
                        proxy = self._aead.decrypt(
                            data[:12], data[12:], code.encode("ascii")
                        ).decode("ascii")
                        if _kind(proxy) != line["kind"]:
                            raise ValueError
                except (InvalidTag, ValueError, UnicodeError, TypeError, OverflowError):
                    ms, ip, region, error = None, "", "", _UNREADABLE
                else:
                    ms, ip, region, error = await _check(proxy)
                stamp = int(time.time())
                with self._connection() as db:
                    db.execute("BEGIN IMMEDIATE")
                    fresh = db.execute(
                        "SELECT id,kind,name FROM lines WHERE id=? AND rev=? AND name IS NOT NULL",
                        (code, line["rev"]),
                    ).fetchone()
                    if fresh is None:
                        raise ValueError(_EARLY)
                    db.execute(
                        "DELETE FROM checks WHERE t<=? OR t>?", (stamp - 86400, stamp)
                    )
                    db.execute(
                        "INSERT OR REPLACE INTO checks VALUES(?,?,?,?,?,?)",
                        (code, stamp, ms, ip, region, error),
                    )
                    result = self._view(db, fresh, stamp)
                    result["busy"] = False
                return result
        finally:
            self._busy.discard(code)
