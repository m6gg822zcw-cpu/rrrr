"""云渡 3.3.0 • authenticated console and account-bound native API routes."""

import asyncio
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import aclosing, suppress
from pathlib import Path

import anyio
import native
import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

from dispatch import GateError, model_id
from account_routes import Policy, PENDING
from egress import Control, OPS as EGRESS_OPS, ProxyError
from monitor import inspect_usage
from operations import Console
from studio_admin import STUDIO_OPS, safe_task, studio_action, failed_login_ids

UPSTREAM = "http://studio:2048"
MAX_BYTES = 2 * 1024 * 1024
STATES = {"ready", "disabled", "cooldown", "auth_required", "restricted", "busy"}
TRANSITIONS = {"syncing", "saving", "refreshing", "draining"}
STEPS = {"login", "reading", "checking", "saving", "verifying", "verify"}
SAFE_EMAIL = re.compile(r"[A-Za-z0-9._+%-]{1,120}@[A-Za-z0-9.-]{1,128}")
SAFE_VERSION = re.compile(r"[vV]?[.0-9A-Za-z_-]{1,32}")
HEADER = {"cache-control": "no-store", "x-content-type-options": "nosniff"}

def _seconds(name, default, minimum, maximum):
    value = os.environ.get(name, "").strip()
    if re.fullmatch("[0-9]{1,4}", value):
        seconds = int(value)
        if minimum <= seconds <= maximum:
            return seconds
    return default


HEARTBEAT_S = _seconds("YUNDU_SSE_HEARTBEAT_S", 8, 3, 20)
UPSTREAM_HEADERS_S = _seconds("YUNDU_HEADERS_S", 120, 15, 300)
STREAM_IDLE_S = _seconds("YUNDU_IDLE_S", 90, 30, 300)
FIRST_TEXT_S = _seconds("YUNDU_FIRST_TEXT_S", 180, 30, 600)

EXPLAIN = {
    "generation_settings": "请检查思考深度、模型和单聊 Key 范围。",
    "context_id": "会话标识格式错误、重复或未指定。请为每段聊天设置独立会话标识。",
    "context_missing": "续接记录已失效，请携带完整历史或开启新会话。",
    "context_changed": "对话已更新或清除，请刷新后再试。",
    "context_limit": "上下文超过限制，请压缩历史或重新开始。",
    "model_forbidden": "此密钥不能调用该模型，请刷新模型列表后选择。",
    "model_config": "请检查模型 ID、公开名称和授权范围。",
    "model_conflict": "模型名称重复或与其他模型 ID 冲突。",
    "model_missing": "密钥已移除，请刷新后再试。",
    "model_stale": "模型设置已更新，请刷新后再试。",
    "upstream_headers_timeout": "等待上游响应头超时。请查看请求透视中的排队、出口和上游耗时。",
    "stream_idle_timeout": "上游长时间没有有效数据，流式传输已停止。已收到的回复可能不完整。",
    "first_text_timeout": "上游长时间没有返回正文。请在请求透视检查事件数和模型设置。",
    "route_missing": "未找到账号对应的出口。请打开云渡同步账号并绑定线路。",
    "route_busy": "正在核对账号出口。请在云渡完成授权后刷新账号列表。",
    "route_metadata": "上游账号区域或时区资料不完整，请先核对账号设置。",
    "route_mismatch": "账号的代理绑定未通过复核。请在账号页重新绑定并检查。",
    "route_unknown": "未识别账号出口，已停止转发。请在云渡账号页重新绑定。",
    "route_in_use": "该线路仍有账号使用，或有账号的出口无法核对，请先改绑。",
    "route_limit": "独立线路数量已达上限。",
    "proxy_changed": "诊断出口 IP 与锁定值不同，已阻断该线路。",
    "egress_busy": "线路正在检测或使用中，请稍后重试。",
    "message_order": "仅支持首条 system 和交替的 user / assistant，中途插入的系统消息无法无损传递。",
    "user_must_be_last": "末条应为 user，助手预填无法保证原样传递。",
    "unsupported_parameter": "有未支持的请求参数。请检查 stop、工具、思考参数和扩展字段。",
    "plain_text_only": "仅支持非空纯文本，不能含首尾空白。",
    "message_fields": "每条消息只允许包含 role 和 content。",
    "invalid_model": "请选择列表中的 Gemini 文本模型。",
    "egress_empty": "请先在云渡「我的 → Gemini 网络出口」保存代理。",
    "egress_offline": "出口服务不可用，已阻止直连。",
    "probe_failed": "出口检测未通过，请到云渡重新检测。",
    "gateway_closed": "接口尚未绑定，请到云渡「密钥」页绑定账号。",
    "invalid_key": "请核对密钥，专用 Key 可能已撤销。",
    "duplicate": "该幂等标识已使用，未重复发送。",
    "queue_full": "队列已满，当前请求未发送。",
    "queued_timeout": "排队时间超过 30 秒，未发送。",
    "binding_changed": "等待期间转发设置变化，本次已取消。",
    "memory_protection": "服务器内存保护生效，暂不接收新对话。",
    "session_conflict": "会话 Key 已绑定其他账号，未发送聊天记录。",
    "paused": "转发已暂停，请在云渡调度页核对原因。",
    "studio_429": "指定账号被限流，本次请求已停止。",
}


class Problem(Exception):
    def __init__(self, code, status=502):
        self.code, self.status = code, status


async def sse_packets(source, delivery, kind):
    """One pending upstream read, no unbounded buffering and no model retries.

    Wait for confirmed SSE headers before sending comments. Only complete data
    events advance the idle timer. Local or upstream comments cannot mask a stall.
    """
    pending = None
    try:
        while True:
            pending = asyncio.create_task(anext(source))
            while True:
                due = (delivery.event_at or delivery.head_at) + STREAM_IDLE_S
                reason = "stream_idle_timeout"
                if kind == native.CHAT and delivery.first is None and not delivery.has_tool_output:
                    limit = delivery.sent_at + FIRST_TEXT_S
                    if limit < due:
                        due, reason = limit, "first_text_timeout"
                remaining = due - time.monotonic()
                if remaining <= 0:
                    raise Problem(reason, 504)
                ready, _ = await asyncio.wait((pending,), timeout=min(HEARTBEAT_S, remaining))
                if ready:
                    break
                if time.monotonic() >= due:
                    raise Problem(reason, 504)
                delivery.beats += 1
                yield b": keep-alive\n\n"
            try:
                packet = pending.result()
            except StopAsyncIteration:
                return
            pending = None
            yield packet
    finally:
        with anyio.CancelScope(shield=True):
            if pending is not None:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
            await source.aclose()


