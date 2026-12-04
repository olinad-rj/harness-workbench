"""Chamadas aos provedores: endpoints, cabeçalhos específicos e leitura de erros HTTP."""

from __future__ import annotations

import base64
import json
import urllib.error
from typing import Any, Optional

from harness.config_manager import load_app_config

PROVIDER_ENDPOINTS = {
    "nvidia": "https://integrate.api.nvidia.com/v1/chat/completions",
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
    "nous": "https://inference-api.nousresearch.com/v1/chat/completions",
    "hermes": "https://inference-api.nousresearch.com/v1/chat/completions",
    "opencode": "https://opencode.ai/inference/openai/v1/chat/completions",
    "deepai": "https://api.deepai.org/deepai_code/chat/completions",
}

ERROR_DETAIL_LIMIT = 140


def provider_key(target_desc: str) -> str:
    """Extrai o nome do provedor de uma descrição de alvo como 'nvidia/modelo'."""
    return target_desc.split("/", 1)[0]


_REASONING_REPLAY_MODELS = ("deepseek", "minimax", "glm", "kimi", "mimo", "step")
_STRIP_CHAT_FIELDS = ("access_programs", "prompt_cache_key", "service_tier", "safety_identifier", "store", "include", "reasoning")


def get_opencode_config() -> dict[str, Any]:
    """Obtém configuração do OpenCode incluindo modo sidecar."""
    cfg = load_app_config()
    opencode_cfg = cfg.get("providers", {}).get("opencode", {})
    return {
        "authMode": opencode_cfg.get("authMode", "cloud"),  # "cloud" ou "sidecar"
        "sidecarPort": opencode_cfg.get("sidecarPort", 0),
        "sidecarPassword": opencode_cfg.get("sidecarPassword", ""),
        "baseUrl": opencode_cfg.get("baseUrl", "https://opencode.ai/inference/openai/v1"),
        "orgId": opencode_cfg.get("orgId", ""),
    }


def get_opencode_endpoint() -> str:
    """Retorna o endpoint correto baseado no modo (cloud vs sidecar)."""
    cfg = get_opencode_config()
    if cfg["authMode"] == "sidecar" and cfg["sidecarPort"]:
        return f"http://127.0.0.1:{cfg['sidecarPort']}/api/session/{{session_id}}/prompt"
    return "https://opencode.ai/inference/openai/v1/chat/completions"


def get_opencode_sidecar_base_url() -> Optional[str]:
    """Retorna base URL do sidecar se configurado."""
    cfg = get_opencode_config()
    if cfg["authMode"] == "sidecar" and cfg["sidecarPort"]:
        return f"http://127.0.0.1:{cfg['sidecarPort']}"
    return None


def get_opencode_auth_headers(api_key: str = "") -> dict[str, str]:
    """Retorna headers de autenticação corretos baseado no modo."""
    cfg = get_opencode_config()
    if cfg["authMode"] == "sidecar":
        # Sidecar usa Basic Auth: opencode:password
        import base64
        pwd = cfg["sidecarPassword"]
        if not pwd:
            return {}
        credentials = f"opencode:{cfg['sidecarPassword']}"
        encoded = base64.b64encode(credentials.encode()).decode()
        return {"Authorization": f"Basic {encoded}"}
    else:
        # Cloud usa Bearer token
        from harness.opencode_auth import build_opencode_headers
        return build_opencode_headers(api_key, cfg["orgId"])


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
    elif "deepai_code" in endpoint or target_desc.startswith("deepai/"):
        import secrets
        headers.pop("Authorization", None)
        headers["Api-Key"] = api_key
        headers["X-DeepAI-Code-Theos"] = "8"
        headers["X-DeepAI-Code-Instance"] = secrets.token_hex(16)
    elif "opencode" in endpoint or target_desc.startswith("opencode/"):
        from harness.opencode_auth import prepare_opencode_payload
        # Detecta modo sidecar vs cloud
        sidecar_base = get_opencode_sidecar_base_url()
        if sidecar_base:
            # Modo sidecar: usa Basic Auth, endpoint diferente
            headers = {"Authorization": get_opencode_auth_headers().get("Authorization", "")}
            # Remove Authorization Bearer se presente
            headers.pop("Authorization", None)
            headers.update({"Authorization": get_opencode_auth_headers().get("Authorization", "")})
        else:
            # Cloud mode
            from harness.opencode_auth import build_opencode_headers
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
