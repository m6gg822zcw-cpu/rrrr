"""YunDu 3.2. Stable private CONNECT listeners. No plaintext proxy URL in Studio."""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import re
import socket
import time
from contextlib import suppress

from proxy_transport import ProxyError, _dns_name, _public_ipv4

DEFAULT = "default"
MAX_ACTIVE = 32
# Below the Linux ephemeral range. Not host ports. Retired IDs are never reassigned.
FIRST = 10000
LAST = 19999
PUBLIC = ("configured", "active", "status", "kind", "ip", "port", "tls_name",
          "has_auth", "exit_ip", "expected_ip", "checked_at", "revision", "tunnels",
          "denied", "id", "label", "last_login", "last_model", "pinned_ip", "model_ttl_s")


def legal(route):
    return type(route) is str and (route == DEFAULT or (
        re.fullmatch(r"[1-9][0-9]{0,4}", route) is not None and int(route) <= LAST))


def port(route):
    if not legal(route):
        raise ProxyError("route_missing")
    return 3128 if route == DEFAULT else FIRST + int(route)


def url(route):
    return "http://egress:" + str(port(route))


def route_of(row):
    """Account metadata is trusted only for an exact private listener.

    An empty override on legacy accounts inherits the pinned global proxy.
    Unknown proxies must never be mapped to the default by guesswork.
    """
    direct = row.get("proxy", "")
    effective = row.get("egress", "")
    if type(direct) is not str or type(effective) is not str:
        return "unknown"
    if direct in ("", url(DEFAULT)) and effective == url(DEFAULT):
        return DEFAULT
    match = re.fullmatch(r"http://egress:([0-9]{5})", direct)
    if match and effective == direct:
        rid = str(int(match[1]) - FIRST)
        if legal(rid) and url(rid) == direct:
            return rid
    return "unknown"


async def resolve_endpoint(params):
    """Resolve once, vet every A result and persist the numerical dial target."""
    host = params.get("ip")
    if _public_ipv4(host):
        return ""
    if not _dns_name(host):
        raise ProxyError("proxy_target")
    host = host.lower()
    try:
        async with asyncio.timeout(4):
            rows = await asyncio.get_running_loop().getaddrinfo(
                host + ".", None, family=socket.AF_INET, type=socket.SOCK_STREAM)
        ips = [r[4][0] for r in rows]
    except (TimeoutError, OSError, ValueError, UnicodeError):
        raise ProxyError("proxy_route") from None
    if not ips or not all(_public_ipv4(ip) for ip in ips):
        raise ProxyError("proxy_target")
    params["ip"] = ips[0]
    if params.get("kind") == "https" and not params.get("tls_name"):
        params["tls_name"] = host
    return host


