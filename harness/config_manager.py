"""
Core Configuration & Storage Manager for free-codex-fallback
Gerencia persistência de chaves, seleção dinâmica de modelos de cada provedor,
leitura do auth nativo do Hermes, e sincronização com o OpenCodeX / Codex config.toml
"""

from __future__ import annotations

import copy
import json
import re
import os
import tempfile
from pathlib import Path
from typing import Any, Optional

APP_DIR = Path.home() / ".free-codex-fallback"
CONFIG_FILE = APP_DIR / "config.json"
CODEX_CONFIG = Path.home() / ".codex" / "config.toml"

# Catálogo completo e padronizado de modelos Free disponíveis por provedor
AVAILABLE_MODELS = {
    "nvidia": [
        {"id": "nvidia/nemotron-3.5-super-vl-120b-a12b", "name": "Nemotron 3.5 Super VL 120B (1M)", "ctx": 1048576, "max_out": 32768, "tier": 1},
        {"id": "nvidia/nemotron-3-ultra-550b-a55b", "name": "Nemotron 3 Ultra 550B (1M)", "ctx": 1000000, "max_out": 32768, "tier": 1},
        {"id": "nvidia/nemotron-3-super-120b-a12b", "name": "Nemotron 3 Super 120B (1M)", "ctx": 1000000, "max_out": 32768, "tier": 2},
        {"id": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning", "name": "Nemotron 3 Nano Omni 30B (256k)", "ctx": 256000, "max_out": 32768, "tier": 3}
    ],
    "openrouter": [
        {"id": "nvidia/nemotron-3-ultra-550b-a55b:free", "name": "Nemotron 3 Ultra (1M)", "ctx": 1000000, "max_out": 65536, "tier": 1},
        {"id": "minimax/minimax-m3.1-flash:free", "name": "MiniMax M3.1 Flash (1M)", "ctx": 1000000, "max_out": 524288, "tier": 2},
        {"id": "cohere/north-mini-code:free", "name": "Cohere North Mini Code (256k)", "ctx": 256000, "max_out": 64000, "tier": 1},
        {"id": "nvidia/nemotron-3.5-super-vl:free", "name": "Nemotron 3.5 Super VL (1M)", "ctx": 1000000, "max_out": 131072, "tier": 2},
        {"id": "thinkingmachines/inkling:free", "name": "Thinking Machines Inkling (1M)", "ctx": 1048576, "max_out": 262144, "tier": 2}
    ],
    "hermes": [
        {"id": "meituan/longcat-2.5-preview:free", "name": "Hermes LongCat 2.5 (1M)", "ctx": 1048576, "max_out": 32768, "tier": 1},
        {"id": "stepfun/step-3.7-flash:free", "name": "StepFun Step 3.7 Flash (262k)", "ctx": 262144, "max_out": 32768, "tier": 2},
        {"id": "poolside/laguna-s-2.1:free", "name": "Poolside Laguna S 2.1 (131k)", "ctx": 131072, "max_out": 32768, "tier": 3},
        {"id": "poolside/laguna-xs-2.1:free", "name": "Poolside Laguna XS 2.1 (131k)", "ctx": 131072, "max_out": 32768, "tier": 4}
    ],
    "opencode": [
        {"id": "opencode/big-pickle", "name": "Big Pickle Agent Coding (200k)", "ctx": 200000, "max_out": 32000, "tier": 1},
        {"id": "opencode/nemotron-3-ultra-free", "name": "Nemotron 3 Ultra Free (1M)", "ctx": 1000000, "max_out": 128000, "tier": 1},
        {"id": "opencode/longcat-2.5-preview-free", "name": "OpenCode LongCat 2.5 (1M)", "ctx": 1000000, "max_out": 131072, "tier": 1},
        {"id": "opencode/nemotron-3.5-super-vl-free", "name": "Nemotron 3.5 Super VL Free (1M)", "ctx": 1048576, "max_out": 131072, "tier": 2},
        {"id": "opencode/beam-free", "name": "Beam Free (1M)", "ctx": 1048576, "max_out": 131072, "tier": 2},
        {"id": "opencode/space-bunny-free", "name": "Space Bunny Free (1M)", "ctx": 1048576, "max_out": 524288, "tier": 1},
        {"id": "opencode/nemotron-3.5-lightning-free", "name": "Nemotron 3.5 Lightning Free (262k)", "ctx": 262144, "max_out": 262144, "tier": 2},
        {"id": "opencode/deepseek-v4.1-flash-free", "name": "DeepSeek V4.1 Flash Free (200k)", "ctx": 200000, "max_out": 32000, "tier": 2},
        {"id": "opencode/mimo-v2.6-flash-free", "name": "Xiaomi MiMo V2.6 Flash Free (200k)", "ctx": 200000, "max_out": 32000, "tier": 3},
        {"id": "opencode/glm-5.3-flash-free", "name": "GLM 5.3 Flash Free (200k)", "ctx": 200000, "max_out": 32000, "tier": 3}
    ]
}

# Manual models: NVIDIA NIM and OpenRouter accept IDs the user types in.
MANUAL_PROVIDERS = ("nvidia", "openrouter")
_BASE_MODELS = {p: list(AVAILABLE_MODELS.get(p, [])) for p in MANUAL_PROVIDERS}
MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:+-]{2,119}$")


