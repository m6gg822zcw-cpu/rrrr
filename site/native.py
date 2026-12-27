"""Native JSON routes for YunDu. No user-specified hosts, cookies or outbound headers."""
import json
import math
import time
import re

from starlette.routing import Route

CHAT = "OpenAI Chat"
RESP = "OpenAI Responses"
ANTH = "Anthropic"
GEM = "Gemini"
_MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}(?:\([a-zA-Z0-9_-]{1,20}\))?")
KEY_HEADERS = ("authorization", "x-api-key", "x-goog-api-key")



ALIAS = re.compile(r"[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9._\u4e00-\u9fff-]{0,63}")


def _visible_row(row, real, public):
    """Return ordinary provider metadata only, never another model or a routing hint."""
    fields = ("object", "created", "created_at", "type", "inputTokenLimit", "outputTokenLimit",
              "supportedGenerationMethods", "temperature", "maxTemperature", "topP", "topK",
              "thinking", "max_input_tokens", "max_tokens", "context_length", "capabilities")
    result = {k:row[k] for k in fields if k in row}
    if "id" in row:
        result["id"] = public
    if "owned_by" in row:
        result["owned_by"] = "yundu"
    for field in ("name","display_name","displayName","baseModelId","base_model_id","model"):
        if field in row:
            result[field] = ("models/" if field=="name" and str(row[field]).startswith("models/") else "") + public
    return result


def visible_catalog(data, mapping, detail=None):
    """Project actual provider rows. Never invent a model missing from upstream."""
    def identify(row):
        if not isinstance(row, dict):
            return None
        real = row.get("id",row.get("name"))
        return real.removeprefix("models/") if isinstance(real,str) else None

    if detail is not None:
        if identify(data) != detail or detail not in mapping:
            raise ValueError("inconsistent upstream model")
        return _visible_row(data,detail,mapping[detail])
    field = "data" if "data" in data else "models"
    if not isinstance(data.get(field),list):
        raise ValueError("invalid model catalog")
    seen, models, ids = set(), [], []
    for row in data[field]:
        real = identify(row)
        if real in mapping and real not in seen:
            seen.add(real)
            ids.append(mapping[real])
            models.append(_visible_row(row,real,ids[-1]))
    result = {field:models}
    if "object" in data:
        result["object"] = "list"
    if "has_more" in data:
        result["has_more"] = False
    for key,index in (("first_id",0),("last_id",-1)):
        if key in data:
            result[key] = ids[index] if ids else None
    if "total" in data:
        result["total"] = len(models)
    return result


def public_metadata(frame, alias):
    """Edit only protocol-defined selectors, never text, tool arguments or output schema."""
    if not alias or not isinstance(frame,dict):
        return False
    changed = False
    for item in (frame,frame.get("message"),frame.get("response")):
        if isinstance(item, dict):
            for key in ("model","modelVersion","model_version"):
                if isinstance(item.get(key),str):
                    item[key] = alias
                    changed = True
    return changed


