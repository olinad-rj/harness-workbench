"""Tradução de payloads da Responses API para mensagens de chat completions."""

from __future__ import annotations

import json
import uuid
from typing import Any

from harness.compaction_bridge import expand_input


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
        if item_type == "message":
            role = item.get("role", "user")
            content = item.get("content", "")
            if isinstance(content, list):
                text_accum = []
                for part in content:
                    if isinstance(part, dict):
                        p_type = part.get("type", "")
                        if p_type in ("input_text", "text", "output_text"):
                            text_accum.append(part.get("text", ""))
                        elif p_type in ('input_image', 'input_file'):
                            raise ValueError('Este fallback aceita somente texto; imagem/arquivo nao pode ser descartado silenciosamente')
                    elif isinstance(part, str):
                        text_accum.append(part)
                content_str = "\n".join(text_accum)
            else:
                content_str = str(content)
            messages.append({"role": "system" if role == "developer" else role, "content": content_str})

        elif item_type in ("function_call", "custom_tool_call"):
            if item_type == "custom_tool_call":
                item = {**item, "arguments": json.dumps({"input": item.get("input", "")})}
            call_id = item.get("call_id") or f"call_{uuid.uuid4().hex[:12]}"
            name = item.get("name", "")
            if item.get('namespace'):
                name = item['namespace'] + '__' + name
            args = item.get("arguments", "{}")
            messages.append({
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": args if isinstance(args, str) else json.dumps(args)}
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
            messages.append({
                "role": "tool",
                "tool_call_id": call_id,
                "content": output_str
            })

    # Chat APIs require parallel calls in one assistant message.
    merged = []
    for message in messages:
        if message.get('tool_calls') and merged and merged[-1].get('tool_calls'):
            merged[-1]['tool_calls'].extend(message['tool_calls'])
        else:
            merged.append(message)
    return merged
