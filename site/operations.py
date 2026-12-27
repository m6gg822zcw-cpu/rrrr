"""Authenticated control plane. No saved Google or administrator sessions."""

import asyncio
import json
import native
import re
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from dispatch import Dispatch, GateError, model_id, trial
from inspector import Inspector
from netcheck import NetChecks
from vitals import Vitals


class Console:
    def __init__(self, folder: Path, key: bytes, network_key: bytes):
        self.queue = Dispatch(folder, key)
        self.logs = Inspector(folder)
        self.health = Vitals(folder)
        self.net = NetChecks(folder, network_key)
        self.stats = self.health.sample()
        self.known = set()
        self.inflight = set()

    def monitoring(self):
        return self.queue.get("monitor") == "on"

    def set_alarm(self, code):
        if not self.queue.get("pause"):
            self.queue.pause(code)
        self.health.update(
            "dispatch",
            "critical",
            "聊天转发已暂停",
            {
                "studio_429": "指定账号出现限流。等待额度恢复后再手动继续。",
                "studio_401": "上游授权失效，请核实登录。",
                "studio_403": "账号被拒绝，请在账号页查看权限及验证状态。",
                "account": "绑定账号未就绪或模型目录异常，请检查账号状态。",
                "manual": "管理员已暂停新请求。",
            }.get(code, "上游连续故障，请检查服务。"),
            True,
        )

    def delivered(self, status, reason):
        if status == 200:
            self.queue.failures = 0
        elif status in (401, 403, 429):
            self.set_alarm("studio_" + str(status))
        elif status >= 500:
            self.queue.failures += 1
            if self.queue.failures >= 3:
                self.set_alarm("errors")

    def account_report(self, profiles, binding):
        self.queue.enrich(profiles)
        flagged = set()
        for p in profiles:
            if (
                p["state"] in ("auth_required", "restricted", "verify", "cooldown")
                or p["catalog_error"]
            ):
                flagged.add(p["ref"])
                label = {
                    "auth_required": "需重新登录",
                    "verify": "需验证",
                    "cooldown": "冷却中",
                    "restricted": "受限",
                }.get(p["state"], "模型目录异常")
                self.health.update(
                    "profile." + p["ref"],
                    "warn",
                    "账号 " + p["ref"][:5].upper() + " " + label,
                    "在账号页核对状态，不会自动切换账号。",
                    True,
                )
        if not self.known:
            self.known.update(
                e["key"][8:]
                for e in self.health.events()
                if e["active"] and e["key"].startswith("profile.")
            )
        for ref in self.known - flagged:
            self.health.update("profile." + ref, "warn", "", "", False)
        self.known = flagged
        if binding and (
            binding in flagged
            or not any(
                a["ref"] == binding and a["state"] != "disabled" for a in profiles
            )
        ):
            self.set_alarm("account")

    async def probe(self, code):
        row = await self.net.probe(code)
        bad = row["ok"] is False
        slow = row["ok"] is True and (row["ms"] or 0) > 1200
        self.health.update(
            "net." + code,
            "critical" if bad else "warn",
            "网络检测失败" if bad else "网络耗时偏高",
            "请在网络页检查对应的诊断连接。没有自动切换出口。",
            bool(bad or slow),
        )
        return row

    async def run(self):
        while True:
            try:
                self.stats = self.health.sample()
                self.health.update("monitor.error", "warn", "", "", False)
                await self.health.mail()
            except Exception:
                with suppress(Exception):
                    self.health.update(
                        "monitor.error",
                        "warn",
                        "采集暂不可用",
                        "请检查数据目录和资源授权。",
                        True,
                    )
            await asyncio.sleep(15)

    async def diagnostics(self):
        while True:
            try:
                if self.monitoring():
                    due = self.net.due()
                    for i in range(0, len(due), 3):
                        if not self.monitoring():
                            break
                        await asyncio.gather(
                            *(self.probe(k) for k in due[i : i + 3]),
                            return_exceptions=False,
                        )
                    self.health.update("monitor.net", "warn", "", "", False)
            except Exception:
                with suppress(Exception):
                    self.health.update(
                        "monitor.net",
                        "warn",
                        "网络监控暂不可用",
                        "请检查诊断记录和密钥。",
                        True,
                    )
            await asyncio.sleep(15)

    @asynccontextmanager
    async def lifespan(self, app):
        for rec in self.logs.recent():
            if not rec["status"]:
                self.logs.finish(rec["id"], 503, "interrupted", rec["elapsed_ms"])
        tasks = [asyncio.create_task(fn()) for fn in (self.run, self.diagnostics)]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.logs.close()
            self.health.close()

    def generation_settings(self):
        raw = self.queue.get("generation_v1")
        if not raw:
            return dict(revision=0, default="client", models={}, single=[], catalog={})
        try:
            saved = json.loads(raw)
            if (type(saved) is dict and type(saved["revision"]) is int and saved["default"] in native.THINKING_MODES
                    and type(saved["models"]) is dict and type(saved["single"]) is list and type(saved["catalog"]) is dict):
                return saved
        except (TypeError, KeyError, ValueError):
            pass
        raise GateError("generation_settings", 503)

    def public_generation(self):
        saved = self.generation_settings()
        valid = {k["id"] for k in self.queue.keys()}
        return {k:v for k,v in saved.items() if k != "catalog" and k != "single"} | {
            "single": [k for k in saved["single"] if k in valid],
            "capabilities": len(saved["catalog"])
        }

    def set_generation(self, obj, catalog):
        if (not isinstance(obj,dict) or set(obj)!={"revision","default","models","single"}
            or type(obj["revision"]) is not int or obj["default"] not in native.THINKING_MODES
            or type(obj["models"]) is not dict or len(obj["models"])>256
            or any(not model_id(k) or v not in native.THINKING_MODES for k,v in obj["models"].items())
            or type(obj["single"]) is not list or len(obj["single"])>128
            or not all(isinstance(k,str) and re.fullmatch("[0-9a-f]{24}",k) for k in obj["single"])):
            raise GateError("generation_settings",400)
        old=self.generation_settings()
        if obj["revision"]!=old["revision"]:
            raise GateError("model_stale")
        ids=set(obj["single"])
        if len(ids)!=len(obj["single"]) or not ids.issubset({k["id"] for k in self.queue.keys()}):
            raise GateError("generation_settings",400)
        revision=old["revision"]+1
        saved=dict(obj, revision=revision, catalog=catalog)
        self.queue.set("generation_v1",json.dumps(saved,ensure_ascii=False,separators=(",",":")))
        for changed in ids.symmetric_difference(old["single"]):
            self.queue.context.clear("key:"+changed)
        return {"ok":True, "revision":revision,"capabilities":len(catalog)}

    def panel(self):
        return dict(
            release="3.3.0",
            model_policy=self.queue.model_policy(),
            generation=self.public_generation(),
            keys=self.queue.keys(),
            legacy_enabled=self.queue.legacy_enabled(),
            metrics=self.stats,
            events=self.health.events(),
            mail=self.health.mail_state(),
            net={**self.net.snapshot(), "enabled": self.monitoring()},
            queue=self.queue.summary(),
            traces=self.logs.recent(),
        )

    async def action(self, op, o, bound, live):
        # No arbitrary URLs, session contents or account credentials accepted.
        if op == "context_clear":
            if set(o)!={"id"} or type(o["id"]) is not str or o["id"] not in {k["id"] for k in self.queue.keys()}:
                raise GateError("key_fields",400)
            return {"ok":True,"count":self.queue.context.clear("key:"+o["id"])}
        if op == "alerts":
            return {"count": self.health.ack(o.get("id"))}
        if op in ("model_catalog", "model_access"):
            result=self.queue.save_models(op, o)
            if op=="model_access":
                self.queue.context.clear(o["subject"])
            return result
        if op == "key_create":
            if set(o) == {"name", "days", "allowed", "revision"}:
                if type(o["revision"]) is not int:
                    raise GateError("model_config", 400)
                return self.queue.create_key(**o)
            if set(o) != {"name", "days"}:
                raise GateError("key_fields", 400)
            return self.queue.create_key(o["name"], o["days"])
        elif op == "key_toggle":
            if set(o) != {"id", "enabled"}:
                raise GateError("key_fields", 400)
            self.queue.toggle_key(o["id"], o["enabled"])
        elif op == "key_revoke":
            if set(o) != {"id"}:
                raise GateError("key_fields", 400)
            self.queue.revoke_key(o["id"])
        elif op == "key_legacy":
            if set(o) != {"enabled"} or type(o["enabled"]) is not bool:
                raise GateError("key_fields", 400)
            self.queue.set("legacy_key_access", "on" if o["enabled"] else "off")
            if not o["enabled"]: self.queue.context.clear("master")
        elif op == "profile":
            ref = o.get("ref")
            if not any(ref == a["ref"] for a in await live()):
                raise GateError("missing", 404)
            self.queue.alias(ref, o.get("nick", ""), o.get("group", ""))
        elif op == "precheck":
            profiles = await live()
            return {
                "ok": True,
                "count": len(profiles),
                "protected": self.stats["protected"],
            }
        elif op == "network":
            if o.get("op") not in ("add", "rename", "delete"):
                raise GateError("action", 400)
            result = self.net.edit(o)
            if o["op"] == "delete":
                self.health.update("net." + o["id"], "warn", "", "", False)
            return result
        elif op == "probe":
            if not self.monitoring():
                raise GateError("monitor_off")
            return await self.probe(o["id"])
        elif op == "monitor":
            if type(o.get("enabled")) != bool:
                raise GateError("action", 400)
            self.queue.set("monitor", "on" if o["enabled"] else "off")
        elif op == "trial":
            if set(o) != {"size", "jobs", "turns"}:
                raise GateError("trial_fields", 400)
            return trial(**o)
        elif op == "pause":
            if o.get("pause") is True:
                self.queue.pause("manual")
            elif o.get("pause") is False:
                if bound and not any(
                    a["ref"] == bound and a["selectable"] for a in await live()
                ):
                    raise GateError("unavailable")
                if self.stats["protected"]:
                    raise GateError("memory_protection", 503)
                self.queue.resume()
                self.health.update("dispatch", "critical", "", "", False)
            else:
                raise GateError("action", 400)
        elif op == "issue":
            if not bound or o.get("ref") != bound:
                raise GateError("binding_changed")
            return {"token": self.queue.create_session(bound, o.get("title"))}
        elif op == "revoke":
            self.queue.revoke(o["id"])
        elif op == "detail":
            ident = o.get("id")
            if type(ident) != str or not re.fullmatch(r"[a-f0-9]{24}", ident):
                raise GateError("missing", 404)
            record = self.logs.detail(ident)
            if record is None:
                raise GateError("missing", 404)
            return record
        elif op == "clear":
            if o.get("confirm") is not True:
                raise GateError("confirm", 400)
            if self.queue.lock.locked() or self.queue.waiting:
                raise GateError("busy")
            return {"deleted": self.logs.clear()}
        else:
            raise GateError("action", 404)
        return {"ok": True}