def encode_json(obj):
    return json.dumps(obj,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()


def model_wire(raw, fields):
    """Replace only selected model string spans in already decoded, unique-key JSON."""
    text = raw.decode("utf8")
    decoder = json.JSONDecoder()
    ws = re.compile(r"\s*")
    changes = []

    def visit(start, path, wanted):
        i = ws.match(text,start+1).end()
        while wanted and text[i] != "}":
            key, i = decoder.raw_decode(text,i)
            i = ws.match(text,i).end()
            start = ws.match(text,i+1).end()
            sub = path + (key,)
            if sub in fields:
                _, i = decoder.raw_decode(text,start)
                changes.append((start,i,json.dumps(fields[sub],ensure_ascii=False)))
                wanted.remove(sub)
            else:
                if any(p[:len(sub)]==sub for p in wanted):
                    visit(start,sub,{p for p in wanted if p[:len(sub)]==sub})
                    wanted.difference_update({p for p in wanted if p[:len(sub)]==sub})
                _, i = decoder.raw_decode(text,start)
            i = ws.match(text,i).end()
            if text[i]==",":
                i = ws.match(text,i+1).end()
    visit(ws.match(text).end(),(),set(fields))
    if len(changes) != len(fields):
        raise ValueError("missing selector")
    for start,end,value in reversed(changes):
        text = text[:start]+value+text[end:]
    return text.encode("utf8")



def routes(endpoint):
    items = [Route(p, endpoint, methods=["POST"]) for p in (
        "/v1/responses", "/v1/responses/compact", "/v1/responses/input_tokens",
        "/v1/messages", "/v1/messages/count_tokens")]
    items.append(Route("/v1beta/models", endpoint, methods=["GET"]))
    for prefix in ("/v1/models/", "/v1beta/models/"):
        for action in ("generateContent", "streamGenerateContent", "countTokens"):
            items.append(Route(prefix + "{model}:" + action, endpoint, methods=["POST"]))
        items.append(Route(prefix + "{model}", endpoint, methods=["GET"]))
    return items


def protocol(request):
    path = request.scope["path"]
    if path.startswith("/v1/responses"):
        return RESP
    if path.startswith("/v1/messages") or (
        request.method == "GET" and path.startswith("/v1/models") and "x-api-key" in request.headers
    ):
        return ANTH
    if path.startswith("/v1beta/") or (
        path.startswith("/v1/models") and
        (request.method == "POST" or "x-goog-api-key" in request.headers)
    ):
        return GEM
    return CHAT


def target(request, problem):
    path = request.scope["path"]
    model = request.path_params.get("model")
    if model is not None and not (_MODEL.fullmatch(model) or ALIAS.fullmatch(model)):
        raise problem("route", 400)
    if request.method == "HEAD":
        raise problem("route", 400)
    query = request.scope.get("query_string", b"")
    if query:
        if not path.endswith(":streamGenerateContent") or query != b"alt=sse":
            raise problem("route", 400)
        return path + "?alt=sse"
    return path


def client_key(request, kind, problem):
    values = [(k,v) for k in KEY_HEADERS for v in request.headers.getlist(k)]
    if len(values) != 1:
        raise problem("invalid_key", 401)
    name, value = values[0]
    if name == "authorization" and value[:7].lower() == "bearer ":
        value = value[7:]
    elif not ((kind == ANTH and name == "x-api-key") or
              (kind == GEM and name == "x-goog-api-key")):
        raise problem("invalid_key", 401)
    if not value or len(value) > 256 or not value.isascii():
        raise problem("invalid_key", 401)
    return value.encode("ascii")


def auth_headers(kind, secret, request):
    if kind == ANTH:
        version = request.headers.get("anthropic-version", "")
        if not re.fullmatch(r"\d{4}-\d\d-\d\d", version):
            version = "2023-06-01"
        return {"x-api-key": secret, "anthropic-version": version}
    if kind == GEM:
        return {"x-goog-api-key": secret}
    return {"authorization": "Bearer " + secret}


def error_body(kind, code, message, status):
    if kind == ANTH:
        typ = {401:"authentication_error",403:"permission_error",404:"not_found_error",
               413:"request_too_large",429:"rate_limit_error",503:"overloaded_error"}.get(
                   status, "api_error" if status >= 500 else "invalid_request_error")
        return {"type":"error","error":{"code":code,"message":message,"type":typ}}
    if kind == GEM:
        typ = {401:"UNAUTHENTICATED",403:"PERMISSION_DENIED",404:"NOT_FOUND",
               413:"RESOURCE_EXHAUSTED",429:"RESOURCE_EXHAUSTED",503:"UNAVAILABLE",
               504:"DEADLINE_EXCEEDED"}.get(status,"INTERNAL" if status >= 500 else "INVALID_ARGUMENT")
        return {"error":{"code":status, "status":typ,"message":message}}
    return {"error":{"code":code,"message":message,"type":"gateway_error"}}


# Canonicalize names before policy checks. Studio accepts both proto field styles and
# Go may match case-insensitively. Never put a user-supplied field or value in notes.
def _key(k):
    return k.casefold().replace("_","").replace("-","")


class Rejected(Exception):
    pass


# AIStudio2API v0.4.2 e0f1c3a8: generation levels are ordered as in
# internal/aistudio/generate.go, not by the numeric values in its protobuf.
THINKING_MODES = ("client", "auto", "minimal", "low", "medium", "high", "xhigh", "max")
_EFFORTS = THINKING_MODES[2:-1]
_THINKING_NAMES = dict(zip(THINKING_MODES, ("跟随客户端", "模型默认", "极低", "低", "中", "高", "极高", "最大")))
# Only these exact stable IDs have a fallback budget when the upstream
# admin catalog is unavailable. Never guess an alias or a preview's limits.
# https://docs.cloud.google.com/gemini/platform/models/capabilities/thinking
_BUDGET_LIMITS = {"gemini-2.5-pro": (128,32768), "gemini-2.5-flash": (1,24576),
                  "gemini-2.5-flash-lite": (512,24576)}


def _thinking_info(row):
    levels = row.get("thinking_levels", row.get("thinkingLevels"))
    options = set()
    if isinstance(levels,list):
        for item in levels[:32]:
            if isinstance(item,str):
                level = item.lower()
                options.add("xhigh" if level in ("extra_high","max") else level)
    budget = row.get("thinking_budget")
    caps = row.get("capabilities")
    return {
        "thinking_levels": [value for value in _EFFORTS if value in options],
        "thinking_budget": {k:budget[k] for k in ("min","max") if isinstance(budget,dict)
                            and type(budget.get(k)) is int and 0 <= budget[k] <= 2**31-1},
        "capabilities": {k:caps[k] for k in ("thinking","thinking_level","thinking_budget")
                         if isinstance(caps,dict) and type(caps.get(k)) is bool}
    }


def thinking_catalog(rows):
    """Project only safe fields from the fixed upstream's authenticated /api/models."""
    catalog = {}
    for row in rows[:2048] if isinstance(rows,list) else ():
        if not isinstance(row,dict) or not isinstance(row.get("id"),str):
            continue
        model = row["id"].removeprefix("models/")
        if _MODEL.fullmatch(model):
            catalog[model] = _thinking_info(row)
    return catalog


def _thinking_setting(model,mode,info):
    """Return (effort, budget, receipt). A known unsupported setting must not
    replace the client's options or be reported as an executed thinking level."""
    note = "思考 · " + _THINKING_NAMES[mode]
    if mode == "auto":
        return "", None, note
    levels, budget, caps = (info[k] for k in ("thinking_levels","thinking_budget","capabilities"))
    wanted = "xhigh" if mode == "max" else mode
    if levels:
        # Same nearest-tier rule as Studio, preferring the lower tier on ties.
        rank = _EFFORTS.index(wanted)
        level = min(levels,key=lambda name: abs(_EFFORTS.index(name)-rank))
        return level, None, note + " → 请求" + _THINKING_NAMES[level] + "档"
    if caps.get("thinking_level") is not True and (budget or caps.get("thinking_budget") or model in _BUDGET_LIMITS):
        lower, upper = _BUDGET_LIMITS.get(model,(1,0))
        lower, upper = max(1,budget.get("min",lower)), budget.get("max",upper)
        if upper < lower:
            return None, None, "思考 · 无有效预算上限，保留客户端设置"
        # Scale only the thinking allocation. Never inflate the caller's output cap.
        scale = {"minimal":0,"low":1,"medium":4,"high":8,"xhigh":12,"max":16}
        value = lower + (upper-lower)*scale[mode]//16
        return "", value, note + " → 请求预算 " + str(value)
    if not any(caps.values()) and any(v is False for v in caps.values()):
        return None, None, "思考 · 目录未声明支持，保留客户端设置"
    return wanted, None, note + " → 请求" + _THINKING_NAMES[wanted] + "档，由上游判定"


def _thinking_remove(obj,field):
    # _check_tree rejects ambiguous spelling before this helper runs.
    match = next((k for k in obj if _key(k)==_key(field)),None)
    return obj.pop(match) if match is not None else None


def _thinking_path(obj,*path,create=False):
    """Copy just the option branches touched by a server override."""
    for key in path:
        previous = _thinking_remove(obj,key)
        if previous is None and not create:
            return {}
        if previous is not None and not isinstance(previous,dict):
            raise Rejected("思考配置需要 JSON 对象。")
        obj[key] = dict(previous or {})
        obj = obj[key]
    return obj


def _thinking_fields(kind,obj,effort,budget):
    """Keep history, tools, output limits, display preferences and streaming intact."""
    fixed = dict(obj)
    suffix = False
    if kind == CHAT:
        _thinking_remove(fixed,"reasoning_effort")
        _thinking_remove(_thinking_path(fixed,"reasoning"),"effort")
        extra = _thinking_path(fixed,"extra_body","google","thinking_config",create=budget is not None)
        for field in ("thinking_level","thinking_budget"):
            _thinking_remove(extra,field)
        if budget is not None:
            extra["thinking_budget"] = budget
        elif effort:
            fixed["reasoning_effort"] = effort
    elif kind == GEM:
        # Studio accepts snake_case input, but maps the native proto names.
        cfg = _thinking_path(fixed,"generationConfig","thinkingConfig",create=bool(effort) or budget is not None)
        for field in ("thinkingLevel","thinkingBudget"):
            _thinking_remove(cfg,field)
        if budget is not None:
            cfg["thinkingBudget"] = budget
        elif effort:
            cfg["thinkingLevel"] = "EXTRA_HIGH" if effort=="xhigh" else effort.upper()
    elif kind == RESP:
        reasoning = _thinking_path(fixed,"reasoning",create=bool(effort))
        _thinking_remove(reasoning,"effort")
        if effort:
            reasoning["effort"] = effort
        items = obj.get("input")
        # An in-band configuration_update outranks top-level reasoning.effort.
        suffix = budget is not None or (isinstance(items,list) and any(
            isinstance(item,dict) and item.get("type")=="configuration_update" for item in items))
    elif kind == ANTH:
        cfg = _thinking_path(fixed,"output_config",create=bool(effort))
        _thinking_remove(cfg,"effort")
        if effort:
            cfg["effort"] = effort
        thinking = _thinking_remove(fixed,"thinking")
        if thinking is not None and not isinstance(thinking,dict):
            raise Rejected("thinking 需要 JSON 对象。")
        # Never enable visible thought blocks when an Anthropic client didn't
        # request them. An omitted thinking field keeps HideThinking enabled.
        if thinking and thinking.get("type") in ("enabled","adaptive"):
            cfg = dict(thinking)
            _thinking_remove(cfg,"budget_tokens")
            cfg["type"] = "adaptive" if budget is None else "enabled"
            if budget is not None:
                cfg["budget_tokens"] = budget
            fixed["thinking"] = cfg
        elif budget is not None:
            suffix = True
        items = obj.get("messages")
        suffix = suffix or (isinstance(items,list) and any(
            isinstance(item,dict) and item.get("role")=="system" and item.get("output_config") for item in items))
    # Studio's documented model suffix is applied in prepareMember *after*
    # per-message settings. It carries budgets where a protocol has no field.
    # The model base was already resolved by the key's allowlist. Never include
    # user text in the suffix, mutate prior messages, or issue a retry.
    if suffix:
        model = fixed.get("model")
        if not isinstance(model,str) or not _MODEL.fullmatch(model.removeprefix("models/")):
            raise Rejected("请从模型目录选择有效的 model。")
        fixed["model"] = model+"("+ (str(budget) if budget is not None else effort or "auto") +")"
    return fixed


def apply_thinking(kind,path,obj,raw,mode,limit,capabilities=None):
    """Project an administrator choice onto a single native generation call.
    Client mode and token-count, compact, and catalog paths are byte-exact."""
    if mode not in THINKING_MODES:
        raise Rejected("思考档位无效，请检查管理设置。")
    clean_path = path.partition("?")[0]
    generation = (kind,clean_path) in ((CHAT,"/v1/chat/completions"),(RESP,"/v1/responses"),
                                     (ANTH,"/v1/messages"))
    if kind==GEM:
        generation = clean_path.endswith((":generateContent",":streamGenerateContent"))
    if mode=="client" or not generation:
        return obj,raw,""
    model = clean_path.rsplit("/",1)[-1].partition(":")[0] if kind==GEM else obj.get("model")
    if isinstance(model,str) and model.endswith(")") and "(" in model:
        return obj,raw,"思考 · 采用上游模型名已有后缀"
    model = model.removeprefix("models/") if isinstance(model,str) else ""
    info = _thinking_info(capabilities if isinstance(capabilities,dict) else {})
    effort,budget,note = _thinking_setting(model,mode,info)
    if effort is None:
        return obj,raw,note
    try:
        _check_tree(obj,kind)
        fixed = _thinking_fields(kind,obj,effort,budget)
        wire = encode_json(fixed)
    except (ValueError,OverflowError,RecursionError):
        raise Rejected("无法调整思考设置，请检查请求结构。") from None
    if len(wire)>limit:
        raise Rejected("调整思考设置后请求过大，请缩短输入。")
    return fixed,wire,note


_ROUTE = set("""proxy proxyurl proxies apiurl baseurl apibase apibaseurl endpoint headers
extraheaders authorization cookie apikey accesstoken account accountid xaistudioaccount
authorizationtoken password upstream httpclient network egress xgoogapikey xapikey""".split())
_STATE = set("""previousresponseid cachedcontent fileid fileids fileuri vectorstoreids
promptid containerid conversation""".split())
_HOSTED = set("""mcp mcpservers serverurl serverlabel streamablehttptransport websearchoptions
googlesearch googlesearchretrieval googlemaps urlcontext codesandbox codeexecution
filesearch enterpriseretrieval retrieval computeruse httpoptions""".split())
_SCHEMA = set("""parameters parametersjsonschema inputschema responseschema responsejsonschema
schema partmetadata""".split())
_TOOLS = {"function", "custom", "namespace", "client"}
_BLOCKED = "托管工具、远程 MCP 和服务器执行选项未开放，请使用客户端函数。"
_MEDIA = "请使用内嵌媒体数据，不能引用远程网址、文件或其他会话。"


def _check_tree(node, kind, depth=0, parent=""):
    if depth > 64:
        raise Rejected("JSON 嵌套过深。")
    if isinstance(node, list):
        for item in node:
            _check_tree(item, kind, depth+1, parent)
        return
    if not isinstance(node, dict):
        if type(node) is float and not math.isfinite(node):
            raise Rejected("数值超出范围。")
        return
    fields = {}
    for raw, value in node.items():
        key = _key(raw)
        if key in fields:
            raise Rejected("请勿重复设置同名参数。")
        fields[key] = value
    typ = fields.get("type")
    if not isinstance(typ,str):
        typ = ""
    typ = _key(typ)
    if typ.startswith("mcp") or typ in ("tooladdition","additionaltools","toolsearchoutput"):
        raise Rejected(_BLOCKED)
    if typ in ("itemreference","containerupload","inputvideoreference") or (
            kind == RESP and parent == "input" and "id" in fields and not typ and not fields.get("role")):
        raise Rejected(_MEDIA)
    if parent == "audio" and fields.get("id"):
        raise Rejected(_MEDIA)
    for key, value in fields.items():
        if value is None:
            continue
        if key in _SCHEMA:  # Application-defined field names inside a JSON schema are data.
            continue
        if key in _ROUTE:
            raise Rejected("请求不能指定代理、账号、凭据或自定义请求头。")
        if key in _STATE:
            raise Rejected(_MEDIA)
        if key in _HOSTED:
            raise Rejected(_BLOCKED)
        if key == "background" and depth == 0 and value is not False:
            raise Rejected("仅支持前台请求，请关闭 background。")
        if key == "store" and depth == 0 and kind == RESP and "store" not in node:
            raise Rejected("请使用小写 store。")
        if (key == "n" and depth == 0 or key == "candidatecount") and (
                type(value) is not int or value != 1):
            raise Rejected("单次请求仅支持一个候选，请设置 n 或 candidateCount 为 1。")
        if key in ("url","imageurl","fileurl","audiourl","videourl"):
            if isinstance(value, dict) and key != "url":
                pass
            elif not (isinstance(value,str) and value.lower().startswith("data:")):
                raise Rejected(_MEDIA)
        if key == "tools":
            if not isinstance(value,list):
                raise Rejected("tools 需要数组。")
            for tool in value:
                if not isinstance(tool,dict):
                    raise Rejected(_BLOCKED)
                spec = {_key(k):v for k,v in tool.items()}
                t = spec.get("type", "")
                if kind == GEM:
                    if set(spec) != {"functiondeclarations"}:
                        raise Rejected(_BLOCKED)
                elif kind == ANTH:
                    if t not in ("","custom","client") or "name" not in spec:
                        raise Rejected(_BLOCKED)
                elif not isinstance(t,str) or t not in _TOOLS:
                    raise Rejected(_BLOCKED)
        _check_tree(value, kind, depth + 1, key)


def prepare(kind, path, obj, raw, limit):
    """Keep original request bytes except for mandatory stateless Responses."""
    try:
        _check_tree(obj, kind)
        if kind != GEM:
            model = obj.get("model")
            if not isinstance(model,str) or not _MODEL.fullmatch(model.removeprefix("models/")):
                raise Rejected("请从模型目录选择有效的 model。")
        wire = raw
        if path == "/v1/responses" and obj.get("store") is not False:
            if "store" in obj:
                wire = json.dumps(dict(obj,store=False),ensure_ascii=False,allow_nan=False,
                                  separators=(",",":")).encode()
            else:
                # Preserve spaces, unicode escapes, numeric literals and ordering.
                end = raw.rfind(b"}")
                wire = raw[:end] + b',"store":false' + raw[end:]
            if len(wire) > limit:
                raise Rejected("添加无状态选项后请求超出大小限制，请缩短输入。")
            return None, kind + " · 已补设 store=false，按无状态请求处理", wire
        return None, kind + " · 原生透传", wire
    except Rejected as exc:
        return "unsupported_parameter", kind + " · " + str(exc), None
    except (RecursionError, ValueError, OverflowError):
        return "unsupported_parameter", kind + " · 请检查请求结构。", None


def diagnostic(kind, path, obj):
    """Project only message shapes. Never copy user values into persisted notes."""
    if kind in (CHAT, ANTH):
        return obj
    rows = []
    if kind == RESP:
        if isinstance(obj.get("instructions"), str):
            rows.append({"role":"system", "content":obj["instructions"]})
        items = obj.get("input", [])
        if isinstance(items,str):
            rows.append({"role":"user", "content":items})
        elif isinstance(items,list):
            rows.extend(items)
        stream = obj.get("stream") is True
    else:
        payload = obj.get("generateContentRequest",obj.get("generate_content_request",obj))
        payload = payload if isinstance(payload,dict) else obj
        parts = payload.get("contents",[])
        for row in parts if isinstance(parts,list) else []:
            if isinstance(row,dict):
                role = row.get("role","user")
                parts = row.get("parts",[])
                rows.append({"role":"assistant" if role=="model" else role,
                             "content":[{"type":"text","text":p["text"]} if
                              isinstance(p,dict) and isinstance(p.get("text"),str) else {}
                              for p in parts] if isinstance(parts,list) else []})
        stream = path.endswith(":streamGenerateContent")
    return {"messages":rows, "stream":stream}


def prepare_chat_stream(obj, raw, accept, limit):
    """Normalise explicit stream intent only. Never infer it from usage/settings."""
    flag = obj.get("stream")
    if isinstance(flag, bool):
        return obj, raw, ""
    missing = "stream" not in obj
    if missing and [v.lower().strip() for v in accept] == ["text/event-stream"]:
        value = True
        note = "根据客户端明确要求的 SSE 补设 stream=true"
    elif type(flag) is int and flag in (0, 1):
        value = bool(flag)
        note = "已将 stream 的数字开关转为布尔值"
    elif isinstance(flag, str) and flag.strip().lower() in ("true", "false", "0", "1"):
        value = flag.strip().lower() in ("true", "1")
        note = "已将 stream 的文字开关转为布尔值"
    elif missing:
        return obj, raw, ""
    else:
        raise Rejected("stream 需要 true 或 false。")
    clean = dict(obj, stream=value)
    try:
        encoded = json.dumps(clean, ensure_ascii=False, separators=(",",":"), allow_nan=False).encode()
    except (ValueError, OverflowError, RecursionError):
        raise Rejected("请求含无效数值、过深嵌套或无效字符。") from None
    if len(encoded) > limit:
        raise Rejected("调整 stream 后请求过大。")
    return clean, encoded, note


def has_text(kind, frame):
    """Never count reasoning, role, tool arguments, usage, or completion snapshots."""
    def rows(obj):
        return obj if isinstance(obj, list) else ()
    def field(obj, name):
        return obj.get(name) if isinstance(obj, dict) else None
    def text(value):
        return isinstance(value, str) and bool(value)
    if kind == CHAT:
        for choice in rows(frame.get("choices")):
            content = field(field(choice, "delta"), "content")
            if text(content) or any(field(p, "type") in ("text","output_text")
                                    and text(field(p,"text")) for p in rows(content)):
                return True
    elif kind == RESP:
        return frame.get("type") == "response.output_text.delta" and text(frame.get("delta"))
    elif kind == ANTH:
        if frame.get("type") == "content_block_start":
            p = frame.get("content_block")
            return field(p,"type") == "text" and text(field(p,"text"))
        p = frame.get("delta")
        return frame.get("type") == "content_block_delta" and field(p,"type") == "text_delta" and text(field(p,"text"))
    elif kind == GEM:
        for cand in rows(frame.get("candidates")):
            for item in rows(field(field(cand, "content"), "parts")):
                if not field(item,"thought") and text(field(item,"text")):
                    return True
    return False


class Delivery:
    """Only counters and elapsed times. Do not keep references to parsed frames."""
    def __init__(self, started):
        self.started = started
        self.requested = False
        self.format = "unknown"
        self.events = self.parts = 0
        self.first = self.last = None
        self.stage, self.since = "check", started
        self.queue_ms = self.egress_ms = self.header_ms = self.event_ms = self.text_ms = None
        self.sent_at = self.head_at = self.event_at = None
        self.beats = 0
        self.cached = None
        self.has_tool_output = False

    @staticmethod
    def _ms(end, start):
        return None if start is None or end is None else max(0, int((end - start) * 1000))

    def stage_at(self, name):
        now = time.monotonic()
        if name == "egress":
            self.queue_ms = self._ms(now, self.since)
        elif name == "upstream":
            self.sent_at = now
        elif name == "first":
            self.head_at = now
            self.header_ms = self._ms(now, self.sent_at)
        self.stage, self.since = name, now

    def progress(self, status=0):
        # Snapshots are computed on demand, in memory. No SQLite write per token.
        now = time.monotonic()
        duration = self._ms(now, self.since)
        stage = ("done" if status == 200 else "error") if status else self.stage
        return dict(stage=stage, failed_at=self.stage if status and status != 200 else None,
            elapsed_ms=self._ms(now, self.started), stage_ms=duration,
            queue_ms=duration if self.stage == "queue" else self.queue_ms,
            egress_ms=duration if self.stage == "egress" and self.egress_ms is None else self.egress_ms,
            cached=self.cached, header_ms=self.header_ms, event_ms=self.event_ms,
            text_ms=self.text_ms,
            first_ms=self.first, last_ms=self.last, events=self.events,
            parts=self.parts, beats=self.beats, stale_ms=self._ms(now, self.event_at or self.sent_at))

    def event(self, kind, frame):
        self.events += 1
        now = self.event_at = time.monotonic()
        if self.event_ms is None:
            self.event_ms = self._ms(now, self.sent_at)
        if has_text(kind, frame):
            self.parts += 1
            self.last = self._ms(now, self.started)
            if self.first is None:
                self.first = self.last
                self.text_ms = self._ms(now, self.sent_at)
                self.stage, self.since = "stream", now
        elif kind == CHAT and isinstance(frame.get("choices"), list):
            for choice in frame["choices"]:
                delta = choice.get("delta") if isinstance(choice,dict) else None
                if isinstance(delta,dict) and any(delta.get(k) for k in ("tool_calls","function_call","audio")):
                    self.has_tool_output = True

    def summary(self, status):
        if status != 200:
            state = "error"
        elif not self.requested:
            state = "no_stream"
        elif self.format == "json":
            state = "json_reply"
        elif self.format == "unknown":
            state = "unknown"
        elif not self.parts:
            state = "no_text"
        elif self.parts == 1:
            state = "single"
        else:
            state = "burst" if self.last - self.first < 100 else "incremental"
        return dict(requested=self.requested,format=self.format,events=self.events,
                    parts=self.parts,first_ms=self.first,last_ms=self.last,state=state)


class StreamCheck:
    """Bounded framing for Studio SSE lines and Gemini REST JSON arrays."""
    FRAME_LIMIT = 8 * 1024 * 1024
    def __init__(self, kind, sse=True, delivery=None, alias=None):
        self.alias = alias
        self.delivery = delivery
        self.kind = kind
        self.sse = sse
        self.complete = False
        self.failed = False

    async def _lines(self, response):
        # Split only on LF, never on a UTF-8 line separator inside a JSON string.
        pending = bytearray()
        async for chunk in response.aiter_bytes():
            start = 0
            while start < len(chunk):
                stop = chunk.find(b"\n", start) + 1
                pending.extend(chunk[start:(stop or len(chunk))])
                if len(pending) > self.FRAME_LIMIT:
                    raise ValueError("oversized stream frame")
                if not stop:
                    break
                yield bytes(pending)
                pending.clear()
                start = stop
        if pending:
            yield bytes(pending)

    def _error(self, prefix, start):
        self.failed = True
        msg = error_body(self.kind, "stream_error", "上游流式请求中断。", 502)
        if self.kind == RESP:
            msg = {"type":"response.failed","response":{"status":"failed", **msg}}
        if not self.sse:
            prefix = b"[" if start else b""
        return prefix + json.dumps(msg,ensure_ascii=False).encode() + (
            b"\n\n" if self.sse else b"\r\n]\n")

    def _accept(self, frame):
        if not isinstance(frame, dict):
            return False
        event = frame.get("type")
        if frame.get("error") is not None or event in ("error", "response.failed") or (
            isinstance(frame.get("response"),dict) and frame["response"].get("error")
        ):
            return False
        if self.delivery is not None:
            self.delivery.event(self.kind, frame)
        if self.kind == RESP and event in ("response.completed","response.incomplete"):
            self.complete = True
        if self.kind == ANTH and event == "message_stop":
            self.complete = True
        if self.kind == GEM:
            candidates = frame.get("candidates")
            if isinstance(candidates,list) and any(isinstance(c,dict) and
               c.get("finishReason") for c in candidates):
                self.complete = True
            if frame.get("promptFeedback"):
                self.complete = True
        return True

    async def _array(self, response):
        # Keep each separator with the following object. Emit only full verified
        # objects, byte-for-byte. Newlines and network chunks are not boundaries.
        state = "open"
        pending = bytearray()
        depth = offset = 0
        quoted = escaped = emitted = False

        def unique(pairs):
            obj = dict(pairs)
            if len(obj) != len(pairs):
                raise ValueError("duplicate key")
            return obj

        try:
            async for chunk in response.aiter_bytes():
                for ch in chunk:
                    if len(pending) >= self.FRAME_LIMIT:
                        raise ValueError("oversized array frame")
                    pending.append(ch)
                    if state == "object":
                        if quoted:
                            if escaped:
                                escaped = False
                            elif ch == 92:
                                escaped = True
                            elif ch == 34:
                                quoted = False
                        elif ch == 34:
                            quoted = True
                        elif ch in b"{[":
                            depth += 1
                        elif ch in b"}]":
                            depth -= 1
                            if not depth:
                                frame = json.loads(pending[offset:], object_pairs_hook=unique)
                                if not self._accept(frame):
                                    raise ValueError("upstream error")
                                emitted = True
                                state = "after"
                                if public_metadata(frame,self.alias):
                                    yield bytes(pending[:offset]) + encode_json(frame)
                                else:
                                    yield bytes(pending)
                                pending.clear()
                                del frame
                    elif ch in b" \t\r\n":
                        continue
                    elif state == "open" and ch == 91:
                        state = "first"
                    elif state in ("first", "next") and ch == 123:
                        offset = len(pending) - 1
                        state = "object"
                        depth = 1
                    elif state == "after" and ch == 44:
                        state = "next"
                    elif state in ("first","after") and ch == 93:
                        state = "closed"
                    else:
                        raise ValueError("invalid array")
        except (ValueError, RecursionError):
            self.complete = False
            patch = self._error(b"", not emitted)
            yield (b"," if emitted else b"") + patch
            return
        if state == "closed":
            yield bytes(pending)
        else:
            self.complete = False

    async def chunks(self, response):
        if not self.sse:
            async for block in self._array(response):
                yield block
            return
        # Keep one event at most. Send its terminating blank line with the JSON
        # in the same ASGI write. Do not wait for another event or for EOF.
        lines = bytearray()
        async for line in self._lines(response):
            if len(lines) + len(line) > self.FRAME_LIMIT:
                raise ValueError("oversized SSE event")
            if line not in (b"\n",b"\r\n"):
                # A Chat data row with a complete JSON object is independently
                # decodable. Some adapters delay the blank line until the next
                # token, or omit it. Forward one canonical event immediately.
                # For multi-line JSON, keep collecting to the SSE delimiter.
                if self.kind == CHAT and not lines and line.startswith(b"data:"):
                    packet = self._packet(line, b"\n", partial=True)
                    if packet is not None:
                        yield packet
                        if self.failed or self.complete:
                            return
                        continue
                lines.extend(line)
                continue
            if lines:
                packet = self._packet(bytes(lines), line)
                lines.clear()
                if packet:
                    yield packet
                if self.failed or (self.complete and self.kind in (CHAT, RESP, ANTH)):
                    return
        if lines:
            # Some providers close right after the terminal event.
            packet = self._packet(bytes(lines), b"\n")
            if packet:
                yield packet

    def _packet(self, lines, end, *, partial=False):
        # Keep event boundaries intact across HTTP chunks and UTF-8 splits.
        fields = lines.rstrip(b"\r\n").split(b"\n")
        payload = []
        for line in fields:
            line = line.rstrip(b"\r")
            if line.startswith(b"data:"):
                payload.append(line[5:].removeprefix(b" "))
        data = b"\n".join(payload).strip()
        if self.kind == CHAT and data == b"[DONE]":
            self.complete = True
            return b"data: [DONE]\n\n"
        if partial and not data:
            return None
        if data:
            try:
                frame = json.loads(data)
            except (ValueError, RecursionError):
                if partial:
                    return None
                frame = None
            if not self._accept(frame):
                prefix = b"event: error\n" if self.kind == ANTH else (
                    b"event: response.failed\n" if self.kind == RESP else b"")
                return prefix + self._error(b"data: ", False)
            # Event framing and the generated text are independent of the public model ID.
            if public_metadata(frame,self.alias):
                data = encode_json(frame)
                metadata = [line.rstrip(b"\r") for line in fields if not line.startswith(b"data:")]
                return b"\n".join(metadata + [b"data: " + data]) + b"\n\n"
            # The Chat endpoint carries data-only events. Retain JSON tokens,
            # normalise CRLF and ensure exactly one space after data: for Tavo.
            if self.kind == CHAT:
                if len(payload)>1:
                    data = b" ".join(payload)
                return b"data: " + data + b"\n\n"
        return lines + (b"" if lines.endswith(b"\n") else end) + end
