"""Private Tavo request diagnostics. No content, arbitrary field names or headers.

'sent' means the body was handed off to the local upstream HTTP client.
'exact' compares those local bytes only. Neither proves what Google received.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

HISTORY = 120
EDGE = 120
ROLES = ("system", "user", "assistant", "developer", "tool", "other")
KNOWN = frozenset(
    (
        "model",
        "messages",
        "temperature",
        "top_p",
        "max_tokens",
        "max_completion_tokens",
        "stream",
        "n",
    )
)
SAFE_REASONS = frozenset(
    (
        "ok",
        "done",
        "success",
        "invalid_json",
        "invalid_model",
        "invalid_stream",
        "invalid_token_limit",
        "invalid_sampling",
        "one_choice_only",
        "two_token_limits",
        "message_fields",
        "plain_text_only",
        "messages_required",
        "unsupported_parameter",
        "invalid_text",
        "message_order",
        "user_must_be_last",
        "json_required",
        "too_large",
        "format",
        "upstream",
        "unavailable",
        "timeout",
        "schema",
        "oversize",
        "stream_error",
        "canceled",
        "cancelled",
        "client_disconnect",
        "disconnected",
        "interrupted",
        "error",
        "session_conflict",
        "queue_full",
        "queue_timeout",
        "paused",
        "memory_protection",
        "duplicate",
        "invalid_idempotency",
        "queued_timeout",
        "upstream_headers_timeout", "stream_idle_timeout", "first_text_timeout",
        "proxy_changed", "probe_failed", "egress_offline", "egress_busy",
        "route_unknown", "route_missing", "route_mismatch", "route_busy",
        "stream_incomplete",
        "invalid_session",
        "transport",
        "gateway_closed",
        "busy",
        "binding_changed",
        "not_ready",
        "rate_limited",
    )
)
ROLE_FLAGS = {
    "developer": "开发者指令",
    "tool": "工具消息",
    "other": "未知角色",
}
PREDICTIONS = {
    "多条开头指令": "连续的开头指令可能合并，原有消息边界可能丢失。",
    "中途系统指令": "对话中的系统指令可能转入用户消息，注入位置和指令角色可能变化。",
    "助手预填": "末尾的助手回复可能成为续写前缀，处理方式取决于上游配置和模型。",
    "同角色相邻": "相邻的同角色对话可能在上游合并。",
    "名称字段": "角色名称可能加入正文。",
    "停止词": "如果停止词匹配闭合标签，输出可能在标签前结束。",
    "空白文本": "空白消息可能被过滤。",
}


def _mark_string(text: str, marks: list[str]) -> None:
    if not text.strip():
        if "空白文本" not in marks:
            marks.append("空白文本")
    elif text != text.strip() and "首尾空白" not in marks:
        marks.append("首尾空白")
    try:
        text.encode("utf-8")
    except UnicodeError:
        if "异常字符" not in marks:
            marks.append("异常字符")


def _body(value, marks: list[str]) -> tuple[int, int]:
    if type(value) is str:
        _mark_string(value, marks)
        return 1, len(value)
    if type(value) is not list:
        marks.append("缺少有效正文")
        return 0, 0
    marks.append("分段内容")
    chars = 0
    if not value:
        marks.append("空内容数组")
    for part in value:
        # Never fetch URLs or inspect arbitrary parts. Count plain text only.
        if type(part) is str:
            text = part
        elif (
            type(part) is dict
            and part.get("type") in ("text", "input_text", "output_text")
            and type(part.get("text")) is str
        ):
            text = part["text"]
            if len(part) != 2 and "分段额外字段" not in marks:
                marks.append("分段额外字段")
        else:
            if "非文本或未知分段" not in marks:
                marks.append("非文本或未知分段")
            continue
        chars += len(text)
        _mark_string(text, marks)
    return len(value), chars


def analyze(obj: dict) -> dict:
    """Read-only shape report. Strings in the result come from internal enums.

    Text lengths count Python Unicode code points, not token amounts. Very long
    arrays retain both ends with original 1-based positions. Totals, counts and
    warnings cover *all* entries, including the omitted middle.
    """
    if type(obj) is not dict:
        obj = {}
    messages = obj.get("messages")
    if type(messages) is not list:
        messages = []
    total = len(messages)
    flags: dict[str, None] = {}
    if not total:
        flags["缺少消息"] = None
    if any(key not in KNOWN and key != "stop" for key in obj):
        flags["额外请求参数"] = None
    if any(
        key in obj for key in ("tools", "tool_choice", "functions", "function_call")
    ):
        flags["工具参数"] = None

    stop = obj.get("stop")
    stop_count = 0
    if "stop" in obj:
        if type(stop) is str:
            stop_count = 1
        elif type(stop) is list:
            stop_count = len(stop)
        flags["停止词" if stop_count else "无效停止参数"] = None

    counts = dict.fromkeys(ROLES, 0)
    rows = []
    chars = 0
    prefix = True
    previous = None
    for index, message in enumerate(messages, 1):
        marks = []
        if type(message) is not dict:
            message = {}
            marks.append("消息格式异常")
        role = message.get("role")
        if type(role) is not str or role not in ROLES:
            role = "other"
        counts[role] += 1
        if role in ROLE_FLAGS:
            marks.append(ROLE_FLAGS[role])
        if role in ("system", "developer"):
            if not prefix:
                marks.append("中途系统指令")
            elif index > 1:
                marks.append("多条开头指令")
            if index == total:
                marks.append("末尾系统指令")
        else:
            if role == "assistant":
                if index == total:
                    marks.append("助手预填")
                if prefix:
                    marks.append("缺少前置用户消息")
            if role == previous and role in ("user", "assistant"):
                marks.append("同角色相邻")
            prefix = False
        previous = role
        if "name" in message:
            marks.append("名称字段")
        if any(k not in ("role", "content", "name") for k in message):
            marks.append("额外消息字段")
        if "tool_calls" in message or "function_call" in message:
            marks.append("工具调用")
        parts, length = _body(message.get("content"), marks)
        chars += length
        for label in marks:
            flags[label] = None
        if index <= EDGE or index > total - EDGE:
            rows.append(
                {
                    "index": index,
                    "role": role,
                    "parts": parts,
                    "chars": length,
                    "flags": marks,
                }
            )
    return {
        "total": total,
        "chars": chars,
        "counts": counts,
        "flags": list(flags),
        "stream": obj.get("stream") is True,
        "stop_count": stop_count,
        "messages": rows,
        "omitted": total - len(rows),
        "predictions": [hint for name, hint in PREDICTIONS.items() if name in flags],
        "upstream": "unconfirmed",
    }


def _number(value: int) -> int:
    return min(value, 2**53 - 1) if type(value) is int and value >= 0 else 0


def _reason(value: str, status: int) -> str:
    if type(value) is str:
        if value in SAFE_REASONS or re.fullmatch(r"studio_[45][0-9]{2}", value):
            return value
        if not value and 200 <= status <= 299:
            return "ok"
    return "other"


def _pack(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


class Inspector:
    """Small, process-safe ledger. No live connections retained between calls."""

    def __init__(self, directory: Path):
        directory = Path(directory)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = directory / "inspector.sqlite3"
        self.live = {}
        fd = os.open(
            self.path, os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600
        )
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        with self._db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS trace (
                seq INTEGER PRIMARY KEY,
                id TEXT NOT NULL UNIQUE,
                summary TEXT NOT NULL,
                detail TEXT NOT NULL,
                sent INTEGER NOT NULL DEFAULT 0,
                exact INTEGER DEFAULT NULL,
                status INTEGER NOT NULL DEFAULT 0,
                reason TEXT NOT NULL DEFAULT 'pending',
                elapsed_ms INTEGER NOT NULL DEFAULT 0
            )""")

    @contextmanager
    def _db(self):
        with closing(sqlite3.connect(self.path, timeout=1.0)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA secure_delete = ON")
            with db:
                yield db

    def begin(self, data: dict, account_ref: str, size: int, *, parameter_note="") -> str:
        summary = analyze(data)
        if parameter_note:
            # The gateway supplies only fixed vocabulary and numeric positions.
            summary["parameter_note"] = parameter_note[:640]
            flags = summary["flags"]
            if "额外请求参数" in flags:
                flags.remove("额外请求参数")
            if data.get("stop") in (None, []) and "无效停止参数" in flags:
                flags.remove("无效停止参数")
        detail = {
            key: summary.pop(key) for key in ("messages", "predictions", "omitted")
        }
        if type(account_ref) is not str or not re.fullmatch(
            r"[a-f0-9]{20}", account_ref
        ):
            account_ref = ""
        ident = secrets.token_hex(12)
        summary.update(
            at=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            account=account_ref,
            bytes=_number(size),
        )
        with self._db() as db:
            db.execute(
                "INSERT INTO trace (id,summary,detail) VALUES (?,?,?)",
                (ident, _pack(summary), _pack(detail)),
            )
            db.execute(
                """DELETE FROM trace WHERE seq <=
                       (SELECT seq FROM trace ORDER BY seq DESC LIMIT 1 OFFSET ?)""",
                (HISTORY,),
            )
        return ident

    def sent(self, id: str, original: bytes, forwarded: bytes) -> None:
        if type(original) is not bytes or type(forwarded) is not bytes:
            raise TypeError("expected two request bodies as bytes")
        with self._db() as db:
            db.execute(
                """UPDATE trace SET sent=1,exact=?
                          WHERE id=? AND status=0 AND sent=0""",
                (original == forwarded, id),
            )

    def finish(self, id: str, status: int, reason: str, elapsed_ms: int, *, delivery=None) -> None:
        self.live.pop(id, None)
        status = status if type(status) is int and 100 <= status <= 599 else 500
        with self._db() as db:
            if delivery is not None:
                row = db.execute("SELECT summary FROM trace WHERE id=? AND status=0",(id,)).fetchone()
                if row is not None:
                    old = json.loads(row["summary"])
                    # Produced by native.Delivery, never a request-supplied dict.
                    old["delivery"] = delivery.summary(status)
                    old["progress"] = delivery.progress(status)
                    db.execute("UPDATE trace SET summary=? WHERE id=? AND status=0",(_pack(old),id))
            db.execute(
                """UPDATE trace SET status=?,reason=?,elapsed_ms=?
                          WHERE id=? AND status=0""",
                (status, _reason(reason, status), _number(elapsed_ms), id),
            )

    def _read(self, row: sqlite3.Row) -> dict:
        item = json.loads(row["summary"])
        item.update(
            id=row["id"],
            sent=bool(row["sent"]),
            exact=bool(row["exact"]) if row["sent"] else None,
            status=row["status"],
            reason=row["reason"],
            elapsed_ms=row["elapsed_ms"],
        )
        delivery = self.live.get(item["id"])
        if not item["status"] and delivery is not None:
            item["progress"] = delivery.progress()
            item["elapsed_ms"] = item["progress"]["elapsed_ms"]
        if "detail" in row.keys():
            item.update(json.loads(row["detail"]))
        return item

    def recent(self) -> list[dict]:
        with self._db() as db:
            rows = db.execute(
                """SELECT id,summary,sent,exact,status,reason,elapsed_ms
                                 FROM trace ORDER BY seq DESC LIMIT ?""",
                (HISTORY,),
            )
            return [self._read(row) for row in rows]

    def detail(self, id: str) -> dict | None:
        if type(id) is not str or not re.fullmatch("[a-f0-9]{24}", id):
            return None
        with self._db() as db:
            row = db.execute("SELECT * FROM trace WHERE id=?", (id,)).fetchone()
            return self._read(row) if row is not None else None

    def clear(self) -> int:
        with self._db() as db:
            return db.execute("DELETE FROM trace").rowcount

    def close(self) -> None:
        # Connections are scoped to atomic operations, never to user sessions.
        pass
