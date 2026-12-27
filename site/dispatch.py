"""One FIFO for the real binding. The lab has no access to accounts or transports."""

import asyncio
import hmac
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path


class GateError(Exception):
    def __init__(self, code, status=409):
        super().__init__(code)
        self.code, self.status = code, status


def label(text, limit):
    if (
        not isinstance(text, str)
        or len(text) > limit
        or not re.fullmatch(r"[\w .·（）()_-]*", text)
    ):
        raise GateError("label", 400)
    return text.strip()


def trial(size=6, jobs=12, turns=2):
    """Allocate synthetic conversations to a ring and keep all their turns together."""
    for n, high in ((size, 6), (jobs, 36), (turns, 6)):
        if type(n) != int or not 1 <= n <= high:
            raise GateError("trial_fields", 400)
    if size < 2:
        raise GateError("trial_fields", 400)
    names = ["LAB-" + str(i + 1).zfill(2) for i in range(size)]
    assigned = {}
    cursor = 0
    report = []
    for turn in range(1, turns + 1):
        for j in range(1, jobs + 1):
            if j not in assigned:
                assigned[j] = names[cursor]
                cursor = (cursor + 1) % size
            report.append(dict(job=j, turn=turn, target=assigned[j]))
    return dict(
        simulated=True,
        records=report,
        workers=[
            dict(name=k, count=sum(r["target"] == k for r in report)) for k in names
        ],
    )