def apply_manual_models(cfg: dict[str, Any]) -> None:
    """Mescla os modelos adicionados manualmente ao catálogo base de cada provedor manual."""
    for prov in MANUAL_PROVIDERS:
        base = _BASE_MODELS[prov]
        known = {m["id"] for m in base}
        extra = [dict(m, custom=True) for m in cfg.get("providers", {}).get(prov, {}).get("customModels", []) if m.get("id") not in known]
        AVAILABLE_MODELS[prov] = base + extra


DEFAULT_SELECTED_MODELS = {
    "nvidia": [
        "nvidia/nemotron-3.5-super-vl-120b-a12b",
        "nvidia/nemotron-3-ultra-550b-a55b",
        "nvidia/nemotron-3-super-120b-a12b",
        "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"
    ],
    "openrouter": [
        "nvidia/nemotron-3-ultra-550b-a55b:free",
        "minimax/minimax-m3.1-flash:free",
        "cohere/north-mini-code:free",
        "nvidia/nemotron-3.5-super-vl:free",
        "thinkingmachines/inkling:free"
    ],
    "hermes": [
        "meituan/longcat-2.5-preview:free",
        "stepfun/step-3.7-flash:free",
        "poolside/laguna-s-2.1:free",
        "poolside/laguna-xs-2.1:free"
    ],
    "opencode": [
        "opencode/big-pickle",
        "opencode/nemotron-3-ultra-free",
        "opencode/longcat-2.5-preview-free",
        "opencode/nemotron-3.5-super-vl-free",
        "opencode/beam-free",
        "opencode/space-bunny-free",
        "opencode/nemotron-3.5-lightning-free",
        "opencode/deepseek-v4.1-flash-free",
        "opencode/mimo-v2.6-flash-free",
        "opencode/glm-5.3-flash-free"
    ]
}

import base64

def _encrypt_secret(val: str) -> str:
    """Criptografa uma chave de API localmente usando Windows DPAPI (vinculada à máquina/usuário atual)."""
    if not val:
        return ""
    if val.startswith("enc:"):
        return val
    try:
        import win32crypt
        raw = val.encode("utf-8")
        enc = win32crypt.CryptProtectData(raw, "FreeCodexFallbackSecret", None, None, None, 0)
        return "enc:" + base64.b64encode(enc).decode("ascii")
    except Exception:
        raise RuntimeError("Nao foi possivel proteger a chave com Windows DPAPI")

def _decrypt_secret(val: str) -> str:
    """Descriptografa uma chave protegida por DPAPI no ambiente local do usuário."""
    if not val:
        return ""
    if not val.startswith("enc:"):
        return val
    try:
        import win32crypt
        raw = base64.b64decode(val[4:].encode("ascii"))
        _, dec = win32crypt.CryptUnprotectData(raw, None, None, None, 0)
        return dec.decode("utf-8")
    except Exception as exc:
        raise RuntimeError("Chave DPAPI ilegivel neste usuario/maquina") from exc

