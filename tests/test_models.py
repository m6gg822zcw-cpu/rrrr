"""Exercise the same authenticated HTTP routes as the console and downstream clients.

The process never opens a real server or queries an account. Each test has a fresh
temporary database and a synthetic Studio transport. No model is invoked.
"""
import asyncio
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "site"))
import gateway


ORIGIN = "https://console.example.invalid"
PRO, FLASH, OFF = "gemini-pro", "gemini-flash", "gemini-disabled"
ALIAS = "云渡-Pro"
CATALOG = [
    {"id": PRO, "alias": ALIAS, "enabled": True},
    {"id": FLASH, "alias": "", "enabled": True},
    {"id": OFF, "alias": "", "enabled": False},
]
CHAT = "/v1/chat/completions"
MESSAGES = [{"role": "user", "content": "Do not rewrite " + PRO}]
CONTENTS = [{"role": "user", "parts": [{"text": "Hello"}]}]


def auth(key):
    return {"authorization": "Bearer " + key}


class ModelAccess(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "binding.json"
        self.master = "sk-" + secrets.token_urlsafe(32)
        self.admin = {"x-yundu": "1", "origin": ORIGIN,
                      "cookie": "aistudio_admin=" + secrets.token_urlsafe(20)}
        self.account = {"id": "demo@example.invalid", "enabled": True,
                        "state": "ready", "callable_models": [PRO, FLASH, OFF]}
        self.calls = []
        self.catalog_reply = None
        self.create_app()
        self.ref = (await self.summary())["accounts"][0]["ref"]
        result = await self.client.post("/api/nebula/binding", headers=self.admin,
                                        json={"ref": self.ref, "ack": True})
        self.assertEqual(result.status_code, 200, result.text)
        created = await self.op("key_create", name="test", days=30)
        self.subject = "key:" + created["id"]
        self.key = created["token"]
        self.headers = auth(self.key)

    def create_app(self, mode="native"):
        with patch.dict(os.environ, YUNDU_CHAT_MODE=mode):
            app = gateway.make_app(self.master, ORIGIN, self.state,
                                   transport=httpx.MockTransport(self.studio))
        app.state.ops.stats["protected"] = False
        self.queue = app.state.ops.queue
        self.client = httpx.AsyncClient(base_url=ORIGIN, transport=httpx.ASGITransport(app=app))
        self.addAsyncCleanup(self.client.aclose)

    def studio(self, request):
        """Return the upstream protocol's real shape and record data-plane calls."""
        path = request.url.path
        if path.startswith("/api/"):
            self.assertEqual(request.headers.get("cookie"), self.admin["cookie"])
            answer = {
                "/api/auth/session": {"enabled": True, "authenticated": True},
                "/api/status": {"ready": True, "running": True},
                "/api/accounts": {"accounts": [self.account]},
                "/api/accounts/tasks": {"tasks": []},
            }[path]
            return httpx.Response(200, json=answer)
        self.assertEqual(request.headers["x-aistudio-account"], self.account["id"])
        self.assertNotIn("cookie", request.headers)
        self.calls.append(request)
        anth = "x-api-key" in request.headers
        gem = "x-goog-api-key" in request.headers
        if request.method == "GET":
            if self.catalog_reply is not None:
                return httpx.Response(200, json=self.catalog_reply)
            def describe(model):
                if gem:
                    return {"name": "models/" + model, "displayName": model,
                            "supportedGenerationMethods": ["generateContent"]}
                if anth:
                    return {"id": model, "display_name": model, "type": "model"}
                return {"id": model, "object": "model", "owned_by": "studio"}
            if path.endswith("/models"):
                rows = [describe(model) for model in self.account["callable_models"]]
                if gem:
                    obj = {"models": rows}
                elif anth:
                    obj = {"data": rows, "has_more": False, "first_id": PRO, "last_id": OFF}
                else:
                    obj = {"object": "list", "data": rows}
            else:
                obj = describe(path.rsplit("/", 1)[-1])
            return httpx.Response(200, json=obj)
        data = json.loads(request.content)
        if path.endswith("countTokens"):
            return httpx.Response(200, json={"totalTokens": 12})
        if path.endswith(("count_tokens", "input_tokens")):
            return httpx.Response(200, json={"input_tokens": 12})
        if gem:
            model = path.rsplit("/", 1)[-1].split(":")[0]
            reply = {"modelVersion": model, "candidates": [{"finishReason": "STOP",
                                                            "content": CONTENTS[0]}]}
            if path.endswith(":streamGenerateContent"):
                if request.url.query == b"alt=sse":
                    return self.sse(reply)
                return httpx.Response(200, json=[reply])
            return httpx.Response(200, json=reply)
        if data.get("stream"):
            if anth:
                return self.sse({"type": "message_start", "message": {"model": data["model"]}},
                                {"type": "message_stop"})
            if path == "/v1/responses":
                return self.sse({"type": "response.created", "response": {"model": data["model"]}},
                                {"type": "response.completed", "response": {"model": data["model"]}})
            return self.sse({"model": data["model"], "choices": [{"delta": {"content": PRO}}]},
                            done=True)
        return httpx.Response(200, json={"model": data["model"], "text": PRO})

    @staticmethod
    def sse(*events, done=False):
        payload = b"".join(b"data: " + json.dumps(obj).encode() + b"\n\n" for obj in events)
        if done:
            payload += b"data: [DONE]\n\n"
        return httpx.Response(200, content=payload, headers={"content-type": "text/event-stream"})

    async def summary(self):
        res = await self.client.get("/api/nebula/summary", headers=self.admin)
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    async def op(self, operation, *, status=200, **fields):
        res = await self.client.post("/api/nebula/ops/" + operation, headers=self.admin, json=fields)
        self.assertEqual(res.status_code, status, res.text)
        return res.json()

    async def edit(self, name, **fields):
        revision = (await self.summary())["model_policy"]["revision"]
        res = await self.op(name, revision=revision, **fields)
        self.assertTrue(res["ok"])
        self.assertGreater(res["revision"], revision)

    async def allow(self, allowed, subject=None):
        await self.edit("model_access", subject=subject or self.subject, allowed=allowed)

    async def ids(self, key=None):
        res = await self.client.get("/v1/models", headers=auth(key or self.key))
        self.assertEqual(res.status_code, 200, res.text)
        self.assertIn("no-store", res.headers["cache-control"])
        return [row["id"] for row in res.json()["data"]]

    async def post_chat(self, model, **extra):
        return await self.client.post(CHAT, headers=self.headers,
                                      json={"model": model, "messages": MESSAGES, **extra})

    async def test_unconfigured_preserves_original_native_bytes(self):
        self.assertEqual(await self.ids(), [PRO, FLASH, OFF])
        raw = b'{ "model":"studio-future", "messages": [{"role":"user","content":"ok"}], "temperature": 0.10 }'
        res = await self.client.post(CHAT, headers={**self.headers, "content-type": "application/json"},
                                     content=raw)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(self.calls[-1].content, raw)

    async def test_mixed_catalog_metadata_and_mismatched_detail_fail_closed(self):
        await self.edit("model_catalog", models=CATALOG)
        await self.allow([PRO])
        self.catalog_reply = {
            "object": "list", "total": 5,
            "data": [None, {"id": OFF}, {"id": PRO, "display_name": PRO, "root": PRO,
                                              "parent": FLASH, "created": 1729},
                     {"id": PRO}, {"id": FLASH}],
        }
        res = await self.client.get("/v1/models", headers=self.headers)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["total"], 1)
        self.assertEqual(res.json()["data"], [{"id": ALIAS, "display_name": ALIAS, "created": 1729}])
        self.catalog_reply = {"object": "model", "id": FLASH}
        res = await self.client.get("/v1/models/" + ALIAS, headers=self.headers)
        self.assertEqual(res.status_code, 502)
        self.assertNotIn(FLASH, res.text)

    async def test_duplicate_selectors_denied_and_selector_only_replaced(self):
        await self.edit("model_catalog", models=CATALOG)
        await self.allow([PRO])
        headers = {**self.headers, "content-type": "application/json"}
        literal = json.dumps(ALIAS).encode()
        msg = b'{"role":"user","content":' + literal + b'}'
        raw = b'{ "messages": [ ' + msg + b' ], "temperature": 0.400, "model": ' + literal + b' }'
        res = await self.client.post(CHAT, headers=headers, content=raw)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(self.calls[-1].content, raw.removesuffix(literal + b' }') + b'"gemini-pro" }')
        before = len(self.calls)
        for extra in (b'"model"', b'"Model"'):
            duplicate = raw[:-1] + b', ' + extra + b': "gemini-flash"}'
            res = await self.client.post(CHAT, headers=headers, content=duplicate)
            self.assertIn(res.status_code, (400, 403, 422), res.text)
        self.assertEqual(len(self.calls), before)

    async def test_large_catalog_and_unknown_new_upstream_model(self):
        rows = [dict(id=f"gemini-model-{i}", alias=f"模型-{i}", enabled=True) for i in range(96)]
        self.account["callable_models"] = [r["id"] for r in rows]
        await self.edit("model_catalog", models=rows)
        self.account["callable_models"].append("gemini-future")
        self.assertCountEqual(await self.ids(), [r["alias"] for r in rows])
        self.assertEqual((await self.post_chat("gemini-future")).status_code, 403)

    async def test_aliases_and_visibility_across_catalog_formats(self):
        await self.edit("model_catalog", models=CATALOG)
        await self.allow([PRO, OFF])
        for header, base, field, ident, prefix in (
            (self.headers, "/v1/models", "data", "id", ""),
            ({"x-api-key": self.key}, "/v1/models", "data", "id", ""),
            ({"x-goog-api-key": self.key}, "/v1beta/models", "models", "name", "models/"),
        ):
            with self.subTest(base=base, field=field, auth=list(header)):
                res = await self.client.get(base, headers=header)
                self.assertEqual(res.status_code, 200, res.text)
                self.assertEqual([m[ident] for m in res.json()[field]], [prefix + ALIAS])
                self.assertNotIn(OFF, res.text)
                self.assertNotIn(PRO, res.text)
                res = await self.client.get(base + "/" + ALIAS, headers=header)
                self.assertEqual(res.status_code, 200, res.text)
                self.assertEqual(res.json()[ident], prefix + ALIAS)
                self.assertNotIn(PRO, res.text)
                self.assertEqual(self.calls[-1].url.path, base + "/" + PRO)
                for hidden in (PRO, FLASH, OFF):
                    res = await self.client.get(base + "/" + hidden, headers=header)
                    self.assertEqual(res.status_code, 403)

    async def test_other_keys_inherit_global_rules_and_empty_means_none(self):
        await self.edit("model_catalog", models=CATALOG)
        await self.allow([])
        self.assertEqual(await self.ids(), [])
        self.assertEqual((await self.post_chat(ALIAS)).status_code, 403)
        ref = await self.op("issue", ref=self.ref, title="fixed")
        session = (await self.summary())["queue"]["sessions"][0]
        subject = "session:" + session["id"]
        self.assertCountEqual(await self.ids(ref["token"]), [ALIAS, FLASH])
        await self.allow([FLASH], subject)
        await self.allow([PRO], "master")
        self.assertEqual(await self.ids(ref["token"]), [FLASH])
        self.assertEqual(await self.ids(self.master), [ALIAS])
        before = len(self.calls)
        for key, forbidden in ((self.master, FLASH), (ref["token"], ALIAS)):
            denied = await self.client.post(CHAT, headers=auth(key),
                                            json={"model": forbidden, "messages": MESSAGES})
            self.assertEqual(denied.status_code, 403)
        self.assertEqual(len(self.calls), before)
        self.assertEqual(await self.ids(), [])
        await self.allow(None)
        self.assertCountEqual(await self.ids(), [ALIAS, FLASH])
        await self.op("revoke", id=session["id"])
        snapshot = await self.summary()
        self.assertNotIn(subject, snapshot["model_policy"]["limits"])
        res = await self.client.get("/v1/models", headers=auth(ref["token"]))
        self.assertEqual(res.status_code, 401)

    async def test_create_restricted_then_restart_rename_and_revoke(self):
        await self.edit("model_catalog", models=CATALOG)
        rev = (await self.summary())["model_policy"]["revision"]
        issued = await self.op("key_create", name="restricted", days=0, allowed=[PRO], revision=rev)
        self.assertEqual(await self.ids(issued["token"]), [ALIAS])
        self.create_app()
        self.assertEqual(await self.ids(issued["token"]), [ALIAS])
        changed = [dict(row, alias="Studio-Plus") if row["id"] == PRO else row for row in CATALOG]
        await self.edit("model_catalog", models=changed)
        self.assertEqual(await self.ids(issued["token"]), ["Studio-Plus"])
        self.assertEqual((await self.post_chat(ALIAS)).status_code, 403)
        self.assertNotIn(issued["token"], json.dumps(await self.summary()))
        await self.op("key_revoke", id=issued["id"])
        self.assertNotIn("key:" + issued["id"], (await self.summary())["model_policy"]["limits"])

    async def test_enforcement_across_generation_and_count_routes(self):
        await self.edit("model_catalog", models=CATALOG)
        await self.allow([PRO])
        for route, payload, headers in (
            (CHAT, {"messages": MESSAGES}, self.headers),
            ("/v1/responses", {"input": "hello"}, self.headers),
            ("/v1/responses/compact", {"input": "hello"}, self.headers),
            ("/v1/responses/input_tokens", {"input": "hello"}, self.headers),
            ("/v1/messages", {"messages": MESSAGES, "max_tokens": 20}, {"x-api-key": self.key}),
            ("/v1/messages/count_tokens", {"messages": MESSAGES}, {"x-api-key": self.key}),
        ):
            with self.subTest(route=route):
                before = len(self.calls)
                for hidden in (PRO, "models/" + PRO, FLASH, OFF, "studio-other"):
                    res = await self.client.post(route, headers=headers, json=dict(payload, model=hidden))
                    self.assertEqual(res.status_code, 403, res.text)
                self.assertEqual(len(self.calls), before)
                res = await self.client.post(route, headers=headers, json=dict(payload, model=ALIAS))
                self.assertEqual(res.status_code, 200, res.text)
                sent = json.loads(self.calls[-1].content)
                self.assertEqual(sent["model"], PRO)
                self.assertEqual({k: sent[k] for k in payload}, payload)
                if route == "/v1/responses":
                    self.assertIs(sent["store"], False)
                if not route.endswith(("input_tokens", "/count_tokens")):
                    self.assertEqual(res.json()["model"], ALIAS)
                    self.assertEqual(res.json()["text"], PRO)
        self.assertFalse(self.queue.get("pause"))

    async def test_gemini_path_mapping_and_hidden_routes(self):
        await self.edit("model_catalog", models=CATALOG)
        await self.allow([PRO])
        headers = {"x-goog-api-key": self.key}
        for version in ("v1", "v1beta"):
            for action in ("generateContent", "countTokens", "streamGenerateContent", "streamGenerateContent?alt=sse"):
                with self.subTest(version=version, action=action):
                    base = f"/{version}/models/"
                    before = len(self.calls)
                    for hidden in (PRO, FLASH, OFF):
                        res = await self.client.post(base + hidden + ":" + action, headers=headers,
                                                     json={"contents": CONTENTS})
                        self.assertEqual(res.status_code, 403, res.text)
                    self.assertEqual(len(self.calls), before)
                    res = await self.client.post(base + ALIAS + ":" + action, headers=headers,
                                                 json={"contents": CONTENTS})
                    self.assertEqual(res.status_code, 200, res.text)
                    self.assertEqual(self.calls[-1].url.raw_path.decode(), base + PRO + ":" + action)
                    self.assertEqual(json.loads(self.calls[-1].content)["contents"], CONTENTS)
                    if action != "countTokens":
                        if action.endswith("?alt=sse"):
                            self.assertTrue(res.text.startswith("data: "))
                            item = json.loads(res.text[6:].strip())
                        else:
                            doc = res.json()
                            item = doc[0] if isinstance(doc, list) else doc
                        self.assertEqual(item["modelVersion"], ALIAS)
                        self.assertEqual(item["candidates"][0]["content"], CONTENTS[0])

    async def test_gemini_conflicting_body_never_routes_hidden_model(self):
        await self.edit("model_catalog", models=CATALOG)
        await self.allow([PRO])
        route = "/v1beta/models/" + ALIAS + ":countTokens"
        for name in ("generateContentRequest", "generate_content_request"):
            with self.subTest(name=name):
                data = {name: {"contents": CONTENTS, "model": "models/" + FLASH}}
                res = await self.client.post(route, headers={"x-goog-api-key": self.key}, json=data)
                self.assertIn(res.status_code, (400, 403, 422), res.text)
        self.assertFalse(self.calls)

    async def test_stream_preserves_events_and_user_content(self):
        await self.edit("model_catalog", models=CATALOG)
        res = await self.post_chat(ALIAS, stream=True)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertTrue(res.headers["content-type"].startswith("text/event-stream"))
        self.assertEqual(res.headers["x-accel-buffering"], "no")
        frames = [line[6:] for line in res.text.splitlines() if line.startswith("data: ")]
        self.assertEqual(frames[-1], "[DONE]")
        self.assertEqual(json.loads(frames[0])["model"], ALIAS)
        self.assertEqual(json.loads(frames[0])["choices"][0]["delta"]["content"], PRO)
        self.assertTrue(json.loads(self.calls[-1].content)["stream"])
        self.assertEqual(json.loads(self.calls[-1].content)["model"], PRO)

    async def test_stream_preserves_responders_and_maps_model_metadata(self):
        await self.edit("model_catalog", models=CATALOG)
        for path, headers, request, field, last in (
            ("/v1/messages", {"x-api-key": self.key},
             {"messages": MESSAGES, "max_tokens": 32}, "message", "message_stop"),
            ("/v1/responses", self.headers, {"input": "ok"}, "response", "response.completed"),
        ):
            with self.subTest(path=path):
                res = await self.client.post(path, headers=headers, json=dict(request, model=ALIAS, stream=True))
                self.assertEqual(res.status_code, 200, res.text)
                events = [json.loads(line[6:]) for line in res.text.splitlines() if line.startswith("data: ")]
                self.assertEqual(events[0][field]["model"], ALIAS)
                self.assertEqual(events[-1]["type"], last)
                self.assertNotIn(PRO, res.text)

    async def test_strict_and_tavo_resolve_alias_before_validation(self):
        await self.edit("model_catalog", models=CATALOG)
        await self.allow([PRO])
        for mode in ("strict", "tavo"):
            self.create_app(mode)
            with self.subTest(mode=mode):
                self.assertEqual(await self.ids(), [ALIAS])
                res = await self.post_chat(ALIAS)
                self.assertEqual(res.status_code, 200, res.text)
                self.assertEqual(json.loads(self.calls[-1].content)["model"], PRO)
                self.assertEqual((await self.post_chat(PRO)).status_code, 403)

    async def test_queued_request_rechecked_before_upstream(self):
        await self.edit("model_catalog", models=CATALOG)
        await self.allow([PRO])
        async with self.queue.lock:
            pending = asyncio.create_task(self.post_chat(ALIAS))
            async with asyncio.timeout(2):
                while not self.queue.waiting:
                    if pending.done():
                        self.fail((await pending).text)
                    await asyncio.sleep(.01)
            await self.allow([FLASH])
        reply = await asyncio.wait_for(pending, 2)
        self.assertIn(reply.status_code, (403, 409), reply.text)
        self.assertFalse(self.calls)
        self.assertFalse(self.queue.lock.locked())

    async def test_unrelated_grant_does_not_interrupt_queued_call(self):
        await self.edit("model_catalog", models=CATALOG)
        async with self.queue.lock:
            pending = asyncio.create_task(self.post_chat(ALIAS))
            async with asyncio.timeout(2):
                while not self.queue.waiting:
                    if pending.done():
                        self.fail((await pending).text)
                    await asyncio.sleep(.01)
            await self.allow([], subject="master")
        reply = await asyncio.wait_for(pending, 2)
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual(len(self.calls), 1)

    async def test_stale_restricted_key_creation_leaves_no_orphan(self):
        before = await self.summary()
        revision = before["model_policy"]["revision"]
        await self.edit("model_catalog", models=CATALOG)
        await self.op("key_create", status=409, name="race", days=30, allowed=[PRO], revision=revision)
        await self.op("key_create", status=400, name="bad", days=30, allowed=[PRO,PRO], revision=revision+1)
        after = await self.summary()
        self.assertEqual(after["keys"], before["keys"])
        self.assertEqual(after["model_policy"]["limits"], {})
        self.assertEqual(after["model_policy"]["revision"], revision+1)

    async def test_reset_catalog_does_not_remove_per_key_restrictions(self):
        await self.edit("model_catalog", models=CATALOG)
        await self.allow([PRO])
        await self.edit("model_catalog", models=[])
        self.assertEqual(await self.ids(), [PRO])
        self.assertEqual((await self.post_chat(FLASH)).status_code, 403)
        await self.allow(None)
        self.assertEqual(await self.ids(), [PRO, FLASH, OFF])

    async def test_access_without_global_catalog_and_key_disable(self):
        await self.allow([FLASH])
        self.assertEqual(await self.ids(), [FLASH])
        self.assertEqual((await self.post_chat(PRO)).status_code, 403)
        self.assertEqual((await self.post_chat(FLASH)).status_code, 200)
        await self.op("key_toggle", id=self.subject[4:], enabled=False)
        count = len(self.calls)
        self.assertEqual((await self.post_chat(FLASH)).status_code, 401)
        res = await self.client.get("/v1/models", headers=self.headers)
        self.assertEqual(res.status_code, 401)
        self.assertEqual(len(self.calls), count)

    async def test_invalid_collision_and_stale_admin_updates(self):
        rev = (await self.summary())["model_policy"]["revision"]
        for alias in ("bad/path", "bad:name", "a b", "sk-abc", "aaa\n", "a"*65):
            rows = [dict(CATALOG[0], alias=alias)]
            await self.op("model_catalog", revision=rev, models=rows, status=400)
        for alias in (ALIAS.lower(), PRO.upper()):
            rows = [CATALOG[0], dict(CATALOG[1], alias=alias)]
            res = await self.client.post("/api/nebula/ops/model_catalog", headers=self.admin,
                                         json={"revision": rev, "models": rows})
            self.assertIn(res.status_code, (400, 409), res.text)
        self.assertEqual((await self.summary())["model_policy"]["revision"], rev)
        await self.edit("model_catalog", models=CATALOG)
        await self.op("model_catalog", revision=rev, models=[], status=409)
        self.assertCountEqual(await self.ids(), [ALIAS, FLASH])

    async def test_admin_route_is_private(self):
        for headers, expected in (({"x-yundu":"1","origin":ORIGIN,**self.headers}, 401),
                                  ({**self.admin, "origin":"https://elsewhere.invalid"}, 403)):
            res = await self.client.post("/api/nebula/ops/model_access", headers=headers,
                                         json={"subject": self.subject, "revision": 0, "allowed": []})
            self.assertEqual(res.status_code, expected, res.text)
        res = await self.client.get("/v1/models")
        self.assertEqual(res.status_code, 401)
