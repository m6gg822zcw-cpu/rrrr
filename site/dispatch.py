"""One FIFO for the real binding. The lab has no access to accounts or transports."""

import asyncio
import hmac
import json
import native
import os
import re
import secrets
import sqlite3
import time
import weakref
from collections import OrderedDict
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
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



def model_id(value):
    return (isinstance(value, str) and native._MODEL.fullmatch(value)
            and not value.lower().startswith(("sk-", "ghp_", "github_pat_")))


def catalog_rules(rows):
    """An empty catalog delegates discovery to Studio. Otherwise use an allowlist."""
    if type(rows) is not list or len(rows) > 256:
        raise GateError("model_config", 400)
    ids, names = set(), {}
    result = []
    for row in rows:
        if type(row) is not dict or set(row) != {"id","alias","enabled"}:
            raise GateError("model_config", 400)
        real, alias, enabled = row["id"], row["alias"], row["enabled"]
        if (not model_id(real) or type(enabled) is not bool or type(alias) is not str or
                (alias and (not native.ALIAS.fullmatch(alias)
                            or alias.lower().startswith(("sk-", "ghp_", "github_pat_"))))):
            raise GateError("model_config", 400)
        if real in ids:
            raise GateError("model_conflict", 409)
        ids.add(real)
        # Even a disabled raw name must not be reused for a different model.
        for name in (real, alias or real):
            if names.setdefault(name.casefold(), real) != real:
                raise GateError("model_conflict", 409)
        result.append(dict(id=real, alias=alias if alias != real else "", enabled=enabled))
    return result


def allowed_models(values):
    if (type(values) is not list or len(values) > 256 or
            not all(model_id(x) for x in values) or len(set(values)) != len(values)):
        raise GateError("model_config", 400)
    return values


class ModelGrant:
    """Exactly one public name per allowed upstream model, scoped to one authenticated key."""
    def __init__(self, revision, catalog, limit):
        self.revision = revision
        self.open = not catalog and limit is None
        subset = set(limit) if limit is not None else None
        if catalog:
            self.expose = {m["id"]: m["alias"] or m["id"] for m in catalog
                           if m["enabled"] and (subset is None or m["id"] in subset)}
        else:
            self.expose = {name:name for name in limit or ()}
        self.accept = {name:real for real,name in self.expose.items()}

    def route(self, name):
        if self.open:
            return name
        if not isinstance(name, str) or name not in self.accept:
            raise GateError("model_forbidden", 403)
        return self.accept[name]