def sse_error(kind, code):
    prefix = b""
    payload = native.error_body(kind, code, EXPLAIN.get(code, "流式传输未完成。"), 504)
    if kind == native.RESP:
        prefix = b"event: response.failed\n"
        payload = {"type":"response.failed","response":{"status":"failed", **payload}}
    elif kind == native.ANTH:
        prefix = b"event: error\n"
    return prefix + b"data: " + json.dumps(payload, ensure_ascii=False).encode() + b"\n\n"


def out(body, code=200):
    return JSONResponse(body, status_code=code, headers=HEADER)


def number(value):
    if type(value) is not int or not 0 <= value <= 2**53 - 1:
        raise Problem("schema")
    return value


def unique(pairs):
    obj = dict(pairs)
    if len(pairs) != len(obj):
        raise ValueError
    return obj


def invalid(value):
    raise ValueError


def decode(raw):
    data = json.loads(
        raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid
    )
    if type(data) is not dict:
        raise ValueError
    return data


async def read_input(request, limit):
    if (
        request.headers.get("content-type", "").split(";")[0].lower().strip()
        != "application/json"
        or request.headers.get("content-encoding", "identity") != "identity"
    ):
        raise Problem("json_required", 415)
    raw = bytearray()
    async for part in request.stream():
        if len(raw) + len(part) > limit:
            raise Problem("too_large", 413)
        raw.extend(part)
    try:
        return bytes(raw), decode(raw)
    except (ValueError, RecursionError):
        raise Problem("invalid_json", 400) from None


def preflight(obj):
    # This is an ingress shape check. Only the upstream can verify its final wire format.
    allowed = {
        "model",
        "messages",
        "temperature",
        "top_p",
        "max_tokens",
        "max_completion_tokens",
        "stream",
        "n",
    }
    if set(obj) - allowed:
        return "unsupported_parameter"
    if not isinstance(obj.get("model"), str) or not re.fullmatch(
        r"gemini-[a-z0-9.-]{1,80}", obj["model"]
    ):
        return "invalid_model"
    if type(obj.get("n", 1)) is not int or obj.get("n", 1) != 1:
        return "one_choice_only"
    if type(obj.get("stream", False)) is not bool:
        return "invalid_stream"
    if all(x in obj for x in ("max_tokens", "max_completion_tokens")):
        return "two_token_limits"
    for k in ("max_tokens", "max_completion_tokens"):
        if k in obj and (type(obj[k]) is not int or not 0 < obj[k] <= 2**31 - 1):
            return "invalid_token_limit"
    for k, m in (("temperature", 2), ("top_p", 1)):
        if k in obj and (type(obj[k]) not in (int, float) or not 0 <= obj[k] <= m):
            return "invalid_sampling"
    msgs = obj.get("messages")
    if not isinstance(msgs, list) or not msgs:
        return "messages_required"
    expected = "user"
    for n, m in enumerate(msgs):
        if type(m) is not dict or set(m) != {"role", "content"}:
            return "message_fields"
        body = m["content"]
        if not isinstance(body, str) or not body.strip() or body.strip() != body:
            return "plain_text_only"
        try:
            body.encode("utf8")
        except UnicodeError:
            return "invalid_text"
        if n == 0 and m["role"] == "system":
            continue
        if m["role"] != expected:
            return "message_order"
        expected = "assistant" if expected == "user" else "user"
    if expected != "assistant":
        return "user_must_be_last"
    return None


# Only forward data fields understood by the pinned Studio chat endpoint.
# Never copy extension names, URLs, text, or user-provided values into diagnostics.
TAVO_FIELDS = frozenset("""
    model messages stream stream_options n max_tokens max_completion_tokens
    temperature top_p top_k seed stop response_format reasoning_effort reasoning
    extra_body tools tool_choice parallel_tool_calls functions function_call modalities
""".split())
STUDIO_NOOP = frozenset("""
    frequency_penalty presence_penalty logit_bias logprobs top_logprobs
""".split())
CLIENT_HINTS = frozenset("""
    min_p top_a typical_p repetition_penalty repeat_penalty tfs tfs_z smoothing_factor
    mirostat mirostat_eta mirostat_tau min_tokens min_length user store metadata
    service_tier provider transforms include_reasoning reasoning_budget thinking_budget
    include_thoughts thinking_config thinking enable_thinking safety_settings
    stream_usage
""".split())
ROUTING_FIELDS = frozenset("""
    proxy proxyurl proxies apiurl baseurl apibase apibaseurl endpoint headers extraheaders
    authorization cookie apikey accesstoken account accountid xaistudioaccount
    authorizationtoken password upstream httpclient network egress
""".split())
ALIASES = {"topK": "top_k", "topP": "top_p", "maxOutputTokens": "max_completion_tokens",
           "stop_sequences": "stop", "stopSequences": "stop"}
MAX_INT = 2**31 - 1


class ChatShapeError(Exception):
    """Only internal constant labels and numeric indexes may reach the viewer."""


def _require_chat(condition, label):
    if not condition:
        raise ChatShapeError(label)


def _fields(d, keys):
    return type(d) is dict and set(d) <= set(keys.split())


def _valid_text(value):
    if type(value) is not str:
        return False
    try:
        value.encode("utf-8")
        return True
    except UnicodeError:
        return False


def _func_name(name):
    return type(name) is str and re.fullmatch(r"[a-zA-Z_][\w.-]{0,127}", name, re.ASCII)


def _function_tools(data):
    # Only client-side function declarations. Never enable hosted tools or MCP.
    known = set()
    tools, legacy = (data[k] if data.get(k) is not None else [] for k in ("tools", "functions"))
    _require_chat(type(tools) is list and type(legacy) is list and not (tools and legacy),
                  "请用 tools 或 functions 中的一种声明函数。")
    for item in tools or legacy:
        if tools:
            _require_chat(_fields(item, "type function") and item.get("type") == "function",
                          "tools 只接受客户端函数。请关闭托管工具、搜索或代码执行。")
            item = item.get("function")
        _require_chat(_fields(item, "name description parameters strict")
                      and _func_name(item.get("name")) and item["name"] not in known
                      and _valid_text(item.get("description", ""))
                      and type(item.get("parameters", {})) is dict
                      and type(item.get("strict", False)) is bool,
                      "请检查 tools 或 functions 的函数名、参数结构和重复声明。")
        known.add(item["name"])
    for k in ("tool_choice", "function_call"):
        choice = data.get(k)
        if choice in (None, "none", "auto"):
            continue
        if k == "tool_choice" and choice == "required" and known:
            continue
        if k == "tool_choice" and _fields(choice, "type function") and choice.get("type") == "function":
            choice = choice.get("function")
        _require_chat(_fields(choice, "name") and _func_name(choice.get("name"))
                      and choice["name"] in known,
                      "请检查 tool_choice 或 function_call 是否与已声明的函数匹配。")


