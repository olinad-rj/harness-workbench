"""Tradução de payloads da Responses API para mensagens de chat completions."""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from harness.compaction_bridge import expand_input


def _shorten_wire_name(name: str) -> str:
    if len(name) > 64:
        return name[:56] + "_" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:7]
    return name


def _extract_message_content(content: Any) -> str | list[dict[str, Any]]:
    """Extrai conteúdo multimodal (texto + input_image/image_url) para Chat Completions."""
    if not isinstance(content, list):
        return str(content) if content is not None else ""

    parts: list[dict[str, Any]] = []
    has_image = False
    for part in content:
        if isinstance(part, str):
            parts.append({"type": "text", "text": part})
        elif isinstance(part, dict):
            p_type = part.get("type", "")
            if p_type in ("input_text", "text", "output_text"):
                parts.append({"type": "text", "text": part.get("text", "")})
            elif p_type == "encrypted_content":
                continue
            elif p_type in ("input_image", "image_url"):
                img = part.get("image_url") or part.get("url")
                if isinstance(img, str) and img:
                    img_obj: dict[str, Any] = {"url": img}
                    if part.get("detail"):
                        img_obj["detail"] = part["detail"]
                    parts.append({"type": "image_url", "image_url": img_obj})
                    has_image = True
                elif isinstance(img, dict) and img.get("url"):
                    parts.append({"type": "image_url", "image_url": img})
                    has_image = True
            elif p_type == "input_file":
                raise ValueError("Este fallback aceita somente texto e imagens; input_file nao pode ser descartado silenciosamente")

    if not has_image:
        return "\n".join(p["text"] for p in parts if p.get("type") == "text")
    return parts