class Dispatch:
    def __init__(self, directory: Path, secret: bytes):
        self.key = secret
        self.file = directory / "dispatch.sqlite"
        self.context = ContextCache()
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
            CREATE TABLE IF NOT EXISTS model_catalog(
                id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, catalog TEXT NOT NULL);
            INSERT OR IGNORE INTO model_catalog VALUES(1,0,'[]');
            CREATE TABLE IF NOT EXISTS model_grants(subject TEXT PRIMARY KEY, models TEXT NOT NULL);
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


    def model_policy(self):
        with self.db() as c:
            c.execute("BEGIN")
            revision, raw = c.execute("SELECT revision, catalog FROM model_catalog WHERE id=1").fetchone()
            limits = {subject:allowed_models(json.loads(value)) for subject,value in
                      c.execute("SELECT subject, models FROM model_grants")}
        return dict(revision=revision, models=catalog_rules(json.loads(raw)), limits=limits)

    def model_grant(self, sid):
        subject = sid if sid == "master" or sid.startswith("key:") else "session:" + sid
        with self.db() as c:
            rev, raw, allowed = c.execute(
                """SELECT p.revision,p.catalog,g.models FROM model_catalog p
                   LEFT JOIN model_grants g ON g.subject=? WHERE p.id=1""", (subject,)).fetchone()
        return ModelGrant(rev, catalog_rules(json.loads(raw)), None if allowed is None else allowed_models(json.loads(allowed)))

    def check_grant(self, sid, grant):
        # Saving another user's Key must not interrupt this user's queued call.
        with self.db() as c:
            if c.execute("SELECT revision FROM model_catalog WHERE id=1").fetchone()[0] == grant.revision:
                return
        current = self.model_grant(sid)
        if grant.open != current.open or grant.expose != current.expose:
            raise GateError("model_stale", 409)
        grant.revision = current.revision

    @staticmethod
    def _compare(c, revision):
        if type(revision) is not int or revision < 0:
            raise GateError("model_config", 400)
        if revision != c.execute("SELECT revision FROM model_catalog WHERE id=1").fetchone()[0]:
            raise GateError("model_stale", 409)

    @staticmethod
    def _forget(c, subject):
        if c.execute("DELETE FROM model_grants WHERE subject=?", (subject,)).rowcount:
            c.execute("UPDATE model_catalog SET revision=revision+1 WHERE id=1")

    def _set_models(self, c, revision, subject, allowed):
        self._compare(c, revision)
        if not isinstance(subject, str):
            raise GateError("model_config", 400)
        if subject == "master":
            found = True
        elif re.fullmatch(r"key:[a-f0-9]{24}", subject):
            found = c.execute("SELECT 1 FROM yundu_api_keys WHERE id=?", (subject[4:],)).fetchone()
        elif re.fullmatch(r"session:[a-f0-9]{16}", subject):
            found = c.execute("SELECT 1 FROM sessions WHERE id=?", (subject[8:],)).fetchone()
        else:
            raise GateError("model_config", 400)
        if not found:
            raise GateError("model_missing", 404)
        if allowed is None:
            c.execute("DELETE FROM model_grants WHERE subject=?", (subject,))
        else:
            c.execute("INSERT OR REPLACE INTO model_grants(subject,models) VALUES (?,?)",
                      (subject,json.dumps(allowed_models(allowed), separators=(",",":"))))
        c.execute("UPDATE model_catalog SET revision=revision+1 WHERE id=1")

    def save_models(self, op, obj):
        with self.db() as c:
            c.execute("BEGIN IMMEDIATE")
            if op == "model_catalog" and set(obj) == {"revision","models"}:
                self._compare(c, obj["revision"])
                rows = catalog_rules(obj["models"])
                c.execute("UPDATE model_catalog SET catalog=?, revision=revision+1 WHERE id=1",
                          (json.dumps(rows,ensure_ascii=False,separators=(",",":")),))
            elif op == "model_access" and set(obj) == {"revision","subject","allowed"}:
                self._set_models(c, **obj)
            else:
                raise GateError("model_config", 400)
        return {"ok": True, "revision":obj["revision"]+1}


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
            self._forget(c, "session:" + ident)
        self.context.clear(ident)

    def _key_digest(self, token: bytes):
        return hmac.digest(self.key, b"yundu-api-v3\x00" + token, "sha256")

    def create_key(self, name, days, *, allowed=None, revision=None):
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
            if allowed is not None or revision is not None:
                self._set_models(c, revision, "key:" + ident, allowed)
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

            self._forget(c, "key:" + ident)
        self.context.clear("key:" + ident)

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
        if not enabled:
            self.context.clear("key:" + ident)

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