def _check_messages(msgs, notes):
    _require_chat(type(msgs) is list and msgs, "messages 需要至少一条对话消息。")
    cleaned, usable = [], False
    for index, msg in enumerate(msgs, 1):
        where = f"第 {index} 条消息"
        _require_chat(type(msg) is dict, where + "格式异常。")
        role = msg.get("role")
        _require_chat(role in ("user", "assistant", "system", "developer", "tool", "function"),
                      where + "的 role 不受支持。")
        # Extra client metadata has no upstream meaning. Do not rewrite dialogue text.
        filtered = {k: v for k, v in msg.items() if k in
                    ("role", "content", "name", "tool_calls", "tool_call_id", "function_call")}
        if len(filtered) != len(msg):
            _require_chat(not any(msg.get(k) for k in ("audio","images","attachments","refusal")),
                          where + "含非文本附件或拒答信息，请改用纯文本。")
            notes["已忽略消息的附加字段"] = None
        cleaned.append(filtered)
        if msg.get("name") is not None:
            _require_chat(_valid_text(msg["name"]), where + "的 name 应为文本。")
        calls = msg.get("tool_calls")
        legacy = msg.get("function_call")
        if calls is not None:
            _require_chat(type(calls) is list and (not calls or role == "assistant"),
                          where + "的 tool_calls 格式异常。")
            for c in calls:
                _require_chat(_fields(c, "id type function index") and c.get("type") == "function"
                              and _valid_text(c.get("id")) and c["id"]
                              and _fields(c.get("function"), "name arguments")
                              and _func_name(c["function"].get("name"))
                              and _valid_text(c["function"].get("arguments")),
                              where + "的 tool_calls 需要函数名、调用编号与文本参数。")
        if legacy is not None:
            _require_chat(role == "assistant" and not calls and _fields(legacy, "name arguments")
                          and _func_name(legacy.get("name")) and _valid_text(legacy.get("arguments")),
                          where + "的 function_call 格式异常。")
        if role == "tool" or msg.get("tool_call_id") is not None:
            _require_chat(role == "tool" and _valid_text(msg.get("tool_call_id")) and msg["tool_call_id"],
                          where + "的 tool_call_id 与工具回复不匹配。")
        if role == "function":
            _require_chat(_func_name(msg.get("name")), where + "的函数名无效。")
        body = msg.get("content")
        if body is None and (calls or legacy):
            continue
        if type(body) is list:
            for p in body:
                _require_chat(_fields(p, "type text") and p.get("type") in ("text", "input_text", "output_text")
                              and _valid_text(p.get("text")),
                              where + "的 content 仅支持文本分段，请移除图片、音频或文件。")
            present = any(p["text"].strip() for p in body)
        else:
            _require_chat(_valid_text(body), where + "的 content 需要文本。")
            present = bool(body.strip())
        usable |= (role in ("user", "tool", "function") and present)
    _require_chat(usable, "messages 缺少非空的用户消息或工具结果。")
    return cleaned, cleaned != msgs


def _relax_extensions(data, notes):
    # Copy before editing. The inspector always analyses the untouched request.
    modified = False
    def keep(src, keys, group):
        nonlocal modified
        _require_chat(type(src) is dict, group + " 需要 JSON 对象。")
        out = {}
        for k, value in src.items():
            if k in keys and value is not None:
                out[k] = value
                continue
            if value is not None:
                field = re.sub(r"[^a-z0-9]", "", k.lower())
                _require_chat(field not in ROUTING_FIELDS, group + " 含路由或凭据字段，请移除。")
                _require_chat(k not in ("tools", "web_search_options", "audio", "plugins",
                                        "mcp_servers", "tool_config", "attachments"),
                              group + " 含工具或媒体选项，请改用文本接口支持的功能。")
                notes["已忽略 " + group + " 中的扩展项"] = None
            modified = True
        return out

    if "stream_options" in data:
        data["stream_options"] = keep(data["stream_options"], {"include_usage"}, "stream_options")
    if "reasoning" in data:
        if _valid_text(data["reasoning"]):
            data["reasoning"] = {"effort": data["reasoning"]}
            modified = True
        data["reasoning"] = keep(data["reasoning"], {"effort"}, "reasoning")
    if "extra_body" in data:
        extra = data["extra_body"] = keep(data["extra_body"], {"google"}, "extra_body")
        if "google" in extra:
            google = extra["google"] = keep(extra["google"], {"thinking_config"}, "extra_body.google")
            if "thinking_config" in google:
                google["thinking_config"] = keep(google["thinking_config"],
                    {"thinking_level", "thinking_budget", "include_thoughts"}, "thinking_config")
    return modified


def _validate_options(data):
    for k in ("stream", "parallel_tool_calls"):
        _require_chat(type(data.get(k, False)) is bool, k + " 应使用 true 或 false。")
    for k, high in (("temperature", 2), ("top_p", 1)):
        v = data.get(k, 0)
        _require_chat(type(v) in (int, float) and 0 <= v <= high, f"{k} 范围为 0 到 {high}。")
    for k, low, high in (("top_k", 0, MAX_INT), ("seed", -(2**63), 2**63 - 1),
                         ("max_tokens", 1, MAX_INT), ("max_completion_tokens", 1, MAX_INT)):
        if k in data:
            v = data[k]
            _require_chat(type(v) in (int, float) and low <= v <= high and int(v) == v,
                          k + " 请填范围内的整数或留空。")
            data[k] = int(v)
    stop = data.get("stop", [])
    _require_chat(stop is None or _valid_text(stop) or (type(stop) is list and all(map(_valid_text, stop))),
                  "stop 请用一个字符串或字符串数组，不需要停止词时可以留空。")
    stream = data.get("stream_options", {})
    _require_chat(_fields(stream, "include_usage") and type(stream.get("include_usage", False)) is bool,
                  "stream_options 仅支持 include_usage 布尔选项。")
    fmt = data.get("response_format", {"type": "text"})
    if _valid_text(fmt):
        fmt = data["response_format"] = {"type": fmt}
    _require_chat(_fields(fmt, "type json_schema") and fmt.get("type") in ("text", "json_object", "json_schema"),
                  "response_format 请设为 text、json_object 或 json_schema。")
    if fmt.get("type") == "json_schema" or "json_schema" in fmt:
        schema = fmt.get("json_schema")
        _require_chat(fmt["type"] == "json_schema" and _fields(schema, "name description strict schema")
                      and type(schema.get("schema")) is dict,
                      "response_format.json_schema.schema 需要 JSON 对象。")
    reason = data.get("reasoning", {})
    _require_chat(_fields(reason, "effort") and _valid_text(reason.get("effort", ""))
                  and _valid_text(data.get("reasoning_effort", "")),
                  "请检查 reasoning.effort 或 reasoning_effort。")
    extra = data.get("extra_body", {})
    _require_chat(_fields(extra, "google") and _fields(extra.get("google", {}), "thinking_config"),
                  "extra_body 仅支持 google.thinking_config，请关闭其他请求体扩展。")
    thinking = extra.get("google", {}).get("thinking_config", {})
    _require_chat(_fields(thinking, "thinking_level thinking_budget include_thoughts")
                  and _valid_text(thinking.get("thinking_level", ""))
                  and type(thinking.get("include_thoughts", False)) is bool
                  and type(thinking.get("thinking_budget", 0)) is int
                  and -1 <= thinking.get("thinking_budget", 0) <= MAX_INT,
                  "请检查 extra_body.google.thinking_config 的思考档位、预算或开关。")
    _require_chat(data.get("modalities", ["text"]) in (["text"], []), "modalities 目前只支持文本输出。")
    _function_tools(data)