def parse_responses_to_chat_messages(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Converte o payload da Responses API (/v1/responses) para OpenAI /v1/chat/completions."""
    messages: list[dict[str, Any]] = []

    # 1. Instruções globais / System prompt
    instructions = payload.get("instructions")
    if instructions and isinstance(instructions, str) and instructions.strip():
        messages.append({"role": "system", "content": instructions})

    # 2. Processa a lista 'input'
    raw_input = expand_input(payload.get("input", []), reject_opaque=True)
    if isinstance(raw_input, str):
        messages.append({"role": "user", "content": raw_input})
        return messages

    if not isinstance(raw_input, list):
        return messages

    for item in raw_input:
        if isinstance(item, str):
            messages.append({"role": "user", "content": item})
            continue
        if not isinstance(item, dict):
            continue

        item_type = item.get("type", "message")
        if item_type in ("reasoning", "additional_tools"):
            continue

        if item_type == "message":
            role = item.get("role", "user")
            content_val = _extract_message_content(item.get("content", ""))
            messages.append({"role": "system" if role == "developer" else role, "content": content_val})

        elif item_type == "agent_message":
            content_val = _extract_message_content(item.get("content", ""))
            if (isinstance(content_val, str) and content_val.strip()) or (isinstance(content_val, list) and content_val):
                messages.append({"role": "user", "content": content_val})

        elif item_type == "tool_search_call":
            call_id = item.get("call_id") or f"call_{uuid.uuid4().hex[:12]}"
            args = item.get("arguments", {})
            args_str = args if isinstance(args, str) else json.dumps(args)
            messages.append({
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": call_id,
                    "type": "function",
                    "function": {"name": "tool_search", "arguments": args_str or "{}"}
                }]
            })

        elif item_type == "tool_search_output":
            call_id = item.get("call_id", "")
            loaded = []
            for t in (item.get("tools") or []):
                if isinstance(t, dict):
                    if t.get("type") == "namespace":
                        ns = t.get("name", "")
                        for sub in (t.get("tools") or []):
                            if isinstance(sub, dict) and sub.get("name"):
                                loaded.append(_shorten_wire_name(f"{ns}__{sub['name']}" if ns else sub["name"]))
                    elif t.get("name"):
                        loaded.append(_shorten_wire_name(t["name"]))
            out_text = f"Tool search loaded tools: {', '.join(loaded)}" if loaded else "Tool search completed."
            if call_id:
                messages.append({"role": "tool", "tool_call_id": call_id, "content": out_text})
            else:
                messages.append({"role": "user", "content": out_text})

        elif item_type in ("function_call", "custom_tool_call"):
            if item_type == "custom_tool_call":
                item = {**item, "arguments": json.dumps({"input": item.get("input", "")})}
            call_id = item.get("call_id") or f"call_{uuid.uuid4().hex[:12]}"
            name = item.get("name", "")
            if item.get("namespace"):
                name = item["namespace"] + "__" + name
            name = _shorten_wire_name(name)
            args = item.get("arguments", "{}")
            args_str = (args if isinstance(args, str) else json.dumps(args)).strip() or "{}"
            messages.append({
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": args_str}
                }]
            })

        elif item_type in ("function_call_output", "custom_tool_call_output"):
            call_id = item.get("call_id", "")
            output = item.get("output", "")
            if isinstance(output, list):
                out_parts = []
                for p in output:
                    if isinstance(p, dict) and "text" in p:
                        out_parts.append(p["text"])
                    elif isinstance(p, str):
                        out_parts.append(p)
                output_str = "\n".join(out_parts)
            elif isinstance(output, dict):
                output_str = json.dumps(output)
            else:
                output_str = str(output)
            if not call_id:
                messages.append({"role": "user", "content": output_str})
            else:
                messages.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": output_str
                })

    # Chat APIs require assistant text + parallel tool_calls in one assistant message.
    merged: list[dict[str, Any]] = []
    for message in messages:
        if message.get("tool_calls") and merged and merged[-1].get("role") == "assistant":
            if merged[-1].get("tool_calls"):
                merged[-1]["tool_calls"].extend(message["tool_calls"])
            else:
                merged[-1]["tool_calls"] = list(message["tool_calls"])
        else:
            merged.append(message)

    # Ensure every assistant tool_calls turn is immediately followed by its matching tool messages.
    repaired: list[dict[str, Any]] = []
    pending_ids: list[str] = []
    seen_ids: set[str] = set()
    deferred_barriers: list[dict[str, Any]] = []

    def _flush_pending() -> None:
        nonlocal pending_ids, deferred_barriers
        for pid in pending_ids:
            repaired.append({"role": "tool", "tool_call_id": pid, "content": "[Tool execution interrupted]"})
        pending_ids = []
        if deferred_barriers:
            repaired.extend(deferred_barriers)
            deferred_barriers = []

    remaining_tool_ids = {m.get("tool_call_id") for m in merged if m.get("role") == "tool" and m.get("tool_call_id")}

    for idx, msg in enumerate(merged):
        role = msg.get("role")
        if msg.get("tool_calls"):
            if pending_ids:
                _flush_pending()
            for tc in msg["tool_calls"]:
                tid = tc.get("id")
                if tid:
                    pending_ids.append(tid)
                    seen_ids.add(tid)
            repaired.append(msg)
        elif role == "tool":
            tid = msg.get("tool_call_id", "")
            if tid in pending_ids:
                pending_ids.remove(tid)
                repaired.append(msg)
                if not pending_ids and deferred_barriers:
                    repaired.extend(deferred_barriers)
                    deferred_barriers = []
            elif tid in seen_ids:
                repaired.append(msg)
            else:
                repaired.append({"role": "user", "content": f"[Tool output {tid}]\n{msg.get('content', '')}"})
        else:
            if pending_ids:
                later_tool_ids = {m.get("tool_call_id") for m in merged[idx + 1:] if m.get("role") == "tool"}
                if any(pid in later_tool_ids for pid in pending_ids):
                    deferred_barriers.append(msg)
                    continue
                _flush_pending()
            repaired.append(msg)

    if pending_ids:
        _flush_pending()

    return repaired