def _read_app_config() -> dict[str, Any]:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    if not CONFIG_FILE.exists():
        initial = {
            "providers": {
                "nvidia": {"enabled": False, "apiKey": "", "baseUrl": "https://integrate.api.nvidia.com/v1", "selectedModels": DEFAULT_SELECTED_MODELS["nvidia"]},
                "openrouter": {"enabled": False, "apiKey": "", "baseUrl": "https://openrouter.ai/api/v1", "selectedModels": DEFAULT_SELECTED_MODELS["openrouter"]},
                "hermes": {"enabled": False, "authMode": "native", "apiKey": "", "baseUrl": "https://inference-api.nousresearch.com/v1", "selectedModels": DEFAULT_SELECTED_MODELS["hermes"]},
                "opencode": {"enabled": False, "apiKey": "", "baseUrl": "https://opencode.ai/inference/openai/v1", "selectedModels": DEFAULT_SELECTED_MODELS["opencode"]}
            },
            "superFallbackEnabled": True,
            "activeFallback": "super-fallback"
        }
        save_app_config(initial)
        return initial

    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        if "superFallbackEnabled" not in data:
            data["superFallbackEnabled"] = True
        if "multiAgentsEnabled" not in data:
            data["multiAgentsEnabled"] = True
        data.pop("godmodeEnabled", None)
        if "superFallbackOrder" not in data or not isinstance(data.get("superFallbackOrder"), list):
            data["superFallbackOrder"] = []
        provs = data.setdefault("providers", {})
        for p in ["nvidia", "openrouter", "hermes", "opencode"]:
            p_data = provs.setdefault(p, {})
            if "selectedModels" not in p_data or not isinstance(p_data["selectedModels"], list):
                p_data["selectedModels"] = DEFAULT_SELECTED_MODELS[p]
            if p == "opencode" and p_data.get("baseUrl") in (None, "", "https://opencode.ai/zen/v1"):
                p_data["baseUrl"] = "https://opencode.ai/inference/openai/v1"
            if not p_data.get('apiKey') and p_data.get('token'):
                p_data['apiKey'] = p_data['token']
            p_data.pop('token', None)
            # Descriptografa localmente a apiKey em memória
            if "apiKey" in p_data and isinstance(p_data["apiKey"], str):
                p_data["apiKey"] = _decrypt_secret(p_data["apiKey"])
            if "refreshToken" in p_data and isinstance(p_data["refreshToken"], str):
                p_data["refreshToken"] = _decrypt_secret(p_data["refreshToken"])
        apply_manual_models(data)
        return data
    except Exception as exc:
        raise RuntimeError("Configuracao ilegivel; arquivo preservado: " + str(CONFIG_FILE)) from exc


_config_cache: dict[str, Any] = {"stamp": None, "data": None}


def _config_stamp() -> Optional[tuple[str, int, int]]:
    try:
        st = CONFIG_FILE.stat()
    except OSError:
        return None
    return (str(CONFIG_FILE), st.st_mtime_ns, st.st_size)


def load_app_config() -> dict[str, Any]:
    """Devolve uma cópia da configuração; o arquivo só é lido e decifrado quando muda."""
    stamp = _config_stamp()
    if stamp is None or _config_cache["stamp"] != stamp:
        data = _read_app_config()
        _config_cache.update(stamp=_config_stamp(), data=data)
        return copy.deepcopy(data)
    return copy.deepcopy(_config_cache["data"])