def chat_request(obj, raw, tavo):
    """Return code, privacy-safe summary and the bytes for one upstream attempt."""
    if not tavo:
        return preflight(obj), "", raw
    data, notes, unknown = {}, {}, []
    changed = False
    try:
        for pos, (k, value) in enumerate(obj.items(), 1):
            if k in TAVO_FIELDS or k in STUDIO_NOOP:
                if value is not None or k in ("model", "messages", "stop", "tools", "functions"):
                    data[k] = value
                else:
                    changed = True
                if k in STUDIO_NOOP and value is not None:
                    notes["上游忽略 " + k] = None
            else:
                changed = True
                if value is None:
                    continue
                route = re.sub(r"[^a-z0-9]", "", k.lower())
                _require_chat(route not in ROUTING_FIELDS,
                              f"第 {pos} 个顶层参数涉及路由或凭据，请移除。")
                _require_chat(k not in ("web_search_options", "audio", "input_audio", "images",
                                        "attachments", "mcp_servers", "plugins", "tool_config") or value in ([], False),
                              "本接口仅处理文本和客户端函数，请关闭搜索、托管工具或媒体扩展。")
                if k in ALIASES:
                    target = ALIASES[k]
                    if target not in obj:
                        data[target] = value
                        notes[k + " 已转换为 " + target] = None
                    else:
                        notes["已优先使用 " + target] = None
                elif k in CLIENT_HINTS:
                    notes["已忽略 " + k] = None
                else:
                    unknown.append(pos)
        if unknown:
            label = "、".join(str(i) for i in unknown[:4])
            notes[f"已忽略第 {label} 个顶层参数" + ("等扩展项" if len(unknown) > 4 else "")] = None
        _require_chat(_valid_text(data.get("model")) and re.fullmatch(r"gemini-[a-z0-9.-]{1,80}", data["model"]),
                      "model 请选择云渡列表中的 Gemini 文本模型。")
        _require_chat(type(data.get("n", 1)) is int and data.get("n", 1) == 1,
                      "n 请选择 1，一次只生成一条回复。")
        # Some clients send a numeric sentinel for an unset optional limit.
        for k in ("max_tokens", "max_completion_tokens", "top_k"):
            if type(data.get(k)) in (int, float) and (data[k] == -1 or (k != "top_k" and data[k] == 0)):
                del data[k]
                notes[k + " 未指定，采用上游默认值"] = None
                changed = True
        if "max_tokens" in data and "max_completion_tokens" in data:
            del data["max_tokens"]
            notes["已优先使用 max_completion_tokens"] = None
            changed = True
        for k in ("top_k", "max_tokens", "max_completion_tokens", "seed"):
            if type(data.get(k)) is float:
                changed = True
        if type(data.get("response_format")) is str:
            changed = True
        if _relax_extensions(data, notes):
            changed = True
        _validate_options(data)
        data["messages"], messages_changed = _check_messages(data.get("messages"), notes)
        changed |= messages_changed
        if changed:
            wire = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
            _require_chat(len(wire) <= MAX_BYTES, "转换后的请求超过大小限制，请减少上下文。")
            if not notes:
                notes["已整理空值或参数格式"] = None
        else:
            wire = raw
    except ChatShapeError as exc:
        return "unsupported_parameter", str(exc), None
    except (ValueError, OverflowError, RecursionError):
        return "unsupported_parameter", "请求含无效字符、过深嵌套或超出范围的数字。", None
    return None, " · ".join(notes) or "文本兼容检查通过", wire


async def get(client, route):
    async with client.stream("GET", route) as response:
        if response.status_code in (401, 403):
            raise Problem("login", 401)
        if response.status_code != 200 or not response.headers.get(
            "content-type", ""
        ).startswith("application/json"):
            raise Problem("upstream")
        raw = bytearray()
        async for part in response.aiter_bytes():
            if len(raw) + len(part) > 4 * MAX_BYTES:
                raise Problem("oversize")
            raw.extend(part)
        return decode(raw)


def profile(row, key):
    ident = row["id"]
    if type(ident) is not str or not ident or type(row["enabled"]) is not bool:
        raise Problem("schema")
    # No account ID, note, proxy, error string or raw profile crosses this projection.
    ref = hmac.digest(key, ident.encode(), "sha256").hex()[:20]
    address = ident if SAFE_EMAIL.fullmatch(ident) else ""
    label = (
        (address.split("@")[0][:2] + "••• · " + ref[:5].upper())
        if address
        else "账号 · " + ref[:5].upper()
    )
    state = row["state"] if row["state"] in STATES else "unknown"
    if row.get("verification_required"):
        state = "verify"
    if not row["enabled"]:
        state = "disabled"
    tier = str(row.get("benefit_tier") or "")
    if not re.fullmatch(
        r"(?:Google AI |AI )?(?:Pro|Free|Ultra|Trial|Plus|Standard|Unpaid|Basic)(?:[ -](?:5x|20x|Trial))?",
        tier,
        re.I,
    ):
        tier = "未知"
    models = row.get("callable_models")
    if models is None:
        models = []
    if type(models) is not list:
        raise Problem("schema")
    trans = row.get("transition")
    return dict(
        ref=ref,
        name=label,
        tier=tier,
        state=state,
        models=len(models),
        model_ids=sorted(
            {
                m
                for m in models
                if model_id(m)
            }
        )[:256],
        syncing=trans if trans in TRANSITIONS else "",
        catalog_error=bool(row.get("catalog_error")),
        temporary=bool(row.get("device_bound_session")),
        active=number(row.get("active_requests", 0)),
        selectable=bool(
            address
            and state == "ready"
            and not trans
            and models
            and not row.get("catalog_error")
        ),
    )


def login_ticket(view, key):
    # A correlation tag is not the WebSocket capability. Terminal records
    # remain ineligible for /internal/view and never disclose their view ID.
    if not key or type(view) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", view):
        return ""
    return hmac.digest(key, b"login-task:" + view.encode("ascii"), "sha256").hex()[:32]


