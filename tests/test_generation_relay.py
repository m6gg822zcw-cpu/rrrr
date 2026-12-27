"""Cloud gateway admin + generation integration tests; local ASGI and synthetic Studio only."""
import asyncio
import json
import unittest
from pathlib import Path
import sys

import httpx

sys.path.insert(0,str(Path(__file__).resolve().parent))
import test_models as fixtures

CHAT=fixtures.CHAT
PRO=fixtures.PRO
ALIAS=fixtures.ALIAS
HEADER="x-yundu-conversation"
CHAT_A="c46fa953-8988-464e-b487-4b8c88c74df1"
CHAT_B="97a49ddc-ecd9-44e5-8c78-092bac46823a"


def user(value):
    return {"role":"user","content":value}


def assistant(value):
    return {"role":"assistant","content":value}


class GenerationRelay(unittest.IsolatedAsyncioTestCase):
    # Share the exact login, binding and client setup without inheriting the
    # model policy test cases a second time.
    create_app=fixtures.ModelAccess.create_app
    op=fixtures.ModelAccess.op
    summary=fixtures.ModelAccess.summary
    edit=fixtures.ModelAccess.edit
    sse=staticmethod(fixtures.ModelAccess.sse)

    async def asyncSetUp(self):
        self.answer="云渡回答"
        self.failure=False
        self.cut=False
        self.catalog=[
            {"id":PRO,"thinking_levels":["low","high"],"extra":"unpublished"},
            {"id":fixtures.FLASH,"thinking_budget":{"min":1,"max":6000}}]
        await fixtures.ModelAccess.asyncSetUp(self)

    def studio(self,request):
        if request.url.path=="/api/models":
            self.assertEqual(request.headers.get("cookie"),self.admin["cookie"])
            return httpx.Response(200,json={"models":self.catalog})
        if request.url.path!=CHAT:
            return fixtures.ModelAccess.studio(self,request)
        self.calls.append(request)
        self.assertNotIn(HEADER,request.headers)
        self.assertNotIn("x-yundu-context",request.headers)
        self.assertNotIn("cookie",request.headers)
        self.assertEqual(request.headers["x-aistudio-account"],self.account["id"])
        if self.failure:
            return httpx.Response(503,json={"error":"synthetic"})
        body=json.loads(request.content)
        model=body["model"]
        if body.get("stream"):
            def delta(value,finish=None):
                return {"model":model,"choices":[{"index":0,"delta":value,"finish_reason":finish}]}
            return self.sse(delta({"role":"assistant"}),delta({"reasoning_content":"private-thought"}),
                            delta({"content":self.answer[:1]}),delta({"content":self.answer[1:]}),
                            delta({},"stop"),done=not self.cut)
        return httpx.Response(200,json={"model":model,"choices":[{"index":0,"message":assistant(self.answer),
                                                                  "finish_reason":"stop"}]})

    async def configure(self,dedicated=False,default="client",models=None):
        state=(await self.summary())["generation"]
        return await self.op("generation_settings",revision=state["revision"],default=default,models=models or {},
                             single=[self.subject[4:]] if dedicated else [])

    async def send(self,rows,model=PRO,conv=None,extra=None,token=None,status=200,**fields):
        headers=fixtures.auth(token or self.key)
        if conv:
            headers[HEADER]=conv
        headers.update(extra or {})
        response=await self.client.post(CHAT,headers=headers,json={"model":model,"messages":rows,**fields})
        self.assertEqual(response.status_code,status,response.text[:480])
        return response

    def sent(self):
        return json.loads(self.calls[-1].content)

    async def test_full_history_always_wins_with_long_tavo_text(self):
        await self.configure(dedicated=True)
        await self.send([user("被舍弃的旧分支")])
        rows=[{"role":"system","content":"设定🌄\n"*2000}]
        for n in range(180):
            rows.extend([user(f"上一轮 {n} "+("语境"*180)),assistant("回复"*50)])
        rows.append(user("今天呢？"))
        await self.send(rows,stream=True)
        self.assertEqual(self.sent()["messages"],rows)
        await self.send([user("明天呢？")])
        self.assertEqual(self.sent()["messages"],rows+[assistant(self.answer),user("明天呢？")])

    async def test_default_no_shared_memory_and_explicit_id_metadata(self):
        await self.send([user("A")],stream=False)
        await self.send([user("B")])
        self.assertEqual(self.sent()["messages"],[user("B")])
        await self.send([user("one")],metadata={"yundu_conversation_id":CHAT_A,"tag":"xyz"})
        self.assertEqual(self.sent()["metadata"],{"tag":"xyz"})
        await self.send([user("two")],conv=CHAT_A)
        self.assertEqual(self.sent()["messages"],[user("one"),assistant(self.answer),user("two")])
        await self.send([user("other chat")],conv=CHAT_B)
        self.assertEqual(self.sent()["messages"],[user("other chat")])
        key=await self.op("key_create",name="other",days=0)
        await self.send([user("other user")],conv=CHAT_A,token=key["token"])
        self.assertEqual(self.sent()["messages"],[user("other user")])
        await self.send([user("separate model")],model=fixtures.FLASH,conv=CHAT_A)
        self.assertEqual(self.sent()["messages"],[user("separate model")])
        await self.send([user("id conflict")],conv=CHAT_A,yundu_conversation_id=CHAT_B,status=400)

    async def test_sse_to_json_and_alias_with_maximum_thinking(self):
        await self.edit("model_catalog",models=fixtures.CATALOG)
        await self.configure(default="low",models={PRO:"max"})
        res=await self.send([user("名字是茉莉")],model=ALIAS,conv=CHAT_A,stream=True,reasoning_effort="low")
        self.assertTrue(res.text.endswith("data: [DONE]\n\n"))
        self.assertIn(ALIAS,res.text)
        self.assertEqual(self.sent()["model"],PRO)
        self.assertEqual(self.sent()["reasoning_effort"],"high")
        self.answer="答二"
        res=await self.send([user("名字是？")],model=ALIAS,conv=CHAT_A)
        self.assertEqual(res.json()["model"],ALIAS)
        self.assertEqual(self.sent()["messages"],[user("名字是茉莉"),assistant("云渡回答"),user("名字是？")])
        self.assertNotIn(b"private-thought",self.calls[-1].content)
        self.assertNotIn(CHAT_A.encode(),self.calls[-1].content)
        await self.send([user("继续")],model=ALIAS,conv=CHAT_A,stream=True)
        self.assertEqual(self.sent()["messages"][-2:], [assistant("答二"),user("继续")])
        view=await self.summary()
        self.assertIn("续接",view["traces"][0]["parameter_note"])
        self.assertIn("最大",view["traces"][0]["parameter_note"])
        for private in (CHAT_A,"名字是茉莉","private-thought","unpublished",self.key):
            self.assertNotIn(private,json.dumps(view,ensure_ascii=False))

    async def test_single_chat_toggle_reset_then_clear(self):
        await self.configure(dedicated=True)
        await self.send([user("继续。")],stream=True)
        await self.send([user("继续。")])
        self.assertEqual(self.sent()["messages"],[user("继续。"),assistant(self.answer),user("继续。")])
        await self.send([user("新故事")],extra={"x-yundu-context":"reset"})
        self.assertEqual(self.sent()["messages"],[user("新故事")])
        res=await self.op("context_clear",id=self.subject[4:])
        self.assertEqual(res["count"],1)
        await self.send([user("要求历史")],extra={"x-yundu-context":"continue"},status=409)
        await self.send([user("新内容")])
        self.assertEqual(self.sent()["messages"],[user("新内容")])
        await self.configure(dedicated=False)
        self.assertFalse(self.queue.context._records)
        await self.send([user("再问")])
        self.assertEqual(self.sent()["messages"],[user("再问")])

    async def test_failed_and_cut_off_stream_do_not_commit(self):
        await self.configure(dedicated=True)
        await self.send([user("原始")])
        self.failure=True
        await self.send([user("失败")],status=503)
        self.failure=False
        self.cut=True
        res=await self.send([user("断流")],stream=True)
        self.assertNotIn("[DONE]",res.text)
        self.cut=False
        await self.send([user("恢复")])
        self.assertEqual(self.sent()["messages"],[user("原始"),assistant(self.answer),user("恢复")])

    async def test_generation_admin_auth_validation_and_staleness(self):
        valid={"revision":0,"default":"max","models":{},"single":[self.subject[4:]]}
        for op,body in (("generation_settings",valid),("context_clear",{"id":self.subject[4:]})):
            for wrong in ({"cookie":""},{"origin":"https://not-our-server.invalid"},{"x-yundu":""}):
                headers={**self.admin,**wrong,**self.headers}
                r=await self.client.post("/api/nebula/ops/"+op,headers=headers,json=body)
                self.assertIn(r.status_code,(401,403),r.text)
        for wrong in ({"default":"infinite"},{"single":["0"*24]},{"single":valid["single"]*2},
                      {"models":{PRO:"unlimited"}}):
            await self.op("generation_settings",status=400,**{**valid,**wrong})
        await self.op("generation_settings",**valid)
        await self.op("generation_settings",status=409,**valid)
        await self.op("context_clear",id="f"*24,status=400)
        self.assertEqual((await self.summary())["generation"]["single"],valid["single"])

    async def test_budget_mapping_client_override_and_persistence(self):
        await self.configure(dedicated=True,default="max")
        await self.send([user("请求预算")],model=fixtures.FLASH,max_tokens=700,stream=True)
        self.assertEqual(self.sent()["extra_body"]["google"]["thinking_config"]["thinking_budget"],6000)
        self.assertEqual(self.sent()["max_tokens"],700)
        self.create_app()
        prefs=(await self.summary())["generation"]
        self.assertEqual(prefs["default"],"max")
        self.assertEqual(prefs["single"],[self.subject[4:]])
        await self.send([user("重启后")],model=fixtures.FLASH)
        self.assertEqual(self.sent()["messages"],[user("重启后")])
        await self.configure(default="client")
        await self.send([user("跟随客户端")],reasoning_effort="medium")
        self.assertEqual(self.sent()["reasoning_effort"],"medium")

    async def test_queued_same_chat_after_clear_does_not_replay(self):
        await self.configure(dedicated=True)
        await self.send([user("旧问题")])
        await self.queue.lock.acquire()
        try:
            pending=asyncio.create_task(self.send([user("排队追问")],status=409))
            for _ in range(100):
                if self.queue.waiting:
                    break
                await asyncio.sleep(.01)
            self.assertEqual(self.queue.waiting,1)
            await self.op("context_clear",id=self.subject[4:])
        finally:
            self.queue.lock.release()
        res=await pending
        self.assertEqual(res.json()["error"]["code"],"context_changed")
        self.assertEqual(len(self.calls),1)