def save_app_config(cfg: dict[str, Any]) -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    
    # Clona para criptografar as chaves antes de persistir em disco
    disk_cfg = json.loads(json.dumps(cfg))
    provs = disk_cfg.get("providers", {})
    for _, p_data in provs.items():
        if isinstance(p_data, dict):
            p_data.pop("token", None)
        if isinstance(p_data, dict) and "apiKey" in p_data and isinstance(p_data["apiKey"], str):
            p_data["apiKey"] = _encrypt_secret(p_data["apiKey"])
        if isinstance(p_data, dict) and "refreshToken" in p_data and isinstance(p_data["refreshToken"], str):
            p_data["refreshToken"] = _encrypt_secret(p_data["refreshToken"])
            
    text = json.dumps(disk_cfg, indent=2, ensure_ascii=False) + "\n"
    fd, tmp_file = tempfile.mkstemp(dir=APP_DIR, prefix="cfg.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp_file, CONFIG_FILE)
        _config_cache.update(stamp=None, data=None)
    finally:
        if os.path.exists(tmp_file):
            try:
                os.unlink(tmp_file)
            except OSError:
                pass


def format_ctx_label(ctx: int) -> str:
    if ctx >= 1000000:
        return "1M"
    return f"{round(ctx / 1000)}k" if ctx % 1000 == 0 else f"{round(ctx / 1024)}k"


def get_public_model_id(prov: str, model_id: str) -> str:
    """Retorna o ID público padronizado '<provedor>/<modelo>' sem duplicar o prefixo."""
    prefix = f"{prov}/"
    return model_id if model_id.startswith(prefix) else f"{prefix}{model_id}"


def get_provider_targets(prov: str, selected_ids: Optional[list[str]] = None) -> list[dict[str, Any]]:
    """Retorna os targets configurados para um provedor específico."""
    catalog = AVAILABLE_MODELS.get(prov, [])
    if selected_ids is None:
        cfg = load_app_config()
        selected_ids = cfg.get("providers", {}).get(prov, {}).get("selectedModels", DEFAULT_SELECTED_MODELS.get(prov, []))
    
    targets = []
    actual_provider = "nous" if prov == "hermes" else prov
    for item in catalog:
        if item["id"] in selected_ids:
            targets.append({
                "provider": actual_provider,
                "model": item["id"],
                "public_id": get_public_model_id(prov, item["id"]),
                "name": item["name"],
                "ctx": item["ctx"],
                "max_out": item.get("max_out", 32768),
                "tier": item["tier"],
                "key": f"{prov}::{item['id']}",
                "prov_key": prov
            })
    return targets


def build_super_fallback_chain(enabled_providers: list[str], app_cfg: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
    """
    Constrói o SUPER FALLBACK combinando EXCLUSIVAMENTE os modelos selecionados dos provedores ativos.
    Se o usuário definiu uma ordem de prioridade personalizada (superFallbackOrder), ela é respeitada rigorosamente.
    """
    if app_cfg is None:
        app_cfg = load_app_config()

    if not app_cfg.get("superFallbackEnabled", True):
        return []

    # 1. Coleta apenas os modelos explicitamente selecionados dos provedores que estão ativos
    active_targets_by_key: dict[str, dict[str, Any]] = {}
    for prov in enabled_providers:
        prov_data = app_cfg.get("providers", {}).get(prov, {})
        sel_ids = prov_data.get("selectedModels", DEFAULT_SELECTED_MODELS.get(prov, []))
        targets = get_provider_targets(prov, sel_ids)
        for t in targets:
            key = t.get("key", f"{prov}::{t['model']}")
            active_targets_by_key[key] = t

    ordered_chain: list[dict[str, Any]] = []

    # 2. Aplica a ordem personalizada configurada pelo usuário no quadrante de prioridade
    custom_order = app_cfg.get("superFallbackOrder", [])
    if isinstance(custom_order, list):
        for key in custom_order:
            if key in active_targets_by_key and active_targets_by_key[key] not in ordered_chain:
                ordered_chain.append(active_targets_by_key[key])

    # 3. Quaisquer modelos ativos restantes (ex: novos modelos selecionados) são adicionados ao final
    remaining = [t for t in active_targets_by_key.values() if t not in ordered_chain]
    remaining.sort(key=lambda x: (x.get("tier", 99), x.get("provider", "")))
    ordered_chain.extend(remaining)

    return ordered_chain


def get_exposed_api_models(app_cfg: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
    """
    Retorna a lista única e sem duplicatas de modelos expostos na API (/v1/models),
    DeepSeek Harness e Codex:
    1) Fallbacks inteligentes ativos (sem duplicatas fcf-*).
    2) Todos os modelos puros (individuais) com prefixo '<provedor>/<modelo>' e janela de contexto exata.
    """
    if app_cfg is None:
        app_cfg = load_app_config()

    providers_cfg = app_cfg.get("providers", {})
    enabled_provs = [
        p for p in ("nvidia", "openrouter", "hermes", "opencode")
        if providers_cfg.get(p, {}).get("enabled") and providers_cfg.get(p, {}).get("apiKey")
    ]
    # Se nenhum provedor estiver ativo ainda, expõe todos do catálogo para consulta na API
    source_provs = enabled_provs if enabled_provs else ["nvidia", "openrouter", "hermes", "opencode"]

    exposed: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    def _add(m_id: str, display: str, owner: str, ctx: int, max_out: int = 32768, is_fallback: bool = False):
        if m_id in seen_ids:
            return
        seen_ids.add(m_id)
        exposed.append({
            "id": m_id,
            "object": "model",
            "owned_by": owner,
            "name": display,
            "context_window": int(ctx),
            "max_context_window": int(ctx),
            "max_tokens": int(max_out),
            "is_fallback": is_fallback
        })

    # 1. Super Fallback (cascata global)
    super_chain = build_super_fallback_chain(source_provs, app_cfg)
    if super_chain or app_cfg.get("superFallbackEnabled", True):
        super_ctx = max((int(t.get("ctx", 131072)) for t in super_chain), default=1048576)
        _add(
            "super/fallback",
            f"super/fallback • Multi-Provider ({format_ctx_label(super_ctx)})",
            "free-codex-fallback",
            super_ctx,
            65536,
            is_fallback=True
        )

    # 2. Fallbacks por provedor (sem duplicatas fcf-*)
    fallback_labels = {
        "nvidia": "NVIDIA NIM",
        "openrouter": "OpenRouter Free",
        "hermes": "Nous Hermes",
        "opencode": "OpenCode Zen"
    }
    for prov in source_provs:
        sel = providers_cfg.get(prov, {}).get("selectedModels") if prov in enabled_provs else DEFAULT_SELECTED_MODELS.get(prov, [])
        targets = get_provider_targets(prov, sel)
        if not targets:
            continue
        max_ctx = max(int(t.get("ctx", 131072)) for t in targets)
        max_out = max(int(t.get("max_out", 32768)) for t in targets)
        _add(
            f"{prov}/fallback",
            f"{prov}/fallback • {fallback_labels.get(prov, prov)} ({format_ctx_label(max_ctx)})",
            prov,
            max_ctx,
            max_out,
            is_fallback=True
        )

    # 3. Modelos Puros (Individuais) prefixados por provedor
    for prov in source_provs:
        sel = providers_cfg.get(prov, {}).get("selectedModels") if prov in enabled_provs else DEFAULT_SELECTED_MODELS.get(prov, [])
        targets = get_provider_targets(prov, sel)
        for t in targets:
            pub_id = t.get("public_id") or get_public_model_id(prov, t["model"])
            ctx = int(t.get("ctx", 131072))
            max_out = int(t.get("max_out", 32768))
            _add(
                pub_id,
                f"{pub_id} ({format_ctx_label(ctx)})",
                prov,
                ctx,
                max_out,
                is_fallback=False
            )

    return exposed


# ==============================================================================
# Token Usage & Telemetry Manager (OpenCodeX Style)
# ==============================================================================

USAGE_FILE = APP_DIR / "usage.json"

def get_token_usage() -> dict[str, Any]:
    """Retorna os dados consolidados de consumo de tokens por modelo e provedor."""
    data = None
    if USAGE_FILE.exists():
        try:
            data = json.loads(USAGE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    if not isinstance(data, dict):
        data = {
            "total_requests": 0,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "total_tokens": 0,
            "by_model": {},
            "by_provider": {"nvidia": 0, "openrouter": 0, "hermes": 0, "opencode": 0}
        }
    by_prov = data.setdefault("by_provider", {})
    if "nous" in by_prov:
        by_prov["hermes"] = by_prov.get("hermes", 0) + by_prov.pop("nous")
    for p in ("nvidia", "openrouter", "hermes", "opencode"):
        by_prov.setdefault(p, 0)
    return data

def record_token_usage(provider: str, model: str, input_tokens: int = 0, output_tokens: int = 0) -> dict[str, Any]:
    """Registra uma requisição e incrementa a contagem de tokens."""
    usage = get_token_usage()
    in_tok = max(0, int(input_tokens or 0))
    out_tok = max(0, int(output_tokens or 0))
    total = in_tok + out_tok
    prov_key = "hermes" if provider == "nous" else provider

    usage["total_requests"] = usage.get("total_requests", 0) + 1
    usage["total_input_tokens"] = usage.get("total_input_tokens", 0) + in_tok
    usage["total_output_tokens"] = usage.get("total_output_tokens", 0) + out_tok
    usage["total_tokens"] = usage.get("total_tokens", 0) + total

    by_prov = usage.setdefault("by_provider", {})
    by_prov[prov_key] = by_prov.get(prov_key, 0) + total

    by_mod = usage.setdefault("by_model", {})
    clean_mod = model.removeprefix("opencode/").removeprefix("nvidia/").removeprefix("openrouter/").removeprefix("hermes/").removeprefix("nous/")
    if clean_mod.lower() in ("ok", "fail", "empty", "truncated", "test"):
        return usage
    mod_stats = by_mod.setdefault(clean_mod, {"input": 0, "output": 0, "total": 0, "requests": 0, "provider": prov_key})
    mod_stats["input"] += in_tok
    mod_stats["output"] += out_tok
    mod_stats["total"] += total
    mod_stats["requests"] += 1
    mod_stats["provider"] = prov_key

    try:
        USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
        USAGE_FILE.write_text(json.dumps(usage, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return usage

def reset_token_usage() -> dict[str, Any]:
    """Reseta todos os contadores de tokens para zero."""
    blank = {
        "total_requests": 0,
        "total_input_tokens": 0,
        "total_output_tokens": 0,
        "total_tokens": 0,
        "by_model": {},
        "by_provider": {"nvidia": 0, "openrouter": 0, "hermes": 0, "opencode": 0}
    }
    try:
        USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
        USAGE_FILE.write_text(json.dumps(blank, indent=2), encoding="utf-8")
    except Exception:
        pass
    return blank

