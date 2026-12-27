"""Offline integration tests for the private Yundu workbench. No credentials."""
import asyncio
import base64
import hashlib
import json
import os
import sqlite3
from pathlib import Path
import struct
import sys
import tempfile
import time
import unittest
import uuid
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import agent


def identifier():
    return str(uuid.uuid4())


class InboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.inbox = self.root / "inbox"
        self.inbox.mkdir(mode=0o700)

    def put(self, req):
        rid = identifier()
        (self.inbox / (rid+".json")).write_bytes(agent.encode(req))
        return rid

    def test_one_use_and_unlink_on_failure(self):
        rid = self.put({"op":"status"})
        self.assertEqual(agent.read_request(self.inbox,rid), {"op":"status"})
        self.assertRaises(FileNotFoundError, agent.read_request,self.inbox,rid)
        rid = self.put({"op":"upload","bytes":"no inline payload"})
        self.assertRaises(agent.SafeError,agent.read_request,self.inbox,rid)
        self.assertEqual(list(self.inbox.iterdir()),[])
        self.assertRaises(agent.SafeError,agent.read_request,self.inbox,"../outside")

    def test_reject_symlinks_hardlinks_and_public_dirs(self):
        secret = self.root / "secret"
        secret.write_text("{}")
        rid = identifier()
        name = self.inbox/(rid+".json")
        name.symlink_to(secret)
        self.assertRaises(OSError,agent.read_request,self.inbox,rid)
        name.unlink()
        os.link(secret,name)
        self.assertRaises(agent.SafeError,agent.read_request,self.inbox,rid)
        self.assertTrue(secret.exists())
        self.inbox.chmod(0o755)
        self.assertRaises(agent.SafeError,agent.read_request,self.inbox,self.put({"op":"status"}))

    def test_attachment_roundtrip(self):
        blob = identifier()
        data = b"demo\x00bytes"
        (self.inbox/(blob+".bin")).write_bytes(data)
        rid = self.put({"op":"upload","name":"图纸 "+"n"*112+".zip","blob":blob})
        req = agent.read_request(self.inbox,rid)
        self.assertFalse(list(self.inbox.iterdir()))
        stored = agent.install_file(self.root,req)["file"]
        self.assertEqual((self.root/stored).read_bytes(),data)
        self.assertEqual((self.root/stored).stat().st_mode & 0o777,0o600)
        prompt = {"prompt":"查看附件","files":[stored]}
        self.assertIn(stored,agent.instructions(self.root,prompt))
        (self.root/stored).unlink()
        (self.root/stored).symlink_to("/etc/passwd")
        self.assertRaises(agent.SafeError,agent.instructions,self.root,prompt)
        self.assertRaises(agent.SafeError,agent.instructions,self.root,
                          {"prompt":"test","files":["../anything"]})

    def test_bad_upload_destinations(self):
        for name in ("../out", ".config", "a\nb", "--danger", "auth.json", "中"*90):
            self.assertRaises(agent.SafeError,agent.install_file,self.root,{"name":name,"bytes":""})
        (self.root/"YunduFiles").symlink_to(self.inbox)
        self.assertRaises(OSError,agent.install_file,self.root,{"name":"ok.txt","bytes":""})
        self.assertFalse(list(self.inbox.iterdir()))

    def test_permissions_and_redaction(self):
        for mode in agent.ROLE:
            command = agent.profile(self.root/"workspace",self.root,mode)
            self.assertEqual(command[:2],[agent.BINARY,"app-server"])
            self.assertIn('approval_policy="never"', command)
            if mode=="full":
                self.assertIn('default_permissions=":danger-full-access"',command)
                config={"default_permissions":":danger-full-access","web_search":"disabled","approval_policy":"never"}
                agent.check_profile(config,self.root/"workspace",self.root,mode)
                self.assertRaises(agent.SafeError,agent.check_profile,config,self.root/"workspace",self.root,"write")
                continue
            self.assertIn('permissions.yundu.network.enabled=false',command)
            settings = " ".join(command)
            self.assertIn('workspace"="read"' if mode=="read" else 'workspace"="write"',settings)
            self.assertIn('arg0-linux"="read"',settings)
            for name in ['.codex', '.workbench', 'agent.sock', 'auth.json', 'sessions', 'config.toml']:
                self.assertIn(name+'"="deny"',settings)
            effective = {"filesystem":agent.filesystem(self.root/"workspace",self.root,mode),
                         "network":{"enabled":False}}
            config = {"default_permissions":"yundu","permissions":{"yundu":effective},
                      "approval_policy":"never","web_search":"disabled"}
            agent.check_profile(config,self.root/"workspace",self.root,mode)
            effective["filesystem"]["/etc"] = "read"
            self.assertRaises(agent.SafeError,agent.check_profile,config,self.root/"workspace",self.root,mode)
        cleaned = agent.clean("ok\nAuthorization: Bearer testvalue\npassword=hidden\n"
                              "http://user:censored@internal\n-----BEGIN PRIVATE KEY-----\n"
                              "fake-pem\n-----END PRIVATE KEY-----\nend")
        for item in ("testvalue","hidden","censored","fake-pem"):
            self.assertNotIn(item,cleaned)
        self.assertTrue(cleaned.startswith("ok"))
        self.assertTrue(cleaned.endswith("end"))

    def test_outer_service_boundary(self):
        with mock.patch.object(agent.os,"getuid",return_value=0):
            self.assertRaises(agent.SafeError,agent.isolate,self.root/"workspace",self.root,["test"])
        (self.root/"workspace").mkdir()
        (self.root/".codex").mkdir(mode=0o700)
        with mock.patch.object(agent.os,"access",return_value=True):
            if os.getuid()==0:
                self.skipTest("Need unprivileged user")
            args=agent.isolate(self.root/"workspace",self.root,["test"])
            self.assertIn("--die-with-parent",args)
            self.assertIn("--unshare-pid",args)
            self.assertNotIn("--unshare-net",args)
            self.assertIn("--ro-bind-try",args)
            self.assertNotIn(str(self.root/".workbench"),args)
            self.assertNotIn(str(self.root/"agent.sock"),args)
            (self.root/".codex/auth.json").symlink_to("/etc/passwd")
            self.assertRaises(agent.SafeError,agent.isolate,self.root/"workspace",self.root,["test"])

    def test_history_survives_legacy_write_after_downgrade(self):
        store = agent.Store(self.root)
        tid=store.start("full","demo","high","inspect","","thread",5)
        store.change(tid,"completed")
        store.db.close()
        # The unmodified 4.0 worker inserts ten positional fields.
        old_id=identifier()
        db=sqlite3.connect(self.root/"history.db")
        db.execute("INSERT INTO task VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (old_id,"completed","old work","write","demo","low",22,"thread2","",""))
        db.commit()
        db.close()
        store=agent.Store(self.root)
        self.assertEqual(store.record(old_id)["minutes"],0)
        self.assertEqual(store.record(tid)["minutes"],5)
        self.assertIsNone(store.record(tid)["expires"])
        self.assertEqual(len(store.history()),2)
        store.db.close()

    def test_legacy_history_migration(self):
        tid=identifier()
        db=sqlite3.connect(self.root/"history.db")
        db.execute("CREATE TABLE task(id TEXT PRIMARY KEY, state TEXT, title TEXT, mode TEXT, "
                   "model TEXT, effort TEXT, created INTEGER, thread TEXT, project TEXT, nonce TEXT)")
        db.execute("INSERT INTO task VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (tid,"completed","old work","write","demo","low",22,"thread","",""))
        db.commit()
        db.close()
        for _ in range(2):
            store=agent.Store(self.root)
            old=store.public(tid)
            self.assertEqual(old["title"],"old work")
            self.assertTrue(old["can_resume"])
            self.assertEqual(old["minutes"],0)
            self.assertIsNone(old["expires"])
            store.db.close()


class Simulator:
    """Imitates the JSON-RPC server, never connects to the network."""
    def __init__(self,root,home,mode,notify):
        self.mode, self.notify = mode, notify
        self.root, self.home = root, home
        self.exited = asyncio.Event()
        self.account = {"type":"chatgpt","email":"private@example.invalid"}
        self.calls = []
        self.url = "https://auth.openai.com/codex/device"
        self.unsafe = False

    async def start(self):
        pass

    async def close(self):
        self.exited.set()

    async def call(self,method,params,timeout=35):
        self.calls.append((method,params))
        if method=="account/read":
            return {"account":self.account}
        if method=="account/login/start":
            if params["type"]=="apiKey":
                self.account = {"type":"apiKey"}
                return {"type":"apiKey"}
            return {"loginId":"pending","verificationUrl":self.url,"userCode":"ABCD-1234"}
        if method=="account/logout":
            self.account = None
            return {}
        if method=="model/list":
            return {"data":[{"model":"demo"},{"model":"removed","hidden":True}]}
        if method=="config/read":
            if self.mode=="full":
                return {"config":{"default_permissions":":danger-full-access",
                                  "approval_policy":"never","web_search":"disabled"}}
            effective = {"filesystem":agent.filesystem(self.root,self.home,self.mode),
                         "network":{"enabled":False}}
            return {"config":{"default_permissions":"yundu","permissions":{"yundu":effective},
                              "approval_policy":"never","web_search":"disabled"}}
        if method in ("thread/start","thread/resume"):
            sandbox = "readOnly" if self.mode=="read" else "workspaceWrite"
            if self.mode=="full" and not self.unsafe:
                sandbox="dangerFullAccess"
            return {"thread":{"id":params.get("threadId",identifier())},
                    "sandbox":{"type":sandbox,"networkAccess":self.unsafe},
                    "approvalPolicy":params.get("approvalPolicy"),"cwd":params["cwd"]}
        if method=="turn/start":
            self.notify("turn/started",{"turn":{"id":"turn-1"}})
            return {"turn":{"id":"turn-1"}}
        if method=="turn/steer":
            return {"turnId":"turn-1"}
        if method=="turn/interrupt":
            self.finish("interrupted")
            return {}
        if method=="account/login/cancel":
            return {}
        raise AssertionError(method)

    def finish(self,state="completed"):
        self.notify("turn/completed",{"turn":{"status":state,"error":"redact me"}})

    def updates(self):
        self.notify("item/reasoning/summaryTextDelta",{"delta":"private analysis"})
        for part in ("已检查。","正在","修复。","sk-","private. ","完成"):
            self.notify("item/agentMessage/delta",{"itemId":"a","delta":part})
        self.notify("item/completed",{"item":{"type":"agentMessage","id":"a","text":"duplicate"}})
        self.notify("item/started",{"item":{"type":"commandExecution","id":"cmd","command":"check"}})
        self.notify("item/completed",{"item":{"type":"commandExecution","id":"cmd",
                     "aggregatedOutput":"ok\npassword=private","exitCode":0}})
        self.notify("item/completed",{"item":{"type":"fileChange","id":"changes",
                     "changes":[{"path":"foo.py","diff":"+demo"}]}})
        self.notify("blocked",{})


class WorkbenchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        (self.root/"workspace").mkdir()
        self.created = []
        self.unsafe = False
        def factory(*args):
            rpc = Simulator(*args)
            rpc.unsafe = self.unsafe
            self.created.append(rpc)
            return rpc
        self.app = agent.Workbench(self.root,factory)

    async def asyncTearDown(self):
        jobs = list(self.app.jobs.values())
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs,return_exceptions=True)
        if self.app.login:
            await self.app.login.close()
        self.app.store.db.close()
        self.temp.cleanup()

    async def send(self,op,**args):
        return await self.app.dispatch(dict(op=op,**args))

    async def wait_for(self,tid,active=True):
        for _ in range(150):
            if (tid in self.app.active if active else tid not in self.app.jobs):
                if active:
                    return self.app.active[tid][0]
                return await self.send("poll",id=tid)
            await asyncio.sleep(.003)
        self.fail("task failed to reach expected state")

    async def test_dynamic_catalog_pagination_and_manual_refresh(self):
        initial=await self.send("status")
        self.assertEqual(initial["apiVersion"],"4.2")
        self.assertTrue(initial["fullAccess"])
        self.assertEqual(initial["catalog"][0]["id"],"demo")
        rpc=self.app.login
        prior=rpc.call
        pages=[]
        async def fetch(method,params,timeout=35):
            if method!="model/list":
                return await prior(method,params,timeout)
            pages.append(params.get("cursor"))
            if not params.get("cursor"):
                return {"data":[{"model":"model/a","id":"unused","displayName":"Name","isDefault":True,
                                 "defaultReasoningEffort":"high",
                                 "supportedReasoningEfforts":[{"reasoningEffort":"low"},{"reasoningEffort":"high"}]},
                                {"model":"bad secret"}, {"model":"sk-hidden"},{"model":"x","hidden":True}],
                        "nextCursor":"page-2"}
            return {"data":[{"model":"model/a"},{"id":"base","supportedReasoningEfforts":["medium"]}],
                    "nextCursor":"page-2"}
        rpc.call=fetch
        self.assertEqual((await self.send("status"))["models"],["demo"])
        result=await self.send("status",refresh=True)
        self.assertEqual(pages,[None,"page-2"])
        self.assertEqual(result["models"],["model/a","base"])
        self.assertEqual(result["catalog"][0],dict(id="model/a",name="Name",isDefault=True,
                                                   defaultEffort="high",efforts=["low","high"]))
        self.assertEqual(result["catalog"][1]["efforts"],["medium"])

    async def grant_request(self):
        challenge = await self.send("grant_prepare")
        self.assertEqual(challenge["waitSeconds"], 5)
        self.assertTrue(challenge["nonce"])
        return dict(nonce=challenge["nonce"], biometric=True, token=os.urandom(32).hex())

    async def grant_long(self):
        # Replace only the agent's clock. asyncio's timer queue uses the OS clock.
        with mock.patch.object(agent, "time", wraps=time) as clock:
            clock.monotonic.return_value = 100.0
            request = await self.grant_request()
            clock.monotonic.return_value = 105.0
            result = await self.send("grant_confirm", **request)
        token = request["token"]
        self.assertNotIn(token, str(result))
        expected = hashlib.sha256(token.encode()).hexdigest()[:32]
        self.assertEqual(result["persistentId"], expected)
        return token, expected

    async def test_persistent_requires_supported_service_and_login(self):
        status = await self.send("status")
        self.assertTrue(status["persistentSupported"])
        self.assertEqual(status["persistentId"], "")
        self.app.can_full = False
        self.assertFalse((await self.send("status"))["persistentSupported"])
        with self.assertRaises(agent.SafeError):
            await self.send("grant_prepare")
        self.app.can_full = True
        await self.send("logout")
        with self.assertRaises(agent.SafeError):
            await self.send("grant_prepare")

    async def test_persistent_confirmation_timer_expiry_and_replay(self):
        with mock.patch.object(agent, "time", wraps=time) as clock:
            clock.monotonic.return_value = 100.0
            first = await self.grant_request()
            for elapsed in (0.0, 4.999):
                clock.monotonic.return_value = 100.0 + elapsed
                with self.assertRaises(agent.SafeError):
                    await self.send("grant_confirm", **first)
                self.assertEqual((await self.send("status"))["persistentId"], "")
            clock.monotonic.return_value = 105.0
            confirmed = await self.send("grant_confirm", **first)
            with self.assertRaises(agent.SafeError):
                await self.send("grant_prepare")
            await self.send("grant_revoke", persistentId=confirmed["persistentId"])
            with self.assertRaises(agent.SafeError):
                await self.send("grant_confirm", **first)
            stale = await self.grant_request()
            current = await self.grant_request()
            self.assertNotEqual(stale["nonce"], current["nonce"])
            clock.monotonic.return_value += 5.0
            with self.assertRaises(agent.SafeError):
                await self.send("grant_confirm", **stale)
            clock.monotonic.return_value += 116.0
            with self.assertRaises(agent.SafeError):
                await self.send("grant_confirm", **current)
        self.assertEqual((await self.send("status"))["persistentId"], "")

    async def test_persistent_confirmation_requires_biometric_nonce_and_well_formed_token(self):
        with mock.patch.object(agent, "time", wraps=time) as clock:
            clock.monotonic.return_value = 1.0
            for invalid in (dict(biometric=False), dict(biometric=1), dict(nonce="invalid"),
                            dict(token="x"*64), dict(token="0"*63), dict(token=None)):
                request = await self.grant_request()
                clock.monotonic.return_value += 5.0
                with self.assertRaises(agent.SafeError):
                    await self.send("grant_confirm", **{**request, **invalid})
            self.assertEqual((await self.send("status"))["persistentId"], "")

    async def test_persistent_confirmation_accepts_only_one_concurrent_request(self):
        with mock.patch.object(agent, "time", wraps=time) as clock:
            clock.monotonic.return_value = 1.0
            request = await self.grant_request()
            clock.monotonic.return_value += 5
            replies = await asyncio.gather(*(self.send("grant_confirm", **request) for _ in range(2)),
                                           return_exceptions=True)
        self.assertEqual(sum(isinstance(reply, agent.SafeError) for reply in replies), 1)
        self.assertEqual(sum(isinstance(reply, dict) for reply in replies), 1)
        grant_id = (await self.send("status"))["persistentId"]
        self.assertEqual(grant_id, hashlib.sha256(request["token"].encode()).hexdigest()[:32])

    async def test_persistent_survives_restart_and_never_exports_token(self):
        token, grant_id = await self.grant_long()
        await self.app.login.close()
        self.app.store.db.close()
        self.app = agent.Workbench(self.root, self.app.factory)
        status = await self.send("status")
        self.assertEqual(status["persistentId"], grant_id)
        self.assertNotIn(token, str(status))
        args = dict(mode="full", minutes=0, prompt="inspect", grantToken=token)
        task = await self.send("start", **args)
        tid = task["id"]
        self.assertEqual(task["minutes"], 0)
        self.assertIsNone(task["expires"])
        self.assertIsNone(task["nonce"])
        self.assertNotIn(tid, self.app.timeouts)
        self.assertNotIn(tid, self.app.approval)
        worker = await self.wait_for(tid)
        self.assertEqual(worker.mode, "full")
        worker.finish()
        result = await self.wait_for(tid, False)
        self.assertEqual(result["state"], "completed")
        for obj in (task, result, await self.send("history"), *(rpc.calls for rpc in self.created)):
            self.assertNotIn(token, str(obj))
        for p in self.app.private.glob("history.db*"):
            self.assertNotIn(token.encode(), p.read_bytes())
        await self.send("grant_revoke", persistentId=grant_id)
        await self.app.login.close()
        self.app.store.db.close()
        self.app = agent.Workbench(self.root, self.app.factory)
        self.assertEqual((await self.send("status"))["persistentId"], "")
        with self.assertRaises(agent.SafeError):
            await self.send("start", **args)

    async def test_persistent_requires_explicit_start_steer_and_resume(self):
        token, grant_id = await self.grant_long()
        for fields in (dict(mode="read", minutes=0), dict(mode="full"), dict(mode="full", minutes=5)):
            with self.assertRaises(agent.SafeError):
                await self.send("start", prompt="invalid", grantToken=token, **fields)
        # A public identifier, empty duration or biometrics alone cannot use the grant.
        for value in (None, grant_id, os.urandom(32).hex()):
            with self.assertRaises(agent.SafeError):
                await self.send("start", mode="full", minutes=0, prompt="test",
                                grantToken=value, biometric=True)
        tid = (await self.send("start", mode="full", minutes=0, prompt="test", grantToken=token))["id"]
        proc = await self.wait_for(tid)
        for extra in ({}, {"biometric":True}, {"grantToken":os.urandom(32).hex()}):
            with self.assertRaises(agent.SafeError):
                await self.send("steer", id=tid, prompt="wrong", **extra)
        self.assertNotIn("turn/steer", dict(proc.calls))
        await self.send("steer", id=tid, prompt="continue", grantToken=token)
        self.assertIn("turn/steer", dict(proc.calls))
        proc.finish()
        await self.wait_for(tid, False)
        with self.assertRaises(agent.SafeError):
            await self.send("resume", id=tid, prompt="continue", minutes=0)
        with self.assertRaises(agent.SafeError):
            await self.send("resume", id=tid, prompt="continue", grantToken=token)
        resumed = await self.send("resume", id=tid, prompt="continue", minutes=0, grantToken=token)
        resumed_proc = await self.wait_for(resumed["id"])
        self.assertIn("thread/resume", dict(resumed_proc.calls))
        resumed_proc.finish()
        await self.wait_for(resumed["id"], False)
        finite = await self.send("resume", id=tid, prompt="timed", minutes=5)
        self.assertEqual(finite["state"], "approval")
        self.assertTrue(finite["nonce"])
        await self.send("stop", id=finite["id"])

    async def test_persistent_revoke_cancels_only_matching_work_and_blocks_reuse(self):
        token, grant_id = await self.grant_long()
        opts = dict(mode="full", minutes=0, grantToken=token)
        tid = (await self.send("start", prompt="running", **opts))["id"]
        active = await self.wait_for(tid)
        queued = (await self.send("start", prompt="queued", **opts))["id"]
        timed = await self.send("start", mode="full", minutes=30, prompt="timed")
        self.assertEqual(timed["state"], "approval")
        read = (await self.send("start", mode="read", prompt="read"))["id"]
        with self.assertRaises(agent.SafeError):
            await self.send("grant_revoke", persistentId="bad")
        self.assertEqual((await self.send("status"))["persistentId"], grant_id)
        self.assertFalse(active.exited.is_set())
        revoke = await self.send("grant_revoke", persistentId=grant_id)
        self.assertEqual(revoke["persistentId"], "")
        for cancelled in (tid, queued):
            self.assertEqual((await self.wait_for(cancelled, False))["state"], "cancelled")
        self.assertTrue(active.exited.is_set())
        self.assertEqual(sum(x.mode=="full" for x in self.created), 1)
        self.assertEqual((await self.send("poll", id=timed["id"]))["state"], "approval")
        await self.send("stop", id=timed["id"])
        remaining = await self.wait_for(read)
        remaining.finish()
        self.assertEqual((await self.wait_for(read, False))["state"], "completed")
        self.assertEqual((await self.send("status"))["persistentId"], "")
        with self.assertRaises(agent.SafeError):
            await self.send("start", prompt="revoked", **opts)
        _, new_id = await self.grant_long()
        with self.assertRaises(agent.SafeError):
            await self.send("grant_revoke", persistentId=grant_id)
        self.assertEqual((await self.send("status"))["persistentId"], new_id)
        with self.assertRaises(agent.SafeError):
            await self.send("start", prompt="old token", **opts)

    async def test_persistent_logout_and_external_account_switch(self):
        with mock.patch.object(agent, "time", wraps=time) as clock:
            clock.monotonic.return_value = 1.0
            request = await self.grant_request()
            self.app.login.account = {"type":"chatgpt","email":"other@example.invalid"}
            clock.monotonic.return_value += 5
            with self.assertRaises(agent.SafeError):
                await self.send("grant_confirm", **request)
        token, _ = await self.grant_long()
        self.app.login.account = {"type":"chatgpt","email":"third@example.invalid"}
        self.assertEqual((await self.send("status"))["persistentId"], "")
        with self.assertRaises(agent.SafeError):
            await self.send("start", mode="full", minutes=0, grantToken=token, prompt="stale")
        await self.grant_long()
        await self.send("logout")
        self.assertEqual((await self.send("status"))["persistentId"], "")
        await self.send("login", key="test-key")
        self.assertEqual((await self.send("status"))["persistentId"], "")

    async def test_persistent_api_login_replacement_revokes_previous_device(self):
        await self.send("login", key="test-key")
        # Synthetic credential markers only. Real Codex auth files are never used here.
        marker = self.root / ".codex" / "auth.json"
        marker.write_text("{}")
        token, grant_id = await self.grant_long()
        self.assertEqual((await self.send("status"))["persistentId"], grant_id)
        updated = marker.with_suffix(".new")
        updated.write_text("{}")
        updated.replace(marker)
        with self.assertRaises(agent.SafeError):
            await self.send("start", mode="full", minutes=0, grantToken=token, prompt="wrong account")
        self.assertEqual((await self.send("status"))["persistentId"], "")

    async def test_persistent_account_switch_while_queued_prevents_worker_launch(self):
        token, _ = await self.grant_long()
        first = (await self.send("start", mode="read", prompt="first"))["id"]
        read = await self.wait_for(first)
        queued = await self.send("start", mode="full", minutes=0, grantToken=token, prompt="queued")
        self.assertEqual(queued["state"], "queued")
        self.app.login.account = {"type":"chatgpt","email":"new@example.invalid"}
        read.finish()
        denied = await self.wait_for(queued["id"], False)
        self.assertIn(denied["state"], ("cancelled", "failed"))
        self.assertEqual((await self.send("status"))["persistentId"], "")
        self.assertFalse(any(rpc.mode == "full" for rpc in self.created))

    async def test_full_access_requires_fresh_approval_and_resume(self):
        for value in (0,-1,1,60,"5",True,5.0,None):
            with self.assertRaises(agent.SafeError):
                await self.send("start",mode="full",minutes=value,prompt="review")
        req=await self.send("start",mode="full",minutes=15,prompt="review")
        self.assertEqual(req["state"],"approval")
        self.assertEqual(req["minutes"],15)
        self.assertLessEqual(req["expires"],time.time()+120)
        self.assertEqual(len(self.created),1)
        tid=req["id"]
        for args in ({},{"biometric":False},{"biometric":1},{"biometric":True,"nonce":"forged"}):
            with self.assertRaises(agent.SafeError):
                await self.send("approve",id=tid,allow=True,**{"nonce":req["nonce"],**args})
        cmd=dict(id=tid,nonce=req["nonce"],allow=True,biometric=True)
        approved=await self.send("approve",**cmd)
        self.assertIsNone(approved["nonce"])
        self.assertLess(abs(approved["expires"]-time.time()-900),3)
        with self.assertRaises(agent.SafeError):
            await self.send("approve",**cmd)
        proc=await self.wait_for(tid)
        self.assertEqual(proc.mode,"full")
        with self.assertRaises(agent.SafeError):
            await self.send("steer",id=tid,prompt="do something")
        await self.send("steer",id=tid,prompt="do something",biometric=True)
        self.assertEqual((await self.send("poll",id=tid))["expires"],approved["expires"])
        proc.finish()
        old=await self.wait_for(tid,False)
        self.assertIsNone(old["expires"])
        self.assertNotIn(tid,self.app.timeouts)
        follow=await self.send("resume",id=tid,prompt="follow",minutes=30,model="m2",effort="xhigh")
        self.assertEqual(follow["state"],"approval")
        self.assertNotEqual(follow["nonce"],req["nonce"])
        self.assertEqual(follow["minutes"],30)
        with self.assertRaises(agent.SafeError):
            await self.send("approve",**{**cmd,"id":follow["id"]})
        await self.send("approve",id=follow["id"],nonce=follow["nonce"],allow=True,biometric=True)
        job=await self.wait_for(follow["id"])
        self.assertEqual(dict(job.calls)["thread/resume"]["model"],"m2")
        self.assertEqual(dict(job.calls)["turn/start"]["effort"],"xhigh")
        self.assertEqual((await self.send("stop",id=follow["id"]))["state"],"cancelled")
        self.assertTrue(job.exited.is_set())

    async def test_full_access_token_timeout_and_queue_expiry(self):
        first=await self.send("start",mode="full",prompt="expire")
        with mock.patch.object(agent.time,"time",return_value=first["expires"]):
            with self.assertRaises(agent.SafeError):
                await self.send("approve",id=first["id"],allow=True,nonce=first["nonce"],biometric=True)
        self.assertEqual((await self.send("poll",id=first["id"]))["state"],"cancelled")
        self.assertFalse(self.app.approval)
        queue=(await self.send("start",mode="write",prompt="queue"))["id"]
        normal=await self.wait_for(queue)
        pending=await self.send("start",mode="full",prompt="expire waiting")
        await self.send("approve",id=pending["id"],nonce=pending["nonce"],biometric=True,allow=True)
        self.app.expire(pending["id"])
        cancelled=await self.wait_for(pending["id"],False)
        self.assertEqual(cancelled["state"],"cancelled")
        normal.finish()
        await self.wait_for(queue,False)
        self.assertEqual(len(self.created),2)
        running=await self.send("start",mode="full",prompt="expire running")
        tid=running["id"]
        await self.send("approve",id=tid,nonce=running["nonce"],biometric=True,allow=True)
        proc=await self.wait_for(tid)
        self.app.expire(tid)
        result=await self.wait_for(tid,False)
        self.assertTrue(proc.exited.is_set())
        self.assertEqual(result["state"],"cancelled")
        self.assertNotIn(tid,self.app.timeouts)
        self.assertIn("到期",str(result))
        self.assertIsNone(result["expires"])

    async def test_full_no_fallback_or_mode_escalation(self):
        request=await self.send("start",mode="read",prompt="test")
        proc=await self.wait_for(request["id"])
        proc.finish()
        await self.wait_for(request["id"],False)
        with self.assertRaises(agent.SafeError):
            await self.send("resume",id=request["id"],mode="full",prompt="test")
        self.unsafe=True
        request=await self.send("start",mode="full",prompt="test")
        await self.send("approve",id=request["id"],allow=True,biometric=True,nonce=request["nonce"])
        self.assertEqual((await self.wait_for(request["id"],False))["state"],"failed")
        self.assertNotIn("turn/start",dict(self.created[-1].calls))
        self.app.can_full=False
        with self.assertRaises(agent.SafeError):
            await self.send("start",mode="full",prompt="test")

    async def test_live_terminal_output_redaction_and_clipping(self):
        tid=(await self.send("start",prompt="build"))["id"]
        rpc=await self.wait_for(tid)
        push=rpc.notify
        event="item/commandExecution/outputDelta"
        push("item/started",{"item":{"type":"commandExecution","id":"a","command":"run tests"}})
        push(event,{"itemId":"a","delta":"starting\npass"})
        live=await self.send("poll",id=tid)
        self.assertEqual([e["text"] for e in live["events"] if e["kind"]=="output"],["starting\n"])
        for part in ("wo","rd=TOPSECRET\n","\x1b[31mhello\x1b[0m\nsk-","supersecret\n","final"):
            push(event,{"itemId":"a","delta":part})
        push("item/completed",{"item":{"type":"commandExecution","id":"a","aggregatedOutput":"duplicate","exitCode":0}})
        push(event,{"itemId":"b","delta":"-----BE"})
        push(event,{"itemId":"b","delta":"GIN PRIVATE KEY-----\nPRIVATE_DATA\n"})
        push("item/completed",{"item":{"type":"commandExecution","id":"b","aggregatedOutput":"duplicate","exitCode":0}})
        push(event,{"itemId":"c","delta":"q"*(agent.MAX_OUTPUT_BYTES+1)})
        push("item/completed",{"item":{"type":"agentMessage","id":"d","text":"final answer"}})
        rpc.finish()
        result=await self.wait_for(tid,False)
        text="".join(x["text"] for x in result["events"])
        for bad in ("TOPSECRET","supersecret","PRIVATE_DATA","duplicate","\x1b"):
            self.assertNotIn(bad,text)
        for good in ("starting","hello","final","final answer","终端输出已到上限"):
            self.assertIn(good,text)
        self.assertEqual(result["state"],"completed")

    async def test_tail_and_resume_override_preserve_existing_data(self):
        tid=(await self.send("start",mode="read",prompt="hi",model="previous",effort="high"))["id"]
        proc=await self.wait_for(tid)
        for i in range(150):
            self.app.store.log(tid,"message",f"part-{i}")
        tail=await self.send("poll",id=tid,tail=True)
        self.assertTrue(tail["tailTruncated"])
        self.assertFalse(tail["more"])
        self.assertEqual(tail["events"][-1]["text"],"part-149")
        self.assertEqual(len(tail["events"]),120)
        with self.assertRaises(agent.SafeError):
            await self.send("poll",id=tid,tail=True,after=1)
        proc.finish()
        await self.wait_for(tid,False)
        next_tid=(await self.send("resume",id=tid,prompt="new",model="updated",effort="low"))["id"]
        nxt=await self.wait_for(next_tid)
        self.assertEqual(dict(nxt.calls)["thread/resume"]["model"],"updated")
        self.assertEqual(dict(nxt.calls)["turn/start"]["effort"],"low")
        old=await self.send("poll",id=tid)
        self.assertEqual(old["model"],"previous")
        self.assertEqual(old["effort"],"high")
        nxt.finish()
        await self.wait_for(next_tid,False)

    async def test_login_logout_and_private_models(self):
        status = await self.send("status")
        self.assertTrue(status["authenticated"])
        self.assertEqual(status["models"],["demo"])
        self.assertNotIn("private",str(status))
        self.assertFalse((await self.send("logout"))["authenticated"])
        device = await self.send("login")
        self.assertEqual(device["code"],"ABCD-1234")
        self.app.login.notify("account/login/completed",{"loginId":"stale","success":False})
        self.assertEqual((await self.send("status"))["code"],device["code"])
        self.app.login.account = {"type":"chatgpt"}
        self.app.login.notify("account/login/completed",{"loginId":"pending","success":True})
        self.assertNotIn("code",await self.send("status"))
        await self.send("logout")
        auth = await self.send("login",key="test-fake-key")
        self.assertEqual(auth["auth"],"API Key")
        self.assertNotIn("test-fake-key",str(auth))
        self.assertEqual((await self.send("history"))["tasks"],[])

    async def test_reject_fake_device_link_or_unauthenticated_task(self):
        await self.send("logout")
        self.app.login.url="https://auth.openai.com.attacker.invalid/"
        with self.assertRaises(agent.SafeError):
            await self.send("login")
        with self.assertRaises(agent.SafeError):
            await self.send("start",prompt="hi")
        with self.assertRaises(agent.SafeError):
            await self.send("login",key="bad\ncommand")

    async def test_stream_steer_resume_and_history(self):
        attachment = await self.send("upload",name="note.txt",bytes=base64.b64encode(b"demo").decode())
        task = await self.send("start",mode="write",prompt="review",model="demo",
                               effort="high",files=[attachment["file"]])
        tid = task["id"]
        self.assertFalse(task["can_resume"])
        rpc = await self.wait_for(tid)
        self.assertEqual(rpc.mode,"write")
        start = dict(rpc.calls)["turn/start"]
        self.assertIn(attachment["file"],start["input"][0]["text"])
        self.assertEqual(start["effort"],"high")
        self.assertEqual(dict(rpc.calls)["thread/start"]["approvalPolicy"],"never")
        self.assertEqual(dict(rpc.calls)["thread/start"]["model"],"demo")
        rpc.updates()
        partial = await self.send("poll",id=tid)
        self.assertEqual(partial["state"],"running")
        self.assertNotIn("private",str(partial))
        self.assertNotIn("duplicate",str(partial))
        self.assertIn("正在修复",str(partial))
        self.assertIn("foo.py",str(partial))
        last = partial["events"][-1]["seq"]
        await self.send("steer",id=tid,prompt="now verify")
        self.assertEqual(dict(rpc.calls)["turn/steer"]["expectedTurnId"],"turn-1")
        rpc.finish()
        result = await self.wait_for(tid,False)
        self.assertTrue(result["can_resume"])
        self.assertEqual(result["state"],"completed")
        tail = await self.send("poll",id=tid,after=last)
        self.assertTrue(all(t["seq"]>last for t in tail["events"]))
        self.assertIn("now verify",str(tail))
        resumed = await self.send("resume",id=tid,prompt="continue")
        next_rpc = await self.wait_for(resumed["id"])
        self.assertEqual(dict(next_rpc.calls)["thread/resume"]["threadId"],start["threadId"])
        with self.assertRaises(agent.SafeError):
            await self.send("resume",id=tid,prompt="duplicate")
        with self.assertRaises(agent.SafeError):
            await self.send("logout")
        next_rpc.finish("failed")
        self.assertTrue((await self.wait_for(resumed["id"],False))["can_resume"])
        history = (await self.send("history"))["tasks"]
        self.assertEqual([r["state"] for r in history],["failed","completed"])
        self.assertTrue(all(not r["events"] for r in history))

    async def test_deployment_preflight_requires_matching_nonce(self):
        first = await self.send("start",mode="deploy",prompt="stage")
        self.assertEqual(first["state"],"approval")
        self.assertEqual(len(self.created),1)  # login worker only
        for args in ({},{"nonce":"wrong"},{"nonce":first["nonce"],"allow":"yes"}):
            with self.assertRaises(agent.SafeError):
                await self.send("approve",id=first["id"],**{"allow":True,**args})
        result = await self.send("approve",id=first["id"],nonce=first["nonce"],allow=False)
        self.assertEqual(result["state"],"cancelled")
        with self.assertRaises(agent.SafeError):
            await self.send("approve",id=first["id"],nonce=first["nonce"],allow=True)
        second = await self.send("start",mode="deploy",prompt="stage changes")
        await self.send("approve",id=second["id"],nonce=second["nonce"],allow=True)
        proc = await self.wait_for(second["id"])
        self.assertEqual(proc.mode,"deploy")
        proc.finish()
        self.assertEqual((await self.wait_for(second["id"],False))["state"],"completed")

    async def test_queue_interrupt_and_unsafe_sandbox(self):
        one = (await self.send("start",prompt="first"))["id"]
        proc = await self.wait_for(one)
        two = (await self.send("start",prompt="second"))["id"]
        self.assertEqual((await self.send("poll",id=two))["state"],"queued")
        self.assertEqual((await self.send("stop",id=two))["state"],"cancelled")
        self.assertEqual((await self.send("stop",id=one))["state"],"cancelled")
        self.assertIn("turn/interrupt",dict(proc.calls))
        self.unsafe=True
        unsafe = (await self.send("start",prompt="check"))["id"]
        failed = await self.wait_for(unsafe,False)
        self.assertEqual(failed["state"],"failed")
        self.assertFalse(failed["can_resume"])
        self.assertNotIn("turn/start",dict(self.created[-1].calls))

    async def test_project_and_input_constraints(self):
        for req in ({"model":";whoami"},{"project":"../secrets"},{"project":"/etc"},
                    {"mode":"root"},{"effort":"invalid"},{"prompt":" "},{"files":["passwd"]}):
            with self.assertRaises(agent.SafeError):
                await self.send("start",**{"prompt":"test",**req})
        (self.app.root/"linked").symlink_to(self.app.home)
        with self.assertRaises(agent.SafeError):
            self.app.project("linked")
        bad = self.app.root/"repo"
        (bad/"src").mkdir(parents=True)
        (bad/".codex").mkdir()
        with self.assertRaises(agent.SafeError):
            self.app.project("repo/src")

    async def test_restart_and_pagination(self):
        tid = (await self.send("start",mode="deploy",prompt="stage"))["id"]
        for n in range(140):
            self.app.store.log(tid,"status",str(n))
        first = await self.send("poll",id=tid)
        self.assertTrue(first["more"])
        tail = await self.send("poll",id=tid,after=first["events"][-1]["seq"])
        self.assertFalse(tail["more"])
        self.assertEqual(len(first["events"])+len(tail["events"]),141)
        self.app.store.db.close()
        self.app.store = agent.Store(self.app.private)
        result = await self.send("poll",id=tid)
        self.assertEqual(result["state"],"failed")
        self.assertIsNone(result["nonce"])
        self.assertNotIn("approval",result)

    async def test_reopened_approval_starts_at_first_character(self):
        text = "先检查" + "中" * 63994 + "再汇报"
        task = await self.send("start",mode="full",prompt=text,minutes=5)
        first = await self.send("poll",id=task["id"],tail=True)
        self.assertFalse(first["tailTruncated"])
        self.assertTrue(first["more"])
        self.assertEqual(first["events"][0]["seq"], task["events"][0]["seq"])
        rest = await self.send("poll",id=task["id"],after=first["events"][-1]["seq"])
        self.assertFalse(rest["more"])
        self.assertEqual("".join(r["text"] for r in first["events"]+rest["events"]), text)

    async def test_long_prompt_visible_before_approval(self):
        text = "查看当前项目。"*8000
        task = await self.send("start",mode="deploy",prompt=text)
        content = "".join(row["text"] for row in task["events"])
        self.assertEqual(content,text)

    async def test_framed_local_transport_and_peer_checks(self):
        class Writer:
            def __init__(self,uid):
                self.uid=uid
                self.data=b""
            def get_extra_info(self,key):
                return self
            def getsockopt(self,*args):
                return struct.pack("3i",1,self.uid,1)
            def write(self,data):
                self.data+=data
            async def drain(self): pass
            def close(self): pass
            async def wait_closed(self): pass
        for uid,ok in ((os.getuid(),True),(os.getuid()+1,False)):
            reader=asyncio.StreamReader()
            data=agent.encode({"op":"status"})
            reader.feed_data(struct.pack("!I",len(data))+data)
            writer=Writer(uid)
            with mock.patch.object(agent.socket,"SO_PEERCRED",17,create=True):
                await self.app.handle(reader,writer)
            self.assertEqual(json.loads(writer.data)["ok"],ok)

    async def test_rpc_subprocess_never_grants_shell_escalation(self):
        faux = self.root/"fake-codex"
        faux.write_text(f"""#!{sys.executable}
import json,sys,os
assert 'API_KEY' not in os.environ
for line in sys.stdin:
    p=json.loads(line)
    if p.get('method')=='initialize':
        print(json.dumps(dict(id=p['id'],result={{}})),flush=True)
    if p.get('method')=='initialized':
        print(json.dumps(dict(method='item/commandExecution/requestApproval',id=999)),flush=True)
    if p.get('id')==999:
        assert p['result']['decision']=='decline'
        print(json.dumps(dict(method='declined')),flush=True)
    if p.get('method')=='account/read':
        print(json.dumps(dict(id=p['id'],result={{'account':None}})),flush=True)
""")
        faux.chmod(0o700)
        events=[]
        rpc=agent.RPC(self.app.root,self.app.home,"read",lambda m,p:events.append(m))
        with mock.patch.object(agent,"BINARY",str(faux)), mock.patch.dict(os.environ,API_KEY="test"):
            try:
                await asyncio.wait_for(rpc.start(),5)
                await rpc.call("account/read",{},3)
                await rpc.call("account/read",{},3)
                self.assertIn("declined",events)
                self.assertIn("blocked",events)
            finally:
                await rpc.close()


if __name__=="__main__":
    unittest.main()
