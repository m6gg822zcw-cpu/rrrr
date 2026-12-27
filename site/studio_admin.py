"""Authenticated, fixed-route account and service actions for the private console.

The caller validates the management session and serializes mutations together
with binding changes. Only opaque references can come from the UI.
"""

import json
import re
import secrets
from urllib.parse import quote

import httpx

from dispatch import GateError
from route_lock import url, legal

_FIELDS = {
    "service_start": set(),
    "service_stop": {"confirm"},
    "account_add": set(),
    "account_route": {"ref","route"},
    "account_reauth": {"ref"},
    "account_verify": {"ref"},
    "account_refresh": {"ref"},
    "account_delete": {"ref", "confirm"},
    "task_cancel": {"id"},
    "task_prune_failed": set(),
}
STUDIO_OPS = frozenset(_FIELDS)
_LOGIN = {"account_add": "", "account_reauth": "/login", "account_verify": "/verify"}
_KINDS = ("login", "relogin", "verify")
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_ACCOUNT = re.compile(r"[A-Za-z0-9._+%-]{1,120}@[A-Za-z0-9.-]{1,128}")
_MAX_RESULT = 8 * 1024 * 1024


def _running(task):
    return (
        isinstance(task, dict)
        and task.get("kind") in _KINDS
        and task.get("state") == "running"
    )


def failed_login_ids(tasks):
    """Scope dismissal to unique, terminal login task IDs. Never use account IDs."""
    seen, duplicates, failed = set(), set(), []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        ident = task.get("id")
        if type(ident) is not str or not _ID.fullmatch(ident):
            continue
        if ident in seen:
            duplicates.add(ident)
        seen.add(ident)
        items = task.get("items")
        if (task.get("kind") in _KINDS and task.get("state") == "failed"
                and isinstance(items, list) and items
                and all(isinstance(i, dict) and i.get("state") in ("done", "failed") for i in items)
                and any(i["state"] == "failed" for i in items)):
            failed.append(ident)
    return [ident for ident in failed if ident not in duplicates]


def safe_task(row):
    """Upstream uses random task IDs and opaque view IDs. Exclude labels and notes."""
    if not _running(row):
        return {}
    return {
        key: row[key]
        for key in ("id", "view")
        if type(row.get(key)) is str and _ID.fullmatch(row[key])
    }


def _list(result, field):
    value = result[field]
    if value is None:
        return []
    if type(value) is not list or not all(type(row) is dict for row in value):
        raise GateError("upstream", 502)
    return value


async def _request(client, headers, method, path, expected=200, data=None):
    opts = {"json": data} if data is not None else {}
    async with client.stream(
        method, path, headers=headers, follow_redirects=False, **opts
    ) as res:
        if res.status_code != expected:
            code, status = {
                400: ("bad_action", 400),
                401: ("login", 401),
                403: ("forbidden", 403),
                404: ("missing", 404),
                409: ("busy", 409),
                429: ("rate_limited", 429),
                503: ("unavailable", 503),
            }.get(res.status_code, ("upstream", 502))
            raise GateError(code, status)
        if expected == 204:
            return {}
        if (
            res.headers.get("content-type", "").split(";")[0].strip().lower()
            != "application/json"
        ):
            raise GateError("upstream", 502)
        raw = bytearray()
        async for part in res.aiter_bytes():
            if len(raw) + len(part) > _MAX_RESULT:
                raise GateError("oversize", 502)
            raw.extend(part)
        result = json.loads(raw.decode("utf-8"))
        if type(result) is not dict:
            raise GateError("upstream", 502)
        return result


