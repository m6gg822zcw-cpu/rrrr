"""Read-only AIStudio2API ledger projection for revision e0f1c3a8.

The caller provides an isolated, pre-authenticated client with a fixed server
base_url. Nothing from the incoming request controls the method, path, filters
or destination. Never return upstream JSON or error strings to the UI.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
from datetime import datetime, timedelta, timezone

import httpx

_LIMIT = 2 * 1024 * 1024
_HOUR = timedelta(hours=1)
# Custom aliases can contain a person's name or key. Only display recognized
# families with public version / modality terms. Unknown labels get local ranks.
_MODEL = re.compile(
    r"(?:gemini|gemma|lyria|veo|imagen|nano-banana)"
    r"(?:-(?:[0-9]{1,4}(?:\.[0-9]{1,2})?b?|flash|lite|pro|preview|latest|exp|"
    r"experimental|tts|image|thinking|audio|native|search|build|neon|hydrogen|"
    r"carbon|helium|decision|live|duplex|nano|banana|omni|it|transcribe|"
    r"translate|embedding|fast|generate|ultra|deep|research|video|vision)){1,10}"
)


def _count(row: dict, field: str) -> int:
    n = row[field]
    if type(n) is not int or n < 0 or n > 2**53 - 1:
        raise ValueError
    return n


def _delay(row: dict, key: str) -> int | None:
    ms = row[key]["avg_ms"]
    if type(ms) not in (float, int) or not 0 <= ms < 2**53 or not math.isfinite(ms):
        raise ValueError
    return round(ms) if ms > 0 else None


def _stats(row: dict) -> dict:
    total, ok = _count(row, "requests"), _count(row, "succeeded")
    if ok > total:
        raise ValueError
    return {
        "requests": total,
        "tokens": _count(row, "total_tokens"),
        "success_rate": round(ok * 100 / total, 2) if total else None,
        "latency_ms": _delay(row, "duration"),
    }


def _iso(at: datetime) -> str:
    return at.isoformat().replace("+00:00", "Z")


def _project(data: dict, start: datetime, end: datetime) -> dict:
    totals = data["totals"]
    result = _stats(totals)
    for key in ("succeeded", "failed", "canceled", "rate_limited"):
        result[key] = _count(totals, key)
    if (
        result["succeeded"] + result["failed"] + result["canceled"]
        != result["requests"]
        or result["rate_limited"] > result["requests"]
    ):
        raise ValueError
    result["first_ms"] = _delay(totals, "first_event")

    models = data["groups"]["model"]
    if not isinstance(models, list):
        raise ValueError
    shown = []
    for i, row in enumerate(models[:12], 1):
        model = row["key"]
        if not isinstance(model, str) or len(model) > 96 or not _MODEL.fullmatch(model):
            model = f"其他模型 {i:02}"
        shown.append({"name": model, **_stats(row)})

    # The server aligns bucket starts to UTC hours. The exact 24h totals
    # normally span 25 buckets, including two partial edge hours. Chart the
    # latest 24 clock hours; activity records are hourly aggregates only.
    buckets = data["buckets"]
    if data["bucket_seconds"] != 3600 or not isinstance(buckets, list):
        raise ValueError
    at = start.replace(minute=0, second=0, microsecond=0)
    hours = []
    for row in buckets:
        if at >= end or row["at"] != _iso(at):
            raise ValueError
        item = {key: _count(row, key) for key in ("requests", "failed", "rate_limited")}
        if max(item["failed"], item["rate_limited"]) > item["requests"]:
            raise ValueError
        hours.append({"at": _iso(at), **item})
        at += _HOUR
    if at < end or any(
        sum(item[key] for item in hours) != result[key]
        for key in ("requests", "failed", "rate_limited")
    ):
        raise ValueError
    return {
        "ok": True,
        "reason": "",
        "window": "24h",
        **result,
        "trend": [b["requests"] for b in hours[-24:]],
        "models": shown,
        "events": [b for b in reversed(hours) if b["requests"]][:8],
    }


async def inspect_usage(client: httpx.AsyncClient) -> dict:
    """Return aggregates or {ok: False, reason: 'auth'|'offline'|'invalid'}."""
    end = datetime.now(timezone.utc)
    start = end - 24 * _HOUR
    params = {"from": _iso(start), "to": _iso(end), "bucket": 3600, "stack": "model"}
    invalid = {"ok": False, "reason": "invalid"}
    offline = {"ok": False, "reason": "offline"}
    try:
        async with (
            asyncio.timeout(8),
            client.stream(
                "GET",
                "/api/usage",
                params=params,
                follow_redirects=False,
                headers={"accept": "application/json", "accept-encoding": "identity"},
                timeout=httpx.Timeout(5, connect=3),
            ) as response,
        ):
            if response.status_code in {401, 403}:
                return {"ok": False, "reason": "auth"}
            if response.status_code == 429 or response.status_code >= 500:
                return offline
            if (
                response.status_code != 200
                or response.headers.get("content-encoding", "identity") != "identity"
                or response.headers.get("content-type", "")
                .split(";")[0]
                .strip()
                .lower()
                != "application/json"
            ):
                return invalid
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > _LIMIT:
                    return invalid
                body.extend(chunk)
            return _project(json.loads(body), start, end)
    except (httpx.HTTPError, TimeoutError, OSError):
        return offline
    except (
        KeyError,
        TypeError,
        ValueError,
        OverflowError,
        RecursionError,
        httpx.InvalidURL,
    ):
        return invalid