# Chat Completions is stateless in Studio 0.4.2. Never infer a conversation
# from an IP, account, model, prompt prefix or an ordinary API key. A client
# supplies a per-chat identifier, or the owner explicitly dedicates one key to
# one chat. Replayed data gets the same validation as the original request.
def _context_options(headers, obj):
    def values(key):
        if hasattr(headers, "getlist"):
            return headers.getlist(key)
        return [v for k,v in headers.items() if k.lower() == key]

    identifiers = list(values("x-yundu-conversation"))
    modes = values("x-yundu-context")
    field = "yundu_conversation_id"
    adjusted = obj
    if field in obj:
        adjusted = obj.copy()
        identifiers.append(adjusted.pop(field))
    meta = obj.get("metadata")
    if isinstance(meta,dict) and field in meta:
        adjusted = adjusted.copy()
        adjusted["metadata"] = meta.copy()
        identifiers.append(adjusted["metadata"].pop(field))
        if not adjusted["metadata"]:
            del adjusted["metadata"]
    if len(identifiers) > 1 or len(modes) > 1:
        raise GateError("context_id",400)
    ident = identifiers[0] if identifiers else None
    if identifiers and (not isinstance(ident,str) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{16,128}",ident)
                        or ident.lower().startswith(("sk-", "ghp_", "github_pat_"))):
        raise GateError("context_id",400)
    mode = modes[0] if modes else "auto"
    if mode not in ("auto","reset","continue","next"):
        raise GateError("context_id",400)
    return ident,mode,adjusted


def _text_message(row):
    if not isinstance(row,dict) or row.get("role") not in ("system","developer","user","assistant"):
        return False
    if any(k not in ("role","name","content") for k in row):
        return False
    if "name" in row and not isinstance(row["name"],str):
        return False
    body = row.get("content")
    if isinstance(body,str):
        return True
    return isinstance(body,list) and bool(body) and all(
        isinstance(part,dict) and set(part)=={"type","text"} and
        part["type"] in ("text","input_text","output_text") and isinstance(part["text"],str)
        for part in body)