def tasks_projection(rows, key=None):
    recent = []
    for row in rows:
        if not isinstance(row, dict) or row.get("kind") not in ("login", "relogin", "verify"):
            continue
        if row.get("state") not in ("running", "failed", "done"):
            continue
        step = next(
            (
                i.get("step")
                for i in (row["items"] if isinstance(row.get("items"), list) else [])
                if isinstance(i, dict) and i.get("state") == "running"
            ),
            None,
        )
        stamp = row.get("started_at") if isinstance(row.get("started_at"), str) else ""
        task = safe_task(row)
        recent.append(
            dict(
                **(task if "id" in task else {}),
                ticket=login_ticket(row.get("view"), key),
                kind=row["kind"],
                state=row["state"],
                step=step if step in STEPS else "",
                at=stamp if re.fullmatch(r"[0-9TZ.+:-]{10,42}", stamp) else "",
            )
        )
    return sorted(
        recent, key=lambda r: (r["state"] == "running", r["at"]), reverse=True
    )[:6]



def model_route(grant, path_id, target, obj, raw):
    """Check every protocol selector before dispatch. A blank key allowlist denies all."""
    if grant.open:
        return target,raw,None,None
    real = alias = None
    changed = {}

    def check(value, field):
        nonlocal real, alias
        if not isinstance(value,str):
            raise Problem("invalid_model",422)
        name = value.removeprefix("models/")
        upstream = grant.route(name)
        if real is not None and upstream != real:
            raise Problem("model_forbidden",403)
        real = upstream
        if name != upstream:
            alias = name
        if field:
            translated = ("models/" if path_id and value.startswith("models/") else "") + upstream
            if translated != value:
                changed[field] = translated
            return translated

    if path_id is not None:
        check(path_id,None)
        target = target.replace("/models/"+path_id,"/models/"+real,1)

    if obj is not None:
        if path_id is None:
            if "model" not in obj:
                raise Problem("invalid_model",422)
            obj["model"] = check(obj["model"],("model",))
        else:
            # Gemini countTokens can carry a second selector inside generateContentRequest.
            def gem_fields(container, prefix):
                for k, val in container.items():
                    if native._key(k) == "model":
                        container[k] = check(val,prefix+(k,))
                    elif native._key(k) == "generatecontentrequest":
                        if prefix or not isinstance(val,dict):
                            raise Problem("invalid_model",422)
                        gem_fields(val,(k,))
            gem_fields(obj,())
    if changed:
        try:
            raw = native.model_wire(raw, changed)
        except (ValueError, UnicodeError, IndexError, RecursionError):
            raise Problem("invalid_json",400) from None
        if len(raw) > MAX_BYTES:
            raise Problem("too_large",413)
    return target,raw,real,alias


async def controlled_body(response, limit):
    content = bytearray()
    async for part in response.aiter_bytes():
        if len(content) + len(part) > limit:
            raise Problem("format")
        content.extend(part)
    try:
        return decode(content)
    except (ValueError, UnicodeError, RecursionError):
        raise Problem("format") from None



