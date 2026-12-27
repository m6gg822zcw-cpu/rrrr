"""Per-chat text replay through the actual stream framer, never an external account."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from starlette.datastructures import Headers
import httpx

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"site"))
import dispatch
import native

USER="key:"+"1"*24
OTHER="key:"+"2"*24
REF="account-A"
MODEL="gemini-3-pro"
CHAT="596499f0-cd4b-418b-918d-0ffd5157d967"
ID="x-yundu-conversation"
MODE="x-yundu-context"
FIELD="yundu_conversation_id"


def user(text):
    return {"role":"user","content":text}


def assistant(text):
    return {"role":"assistant","content":text}


def system(text):
    return {"role":"system","content":text}


def reply(text):
    return {"choices":[{"index":0,"message":assistant(text),"finish_reason":"stop"}]}


def event(row):
    return b"data: "+native.encode_json(row)+b"\n\n"


class Context(unittest.TestCase):
    def setUp(self):
        self.c=dispatch.ContextCache()

    def prepare(self,rows,sid=USER,ref=REF,actual=MODEL,headers=None,single=False,limit=2097152,**fields):
        req={"model":actual or MODEL,"messages":rows,**fields}
        raw=json.dumps(req,ensure_ascii=False,indent=2).encode()
        ctx=self.c.prepare({ID:CHAT} if headers is None else headers,sid,ref,actual,req,raw,limit,single)
        self.assertEqual(json.loads(ctx.raw),ctx.obj)
        return ctx

    def complete(self,ctx,text="白鹤",success=True):
        self.c.check(ctx)
        ctx.capture(reply(text))
        self.c.finish(ctx,success)

    def push(self,rows,text="白鹤",**kw):
        self.complete(self.prepare(rows,**kw),text)

    def test_default_no_inference_and_exact_wire(self):
        rows=[system("人物"),user("姓名？")]
        req={"model":MODEL,"messages":rows}
        raw=json.dumps(req,indent=2,ensure_ascii=False).encode()
        ctx=self.prepare(rows,headers={})
        self.assertEqual(ctx.raw,raw)
        self.complete(ctx)
        self.assertFalse(self.c._records)
        ctx=self.prepare([user("继续")],headers={})
        self.assertEqual(ctx.obj["messages"],[user("继续")])
        self.assertIn("仅收到本轮",ctx.note)

    def test_explicit_header_or_field_does_not_reach_studio(self):
        self.push([system("A"),user("首条")],headers={},**{FIELD:CHAT})
        ctx=self.prepare([system("B"),user("追问")],headers={},metadata={FIELD:CHAT,"other":"kept"},
                         stream=True,temperature=0.42)
        self.assertEqual(ctx.obj["messages"],[system("B"),user("首条"),assistant("白鹤"),user("追问")])
        self.assertEqual(ctx.obj["metadata"],{"other":"kept"})
        self.assertTrue(ctx.obj["stream"])
        self.assertEqual(ctx.obj["temperature"],0.42)
        self.assertNotIn(CHAT.encode(),ctx.raw)
        self.complete(ctx,"第二轮")
        ctx=self.prepare([user("第三轮？")])
        self.assertEqual(ctx.obj["messages"],[system("B"),user("首条"),assistant("白鹤"),
                                               user("追问"),assistant("第二轮"),user("第三轮？")])

    def test_no_cross_key_model_account_or_conversation(self):
        self.push([user("第1轮")],actual=None)
        for opt in ({"sid":OTHER},{"ref":"other"},{"actual":"flash"},{"headers":{ID:"A"*24}},
                    {"headers":{},"single":True},{"headers":{}}):
            with self.subTest(opt):
                self.assertEqual(self.prepare([user("第2轮")],**opt).obj["messages"],[user("第2轮")])
        self.assertEqual(len(self.prepare([user("第2轮")]).obj["messages"]),3)

    def test_key_dedication_opt_in_never_master(self):
        for sid,allowed in ((USER,3),("a"*16,3),("master",1)):
            self.push([user("专用")],sid=sid,headers={},single=True)
            ctx=self.prepare([user("新一轮")],sid=sid,headers={},single=True)
            self.assertEqual(len(ctx.obj["messages"]),allowed)
            self.assertEqual(len(self.prepare([user("新一轮")],sid=sid,headers={}).obj["messages"]),1)

    def test_complete_history_edits_and_regeneration(self):
        self.push([user("旧分支")])
        new=[system("开场"),user("编辑后的"),assistant("答"),user("这是谁？")]
        ctx=self.prepare(new)
        self.assertEqual(ctx.obj["messages"],new)
        self.assertIn("完整历史",ctx.note)
        self.complete(ctx,"A")
        ctx=self.prepare([system("新开场"),user("这是谁？")])
        self.assertEqual(ctx.obj["messages"],[system("新开场")]+new[1:])
        self.complete(ctx,"B")
        ctx=self.prepare([user("这是谁？")],headers={ID:CHAT,MODE:"next"})
        self.assertEqual(ctx.obj["messages"],[system("新开场")]+new[1:]+[assistant("B"),user("这是谁？")])

    def test_repeated_continue_advances_instead_of_regenerating(self):
        for prompt in ("继续","继续。","continue"," Continue! ",[{"type":"text","text":"继续…"}]):
            with self.subTest(prompt=prompt):
                self.c.clear()
                self.push([user(prompt)],"第一段")
                ctx=self.prepare([user(prompt)])
                self.assertEqual(ctx.obj["messages"],[user(prompt),assistant("第一段"),user(prompt)])
                self.complete(ctx,"第二段")
                self.assertEqual(len(self.prepare([user(prompt)]).obj["messages"]),5)

    def test_explicit_reset_and_expiry(self):
        self.push([user("历史")])
        ctx=self.prepare([user("开头")],headers={ID:CHAT,MODE:"reset"})
        self.assertEqual(ctx.obj["messages"],[user("开头")])
        self.complete(ctx)
        self.assertNotIn("历史",self.prepare([user("下一轮")]).raw.decode())
        with patch.object(dispatch.time,"monotonic",return_value=10**15):
            with self.assertRaisesRegex(dispatch.GateError,"context_missing"):
                self.prepare([user("下一轮")],headers={ID:CHAT,MODE:"continue"})
        self.assertFalse(self.c._records)

    def test_trailing_reminders_do_not_accumulate(self):
        msg=user([{"type":"text","text":"A"}])
        self.push([system("人物"),msg,system("本轮要求")])
        ctx=self.prepare([user("B"),system("本轮要求")])
        self.assertEqual(ctx.obj["messages"],[system("人物"),msg,assistant("白鹤"),
                                              user("B"),system("本轮要求")])

    def test_tool_media_and_hidden_thoughts_not_cached(self):
        rows=[user([{"type":"image_url","image_url":{"url":"data:image/png;base64,AAAA"}}])]
        self.push([user("旧")])
        ctx=self.prepare(rows)
        self.assertEqual(ctx.obj["messages"],rows)
        self.complete(ctx)
        self.assertFalse(self.c._records)
        ctx=self.prepare([user("新")])
        self.c.check(ctx)
        answer=reply("实际回答")
        answer["choices"][0]["message"]["reasoning_content"]="不传给下一轮"
        ctx.capture(answer)
        self.c.finish(ctx,True)
        ctx=self.prepare([user("接着")])
        self.assertNotIn("不传给下一轮",ctx.raw.decode())
        self.assertIn("实际回答",ctx.raw.decode())
        self.c.check(ctx)
        answer=reply("附带工具")
        answer["choices"][0]["message"]["tool_calls"]=[{"name":"x"}]
        ctx.capture(answer)
        self.c.finish(ctx,True)
        self.assertFalse(self.c._records)

    def test_failed_and_incomplete_responses_never_poison_turns(self):
        self.push([user("好轮次")])
        ctx=self.prepare([user("坏轮次")])
        self.complete(ctx,"不可见",success=False)
        ctx=self.prepare([user("坏轮次2")])
        self.c.check(ctx)
        ctx.feed(event({"choices":[{"delta":{"content":"不完整"}}]}),"sse")
        self.c.finish(ctx,True)
        self.assertEqual(self.prepare([user("继续")]).obj["messages"],
                         [user("好轮次"),assistant("白鹤"),user("继续")])

    def test_completed_tool_response_does_not_replay_a_stale_text_branch(self):
        self.push([user("上次文字")])
        ctx=self.prepare([user("用工具")])
        self.c.check(ctx)
        ctx.feed(event({"choices":[{"delta":{"tool_calls":[{"id":"abc"}]}}]}),"sse")
        ctx.feed(b"data: [DONE]\n\n","sse")
        self.c.finish(ctx,True)
        self.assertFalse(self.c._records)

    def test_json_fragments_and_oversized_context(self):
        ctx=self.prepare([user("内容")])
        self.c.check(ctx)
        for b in native.encode_json(reply("中🌕文")):
            ctx.feed(bytes([b]),"json")
        self.c.finish(ctx,True)
        self.assertEqual(self.prepare([user("后续")]).obj["messages"][-2],assistant("中🌕文"))
        with self.assertRaisesRegex(dispatch.GateError,"context_limit"):
            self.prepare([user("后续")],limit=15)

    def test_duplicate_invalid_or_credential_like_id(self):
        for header in ({ID:"too-short"},{ID:"sk-"+"a"*22},{ID:"a"*129},{MODE:"reset"},
                       {ID:CHAT,MODE:"oops"}, Headers(raw=[(ID.encode(),CHAT.encode())]*2)):
            with self.assertRaisesRegex(dispatch.GateError,"context_id"):
                self.prepare([user("问题")],headers=header)
        with self.assertRaisesRegex(dispatch.GateError,"context_id"):
            self.prepare([user("问题")],metadata={FIELD:CHAT})
        with self.assertRaisesRegex(dispatch.GateError,"context_id"):
            self.prepare([user("问题")],headers={},**{FIELD:False})

    def test_concurrent_preparation_and_clear(self):
        a,b=(self.prepare([user(msg)]) for msg in ("a","b"))
        self.complete(a)
        with self.assertRaisesRegex(dispatch.GateError,"context_changed"):
            self.c.check(b)
        self.push([user("独立")],sid=OTHER)
        queued=self.prepare([user("排队")])
        sending=self.prepare([user("途中")])
        self.c.check(sending)
        self.assertEqual(self.c.clear(USER),1)
        sending.capture(reply("不可落库"))
        self.c.finish(sending,True)
        with self.assertRaisesRegex(dispatch.GateError,"context_changed"):
            self.c.check(queued)
        self.assertEqual(len(self.c._records),1)
        self.assertEqual(self.c.clear(),1)
        self.assertEqual(self.c._bytes,0)

    def test_ephemeral_ciphertext_no_log_and_eviction(self):
        self.c.MAX_SESSIONS=2
        self.push([user("一号秘密")],"回复秘密")
        item=repr(self.c._records)
        for term in ("秘密",CHAT,USER):
            self.assertNotIn(term,item)
        for i in (2,3):
            self.push([user(str(i))],headers={ID:CHAT+str(i)})
        self.assertEqual(len(self.c._records),2)
        self.assertEqual(len(self.prepare([user("再次")]).obj["messages"]),1)
        self.c.MAX_BYTES=230
        self.push([user("四")],headers={ID:CHAT+"4"})
        self.assertLessEqual(self.c._bytes,230)

    def test_turns_not_persisted_and_revoke_or_disable(self):
        with tempfile.TemporaryDirectory() as d:
            q=dispatch.Dispatch(Path(d),b"x"*32)
            self.c=q.context
            created=q.create_key("client",0)
            sid="key:"+created["id"]
            self.push([user("不可存盘")],sid=sid)
            self.assertNotIn("不可存盘".encode(),q.file.read_bytes())
            self.assertFalse(dispatch.Dispatch(Path(d),b"x"*32).context._records)
            q.toggle_key(created["id"],False)
            self.assertFalse(self.c._records)
            self.push([user("不可存盘")],sid=sid)
            q.revoke_key(created["id"])
            self.assertFalse(self.c._records)

    def test_real_sse_framing_utf8_and_done(self):
        async def run():
            ctx=self.prepare([user("流式")])
            self.c.check(ctx)
            frames=[{"choices":[{"delta":d}]} for d in (
                {"role":"assistant"},{"reasoning_content":"私有内容"},{"content":"云"},{"content":"渡🌠"})]
            data=b"".join(event(frame) for frame in frames)+event({"choices":[],"usage":{"total_tokens":3}})+b"data: [DONE]\n\n"
            async def split():
                for i in range(0,len(data),3):
                    yield data[i:i+3]
            check=native.StreamCheck(native.CHAT)
            response=httpx.Response(200,content=split())
            async for chunk in check.chunks(response):
                ctx.feed(chunk,"sse")
            self.assertTrue(check.complete and not check.failed)
            self.c.finish(ctx,True)
            self.assertEqual(self.prepare([user("继续")]).obj["messages"],
                             [user("流式"),assistant("云渡🌠"),user("继续")])
        asyncio.run(run())