def _encoded(value):
    return json.dumps(value,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode("utf-8")


def _prefix(rows):
    pos = 0
    while pos < len(rows) and rows[pos]["role"] in ("system","developer"):
        pos += 1
    return rows[:pos], rows[pos:]


def _advance(row):
    # In role play, repeated short "continue" instructions are intentional
    # new turns. Keep longer repeated user questions as regeneration.
    text=row["content"]
    if isinstance(text,list):
        text="".join(part["text"] for part in text)
    return text.strip().rstrip("。.!！…").strip().casefold() in ("继续","continue")


class _ContextTurn:
    """Observe complete public assistant text only. Never relay or log this collector."""
    def __init__(self, obj, raw):
        self.obj, self.raw = obj, raw
        self.note = ""
        self.scope = self.subject = self.version = None
        self.valid, self.checked = True, False
        self.rows = None
        self.stream = self.done = False
        self.buffer = bytearray()

    def _discard(self):
        self.rows = None
        self.buffer.clear()

    def capture(self, body):
        """JSON object already parsed by the public model alias path."""
        if self.rows is None:
            return
        try:
            self._frame(body,False)
        except (ValueError,TypeError,RecursionError,OverflowError):
            self._discard()

    def _frame(self, body, stream):
        if not isinstance(body,dict) or body.get("error") is not None:
            return self._discard()
        choices = body.get("choices")
        if stream and choices == [] and "usage" in body:
            return
        if not isinstance(choices,list) or len(choices)!=1 or not isinstance(choices[0],dict):
            return self._discard()
        choice = choices[0]
        if choice.get("index",0)!=0 or choice.get("finish_reason") not in (None,"stop"):
            return self._discard()
        message = choice.get("delta" if stream else "message")
        if not isinstance(message,dict) or message.get("role","assistant")!="assistant":
            return self._discard()
        if any(message.get(k) for k in ("tool_calls","function_call","audio","images","refusal")):
            return self._discard()
        text = message.get("content")
        if text is None and stream:
            return  # role, usage and reasoning are not part of the replay
        if not isinstance(text,str) or len(text) > ContextCache.MAX_ENTRY:
            return self._discard()
        chunk = text.encode()
        if len(self.buffer)+len(chunk)>ContextCache.MAX_ENTRY:
            return self._discard()
        self.buffer.extend(chunk)
        if not stream:
            self.done=True

    def feed(self,chunk,kind):
        """For SSE, each chunk is one canonical event from native.StreamCheck."""
        if kind=="sse" and chunk==b"data: [DONE]\n\n":
            # Keep the terminal marker even when a tool or media delta made
            # this turn uncacheable. An older text branch must not resurface.
            self.stream=self.done=True
            return
        if self.rows is None:
            return
        try:
            if kind=="json" and len(self.buffer)+len(chunk)<=ContextCache.MAX_ENTRY:
                self.buffer.extend(chunk)
                return
            if kind!="sse" or len(chunk)>ContextCache.MAX_ENTRY:
                return self._discard()
            self.stream=True
            data=b"\n".join(line[5:].lstrip() for line in chunk.split(b"\n")
                            if line.startswith(b"data:")).strip()
            if not data:
                return
            if data==b"[DONE]":
                self.done=True
            else:
                self._frame(json.loads(data),True)
        except (ValueError,TypeError,RecursionError,OverflowError):
            self._discard()

    def completed(self):
        if self.rows is not None and not self.done and not self.stream:
            data,self.buffer=self.buffer,bytearray()
            self.capture(json.loads(data))
        if self.rows is None or not self.done or not self.buffer.strip():
            return None
        return self.rows+[{"role":"assistant","content":self.buffer.decode()}]


class ContextCache:
    """Bounded per-process encrypted cache. No transcript in SQLite, logs or backups."""
    TTL = 30*60
    MAX_SESSIONS = 64
    MAX_BYTES = 8*1024*1024
    MAX_ENTRY = 1024*1024
    MAX_ROWS = 2048

    def __init__(self):
        self._mac = secrets.token_bytes(32)
        self._cipher = AESGCM(AESGCM.generate_key(bit_length=256))
        self._records = OrderedDict()
        self._active = weakref.WeakSet()
        self._bytes = 0

    def _subject(self,sid):
        return hmac.digest(self._mac,b"owner\0"+sid.encode(),"sha256")

    def _drop(self,key):
        rec=self._records.pop(key,None)
        if rec is not None:
            self._bytes-=len(rec["cipher"])
            if rec["timer"] is not None:
                rec["timer"].cancel()

    def _expire(self,key,version):
        if self._records.get(key,{}).get("version")==version:
            self._drop(key)

    def _purge(self):
        now=time.monotonic()
        for key,rec in list(self._records.items()):
            if rec["until"]<=now:
                self._drop(key)

    def clear(self,sid=None):
        if isinstance(sid,str):
            sid=sid.removeprefix("session:")
        subject=None if sid is None else self._subject(sid)
        before=len(self._records)
        for key,rec in list(self._records.items()):
            if subject is None or rec["subject"]==subject:
                self._drop(key)
        for turn in tuple(self._active):
            if subject is None or turn.subject==subject:
                turn.valid=False
                turn._discard()
        return before-len(self._records)

    def prepare(self,headers,sid,ref,actual,obj,raw,limit,single=False):
        ident,mode,request=_context_options(headers,obj)
        turn=_ContextTurn(request,raw)
        rows=request.get("messages")
        users=sum(1 for row in rows if isinstance(row,dict) and row.get("role")=="user") if isinstance(rows,list) else 0
        if ident is None and not (single is True and sid!="master"):
            if mode!="auto":
                raise GateError("context_id",400)
            turn.note="客户端已带历史" if users>1 or (isinstance(rows,list) and any(
                isinstance(row,dict) and row.get("role")=="assistant" for row in rows)) else "仅收到本轮，未启用续接"
            return turn

        model=actual or request.get("model")
        if not isinstance(model,str) or not model:
            raise GateError("invalid_model",422)
        # HMAC prevents storing even user-supplied conversation identifiers.
        turn.subject=self._subject(sid)
        turn.scope=hmac.digest(self._mac,b"chat\0"+_encoded([sid,ref,model.removeprefix("models/"),ident]),"sha256")
        self._purge()
        rec=self._records.get(turn.scope)
        turn.version=rec["version"] if rec else None
        self._active.add(turn)
        if mode=="continue" and not rec:
            raise GateError("context_missing")
        if (not isinstance(rows,list) or len(rows)>self.MAX_ROWS or not users
                or not all(_text_message(row) for row in rows)):
            turn.note="非纯文本或超限，使用客户端历史"
        else:
            supplied,body=_prefix(rows)
            only_user=users==1 and body[0]["role"]=="user" and all(
                row["role"] in ("system","developer") for row in body[1:])
            if not only_user:
                turn.rows=rows
                turn.note="采用客户端完整历史"
            else:
                old=[]
                if rec and mode!="reset":
                    try:
                        stored=json.loads(self._cipher.decrypt(rec["nonce"],rec["cipher"],turn.scope))
                    except (InvalidTag,ValueError,RecursionError):
                        self._drop(turn.scope)
                        raise GateError("context_missing") from None
                    previous,old=_prefix(stored)
                    supplied=supplied or previous
                retry=(mode not in ("next","continue") and len(old)>=2
                       and old[-1]["role"]=="assistant" and old[-2]==body[0]
                       and not _advance(body[0]))
                if retry:
                    old=old[:-2]
                if supplied+old+body!=rows:
                    request=dict(request,messages=supplied+old+body)
                # Do not accumulate per-turn trailing system reminders.
                turn.rows=supplied+old+[body[0]]
                if retry:
                    turn.note="同文重新生成，未重复追加"
                elif old:
                    turn.note=f"已续接 {len(old)} 条历史"
                elif mode=="reset":
                    turn.note="从本轮重新开始"
                else:
                    turn.note="单聊首轮，等待完整回复"
        if request is not obj:
            try:
                turn.raw=_encoded(request)
            except (ValueError,OverflowError,RecursionError):
                raise GateError("invalid_json",400) from None
            if len(turn.raw)>limit:
                raise GateError("context_limit",413)
            turn.obj=request
        if turn.rows is not None and (len(turn.rows)>=self.MAX_ROWS or len(turn.raw)>self.MAX_ENTRY):
            turn._discard()
            turn.note="超过单聊缓存限制，使用客户端历史"
        return turn

    def check(self,turn):
        """Called while holding the upstream FIFO lock. Reject racing stale merges."""
        if turn is None or turn.scope is None:
            return
        self._purge()
        current=self._records.get(turn.scope,{}).get("version")
        if not turn.valid or turn.version!=current:
            raise GateError("context_changed")
        turn.checked=True

    def finish(self,turn,success):
        if turn is None or turn.scope is None or not turn.checked:
            return
        self._active.discard(turn)
        turn.checked=False
        try:
            if not success or not turn.valid:
                return
            current=self._records.get(turn.scope,{}).get("version")
            if current is not None and current!=turn.version:
                return
            # Never continue a stale branch after an unsupported or non-text
            # successful turn. Failed HTTP and interrupted SSE calls do not commit.
            rows=turn.completed()
            if rows is None:
                if turn.stream and not turn.done:
                    return
                self._drop(turn.scope)
                return
            payload=_encoded(rows)
            if len(payload)>self.MAX_ENTRY:
                self._drop(turn.scope)
                return
            nonce=secrets.token_bytes(12)
            cipher=self._cipher.encrypt(nonce,payload,turn.scope)
            self._drop(turn.scope)
            while self._records and (len(self._records)>=self.MAX_SESSIONS or self._bytes+len(cipher)>self.MAX_BYTES):
                self._drop(next(iter(self._records)))
            version=secrets.token_bytes(16)
            try:
                loop=asyncio.get_running_loop()
            except RuntimeError:
                timer=None
            else:
                timer=loop.call_later(self.TTL,self._expire,turn.scope,version)
            self._records[turn.scope]=dict(subject=turn.subject,version=version,nonce=nonce,
                                            cipher=cipher,until=time.monotonic()+self.TTL,timer=timer)
            self._bytes+=len(cipher)
        except (ValueError,OverflowError,RecursionError,TypeError):
            self._drop(turn.scope)
        finally:
            turn._discard()
