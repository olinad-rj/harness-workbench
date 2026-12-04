"""Resolução da cadeia de modelos e provedores para failover."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from harness.config_manager import (
    AVAILABLE_MODELS,
    build_super_fallback_chain,
    get_provider_targets,
    get_public_model_id,
    infer_model_efforts,
)

_EFFORT_RANK = {
    "none": 0,
    "minimal": 1,
    "low": 2,
    "medium": 3,
    "high": 4,
    "xhigh": 5,
    "max": 6,
    "ultra": 7,
}


def resolve_effort_for_target(requested_effort: Optional[str], target: Dict[str, Any]) -> Tuple[Optional[str], int]:
    """
    Resolve o effort efetivo para um modelo específico:
    - Match exato -> (requested_effort, 0)
    - Não suporta o exato -> (effort mais próximo suportado, distância)
    - Modelo sem reasoning -> (None, 99)
    """
    if not requested_effort:
        return None, 0
    req = requested_effort.strip().lower()
    if not req:
        return None, 0

    supported = target.get("efforts") if isinstance(target.get("efforts"), list) else infer_model_efforts(target.get("model", ""), target)
    if req == "none":
        return ("none", 0) if supported else (None, 0)
    if not supported:
        return None, 99
    if req in supported:
        return req, 0

    req_rank = _EFFORT_RANK.get(req, 3)
    best = min(
        supported,
        key=lambda e: (abs(_EFFORT_RANK.get(e, 3) - req_rank), -_EFFORT_RANK.get(e, 3)),
    )
    return best, abs(_EFFORT_RANK.get(best, 3) - req_rank)


def prioritize_targets_for_effort(targets: List[Dict[str, Any]], requested_effort: Optional[str]) -> List[Dict[str, Any]]:
    """
    Reordena de forma estável a cadeia de fallback para tentar primeiro modelos que suportam
    o effort desejado e, se não houver/falharem, cair para o effort mais próximo disponível.
    Cada target devolvido inclui 'resolved_effort'.
    """
    if not targets:
        return []
    scored = []
    for t in targets:
        eff, dist = resolve_effort_for_target(requested_effort, t)
        scored.append((dist, {**t, "resolved_effort": eff}))
    req = (requested_effort or "").strip().lower()
    if req and req != "none" and len(scored) > 1:
        scored.sort(key=lambda pair: pair[0])
    return [t for _, t in scored]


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
                "tier": int(matched.get("tier", 1)) if matched else 1,
                "efforts": list(matched["efforts"]) if (matched and isinstance(matched.get("efforts"), list)) else infer_model_efforts(m_id, matched),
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
                    "tier": int(item.get("tier", 1)),
                    "efforts": list(item["efforts"]) if isinstance(item.get("efforts"), list) else infer_model_efforts(item["id"], item),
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
            "tier": 1,
            "efforts": infer_model_efforts(upstream_id),
        }]

    # Modelos nativos oficiais da OpenAI nunca devem ser interceptados pela cascata de terceiros
    if req.startswith(('gpt-', 'o1', 'o3', 'o4', 'codex-')):
        return []

    # 9. Fallback universal: qualquer modelo vindo do DeepSeek Harness (ex: deepseek-chat, custom)
    # é atendido com resiliência pela cascata do Super Fallback se houver provedores ativos.
    if enabled_providers:
        return build_super_fallback_chain(enabled_providers, app_cfg)

    return []
