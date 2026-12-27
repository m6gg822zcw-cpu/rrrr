"""Offline integration tests for the private Yundu workbench. No credentials."""
import asyncio
import base64
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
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
            effective = {"filesystem":agent.filesystem(self.root,self.home,self.mode),
                         "network":{"enabled":False}}
            return {"config":{"default_permissions":"yundu","permissions":{"yundu":effective},
                              "approval_policy":"never","web_search":"disabled"}}
        if method in ("thread/start","thread/resume"):
            sandbox = "readOnly" if self.mode=="read" else "workspaceWrite"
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
