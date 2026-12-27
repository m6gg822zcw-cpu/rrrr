"""Offline contract tests against Studio v0.4.2's four generation adapters."""
import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"site"))
import native as n


CHAT = "/v1/chat/completions"
RESP = "/v1/responses"
ANTH = "/v1/messages"
GEM = "/v1beta/models/studio:streamGenerateContent?alt=sse"
LEVELS = {"thinking_levels":["HIGH","LOW"]}
MAXIMUM = {"thinking_budget":{"min":100,"max":21500}}
SECRET = "private-test-body"


class Thinking(unittest.TestCase):
    def send(self,kind,path,obj,mode="max",caps=None,limit=2_097_152):
        raw = json.dumps(obj,indent=2).encode()
        before = copy.deepcopy(obj)
        new, wire, note = n.apply_thinking(kind,path,obj,raw,mode,limit,caps)
        self.assertEqual(before,obj)
        self.assertEqual(json.loads(wire),new)
        self.assertNotIn(SECRET,note)
        if not note:
            self.assertEqual(raw,wire)
        code,detail,wire2 = n.prepare(kind,path.partition("?")[0],new,wire,limit)
        self.assertIsNone(code,detail)
        if path==RESP:
            self.assertIs(json.loads(wire2)["store"],False)
        return new,note

    def test_catalog_is_filtered_and_idempotent(self):
        raw = {"id":"models/studio","name":SECRET,"thinking_levels":["HIGH",None,"EXTRA_HIGH","low",SECRET],
               "capabilities":{"thinking":True,"thinking_budget":"false","tools":True,"x":SECRET},
               "thinking_budget":{"min":False,"max":20000,"default":SECRET}}
        catalog=n.thinking_catalog([raw,None,{},{"id":"#bad"}])
        self.assertEqual(catalog,{"studio":{"thinking_levels":["low","high","xhigh"],
                        "capabilities":{"thinking":True},"thinking_budget":{"max":20000}}})
        again=n.thinking_catalog([dict(catalog["studio"],id="studio")])
        self.assertEqual(catalog,again)
        self.assertEqual(n.thinking_catalog(None),{})
        self.assertNotIn(SECRET,str(catalog))

    def test_client_default_and_nongeneration_byte_exact(self):
        for kind,path in ((n.CHAT,CHAT),(n.RESP,RESP),(n.ANTH,ANTH),(n.GEM,GEM)):
            obj={"model":"studio","content":SECRET,"reasoning_effort":"medium","stream":True}
            out,note=self.send(kind,path,obj,"client")
            self.assertEqual(note,"")
            self.assertIs(out,obj)
        for kind,path in ((n.RESP,RESP+"/compact"),(n.RESP,RESP+"/input_tokens"),
                          (n.ANTH,ANTH+"/count_tokens"),(n.GEM,"/v1/models/test:countTokens"),
                          (n.CHAT,"/v1/models")):
            obj={"model":"studio"}
            out,note=self.send(kind,path,obj)
            self.assertEqual(note,"")
            self.assertIs(out,obj)

    def test_tavo_explicit_max_keeps_all_turns_tools_and_stream(self):
        messages=[{"role":"system","content":"前文"},
                  {"role":"user","content":"你好"},
                  {"role":"assistant","content":SECRET,
                   "tool_calls":[{"id":"call_1","type":"function","function":{"name":"test","arguments":"{}"}}]},
                  {"role":"tool","tool_call_id":"call_1","content":"结果"},
                  {"role":"user","content":"接着说"}]
        obj={"messages":messages,"model":"studio","stop":["END"],"temperature":0.97,"max_tokens":333,
             "tools":[{"type":"function","function":{"name":"test","parameters":{"type":"object"}}}],
             "stream":True,"stream_options":{"include_usage":True},"reasoning":{"effort":"low","summary":"none"},
             "reasoning_effort":"low","extra_body":{"google":{"thinking_config":{
             "thinking_level":"LOW","thinking_budget":16,"include_thoughts":False}}}}
        new,note=self.send(n.CHAT,CHAT,obj,caps=LEVELS)
        self.assertEqual(new["reasoning_effort"],"high")
        self.assertIn("高档",note)
        self.assertEqual(new["reasoning"],{"summary":"none"})
        self.assertEqual(new["extra_body"]["google"]["thinking_config"],{"include_thoughts":False})
        for field in ("model","messages","tools","stream","max_tokens","stop","temperature","stream_options"):
            self.assertEqual(new[field],obj[field])
        self.assertIs(new["messages"],obj["messages"])

    def test_budget_uses_catalog_before_known_model_fallback(self):
        obj={"model":"gemini-2.5-pro","messages":[],"max_tokens":1024,"reasoning_effort":"low"}
        for caps,maximum in ((MAXIMUM,21500),(None,32768),({"thinking_budget":{"max":999}},999)):
            out,note=self.send(n.CHAT,CHAT,obj,caps=caps)
            self.assertEqual(out["extra_body"]["google"]["thinking_config"],{"thinking_budget":maximum})
            self.assertNotIn("reasoning_effort",out)
            self.assertEqual(out["max_tokens"],1024)
            self.assertIn(str(maximum),note)
        budgets=[]
        for mode in n.THINKING_MODES[2:]:
            new,_=self.send(n.CHAT,CHAT,obj,mode,MAXIMUM)
            budgets.append(new["extra_body"]["google"]["thinking_config"]["thinking_budget"])
        self.assertEqual((budgets[0],budgets[-1]),(100,21500))
        self.assertEqual(sorted(set(budgets)),budgets)

    def test_gemini_native_casing_and_history(self):
        obj={"generation_config":{"temperature":0.7,"thinking_config":{"include_thoughts":True,
             "thinking_level":"LOW","thinking_budget":1}},
             "contents":[{"role":"model","parts":[{"text":SECRET,"thoughtSignature":"opaque"}]},
                         {"role":"user","parts":[{"text":"继续"}]}]}
        out,note=self.send(n.GEM,GEM,obj,caps={"thinking_levels":["HIGH","EXTRA_HIGH"]})
        self.assertEqual(out["generationConfig"],{"temperature":0.7,"thinkingConfig":{
                         "include_thoughts":True,"thinkingLevel":"EXTRA_HIGH"}})
        self.assertEqual(out["contents"],obj["contents"])
        out,note=self.send(n.GEM,"/v1/models/gemini-2.5-flash:generateContent",obj)
        self.assertEqual(out["generationConfig"]["thinkingConfig"],{"include_thoughts":True,"thinkingBudget":24576})

    def test_responses_and_anthropic_adapter_options(self):
        obj={"model":"studio","input":SECRET,"stream":True,"reasoning":{"summary":"none","effort":"low"}}
        new,_=self.send(n.RESP,RESP,obj,caps=LEVELS)
        self.assertEqual(new["reasoning"],{"effort":"high","summary":"none"})
        self.assertEqual(new["input"],SECRET)
        new,_=self.send(n.RESP,RESP,obj,caps=MAXIMUM)
        self.assertEqual(new["model"],"studio(21500)")
        self.assertEqual(new["reasoning"],{"summary":"none"})
        obj={"model":"studio","max_tokens":512,"messages":[{"role":"user","content":SECRET}],
             "thinking":{"type":"enabled","budget_tokens":100,"display":"omitted"},
             "output_config":{"effort":"low","format":{"type":"json_schema"}}}
        new,_=self.send(n.ANTH,ANTH,obj,caps=LEVELS)
        self.assertEqual(new["output_config"],{"effort":"high","format":{"type":"json_schema"}})
        self.assertEqual(new["thinking"],{"type":"adaptive","display":"omitted"})
        new,_=self.send(n.ANTH,ANTH,obj,caps=MAXIMUM)
        self.assertEqual(new["thinking"],{"type":"enabled","budget_tokens":21500,"display":"omitted"})
        self.assertEqual(new["max_tokens"],512)
        new,_=self.send(n.ANTH,ANTH,dict(obj,thinking={"type":"disabled"}),caps=MAXIMUM)
        self.assertNotIn("thinking",new)
        self.assertEqual(new["model"],"studio(21500)")

    def test_history_configuration_does_not_undo_gateway_override(self):
        items=[{"type":"configuration_update","reasoning":{"effort":"low"}},
               {"role":"user","content":SECRET}]
        req={"model":"studio","input":items}
        new,_=self.send(n.RESP,RESP,req,caps=LEVELS)
        self.assertEqual(new["model"],"studio(high)")
        self.assertEqual(new["input"],items)
        messages=[{"role":"system","content":SECRET,"output_config":{"effort":"low"}}]
        new,_=self.send(n.ANTH,ANTH,{"model":"studio","messages":messages},caps=LEVELS)
        self.assertEqual(new["model"],"studio(high)")
        self.assertEqual(new["messages"],messages)

    def test_auto_unsets_effort_but_keeps_visibility(self):
        obj={"model":"studio","reasoning_effort":"high","reasoning":{"effort":"low"},
             "extra_body":{"google":{"thinking_config":{"thinking_budget":1000,"include_thoughts":True}}}}
        new,_=self.send(n.CHAT,CHAT,obj,"auto")
        self.assertNotIn("reasoning_effort",new)
        self.assertNotIn("effort",new["reasoning"])
        self.assertEqual(new["extra_body"]["google"]["thinking_config"],{"include_thoughts":True})

    def test_nearest_supported_and_unknown_capabilities(self):
        req={"model":"studio"}
        for mode,expected in (("minimal","low"),("medium","low"),("xhigh","high"),("max","high")):
            out,_=self.send(n.CHAT,CHAT,req,mode,LEVELS)
            self.assertEqual(out["reasoning_effort"],expected)
        out,note=self.send(n.CHAT,CHAT,req)
        self.assertIn("上游判定",note)
        self.assertEqual(out["reasoning_effort"],"xhigh")
        for caps in ({"capabilities":{"thinking":False}},{"capabilities":{"thinking_budget":True}}):
            out,note=self.send(n.CHAT,CHAT,req,caps=caps)
            self.assertIs(out,req)
            self.assertIn("保留客户端设置",note)
        named={"model":"studio(low)"}
        out,note=self.send(n.CHAT,CHAT,named)
        self.assertIs(out,named)
        self.assertIn("后缀",note)

    def test_limits_duplicates_protected_fields_still_rejected(self):
        for req in ({"reasoning_effort":"low","reasoningEffort":"high"},
                    {"thinking":{"api_key":SECRET}},{"reasoning":"invalid"},
                    {"extra_body":{"google":{"thinking_config":{"proxy":SECRET}}}}):
            with self.assertRaises(n.Rejected) as e:
                self.send(n.CHAT,CHAT,dict(req,model="studio"))
            self.assertNotIn(SECRET,str(e.exception))
        with self.assertRaises(n.Rejected):
            self.send(n.CHAT,CHAT,{"model":"x"},limit=15)
        with self.assertRaises(n.Rejected):
            self.send(n.CHAT,CHAT,{"model":"x"},"ultra-cost")