async def studio_action(
    client, op, payload, *, bound, make_profile, origin, busy, protected, policy=None
):
    """Run one explicit administrator operation. Never replay a mutation."""
    try:
        if type(op) is not str or op not in _FIELDS:
            raise GateError("action", 404)
        if (
            type(payload) is not dict
            or (set(payload) != _FIELDS[op] and not (
                op == "account_add" and policy and set(payload) == {"route"}))
            or ("confirm" in payload and payload["confirm"] is not True)
            or (
                "ref" in payload
                and (
                    type(payload["ref"]) is not str
                    or not re.fullmatch(r"[a-f0-9]{20}", payload["ref"])
                )
            )
            or (
                "id" in payload
                and (type(payload["id"]) is not str or not _ID.fullmatch(payload["id"]))
            )
        ):
            raise GateError("bad_action", 400)
        if not re.fullmatch(
            r"https://(?:[0-9.]+|(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63})(?::[0-9]{1,5})?",
            origin,
        ):
            raise GateError("origin", 403)
        if policy and op == "account_add" and not legal(payload.get("route")):
            raise GateError("route_missing", 400)
        if not policy and op == "account_route":
            raise GateError("route_missing")
        if policy and busy and op in ("account_add", "account_route"):
            raise GateError("route_busy")
        if protected and (op in _LOGIN or op in ("service_start", "account_refresh")):
            raise GateError("memory_protection", 503)
        if busy and op in ("service_stop", "account_delete"):
            raise GateError("busy", 409)
        if op == "account_delete" and bound == payload["ref"]:
            raise GateError("bound", 409)

        # Host and Origin come only from the trusted deployment configuration.
        # Studio receives a container-network request with its own admin cookie.
        headers = {
            "host": origin[8:],
            "origin": origin,
            "x-forwarded-proto": "https",
            "sec-fetch-site": "same-origin",
        }

        async def call(method, path, expected=200, data=None):
            return await _request(client, headers, method, path, expected, data)

        if op in ("service_start", "service_stop"):
            if op == "service_stop":
                status = await call("GET", "/api/status")
                if status.get("active_requests", 0) != 0 or status.get("transition"):
                    raise GateError("busy", 409)
            route = (
                "/api/control/start" if op == "service_start" else "/api/control/stop"
            )
            await call("POST", route)
            return {"ok": True}

        if op == "task_prune_failed":
            # This operation never accepts a task ID from the client. Query Studio
            # again under the admin lock before touching each terminal task.
            async def candidates():
                return failed_login_ids(_list(await call("GET", "/api/accounts/tasks"), "tasks"))

            ids = (await candidates())[:8]
            removed = 0
            for ident in ids:
                if ident not in await candidates():
                    continue
                try:
                    await call("DELETE", "/api/accounts/tasks/" + ident, 204)
                    removed += 1
                except GateError as exc:
                    if exc.status != 404:
                        raise
            return {"ok": True, "removed": removed}

        if op in _LOGIN or op in ("task_cancel", "account_delete", "account_route"):
            tasks = _list(await call("GET", "/api/accounts/tasks"), "tasks")
            if op == "task_cancel":
                ident = payload["id"]
                if not any(safe_task(task).get("id") == ident for task in tasks):
                    raise GateError("missing", 404)
                await call("DELETE", "/api/accounts/tasks/" + ident, 204)
                return {"ok": True}
            if any(_running(task) for task in tasks):
                raise GateError("login_pending", 409)

        path = "/api/accounts"
        if "ref" in payload:
            rows = _list(await call("GET", path), "accounts")
            chosen = [r for r in rows if make_profile(r)["ref"] == payload["ref"]]
            if len(chosen) != 1:
                raise GateError("missing", 404)
            row = chosen[0]
            if not _ACCOUNT.fullmatch(row["id"]):
                raise GateError("unsupported_account", 409)
            if (
                row.get("transition")
                or row.get("active_requests", 0) != 0
                or row.get("state") == "busy"
            ):
                raise GateError("busy", 409)
            path += "/" + quote(row["id"], safe="")

        if op == "account_route":
            return await policy.rebind(call, path, payload["ref"], row, payload["route"])
        options = {}
        if policy and op == "account_add":
            route = payload["route"]
            await policy.guard(route, "login")
            options["proxy"] = url(route)
            policy.registration()
        elif policy and op in ("account_reauth","account_verify","account_refresh"):
            route = policy.verify_account(payload["ref"], row)
            await policy.guard(route, "refresh" if op == "account_refresh" else "login")
        if op in _LOGIN:
            view = secrets.token_hex(16)
            task = (await call("POST", path + _LOGIN[op], 202, {"view": view, **options}))["task"]
            if safe_task(task).get("view") != view:
                # Task may have been accepted. Let the next summary resolve its state.
                raise GateError("view_unavailable", 502)
            return {"ok": True, "view": view}
        if op == "account_refresh":
            await call("POST", path + "/refresh")
        elif op == "account_delete":
            await call("DELETE", path, 204)
        else:
            raise GateError("action", 404)
        return {"ok": True}
    except GateError:
        raise
    except (httpx.TimeoutException, TimeoutError):
        raise GateError("timeout", 504) from None
    except Exception:
        # Never reflect upstream messages, request paths, account IDs or credentials.
        raise GateError("upstream", 502) from None