class Routes:
    """One broker per saved route. Socket API is private to the console."""
    def __init__(self, path, master, broker, store, listen=asyncio.start_server):
        self.path, self.master = path, master
        self.broker, self.store, self.listen = broker, store, listen
        # Compose opts in explicitly. Legacy/invalid settings mean always probe.
        ttl = os.getenv("YUNDU_PROBE_TTL_S", "0")
        self.model_ttl = int(ttl) if re.fullmatch(r"[0-9]|10", ttl) else 0
        self.mutating = asyncio.Lock()
        self.listeners = {}
        self.routes = {DEFAULT: self._slot(DEFAULT)}
        self.next_id = 1
        for entry in path.parent.glob("route-*.enc"):
            rid = entry.stem[6:]
            if not legal(rid) or rid == DEFAULT:
                raise RuntimeError("Unsupported private route state")
            self.next_id = max(self.next_id, int(rid)+1)
            slot = self._slot(rid)
            if slot.cfg:
                self.routes[rid] = slot
        if len(self.routes) > MAX_ACTIVE + 1:
            raise RuntimeError("Too many active routes")
        self.limiter = asyncio.Semaphore(4)

    def _slot(self, rid):
        if rid == DEFAULT:
            store = self.store(self.path, self.master)
        else:
            key = hmac.digest(self.master, b"Yundu.Route.v1:" + rid.encode(), "sha256")
            store = self.store(self.path.with_name("route-" + rid + ".enc"), key)
        slot = self.broker(store)
        slot.last_login = slot.last_model = 0
        return slot

    def _view(self, rid, slot):
        view = slot.summary()
        return dict(view, id=rid, label=slot.store.label or ("默认出口" if rid == DEFAULT else "线路 " + rid),
                    ip=slot.store.host or view["ip"], pinned_ip=view["ip"],
                    last_login=slot.last_login, last_model=slot.last_model)

    def summary(self):
        return dict(self._view(DEFAULT, self.routes[DEFAULT]), model_ttl_s=self.model_ttl,
                    routes=[self._view(r,s) for r,s in self.routes.items()])

    async def _start(self, rid, slot):
        self.listeners[rid] = await self.listen(slot.handle, "0.0.0.0", port(rid), limit=16384)

    async def start(self):
        for rid, slot in self.routes.items():
            await self._start(rid, slot)

    async def _stop(self, rid, slot):
        server = self.listeners.pop(rid, None)
        if server:
            server.close()
        slot.close_all()
        if server:
            await server.wait_closed()

    async def close(self):
        for rid, slot in list(self.routes.items()):
            await self._stop(rid, slot)

    async def periodic(self):
        async def check(slot):
            async with self.limiter:
                if slot.cfg and (not slot.checked or (slot.state == "ready" and
                        time.monotonic() - slot.last_check >= 60)):
                    await slot.verify()
        while True:
            await asyncio.gather(*(check(s) for s in list(self.routes.values())))
            await asyncio.sleep(5)

    def _identity(self, rid, slot):
        # Cover the pinned IP, route revision and the exact effective proxy
        # settings without retaining a second copy of its credentials.
        values = [rid, slot.rev, slot.expected, slot.cfg]
        return hmac.digest(self.master, b"Yundu.Probe.v1:" +
                           json.dumps(values, sort_keys=True).encode(), "sha256")

    async def _guard(self, rid, slot, payload):
        purpose = payload.get("purpose")
        scope = payload.get("scope")
        scoped = (purpose == "model" and set(payload) == {"purpose", "scope"} and
                  isinstance(scope, str) and re.fullmatch(r"[a-f0-9]{64}", scope))
        if (set(payload) != {"purpose"} and not scoped) or purpose not in ("model","login","bind","refresh"):
            raise ProxyError("proxy_fields")
        if not slot.cfg:
            raise ProxyError("egress_empty")
        if slot.state != "ready":
            raise ProxyError("probe_failed")
        identity = self._identity(rid, slot)
        async with asyncio.timeout(23):
            while slot.lock.locked():
                await asyncio.sleep(.05)
            if slot.state != "ready" or slot is not self.routes.get(rid):
                raise ProxyError("probe_failed")
            if identity != self._identity(rid, slot):
                raise ProxyError("egress_changed")
            # Nothing can interleave between checking the broker lock, comparing
            # this in-memory receipt and returning it. Never refresh its clock.
            receipt = (scope, identity, slot.last_check)
            if (scoped and self.model_ttl and slot.model_receipt == receipt
                    and slot.exit == slot.expected and _public_ipv4(slot.expected)
                    and 0 <= time.monotonic() - slot.last_check < self.model_ttl):
                return dict(ok=True, route=rid, cached=True,
                            exit_ip=slot.exit, checked_at=slot.checked)
            result = await slot.action("egress_check", {})
            if (slot is not self.routes.get(rid) or identity != self._identity(rid, slot)
                    or slot.state != "ready" or slot.exit != slot.expected):
                raise ProxyError("egress_changed")
            if purpose == "model":
                slot.last_model = result["checked_at"]
                if scoped and self.model_ttl:
                    slot.model_receipt = (scope, identity, slot.last_check)
            if purpose == "login":
                slot.last_login = result["checked_at"]
            return dict(result, route=rid, cached=False)

    async def action(self, op, form):
        if type(form) is not dict:
            raise ProxyError("proxy_fields")
        payload = dict(form)
        rid = payload.pop("route", DEFAULT)
        create = rid == "new" and op in ("egress_save", "egress_test")
        if not create and (not legal(rid) or rid not in self.routes):
            raise ProxyError("route_missing")
        if op == "route_guard":
            slot = self.routes[rid]
            try:
                return await self._guard(rid, slot, payload)
            except BaseException:
                slot.model_receipt = None
                raise

        if op == "egress_check":
            return dict(await self.routes[rid].action(op,payload), route=rid)
        if op not in ("egress_save", "egress_clear", "egress_test"):
            raise ProxyError("proxy_fields")
        if self.mutating.locked():
            raise ProxyError("egress_busy")
        async with self.mutating:
            if create:
                if len(self.routes) >= MAX_ACTIVE+1 or self.next_id > LAST:
                    raise ProxyError("route_limit")
                rid = str(self.next_id)
                slot = self._slot(rid)
                if payload.pop("revision", "") != "" or slot.cfg:
                    raise ProxyError("egress_changed")
                if op == "egress_save":
                    payload["revision"] = slot.rev
            else:
                slot = self.routes[rid]
                slot.model_receipt = None
            extra = {}
            if op != "egress_clear":
                label = payload.pop("label", "") or slot.store.label or ("默认出口" if rid == DEFAULT else "线路 "+rid)
                pin = payload.pop("expected_ip", "")
                if type(label) is not str or not re.fullmatch(r"[\w .\-]{1,24}", label) or not label.strip():
                    raise ProxyError("proxy_fields")
                if pin != "" and not _public_ipv4(pin):
                    raise ProxyError("proxy_fields")
                if op == "egress_test":
                    payload.pop("revision", None)
                # Editing with an empty target never silently changes a saved pin.
                extra = dict(expected=pin or slot.expected, label=label.strip(),
                             host=await resolve_endpoint(payload))
            opened = create and op == "egress_save"
            if opened:
                await self._start(rid, slot)
            try:
                result = await slot.action(op, payload, **extra)
            except BaseException:
                if opened:
                    await self._stop(rid, slot)
                raise
            if opened:
                self.routes[rid] = slot
                self.next_id += 1
            if op != "egress_test":
                slot.last_login = slot.last_model = 0
            if op == "egress_clear" and rid != DEFAULT:
                del self.routes[rid]
                await self._stop(rid, slot)
            return dict(result, route=rid)
