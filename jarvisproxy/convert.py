"""Protocol conversion: OpenAI Chat Completions <-> OpenAI Responses (jarvisai.to).

jarvisai.to only accepts the Responses API (wire_api = responses), so IDE clients
that speak Chat Completions are translated here, and the Responses SSE stream is
translated back into chat.completion.chunk events.
"""
from __future__ import annotations

import json
import time
import uuid


def content_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content
                         if isinstance(p, dict) and p.get("type") in ("text", "input_text"))
    return ""


def messages_to_input(messages: list[dict]) -> tuple[list[dict], str]:
    """Chat messages -> (Responses input items, instructions)."""
    items: list[dict] = []
    instructions: list[str] = []
    for m in messages or []:
        role = m.get("role")
        content = m.get("content")
        if role in ("system", "developer"):
            instructions.append(content_text(content))
            continue
        if role == "tool":
            items.append({"type": "function_call_output",
                          "call_id": m.get("tool_call_id") or "",
                          "output": content_text(content)})
            continue
        if role == "assistant":
            text = content_text(content)
            if text:
                items.append({"type": "message", "role": "assistant",
                              "content": [{"type": "output_text", "text": text}]})
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                items.append({"type": "function_call", "call_id": tc.get("id") or "",
                              "name": fn.get("name") or "", "arguments": fn.get("arguments") or "{}"})
            continue
        parts: list[dict] = []
        if isinstance(content, str):
            parts.append({"type": "input_text", "text": content})
        elif isinstance(content, list):
            for p in content:
                if not isinstance(p, dict):
                    continue
                if p.get("type") in ("text", "input_text"):
                    parts.append({"type": "input_text", "text": p.get("text", "")})
                elif p.get("type") == "image_url":
                    url = p.get("image_url")
                    url = url.get("url") if isinstance(url, dict) else url
                    if url:
                        parts.append({"type": "input_image", "image_url": url})
        items.append({"type": "message", "role": "user", "content": parts})
    return items, "\n\n".join(x for x in instructions if x)


def tools_to_responses(tools) -> list[dict]:
    out = []
    for t in tools or []:
        if not isinstance(t, dict) or t.get("type") != "function":
            continue
        fn = t.get("function") or {}
        item = {"type": "function", "name": fn.get("name"), "parameters": fn.get("parameters") or {}}
        if fn.get("description"):
            item["description"] = fn["description"]
        out.append(item)
    return out


def chat_to_responses(body: dict) -> dict:
    """Convert a Chat Completions request body into a Responses request body."""
    items, instructions = messages_to_input(body.get("messages") or [])
    out: dict = {"model": body.get("model") or "gpt-6.1-sol", "input": items, "stream": True}
    if instructions:
        out["instructions"] = instructions
    tools = tools_to_responses(body.get("tools"))
    if tools:
        out["tools"] = tools
        if body.get("tool_choice"):
            out["tool_choice"] = body["tool_choice"]
    if body.get("temperature") is not None:
        out["temperature"] = body["temperature"]
    if body.get("top_p") is not None:
        out["top_p"] = body["top_p"]
    if body.get("max_tokens"):
        out["max_output_tokens"] = body["max_tokens"]
    if body.get("reasoning_effort"):
        out["reasoning"] = {"effort": body["reasoning_effort"]}
    return out


def iter_events(chunks):
    """Parse a Responses SSE stream. Chunks are buffered until a full line arrives."""
    buf = ""
    for raw in chunks:
        buf += raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        while "\n" in buf:
            line, buf = buf.split("\n", 1)
            line = line.strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                yield json.loads(payload)
            except json.JSONDecodeError:
                continue


class ChatStream:
    """Responses SSE -> chat.completion.chunk SSE."""

    def __init__(self, model: str):
        self.id = "chatcmpl-" + uuid.uuid4().hex[:24]
        self.model = model
        self.created = int(time.time())
        self.tool_index = -1
        self.saw_tool = False

    def _chunk(self, delta: dict, finish: str | None = None) -> str:
        payload = {"id": self.id, "object": "chat.completion.chunk", "created": self.created,
                   "model": self.model,
                   "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
        return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"

    def handle_event(self, evt: dict) -> list[str]:
        out: list[str] = []
        typ = evt.get("type") or ""
        if typ == "response.output_text.delta" and evt.get("delta"):
            out.append(self._chunk({"content": evt["delta"]}))
        elif typ == "response.output_item.added":
            item = evt.get("item") or {}
            if item.get("type") == "function_call":
                self.tool_index += 1
                self.saw_tool = True
                out.append(self._chunk({"tool_calls": [{
                    "index": self.tool_index,
                    "id": item.get("call_id") or item.get("id") or "",
                    "type": "function",
                    "function": {"name": item.get("name") or "", "arguments": ""}}]}))
        elif typ == "response.function_call_arguments.delta" and evt.get("delta"):
            out.append(self._chunk({"tool_calls": [{
                "index": max(self.tool_index, 0),
                "function": {"arguments": evt["delta"]}}]}))
        elif typ in ("response.completed", "response.incomplete"):
            out.append(self._chunk({}, "tool_calls" if self.saw_tool else "stop"))
            out.append("data: [DONE]\n\n")
        elif typ in ("response.failed", "error"):
            err = (evt.get("response") or {}).get("error") or evt.get("error") or evt
            out.append(self._chunk({"content": f"\n[upstream error] {json.dumps(err, ensure_ascii=False)[:300]}"}, "stop"))
            out.append("data: [DONE]\n\n")
        return out


def aggregate_stream(chunks, model: str) -> dict:
    """Collect a Responses stream into one non-streaming chat.completion object."""
    text: list[str] = []
    tool_calls: list[dict] = []
    finish = "stop"
    for evt in iter_events(chunks):
        typ = evt.get("type") or ""
        if typ == "response.output_text.delta":
            text.append(evt.get("delta") or "")
        elif typ == "response.output_item.added" and (evt.get("item") or {}).get("type") == "function_call":
            it = evt["item"]
            tool_calls.append({"id": it.get("call_id") or it.get("id") or "", "type": "function",
                               "function": {"name": it.get("name") or "", "arguments": ""}})
            finish = "tool_calls"
        elif typ == "response.function_call_arguments.delta" and tool_calls:
            tool_calls[-1]["function"]["arguments"] += evt.get("delta") or ""
        elif typ in ("response.failed", "error"):
            err = (evt.get("response") or {}).get("error") or evt.get("error") or evt
            text.append(f"\n[upstream error] {json.dumps(err, ensure_ascii=False)[:300]}")
    msg: dict = {"role": "assistant", "content": "".join(text) or None}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return {"id": "chatcmpl-" + uuid.uuid4().hex[:24], "object": "chat.completion",
            "created": int(time.time()), "model": model,
            "choices": [{"index": 0, "message": msg, "finish_reason": finish}]}
