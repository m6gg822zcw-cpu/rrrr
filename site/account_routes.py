"""Bind an existing Studio account to a private listener. No persistent admin cookies."""
from __future__ import annotations

import hmac
import secrets

from dispatch import GateError
from route_lock import legal, route_of, url
from proxy_transport import ProxyError


PENDING = "egress_registration_pending"


def key(ref):
    # ref is already a keyed account digest.
    return "egress_binding_v1_" + ref


class Policy:
    def __init__(self, queue, control):
        self.queue = queue
        self.control = control
        self.serial = 0
        self.invalidate()

    def invalidate(self):
        # Revoke all short-lived tickets without sending the user identity or
        # persisting anything. A console restart also changes this namespace.
        self._scope_key = secrets.token_bytes(32)

    def _scope(self, route, ref):
        fields = f"{self.queue.epoch}:{self.serial}:{route}:{ref}".encode()
        return hmac.digest(self._scope_key, fields, "sha256").hex()

    def observe(self, rows, profiles, snapshot, *, settled):
        """Never silently adopt an unexpected route on an existing account."""
        routes = {item["id"]: item for item in snapshot.get("routes", [])}
        with self.queue.db() as db:
            for row, item in zip(rows, profiles, strict=True):
                rid = route_of(row)
                name = key(item["ref"])
                old = db.execute("SELECT v FROM settings WHERE k=?", (name,)).fetchone()
                if old and old[0] != rid:
                    rid = "unknown"
                if settled and (not old or old[0] != rid):
                    db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (name, rid))
                route = routes.get(rid, {})
                item["route"] = rid
                item["route_state"] = ("unknown" if not legal(rid) else
                                       "ready" if route.get("active") is True else
                                       "blocked" if route.get("configured") else "empty")
                if item["route_state"] != "ready":
                    item["selectable"] = False
            if settled and db.execute("SELECT 1 FROM settings WHERE k=?", (PENDING,)).fetchone():
                db.execute("DELETE FROM settings WHERE k=?", (PENDING,))

    def registration(self):
        # Studio may upsert a duplicate email during account_add. Until the
        # authenticated post-login snapshot is reconciled, refuse new generations.
        self.serial += 1
        self.queue.set(PENDING, "1")
        self.queue.epoch += 1

    def remembered(self, ref):
        if self.queue.get(PENDING):
            raise GateError("route_busy", 409)
        rid = self.queue.get(key(ref))
        if not legal(rid):
            raise GateError("route_unknown" if rid else "route_missing", 503)
        return rid

    def verify_account(self, ref, row):
        actual = route_of(row)
        old = self.queue.get(key(ref))
        if not legal(actual) or (old and old != actual):
            self.queue.set(key(ref), "unknown")
            raise GateError("route_mismatch")
        self.queue.set(key(ref), actual)
        return actual

    async def guard(self, route, purpose, *, scope=None):
        if not legal(route):
            raise GateError("route_missing", 409)
        request = {"route":route, "purpose":purpose}
        if scope:
            request["scope"] = scope
        try:
            try:
                result = await self.control.call("route_guard", request)
            except ProxyError as exc:
                # An older egress daemon rejects the new field before probing.
                # Only this explicit schema error may fall back to a full check.
                if not scope or exc.code != "proxy_fields":
                    raise
                request.pop("scope")
                result = await self.control.call("route_guard", request)
        except ProxyError as exc:
            raise GateError(exc.code, 503) from None
        if result.get("ok") is not True or result.get("route") != route:
            raise GateError("route_mismatch", 503)
        cached = result.get("cached", False)
        if type(cached) is not bool or (cached and (purpose != "model" or "scope" not in request)):
            raise GateError("route_mismatch", 503)
        return cached

    async def for_request(self, ref, *, reuse=True):
        try:
            route = self.remembered(ref)
            scope = self._scope(route, ref) if reuse else None
            cached = await self.guard(route, "model", scope=scope)
            if route != self.remembered(ref) or (scope and scope != self._scope(route, ref)):
                raise GateError("route_mismatch", 503)
            return cached
        except BaseException:
            self.invalidate()
            raise

    async def for_binding(self, ref, row):
        if self.queue.get(PENDING):
            raise GateError("route_busy")
        route = self.verify_account(ref, row)
        await self.guard(route, "bind")

    def before_clear(self, rid, accounts):
        if not legal(rid):
            raise GateError("route_missing")
        for row in accounts:
            if route_of(row) in (rid,"unknown"):
                raise GateError("route_in_use")

    async def rebind(self, call, path, ref, row, route):
        if not legal(route):
            raise GateError("route_missing", 400)
        if (type(row.get("enabled")) is not bool or not all(
            type(row.get(k)) is str and row[k].strip() for k in ("locale", "timezone"))
            or type(row.get("note","")) is not str):
            raise GateError("route_metadata")
        await self.guard(route, "bind")
        new = dict(label=row["id"], enabled=row["enabled"], note=row.get("note",""),
                   locale=row["locale"], timezone=row["timezone"], proxy=url(route))
        self.queue.epoch += 1
        self.serial += 1
        # Fail closed on interruption, ambiguous PUT or stale read-back. Only a
        # verified PUT can reopen this account; never retry it automatically.
        self.queue.set(key(ref), "unknown")
        try:
            updated = (await call("PUT", path, 200, new)).get("account") or {}
            result = await call("GET", "/api/accounts")
            again = [r for r in result.get("accounts") or [] if r.get("id") == row["id"]]
            if len(again) != 1:
                raise GateError("route_mismatch")
            for check in (updated, again[0]):
                if (check.get("id") != row["id"] or check.get("proxy") != url(route)
                        or route_of(check) != route):
                    raise GateError("route_mismatch")
        finally:
            self.serial += 1
        self.queue.set(key(ref), route)
        return {"ok":True, "route":route}
