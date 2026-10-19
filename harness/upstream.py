"""Chamadas aos provedores: endpoints, cabeçalhos específicos e leitura de erros HTTP."""

from __future__ import annotations

import json
import urllib.error
from typing import Any

from harness.config_manager import load_app_config

PROVIDER_ENDPOINTS = {
    "nvidia": "https://integrate.api.nvidia.com/v1/chat/completions",
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
    "nous": "https://inference-api.nousresearch.com/v1/chat/completions",
    "hermes": "https://inference-api.nousresearch.com/v1/chat/completions",
    "opencode": "https://opencode.ai/inference/openai/v1/chat/completions"
}

ERROR_DETAIL_LIMIT = 140


def provider_key(target_desc: str) -> str:
    """Extrai o nome do provedor de uma descrição de alvo como 'nvidia/modelo'."""
    return target_desc.split("/", 1)[0]


_REASONING_REPLAY_MODELS = ("deepseek", "minimax", "glm", "kimi", "mimo", "step")
_STRIP_CHAT_FIELDS = ("access_programs", "prompt_cache_key", "service_tier", "safety_identifier", "store", "include", "reasoning")


def prepare_request(endpoint: str, api_key: str, payload: dict[str, Any], target_desc: str) -> tuple[dict[str, str], dict[str, Any]]:
    """Monta os cabeçalhos e ajusta o payload conforme o provedor de destino."""
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        "User-Agent": "FreeCodexFallback",
    }
    payload = {k: v for k, v in payload.items() if k not in _STRIP_CHAT_FIELDS}
    model_lower = str(payload.get("model", "") or target_desc).lower()
    if any(tag in model_lower for tag in _REASONING_REPLAY_MODELS) and isinstance(payload.get("messages"), list):
        patched_msgs = []
        for m in payload["messages"]:
            if isinstance(m, dict) and m.get("role") == "assistant" and m.get("tool_calls") and not m.get("reasoning_content"):
                m = {**m, "reasoning_content": " "}
            patched_msgs.append(m)
        payload["messages"] = patched_msgs
    if "openrouter" in endpoint:
        headers["HTTP-Referer"] = "https://github.com/danilorij/free-codex-fallback"
        headers["X-Title"] = "Free Codex Fallback"
    elif "opencode" in endpoint or target_desc.startswith("opencode/"):
        from harness.opencode_auth import build_opencode_headers, prepare_opencode_payload
        org_id = load_app_config().get("providers", {}).get("opencode", {}).get("orgId", "")
        headers = build_opencode_headers(api_key, org_id)
        payload = prepare_opencode_payload(payload)
    return headers, payload


def read_http_error(exc: urllib.error.HTTPError) -> str:
    """Lê a mensagem de erro devolvida pelo provedor e fecha a resposta."""
    message = ""
    try:
        parsed = json.loads(exc.read().decode("utf-8", errors="replace"))
        if isinstance(parsed, dict) and "error" in parsed:
            info = parsed["error"]
            message = info.get("message", "") if isinstance(info, dict) else str(info)
    except Exception:
        pass
    finally:
        exc.close()
    return message


def format_error_detail(message: str) -> str:
    """Formata a mensagem de erro para o log de failover, truncada."""
    return f": {message[:ERROR_DETAIL_LIMIT]}" if message else ""