def make_app(secret, origin, state, transport=None, network_key=None, control=None):
    if not re.fullmatch(r"sk-[a-zA-Z0-9_-]{38,128}", secret) or not re.fullmatch(
        r"https://(?:[0-9.]+|(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63})(?::[0-9]{1,5})?",
        origin,
    ):
        raise RuntimeError("Run manage.py init and check configuration")
    native_mode = os.environ.get("YUNDU_CHAT_MODE", "strict") == "native"
    tavo = os.environ.get("YUNDU_CHAT_MODE", "strict") == "tavo"
    key = secret.encode()
    ops = Console(
        state.parent,
        key,
        network_key if network_key is not None else secrets.token_bytes(32),
    )
    q = ops.queue
    # Production always supplies a UDS Control. A transport with no routes is
    # available only to the legacy offline fixtures.
    policy = Policy(q, control) if control is not None and (
        native_mode or getattr(control, "transport", None) is None) else None
    admin_lock = asyncio.Lock()
    stopping = False

    def load():
        try:
            data = decode(state.read_bytes())
            if (
                set(data) == {"email", "ref"}
                and SAFE_EMAIL.fullmatch(data["email"])
                and hmac.compare_digest(
                    data["ref"],
                    hmac.digest(key, data["email"].encode(), "sha256").hex()[:20],
                )
            ):
                return data
        except (OSError, ValueError, TypeError, RecursionError):
            pass
        return {}

    def save(profile):
        if not profile:
            state.unlink(missing_ok=True)
            return
        tmp = state.with_name(secrets.token_hex(12))
        try:
            with tmp.open("xb") as f:
                os.fchmod(f.fileno(), 0o600)
                f.write(json.dumps(profile).encode())
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, state)
        finally:
            tmp.unlink(missing_ok=True)

    def http(headers):
        return httpx.AsyncClient(
            base_url=UPSTREAM,
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            headers={"accept-encoding": "identity", **headers},
            timeout=httpx.Timeout(18, connect=3),
        )

    async def require_egress(bound=None, *, reuse=False):
        if policy and bound:
            return await policy.for_request(bound["ref"], reuse=reuse)
        if (
            control is None
        ):  # Only unit tests instantiate the app without the private socket.
            return
        cfg = await control.snapshot()
        if policy and any(x.get("active") is True for x in cfg.get("routes", [])):
            return
        if cfg.get("active") is not True:
            code = {"offline": "egress_offline", "empty": "egress_empty"}.get(
                cfg.get("status"), "probe_failed"
            )
            raise Problem(code, 503)

    stream_headers = {**HEADER, "cache-control":"no-store, no-cache, no-transform",
                      "x-accel-buffering":"no"}
    async def sample_events():
        # This local admin diagnostic does not touch the model, keys or proxy.
        for n in range(1, 6):
            if n > 1:
                await asyncio.sleep(0.5)
            yield b'data: {"i":' + str(n).encode("ascii") + b'}\n\n'
        yield b'data: [DONE]\n\n'

    async def admin(r: Request):
        nonlocal stopping
        if (
            "https://" + r.headers.get("host", "") != origin
            or r.headers.get("sec-fetch-site", "same-origin") != "same-origin"
            or r.headers.get("x-yundu") != "1"
        ):
            raise Problem("origin", 403)
        if (r.method == "POST" or "origin" in r.headers) and r.headers.get(
            "origin"
        ) != origin:
            raise Problem("origin", 403)
        token = r.cookies.get("aistudio_admin", "")
        if not re.fullmatch("[A-Za-z0-9_-]{16,192}", token):
            raise Problem("login", 401)
        async with (
            asyncio.timeout(50 if r.method == "POST" else 13),
            http(
                {"cookie": "aistudio_admin=" + token, "accept": "application/json"}
            ) as client,
        ):
            session = await get(client, "/api/auth/session")
            if (
                session.get("enabled") is not True
                or session.get("authenticated") is not True
            ):
                raise Problem("login", 401)
            if r.url.path == "/api/nebula/summary" and r.method == "GET" and r.url.query == "traces=1":
                return out({"traces": ops.logs.recent()})
            if r.url.path == "/api/nebula/stream-test":
                if r.method != "GET" or r.url.query:
                    raise Problem("route", 400)
                return StreamingResponse(sample_events(), media_type="text/event-stream",
                                         headers=stream_headers)
            if r.url.path == "/internal/view":
                match = re.fullmatch(
                    r"/api/login-view/([a-zA-Z0-9_-]{1,128})",
                    r.headers.get("x-yundu-view-path", ""),
                )
                if not match or r.headers.get("origin") != origin:
                    raise Problem("origin", 403)
                rows = (await get(client, "/api/accounts/tasks"))["tasks"] or []
                if not any(
                    t.get("id") and t.get("view") == match[1]
                    for t in map(safe_task, rows)
                ):
                    raise Problem("inactive", 403)
                return out({"ok": True})
            if r.method == "POST" and "op" in r.path_params:
                op = r.path_params["op"]
                room = 192*1024 if op in {"model_catalog","model_access","key_create","generation_settings"} else 4096
                _, payload = await read_input(r, room)

                if op == "generation_settings":
                    if not native_mode:
                        raise Problem("generation_settings",409)
                    catalog={}
                    if payload.get("default") not in ("client","auto") or payload.get("models"):
                        try:
                            async with asyncio.timeout(6):
                                info=await get(client,"/api/models")
                            if isinstance(info,dict):
                                catalog=native.thinking_catalog(info.get("models"))
                        except (Problem,TimeoutError,httpx.HTTPError,ValueError):
                            pass
                    return out(ops.set_generation(payload,catalog))

                if op in EGRESS_OPS:
                    if control is None:
                        raise Problem("egress_offline", 503)
                    if admin_lock.locked():
                        raise Problem("egress_busy", 409)
                    async with admin_lock:
                        stopping = op in ("egress_save", "egress_clear")
                        try:
                            if stopping:
                                if q.lock.locked() or q.waiting:
                                    raise Problem("egress_busy", 409)
                                status, tasks = await asyncio.gather(
                                    get(client, "/api/status"),
                                    get(client, "/api/accounts/tasks"),
                                )
                                if number(status.get("active_requests", 0)) or any(
                                    t.get("state") == "running"
                                    for t in tasks["tasks"] or []
                                ):
                                    raise Problem("egress_busy", 409)
                                if policy and op == "egress_clear":
                                    rows = (await get(client, "/api/accounts"))["accounts"] or []
                                    policy.before_clear(payload.get("route","default"), rows)
                            return out(await control.call(op, payload))
                        except ProxyError as exc:
                            raise Problem(
                                exc.code, 503 if exc.code == "egress_offline" else 409
                            ) from None
                        finally:
                            stopping = False

                if op in STUDIO_OPS:
                    async with admin_lock:
                        if op == "service_start" or not policy and op in {
                            "account_add",
                            "account_reauth",
                            "account_verify",
                            "account_refresh",
                            "service_start",
                        }:
                            await require_egress()
                        stopping = op == "service_stop" or bool(policy and op in ("account_add","account_route"))
                        try:
                            result = await studio_action(
                                client,
                                op,
                                payload,
                                bound=load().get("ref", ""),
                                make_profile=lambda row: profile(row, key),
                                origin=origin,
                                busy=bool(q.lock.locked() or q.waiting),
                                protected=bool(ops.stats.get("protected")),
                                policy=policy,
                            )
                            if result.get("view"):
                                result["ticket"] = login_ticket(result["view"], key)
                            return out(result)
                        finally:
                            stopping = False

                async def live():
                    return [
                        profile(x, key)
                        for x in (
                            (await get(client, "/api/accounts"))["accounts"] or []
                        )
                    ]

                try:
                    return out(
                        await ops.action(op, payload, load().get("ref", ""), live)
                    )
                except (KeyError, ValueError, TypeError):
                    raise Problem("bad_action", 400) from None
            if r.method == "POST":
                _, obj = await read_input(r, 1024)
                async with admin_lock:
                    if set(obj) == {"disable"} and obj["disable"] is True:
                        q.context.clear()
                        save({})
                        q.epoch += 1
                        return out({"ok": True})
                    if (
                        set(obj) != {"ref", "ack"}
                        or obj["ack"] is not True
                        or not isinstance(obj["ref"], str)
                    ):
                        raise Problem("confirm", 400)
                    rows = (await get(client, "/api/accounts"))["accounts"]
                    for row in rows or []:
                        p = profile(row, key)
                        if p["ref"] == obj["ref"] and p["selectable"]:
                            if policy:
                                await policy.for_binding(p["ref"], row)
                            if load().get("ref") != p["ref"]:
                                q.context.clear()
                            save(dict(email=row["id"], ref=p["ref"]))
                            q.epoch += 1
                            return out({"ok": True})
                    raise Problem("unavailable", 409)
            serial = policy.serial if policy else 0
            paths = ["/api/status", "/api/accounts", "/api/accounts/tasks"]
            jobs = [get(client, url) for url in paths]
            if r.query_params.get("usage") == "1":
                jobs.append(inspect_usage(client))
            st, rows, ts, *ledger = await asyncio.gather(*jobs, return_exceptions=True)
            for item in (st, rows, ts, *ledger):
                if isinstance(item, BaseException):
                    raise item
            if ledger and ledger[0].get("reason") == "auth":
                raise Problem("login", 401)
            if type(st.get("ready")) is not bool or type(st.get("running")) is not bool:
                raise Problem("schema")
            version = str(st.get("version", ""))
            stable = False
            if policy:
                stable = (not admin_lock.locked() and policy.serial == serial and not any(
                    t.get("state") in ("running","pending") for t in ts["tasks"] or []))
                if stable and q.get(PENDING):
                    # The first account list may predate the terminal task snapshot.
                    rows = await get(client, "/api/accounts")
            profiles = [profile(x, key) for x in (rows["accounts"] or [])]
            if len({p["ref"] for p in profiles}) != len(profiles):
                raise Problem("schema")
            data = dict(
                chat_mode="native" if native_mode else "tavo" if tavo else "strict",
                online=st["ready"],
                running=st["running"],
                version=version if SAFE_VERSION.fullmatch(version) else "",
                active=number(st.get("active_requests", 0)),
                accounts=profiles,
                tasks=tasks_projection(ts["tasks"] or [], key),
                failed_logins=len(failed_login_ids(ts["tasks"] or [])),
                binding=load().get("ref", ""),
                browser="preparing"
                if (st.get("camoufox") or {}).get("preparing")
                else "ready"
                if (st.get("camoufox") or {}).get("ready")
                else "pending",
            )
            ops.account_report(profiles, data["binding"])
            ops.health.update(
                "studio.ready",
                "warn",
                "生成服务未就绪",
                "请在云渡「账号」页检查服务和账号状态。",
                not st["ready"],
            )
            data.update(ops.panel())
            if control is not None:
                data["egress"] = await control.snapshot()
                if policy:
                    policy.observe(rows["accounts"] or [], profiles, data["egress"],
                                   settled=stable and not admin_lock.locked() and policy.serial == serial)
            if ledger:
                data["usage"] = ledger[0]
            return out(data)

    async def relay(r: Request):
        # One upstream, fixed paths, no caller proxy overrides. Never resubmit a request.
        target = r.scope["path"]
        kind = native.CHAT
        if native_mode:
            kind = r.state.native_kind = native.protocol(r)
            target = native.target(r, Problem)
            token = native.client_key(r, kind, Problem)
        else:
            if r.method == "HEAD" or r.url.query:
                raise Problem("route", 400)
            auth = r.headers.getlist("authorization")
            if len(auth) != 1 or not auth[0].startswith("Bearer "):
                raise Problem("invalid_key", 401)
            token = auth[0][7:].encode("latin1")
        bound = load()
        sid = q.check(token, bound.get("ref", ""))
        if not bound:
            q.record_key(sid, 403)
            raise Problem("gateway_closed", 403)
        ref = bound["ref"]
        generation = r.method == "POST"
        epoch = q.epoch
        started = time.monotonic()
        delivery = native.Delivery(started)
        logid = None
        locked = False
        sent = False
        raw = wire = None
        ctx = settings = None
        response = None
        client = None
        released = False

        async def release(status, reason):
            nonlocal released
            if released:
                return
            released = True
            try:
                q.context.finish(ctx,status==200)
                if status != 200 and policy and sent:
                    policy.invalidate()
                q.record_key(sid, status)
                if logid:
                    ops.logs.finish(
                        logid, status, reason, int((time.monotonic() - started) * 1000), delivery=delivery
                    )
                if sent:
                    ops.delivered(status, reason)
            finally:
                if logid:
                    ops.logs.live.pop(logid, None)
                if locked:
                    q.lock.release()
                with anyio.CancelScope(shield=True):
                    if response is not None:
                        with suppress(Exception):
                            await response.aclose()
                    if client is not None:
                        with suppress(Exception):
                            await client.aclose()

        def allowed():
            if stopping or q.get("pause"):
                raise GateError("paused", 503)
            if ops.stats.get("protected"):
                raise GateError("memory_protection", 503)

        try:
            grant = q.model_grant(sid)
            raw, obj = await read_input(r, MAX_BYTES) if generation else (None, None)
            path_id = r.path_params.get("model")
            if grant.open and path_id is not None and not native._MODEL.fullmatch(path_id):
                raise Problem("route",400)
            target, adjusted, actual, alias = model_route(grant,path_id,target,obj,raw)
            if generation:
                if native_mode:
                    correction = thinking_note = ""
                    settings=ops.generation_settings()
                    real=actual or path_id or obj.get("model")
                    real=real.removeprefix("models/") if isinstance(real,str) else ""
                    mode=settings["models"].get(real,settings["default"])
                    try:
                        if kind==native.CHAT and target=="/v1/chat/completions":
                            ctx=q.context.prepare(r.headers,sid,ref,real,obj,adjusted,MAX_BYTES,
                                single=sid.startswith("key:") and sid[4:] in settings["single"])
                            obj,adjusted=ctx.obj,ctx.raw
                        previous=obj.get("model")
                        obj,adjusted,thinking_note=native.apply_thinking(kind,target,obj,adjusted,mode,MAX_BYTES,
                                capabilities=settings["catalog"].get(real))
                        if previous and previous!=obj.get("model") and not alias:
                            alias=previous
                        if kind == native.CHAT and target == "/v1/chat/completions":
                            obj, adjusted, correction = native.prepare_chat_stream(
                                obj, adjusted, r.headers.getlist("accept"), MAX_BYTES)
                        code, note, wire = native.prepare(kind, r.scope["path"], obj, adjusted, MAX_BYTES)
                        if correction and not code:
                            note = native.CHAT + " · " + correction
                    except native.Rejected as exc:
                        code, note, wire = "unsupported_parameter", str(exc), None
                    if not code:
                        note=" · ".join(x for x in (note,ctx.note if ctx else "",thinking_note) if x)
                    report = native.diagnostic(kind, r.scope["path"], obj)
                else:
                    code, note, wire = chat_request(obj, adjusted, tavo)
                    report = obj
                if alias and not code:
                    note = (note + " · 已映射公开模型名").strip()
                delivery.requested = report.get("stream") is True
                logid = ops.logs.begin(report, ref, len(raw), parameter_note=note)
                if code:
                    r.state.param_hint = note
                    raise Problem(code, 422)
                allowed()
                delivery.stage_at("queue")
                ops.logs.live[logid] = delivery
                await q.acquire()
                locked = True
                delivery.stage_at("egress")
                if await r.is_disconnected():
                    raise GateError("client_disconnect", 499)
                allowed()
                if load() != bound or epoch != q.epoch:
                    raise GateError("binding_changed")
                q.check(token, ref)
                q.check_grant(sid, grant)
                q.context.check(ctx)
                if settings and ops.generation_settings()["revision"]!=settings["revision"]:
                    raise GateError("model_stale")
                ids = r.headers.getlist("idempotency-key")
                if len(ids) > 1 or (ids and not ids[0]):
                    raise GateError("invalid_idempotency", 400)
                q.dedup(ids[0] if ids else "", sid, ref)
            if not generation:
                delivery.stage_at("egress")
            delivery.since = time.monotonic()
            delivery.cached = await require_egress(bound, reuse=generation)
            delivery.egress_ms = delivery._ms(time.monotonic(), delivery.since)
            if generation and await r.is_disconnected():
                raise GateError("client_disconnect", 499)
            if stopping:
                raise GateError("paused", 503)
            if load() != bound or epoch != q.epoch:
                raise GateError("binding_changed")
            q.check(token, ref)
            q.check_grant(sid, grant)
            if generation:
                q.context.check(ctx)
                if settings and ops.generation_settings()["revision"]!=settings["revision"]:
                    raise GateError("model_stale")
            headers = {
                **native.auth_headers(kind, secret, r),
                "x-aistudio-account": bound["email"],
                "content-type": "application/json",
            }
            if delivery.requested and (kind != native.GEM or target.endswith("?alt=sse")):
                headers["accept"] = "text/event-stream"
            client = http(headers)
            request = client.build_request(
                r.method, target, content=wire, timeout=httpx.Timeout(300, connect=5)
            )
            if logid:
                ops.logs.sent(logid, raw, request.content)
                sent = True
            delivery.stage_at("upstream")
            if generation and delivery.requested:
                # Preserve real HTTP errors before committing headers. Watch for
                # a disconnected phone even when Studio has not sent its headers.
                async def wait_disconnect():
                    while (await r.receive())["type"] != "http.disconnect":
                        await asyncio.sleep(.05)
                watching = asyncio.create_task(wait_disconnect())
                sending = asyncio.create_task(client.send(request, stream=True))
                try:
                    done, _ = await asyncio.wait((watching, sending),
                        timeout=UPSTREAM_HEADERS_S, return_when=asyncio.FIRST_COMPLETED)
                    if watching in done:
                        raise GateError("client_disconnect", 499)
                    if sending not in done:
                        raise Problem("upstream_headers_timeout", 504)
                    response = sending.result()
                finally:
                    with anyio.CancelScope(shield=True):
                        watching.cancel()
                        if not sending.done():
                            sending.cancel()
                        _, result = await asyncio.gather(watching, sending, return_exceptions=True)
                        if response is None and isinstance(result, httpx.Response):
                            await result.aclose()
            else:
                response = await client.send(request, stream=True)
            if response.status_code != 200:
                status = (
                    response.status_code if 400 <= response.status_code < 600 else 502
                )
                raise Problem("studio_" + str(status), status)
            mime = (
                response.headers.get("content-type", "").split(";")[0].lower().strip()
            )
            if mime not in {"application/json", "text/event-stream"}:
                raise Problem("format")
            delivery.stage_at("first")
            delivery.format = "sse" if mime == "text/event-stream" else (
                "array" if kind == native.GEM and target.endswith(":streamGenerateContent") else "json")
            if delivery.format == "json":
                delivery.stage_at("body")
            if not generation:
                # Hold only a bounded catalog, never let the unfiltered upstream reply through.
                if mime != "application/json":
                    raise Problem("format")
                body = await controlled_body(response,4*1024*1024)
                q.check(token, ref)
                q.check_grant(sid, grant)
                if load() != bound or q.epoch != epoch:
                    raise GateError("binding_changed")
                if not grant.open:
                    body = native.visible_catalog(body,grant.expose,actual)
                reply = out(body)
                await release(200,"ok")
                return reply
            if alias and delivery.format == "json":
                body = await controlled_body(response,32*1024*1024)
                native.public_metadata(body,alias)
                if ctx: ctx.capture(body)
                reply = out(body)
                if logid:
                    reply.headers["x-yundu-trace"] = logid
                await release(200,"ok")
                return reply
        except BaseException as exc:
            if isinstance(exc, (GateError, Problem)):
                status, reason = exc.status, exc.code
            elif isinstance(exc, (TimeoutError, httpx.TimeoutException)):
                status, reason = 504, "timeout"
            elif isinstance(exc, asyncio.CancelledError):
                status, reason = 499, "cancelled"
            else:
                status, reason = 503, "transport"
            await release(status, reason)
            if logid:
                r.state.trace = logid
            raise

        class WatchedResponse(StreamingResponse):
            async def __call__(self, scope, receive, send):
                try:
                    await super().__call__(scope, receive, send)
                finally:
                    await release(499, "client_disconnect")

        async def stream():
            if delivery.format in ("sse","array"):
                check = native.StreamCheck(kind, mime == "text/event-stream", delivery,alias)
                try:
                    packets = check.chunks(response)
                    if check.sse:
                        packets = sse_packets(packets, delivery, kind)
                    async with aclosing(packets):
                        async for chunk in packets:
                            if ctx: ctx.feed(chunk,delivery.format)
                            yield chunk
                    if check.failed:
                        await release(502, "stream_error")
                    elif not check.complete:
                        await release(502, "stream_incomplete")
                    else:
                        await release(200, "ok")
                except (Problem, httpx.ReadTimeout) as exc:
                    if not check.sse:
                        await release(504, "timeout")
                        raise RuntimeError("upstream stream interrupted") from None
                    reason = exc.code if isinstance(exc, Problem) else "stream_idle_timeout"
                    await release(504, reason)
                    yield sse_error(kind, reason)
                except (httpx.HTTPError, OSError, sqlite3.Error, ValueError):
                    await release(502, "stream_error")
                    raise RuntimeError("upstream stream interrupted") from None
                return
            try:
                async for chunk in response.aiter_bytes():
                    if ctx: ctx.feed(chunk,delivery.format)
                    yield chunk
                await release(200, "ok")
            except (asyncio.CancelledError, GeneratorExit):
                await release(499, "client_disconnect")
                raise
            except (httpx.HTTPError, OSError, sqlite3.Error):
                await release(502, "stream_error")
                # An interrupted response must not be marked as a successful end.
                raise RuntimeError("upstream stream interrupted") from None

        extra = {"x-yundu-trace": logid} if logid else {}
        return WatchedResponse(
            stream(),
            media_type=mime,
            headers={**(stream_headers if delivery.format in ("sse","array") else HEADER), "x-accel-buffering":"no", **extra},
        )

    def guarded(fn):
        async def handler(request):
            try:
                return await fn(request)
            except (Problem, GateError) as e:
                code, status = e.code, e.status
            except (httpx.TimeoutException, TimeoutError):
                code, status = "timeout", 504
            except (httpx.HTTPError, OSError, sqlite3.Error):
                code, status = "unavailable", 503
            except (
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
                OverflowError,
                RecursionError,
            ):
                code, status = "schema", 502
            msg = getattr(request.state, "param_hint", "") or EXPLAIN.get(code, code)
            reply = out(native.error_body(getattr(request.state, "native_kind", None), code, msg, status),
                        status)
            if getattr(request.state, "trace", None):
                reply.headers["x-yundu-trace"] = request.state.trace
            return reply

        return handler

    app = Starlette(
        lifespan=ops.lifespan,
        routes=[
            Route("/api/nebula/stream-test", guarded(admin), methods=["GET"]),
            Route("/internal/view", guarded(admin), methods=["GET"]),
            Route("/api/nebula/ops/{op}", guarded(admin), methods=["POST"]),
            Route("/api/nebula/summary", guarded(admin), methods=["GET"]),
            Route("/api/nebula/binding", guarded(admin), methods=["POST"]),
            Route("/v1/chat/completions", guarded(relay), methods=["POST"]),
            Route("/v1/models", guarded(relay), methods=["GET"]),
            *(native.routes(guarded(relay)) if native_mode else []),
        ],
    )

    app.state.ops = ops
    return app


def create_app():
    return make_app(
        Path("/run/secrets/tavo").read_text().strip(),
        os.environ["ORIGIN"],
        Path("/state/binding.json"),
        network_key=Path("/run/secrets/network").read_bytes(),
        control=Control(),
    )
