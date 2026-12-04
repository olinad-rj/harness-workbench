"""Resolução da cadeia de modelos e provedores para failover."""

from __future__ import annotations

from typing import Any, Dict, List

from harness.config_manager import AVAILABLE_MODELS, build_super_fallback_chain, get_provider_targets, get_public_model_id


def resolve_target_chain(requested_model: str, app_cfg: dict[str, Any]) -> List[Dict[str, Any]]:
    """
    Resolve a cadeia ordenada de modelos e provedores para failover
    com base no modelo requisitado pelo Codex, DeepSeek Harness ou teste direto.
    """
    providers_cfg = app_cfg.get("providers", {})
    enabled_providers = [p for p, data in providers_cfg.items() if data.get("enabled") and data.get("apiKey")]
    req = requested_model.removeprefix("local/") if requested_model else "super/fallback"
    
    # 1. Super Fallback
    if req in ("super/fallback", "fcf-super-fallback", "super-fallback", "default", "fallback"):
        return build_super_fallback_chain(enabled_providers, app_cfg)
    
    # 2. Fallback individual NVIDIA
    if req in ("nvidia/fallback", "fcf-nvidia-nim", "nvidia-fallback"):
        if "nvidia" in enabled_providers:
            return get_provider_targets("nvidia", providers_cfg["nvidia"].get("selectedModels"))
        return []

    # 3. Fallback individual OpenRouter
    if req in ("openrouter/fallback", "fcf-openrouter-free", "openrouter-fallback-free"):
        if "openrouter" in enabled_providers:
            return get_provider_targets("openrouter", providers_cfg["openrouter"].get("selectedModels"))
        return []

    # 4. Fallback individual Hermes
    if req in ("hermes/fallback", "fcf-hermes-nous", "hermes-fallback"):
        if "hermes" in enabled_providers:
            return get_provider_targets("hermes", providers_cfg["hermes"].get("selectedModels"))
        return []

    # 5. Fallback individual OpenCode
    if req in ("opencode/fallback", "fcf-opencode-zen", "opencode-fallback"):
        if "opencode" in enabled_providers:
            return get_provider_targets("opencode", providers_cfg["opencode"].get("selectedModels"))
        return []

    # 5b. Fallback individual DeepAI
    if req in ("deepai/fallback", "deepai-fallback"):
        if "deepai" in enabled_providers:
            return get_provider_targets("deepai", providers_cfg["deepai"].get("selectedModels"))
        return []

    # 6. Rota direta com separador explícito '::'
    if "::" in req:
        p_name, m_id = req.split("::", 1)
        if p_name in ("nvidia", "openrouter", "nous", "hermes", "opencode", "deepai"):
            prov_key = "hermes" if p_name == "nous" else p_name
            actual_prov = "nous" if prov_key == "hermes" else prov_key
            matched = next((m for m in AVAILABLE_MODELS.get(prov_key, []) if m["id"] == m_id), None)
            return [{
                "provider": actual_prov,
                "model": m_id,
                "name": matched["name"] if matched else m_id,
                "ctx": int(matched["ctx"]) if matched else 131072,
                "tier": int(matched.get("tier", 1)) if matched else 1
            }]

    # 7. Rota pura '<provedor>/<modelo>' do catálogo oficial
    norm_req = "hermes/" + req[5:] if req.startswith("nous/") else req
    for prov_key, items in AVAILABLE_MODELS.items():
        actual_prov = "nous" if prov_key == "hermes" else prov_key
        for item in items:
            pub_id = get_public_model_id(prov_key, item["id"])
            if norm_req == pub_id:
                return [{
                    "provider": actual_prov,
                    "model": item["id"],
                    "name": item["name"],
                    "ctx": int(item["ctx"]),
                    "tier": int(item.get("tier", 1))
                }]

    # 8. Rota pura genérica '<provedor>/<modelo>' (ex: modelo customizado)
    parts = req.split("/", 1)
    if len(parts) == 2 and parts[0] in ("nvidia", "openrouter", "nous", "hermes", "opencode", "deepai"):
        prov = "hermes" if parts[0] == "nous" else parts[0]
        actual_prov = "nous" if prov == "hermes" else prov
        upstream_id = req if (prov == "nvidia" and "/" not in parts[1]) else parts[1]
        return [{
            "provider": actual_prov,
            "model": upstream_id,
            "name": upstream_id,
            "ctx": 131072,
            "tier": 1
        }]

    # Modelos nativos oficiais da OpenAI nunca devem ser interceptados pela cascata de terceiros
    if req.startswith(('gpt-', 'o1', 'o3', 'o4', 'codex-')):
        return []

    # 9. Fallback universal: qualquer modelo vindo do DeepSeek Harness (ex: deepseek-chat, custom)
    # é atendido com resiliência pela cascata do Super Fallback se houver provedores ativos.
    if enabled_providers:
        return build_super_fallback_chain(enabled_providers, app_cfg)

    return []