class Dispatch:
    def __init__(self, directory: Path, secret: bytes):
        self.key = secret
        self.file = directory / "dispatch.sqlite"
        self.waiting = 0
        self.lock = asyncio.Lock()
        self.failures = 0
        self.epoch = 0
        with self.db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY,v TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS nicknames(ref TEXT PRIMARY KEY,nick TEXT,grp TEXT);
            CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY,ref TEXT NOT NULL,digest TEXT UNIQUE NOT NULL,title TEXT,at INTEGER);
            CREATE TABLE IF NOT EXISTS sent(key TEXT PRIMARY KEY,until INTEGER);
            CREATE TABLE IF NOT EXISTS yundu_api_keys(
                id TEXT PRIMARY KEY NOT NULL,
                name TEXT NOT NULL,
                digest BLOB UNIQUE NOT NULL,
                last4 TEXT NOT NULL,
                at INTEGER NOT NULL,
                expires INTEGER NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
                last_used INTEGER NOT NULL DEFAULT 0,
                success INTEGER NOT NULL DEFAULT 0,
                failed INTEGER NOT NULL DEFAULT 0
            );
            """)
            if (directory / "no-external-master").is_file():
                db.execute(
                    "INSERT OR IGNORE INTO settings(k,v) VALUES (?,?)",
                    ("legacy_key_access", "off"),
                )
        os.chmod(self.file, 0o600)

    @contextmanager
    def db(self):
        c = sqlite3.connect(self.file, timeout=2)
        try:
            with c:
                yield c
        finally:
            c.close()

    def get(self, key):
        with self.db() as c:
            row = c.execute("SELECT v FROM settings WHERE k=?", (key,)).fetchone()
        return row[0] if row else ""

    def set(self, key, value):
        with self.db() as c:
            c.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, value))

    def alias(self, ref, nick, group):
        with self.db() as c:
            c.execute(
                "INSERT OR REPLACE INTO nicknames VALUES (?,?,?)",
                (ref, label(nick, 24), label(group, 16)),
            )

    def enrich(self, accounts):
        with self.db() as c:
            names = {k: (n, g) for k, n, g in c.execute("SELECT * FROM nicknames")}
        for p in accounts:
            p["nick"], p["group"] = names.get(p["ref"], ("", ""))

    def create_session(self, ref, title):
        name = label(title, 24)
        if not ref or not name:
            raise GateError("bind_first")
        token = "sk-yd2-" + secrets.token_urlsafe(32)
        digest = hmac.digest(self.key, token.encode(), "sha256").hex()
        with self.db() as c:
            if c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] >= 50:
                raise GateError("too_many_sessions")
            c.execute(
                "INSERT INTO sessions VALUES (?,?,?,?,?)",
                (secrets.token_hex(8), ref, digest, name, int(time.time())),
            )
        return token

    def revoke(self, ident):
        if type(ident) != str:
            raise GateError("invalid_session", 400)
        with self.db() as c:
            c.execute("DELETE FROM sessions WHERE id=?", (ident,))

    def _key_digest(self, token: bytes):
        return hmac.digest(self.key, b"yundu-api-v3\x00" + token, "sha256")

    def create_key(self, name, days):
        """Return the plaintext only to the caller of this creation request."""
        name = label(name, 24)
        if not name or type(days) is not int or days not in (0, 7, 30, 90, 365):
            raise GateError("key_fields", 400)
        now = int(time.time())
        expires = now + 86400 * days if days else 0
        ident = secrets.token_hex(12)
        token = "sk-yd3-" + secrets.token_urlsafe(32)
        digest = self._key_digest(token.encode("ascii"))
        with self.db() as c:
            c.execute("BEGIN IMMEDIATE")
            if c.execute("SELECT COUNT(*) FROM yundu_api_keys").fetchone()[0] >= 100:
                raise GateError("too_many_keys")
            c.execute(
                """INSERT INTO yundu_api_keys (id,name,digest,last4,at,expires)
                   VALUES (?,?,?,?,?,?)""",
                (ident, name, digest, token[-4:], now, expires),
            )
        return {"id": ident, "token": token}

    def keys(self):
        with self.db() as c:
            c.row_factory = sqlite3.Row
            rows = c.execute(
                """SELECT id,name,last4,at,expires,enabled,last_used,success,failed
                   FROM yundu_api_keys ORDER BY at DESC, rowid DESC"""
            )
            return [dict(row, enabled=bool(row["enabled"])) for row in rows]

    def legacy_enabled(self):
        # Existing installations retain their old client credentials on upgrade.
        return self.get("legacy_key_access") in ("", "on")

    @staticmethod
    def _validate_key_id(ident):
        if type(ident) is not str or not re.fullmatch("[0-9a-f]{24}", ident):
            raise GateError("key_fields", 400)

    def revoke_key(self, ident):
        self._validate_key_id(ident)
        with self.db() as c:
            row = c.execute("DELETE FROM yundu_api_keys WHERE id=?", (ident,))
            if row.rowcount != 1:
                raise GateError("missing", 404)

    def toggle_key(self, ident, enabled):
        self._validate_key_id(ident)
        if type(enabled) is not bool:
            raise GateError("key_fields", 400)
        with self.db() as c:
            row = c.execute(
                """UPDATE yundu_api_keys SET enabled=?
                   WHERE id=? AND (?=0 OR expires=0 OR expires>?)""",
                (enabled, ident, enabled, int(time.time())),
            )
            if row.rowcount != 1:
                found = c.execute(
                    "SELECT 1 FROM yundu_api_keys WHERE id=?", (ident,)
                ).fetchone()
                if found:
                    raise GateError("key_expired")
                raise GateError("missing", 404)

    def record_key(self, sid, status):
        """Count each authenticated external call once, after stream completion."""
        if not sid.startswith("key:"):
            return
        ok = int(200 <= status < 300)
        # Authentication fails closed on a storage error. Counter writes must
        # not replace an already determined upstream result or block cleanup.
        try:
            with self.db() as c:
                c.execute(
                    """UPDATE yundu_api_keys
                       SET last_used=?, success=success+?, failed=failed+?
                       WHERE id=?""",
                    (int(time.time()), ok, 1 - ok, sid[4:]),
                )
        except (sqlite3.Error, OSError):
            return

    def check(self, token, bound):
        if hmac.compare_digest(token, self.key):
            if not self.legacy_enabled():
                raise GateError("invalid_key", 401)
            return "master"
        if re.fullmatch(rb"sk-yd3-[A-Za-z0-9_-]{43}", token):
            with self.db() as c:
                row = c.execute(
                    """SELECT id FROM yundu_api_keys WHERE digest=? AND enabled=1
                       AND (expires=0 OR expires>?)""",
                    (self._key_digest(token), int(time.time())),
                ).fetchone()
            if not row:
                raise GateError("invalid_key", 401)
            return "key:" + row[0]
        if not token.startswith(b"sk-yd2-"):
            raise GateError("invalid_key", 401)
        digest = hmac.digest(self.key, token, "sha256").hex()
        with self.db() as c:
            s = c.execute(
                "SELECT id,ref FROM sessions WHERE digest=?", (digest,)
            ).fetchone()
        if not s:
            raise GateError("invalid_key", 401)
        if s[1] != bound:
            raise GateError("session_conflict")
        return s[0]

    def dedup(self, ident, sid, ref):
        if not ident:
            return
        if not re.fullmatch("[a-zA-Z0-9_.:-]{1,128}", ident):
            raise GateError("invalid_idempotency", 400)
        key = hmac.digest(
            self.key, (sid + "|" + ref + "|" + ident).encode(), "sha256"
        ).hex()
        now = int(time.time())
        with self.db() as c:
            c.execute("DELETE FROM sent WHERE until<=?", (now,))
            if not c.execute(
                "INSERT OR IGNORE INTO sent VALUES(?,?)", (key, now + 3600)
            ).rowcount:
                raise GateError("duplicate")

    def pause(self, reason):
        if not self.get("pause"):
            self.set("pause", reason)
        self.epoch += 1

    def resume(self):
        self.failures = 0
        self.set("pause", "")
        self.epoch += 1

    def summary(self):
        with self.db() as c:
            sessions = [
                dict(id=a, ref=b, name=d, at=e)
                for a, b, d, e in c.execute(
                    "SELECT id,ref,title,at FROM sessions ORDER BY at DESC"
                )
            ]
        return dict(
            active=int(self.lock.locked()),
            waiting=self.waiting,
            max_waiting=6,
            paused=self.get("pause"),
            failures=self.failures,
            sessions=sessions,
        )

    async def acquire(self):
        if self.get("pause"):
            raise GateError("paused", 503)
        if self.waiting >= 6:
            raise GateError("queue_full", 503)
        self.waiting += 1
        try:
            async with asyncio.timeout(30):
                await self.lock.acquire()
        except TimeoutError:
            raise GateError("queued_timeout", 503) from None
        finally:
            self.waiting -= 1
