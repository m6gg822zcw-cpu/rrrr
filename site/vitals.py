"""Resource readings, private local incidents and optional TLS email summaries.

All configuration is operator controlled. Sampling makes no network requests.
Alert titles/details must be templated by the caller, never upstream error text.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import smtplib
import sqlite3
import ssl
import stat
import threading
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

_HOST = Path("/host")
_PROC = Path("/proc")
_PASSWORD = Path("/run/secrets/smtp_password")
_LEVELS = {"info": 0, "warn": 1, "critical": 2}
_ADDRESS = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}")
_SAFE_KEY = re.compile(r"[a-zA-Z0-9_.:-]{1,116}")
_MAIL_USER = re.compile(r"[!-~]{1,220}")
_SENSITIVE = re.compile(
    r"https?://|socks5?://|@|\b(?:bearer|cookie|authorization|sk-|password|token)\b",
    re.I,
)


def _now():
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _message(value, limit):
    if not isinstance(value, str) or _SENSITIVE.search(value):
        return "详情已隐藏"
    return " ".join(value.split())[:limit]


def _read(kind, parse):
    for label, root in (("host", _HOST / "proc"), ("local", _PROC)):
        try:
            with (root / kind).open("r", encoding="ascii") as src:
                return parse(src), label
        except (ValueError, KeyError, OSError, IndexError, OverflowError):
            pass
    return None, "unknown"


def _cpu(src):
    fields = src.readline().split()
    if fields[0] != "cpu" or len(fields) < 5:
        raise ValueError
    # guest fields are already included in user and nice.
    counters = list(map(int, fields[1:9]))
    if min(counters) < 0:
        raise ValueError
    idle = sum(counters[3:5])
    return sum(counters), idle


def _memory(src):
    fields = {
        line.split(":", 1)[0]: int(line.split()[1])
        for line in src
        if line.startswith(("MemTotal:", "MemAvailable:"))
    }
    total, available = fields["MemTotal"], fields["MemAvailable"]
    if not 0 <= available <= total or total == 0:
        raise ValueError
    return round((total - available) * 100 / total, 1)


def _network(src):
    stats = {}
    for line in src:
        if ":" not in line:
            continue
        nic, values = line.strip().split(":", 1)
        if nic == "lo" or nic.startswith(("docker", "veth", "br-")):
            continue
        counts = values.split()
        rx, tx = int(counts[0]), int(counts[8])
        if min(rx, tx) < 0:
            raise ValueError
        stats[nic] = (rx, tx)
    if not stats:
        raise ValueError
    return stats


def _disk(directory):
    for label, path in (("host", _HOST / "disk"), ("local", directory)):
        try:
            total, _, free = shutil.disk_usage(path)
            if 0 <= free <= total and total:
                return round((total - free) * 100 / total, 1), label
        except OSError:
            pass
    return None, "unknown"


def _settings():
    if os.environ.get("YUNDU_MAIL_ENABLED") != "1":
        return None
    host = os.environ.get("YUNDU_SMTP_HOST", "")
    port = int(os.environ.get("YUNDU_SMTP_PORT", "465"))
    user = os.environ.get("YUNDU_SMTP_USER", "")
    sender = os.environ.get("YUNDU_MAIL_FROM", "")
    recipient = os.environ.get("YUNDU_MAIL_TO", "")
    if (
        not re.fullmatch(r"[a-zA-Z0-9.-]{1,253}", host)
        or not 1 <= port <= 65535
        or not _MAIL_USER.fullmatch(user)
        or not all(_ADDRESS.fullmatch(x) for x in (sender, recipient))
    ):
        raise ValueError
    info = _PASSWORD.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_mode & 0o077
        or info.st_uid != os.geteuid()
        or not 1 <= info.st_size <= 1024
    ):
        raise ValueError
    return host, port, user, sender, recipient


def _notify(config, critical, warn):
    host, port, user, sender, recipient = config
    with os.fdopen(os.open(_PASSWORD, os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
        pw = f.read(1025).decode("ascii").rstrip("\r\n")
    if not pw or len(pw) > 1024 or "\r" in pw or "\n" in pw:
        raise ValueError
    msg = EmailMessage()
    msg["From"], msg["To"] = sender, recipient
    msg["Subject"] = "云渡 · 服务器有新的异常提醒"
    # No addresses, account names, event text, URLs or credentials in the body.
    msg.set_content(
        f"新增严重异常 {critical} 项，警告 {warn} 项。请打开私人控制台的消息中心核对。"
    )
    with smtplib.SMTP_SSL(
        host, port, timeout=8, context=ssl.create_default_context()
    ) as smtp:
        smtp.login(user, pw)
        smtp.send_message(msg)


class Vitals:
    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.file = self.directory / "vitals.sqlite3"
        self._initialized = False
        self._lock = threading.RLock()
        self._previous = None
        self._cpu_streak = 0
        self._mail_lock = asyncio.Lock()
        self._sent_at = None
        self._status = "ready"
        self._next = 0.0

    @contextmanager
    def _db(self):
        with self._lock:
            if not self._initialized:
                self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                fd = os.open(self.file, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
                os.close(fd)
            with closing(sqlite3.connect(self.file, timeout=2)) as conn, conn:
                conn.row_factory = sqlite3.Row
                if not self._initialized:
                    conn.executescript("""
                        CREATE TABLE IF NOT EXISTS incident(
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            key TEXT NOT NULL, severity TEXT NOT NULL,
                            title TEXT NOT NULL, detail TEXT NOT NULL,
                            at TEXT NOT NULL, recovered_at TEXT,
                            acknowledged INTEGER DEFAULT 0,
                            mailed INTEGER DEFAULT 1);
                        CREATE UNIQUE INDEX IF NOT EXISTS active_key
                            ON incident(key) WHERE recovered_at IS NULL;
                    """)
                    self._initialized = True
                yield conn

    def close(self):
        # DB transactions always own and close their connections.
        self._previous = None
        self._cpu_streak = 0

    def update(self, key: str, severity: str, title: str, detail: str, active: bool):
        """One row per uninterrupted incident. Escalation reopens and re-notifies."""
        if (
            not _SAFE_KEY.fullmatch(key)
            or severity not in _LEVELS
            or type(active) is not bool
        ):
            raise ValueError("Invalid alert metadata")
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            old = conn.execute(
                "SELECT id,severity FROM incident WHERE key=? AND recovered_at IS NULL",
                (key,),
            ).fetchone()
            if not active:
                if old:
                    conn.execute(
                        "UPDATE incident SET recovered_at=?,mailed=1 WHERE id=?",
                        (_now(), old["id"]),
                    )
                    conn.execute("""DELETE FROM incident WHERE id IN (SELECT id FROM incident
                                    WHERE recovered_at IS NOT NULL ORDER BY id DESC LIMIT -1 OFFSET 200)""")
                return
            if old and old["severity"] == severity:
                return
            title, detail = _message(title, 80), _message(detail, 200)
            mailed = int(
                severity == "info" or self.mail_state()["status"] in ("invalid", "off")
            )
            if not old:
                conn.execute(
                    "INSERT INTO incident(key,severity,title,detail,at,mailed) VALUES(?,?,?,?,?,?)",
                    (key, severity, title, detail, _now(), mailed),
                )
            elif _LEVELS[severity] > _LEVELS[old["severity"]]:
                conn.execute(
                    "UPDATE incident SET severity=?,title=?,detail=?,at=?,acknowledged=0,mailed=? WHERE id=?",
                    (severity, title, detail, _now(), mailed, old["id"]),
                )
            else:
                conn.execute(
                    "UPDATE incident SET severity=?,title=?,detail=? WHERE id=?",
                    (severity, title, detail, old["id"]),
                )

    def events(self) -> list[dict]:
        with self._db() as conn:
            rows = conn.execute("""SELECT id,key,severity,title,detail,at,acknowledged,recovered_at
                                    FROM incident ORDER BY COALESCE(recovered_at,at) DESC,id DESC LIMIT 50""")
            return [
                {
                    **dict(r),
                    "active": r["recovered_at"] is None,
                    "acknowledged": bool(r["acknowledged"]),
                }
                for r in rows
            ]

    def ack(self, id: int) -> int:
        if type(id) is not int or not 0 <= id <= 2**53 - 1:
            raise ValueError("Invalid alert ID")
        with self._db() as conn:
            return conn.execute(
                """UPDATE incident SET acknowledged=1,mailed=1
                                  WHERE acknowledged=0 AND (?=0 OR id=?)""",
                (id, id),
            ).rowcount

    def sample(self) -> dict:
        now = time.monotonic()
        sources = {}
        ticks, sources["cpu"] = _read("stat", _cpu)
        memory, sources["memory"] = _read("meminfo", _memory)
        net, sources["network"] = _read("net/dev", _network)
        disk, sources["disk"] = _disk(self.directory)
        cpu = rx = tx = None
        with self._lock:
            if self._previous:
                then, prev, raw, past = self._previous
                if ticks and raw and prev["cpu"] == sources["cpu"]:
                    elapsed, rest = ticks[0] - raw[0], ticks[1] - raw[1]
                    if elapsed > 0 and 0 <= rest <= elapsed:
                        cpu = round(100 * (elapsed - rest) / elapsed, 1)
                if (
                    net
                    and past
                    and net.keys() == past.keys()
                    and now > then
                    and prev["network"] == sources["network"]
                ):
                    diffs = [tuple(net[k][i] - past[k][i] for k in net) for i in (0, 1)]
                    if all(min(x) >= 0 for x in diffs):
                        rx, tx = (round(sum(x) / (now - then)) for x in diffs)
            self._previous = now, sources.copy(), ticks, net
            if cpu is not None:
                self._cpu_streak = self._cpu_streak + 1 if cpu >= 95 else 0
                self.update(
                    "host.cpu",
                    "warn",
                    "CPU 持续繁忙",
                    "连续两次采样达到 95%，请检查运行任务。",
                    self._cpu_streak >= 2,
                )
            if memory is not None:
                self.update(
                    "host.memory",
                    "critical" if memory >= 85 else "warn",
                    "内存占用偏高",
                    f"触发时已用 {memory}%，请检查运行任务。",
                    memory >= 75,
                )
            if disk is not None:
                self.update(
                    "host.disk",
                    "critical" if disk >= 95 else "warn",
                    "磁盘空间不足",
                    f"触发时已用 {disk}%，请检查存储空间。",
                    disk >= 85,
                )
        source = (
            next(iter(sources.values())) if len(set(sources.values())) == 1 else "mixed"
        )
        return dict(
            at=_now(),
            cpu=cpu,
            memory=memory,
            disk=disk,
            rx_bps=rx,
            tx_bps=tx,
            source=source,
            sources=sources,
            protected=memory is not None and memory >= 85,
        )

    def mail_state(self):
        try:
            enabled = bool(_settings())
            status = self._status if enabled else "off"
        except (OSError, ValueError, OverflowError):
            enabled, status = False, "invalid"
        return {"enabled": enabled, "status": status, "last_at": self._sent_at}

    async def mail(self):
        """At most one aggregated alert per minute. Never initiate when disabled."""
        async with self._mail_lock:
            config = self.mail_state()
            if not config["enabled"] or self._next > time.monotonic():
                return config
            with self._db() as conn:
                rows = conn.execute("""SELECT id,severity,at FROM incident WHERE mailed=0
                                    AND recovered_at IS NULL AND acknowledged=0""").fetchall()
            if not rows:
                return config
            critical = sum(r["severity"] == "critical" for r in rows)
            try:
                await asyncio.to_thread(
                    _notify, _settings(), critical, len(rows) - critical
                )
            except (OSError, ValueError, smtplib.SMTPException, OverflowError):
                self._status, self._next = "error", time.monotonic() + 300
            else:
                self._status, self._sent_at, self._next = (
                    "sent",
                    _now(),
                    time.monotonic() + 60,
                )
                with self._db() as conn:
                    conn.executemany(
                        "UPDATE incident SET mailed=1 WHERE id=? AND severity=? AND at=?",
                        (tuple(r) for r in rows),
                    )
            return self.mail_state()
