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
import threading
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
        # Modelos GRATUITOS descobertos via engenharia reversa (OpenCode Desktop v2.1.4)
        {"id": "opencode/big-pickle", "name": "Big Pickle Agent Coding (200k)", "ctx": 200000, "max_out": 32000, "tier": 1},
        {"id": "opencode/nemotron-3-ultra-free", "name": "Nemotron 3 Ultra Free (1M)", "ctx": 1000000, "max_out": 128000, "tier": 1},
        {"id": "opencode/longcat-2.5-preview-free", "name": "OpenCode LongCat 2.5 (1M)", "ctx": 1000000, "max_out": 131072, "tier": 1},
        {"id": "opencode/nemotron-3.5-super-vl-free", "name": "Nemotron 3.5 Super VL Free (1M)", "ctx": 1048576, "max_out": 131072, "tier": 2},
        {"id": "opencode/beam-free", "name": "Beam Free (1M)", "ctx": 1048576, "max_out": 131072, "tier": 2},
        {"id": "opencode/space-bunny-free", "name": "Space Bunny Free (1M)", "ctx": 1048576, "max_out": 524288, "tier": 1},
        {"id": "opencode/nemotron-3.5-lightning-free", "name": "Nemotron 3.5 Lightning Free (262k)", "ctx": 262144, "max_out": 262144, "tier": 2},
        {"id": "opencode/deepseek-v4.1-flash-free", "name": "DeepSeek V4.1 Flash Free (200k)", "ctx": 200000, "max_out": 32000, "tier": 2},
        {"id": "opencode/mimo-v2.6-flash-free", "name": "Xiaomi MiMo V2.6 Flash Free (200k)", "ctx": 200000, "max_out": 32000, "tier": 3},
        {"id": "opencode/glm-5.3-flash-free", "name": "GLM 5.3 Flash Free (200k)", "ctx": 200000, "max_out": 32000, "tier": 3},
        # Free tier models (podem ter limites)
        {"id": "opencode/gemini-4-argon", "name": "Gemini 4 Argon Free Tier (1M)", "ctx": 1000000, "max_out": 65536, "tier": 2},
        {"id": "opencode/claude-haiku-4-5", "name": "Claude Haiku 4.5 Free Tier (200k)", "ctx": 200000, "max_out": 32000, "tier": 2},
        {"id": "opencode/gpt-5.5-pro", "name": "GPT 5.5 Pro Free Tier (200k)", "ctx": 200000, "max_out": 32000, "tier": 2},
        {"id": "opencode/gpt-5.5", "name": "GPT 5.5 Free Tier (200k)", "ctx": 200000, "max_out": 32000, "tier": 2},
        {"id": "opencode/gpt-5.4-nano", "name": "GPT 5.4 Nano Free Tier (200k)", "ctx": 200000, "max_out": 32000, "tier": 2},
        {"id": "opencode/gpt-5.4-mini", "name": "GPT 5.4 Mini Free Tier (200k)", "ctx": 200000, "max_out": 32000, "tier": 2},
        {"id": "opencode/gpt-5.3-codex", "name": "GPT 5.3 Codex Free Tier (200k)", "ctx": 200000, "max_out": 32000, "tier": 2},
        {"id": "opencode/gpt-5.3-codex-spark", "name": "GPT 5.3 Codex Spark Free Tier (200k)", "ctx": 200000, "max_out": 32000, "tier": 2},
        {"id": "opencode/gemini-3.1-pro", "name": "Gemini 3.1 Pro Free Tier (200k)", "ctx": 200000, "max_out": 32000, "tier": 2},
        {"id": "opencode/grok-build-0.1", "name": "Grok Build 0.1 Free Tier (200k)", "ctx": 200000, "max_out": 32000, "tier": 2},
        {"id": "opencode/qwen3.6-plus", "name": "Qwen 3.6 Plus Free Tier (200k)", "ctx": 200000, "max_out": 32000, "tier": 2},
    ],
    "deepai": [
        {"id": "glm-5.3-flash", "name": "GLM 5.3 Flash", "ctx": 320000, "max_out": 131072, "tier": 1},
        {"id": "deepseek-v4.1-flash", "name": "DeepSeek V4.1 Flash 1017", "ctx": 320000, "max_out": 131072, "tier": 1},
        {"id": "qwen-3.8-flash", "name": "Qwen 3.8 Flash", "ctx": 320000, "max_out": 128000, "tier": 1},
        {"id": "minimax-m3.1-flash", "name": "MiniMax M3.1 Flash", "ctx": 320000, "max_out": 131072, "tier": 1},
        {"id": "muse-ember", "name": "Muse Ember", "ctx": 320000, "max_out": 131072, "tier": 1},
        {"id": "gpt-6-luna", "name": "GPT-6 Luna", "ctx": 320000, "max_out": 128000, "tier": 1},
        {"id": "claude-haiku-5-5", "name": "Claude Haiku 5.5", "ctx": 95000, "max_out": 64000, "tier": 1},
        {"id": "mimo-2.6-pro", "name": "MiMo 2.6 Pro", "ctx": 320000, "max_out": 131072, "tier": 1},
        {"id": "inkling-2-mini", "name": "Inkling 2 Mini", "ctx": 320000, "max_out": 131072, "tier": 1},
        {"id": "glyph-cluster", "name": "Glyph Cluster", "ctx": 256000, "max_out": 131072, "tier": 1},
        {"id": "deepai-cyber", "name": "DeepAI Cyber", "ctx": 320000, "max_out": 131072, "tier": 1},
    ],
}

# Manual models: NVIDIA NIM and OpenRouter accept IDs the user types in.
MANUAL_PROVIDERS = ("nvidia", "openrouter")
_BASE_MODELS = {p: list(AVAILABLE_MODELS.get(p, [])) for p in MANUAL_PROVIDERS}
MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:+-]{2,119}$")

REASONING_EFFORT_ORDER = ("low", "medium", "high", "xhigh")
REASONING_EFFORT_DESCRIPTIONS = {
    "low": "Fast responses with lighter reasoning",
    "medium": "Balances speed and reasoning depth for everyday tasks",
    "high": "Greater reasoning depth for complex problems",
    "xhigh": "Extra high reasoning depth for complex problems",
}
_EXTENDED_EFFORT_RE = re.compile(
    r"(gpt-5|gpt-6|codex|(^|[-_/])o[134]([-_.:/]|$)|claude|gemini|nemotron|deepseek|qwen|glm|minimax|mimo|inkling|longcat|big-pickle|kimi|step|grok)",
    re.IGNORECASE,
)
_BASIC_EFFORT_RE = re.compile(
    r"(reasoning|thinking|(^|[-_/])r1([-_.:/]|$)|laguna|muse|glyph|cyber|beam|space-bunny|north)",
    re.IGNORECASE,
)


def infer_model_efforts(model_id: str, raw: Optional[dict[str, Any]] = None) -> list[str]:
    """Descobre automaticamente os níveis de reasoning effort suportados por um modelo."""
    if isinstance(raw, dict):
        explicit = raw.get("efforts") or raw.get("reasoning_efforts") or raw.get("supported_reasoning_levels")
        if isinstance(explicit, list):
            out = []
            for item in explicit:
                val = item.get("effort") if isinstance(item, dict) else item
                if isinstance(val, str):
                    norm = val.strip().lower()
                    if norm in REASONING_EFFORT_DESCRIPTIONS and norm not in out:
                        out.append(norm)
            if out:
                return [e for e in REASONING_EFFORT_ORDER if e in out]
        if raw.get("reasoning") is False:
            return []
        params = raw.get("supported_parameters")
        has_param = isinstance(params, list) and any(
            str(p).lower() in ("reasoning", "include_reasoning", "reasoning_effort") for p in params
        )
        if raw.get("reasoning") is True or has_param:
            if _EXTENDED_EFFORT_RE.search(model_id or ""):
                return list(REASONING_EFFORT_ORDER)
            return ["low", "medium", "high"]

    mid = str(model_id or "")
    if _EXTENDED_EFFORT_RE.search(mid):
        return list(REASONING_EFFORT_ORDER)
    if _BASIC_EFFORT_RE.search(mid):
        return ["low", "medium", "high"]
    return []


def apply_manual_models(cfg: dict[str, Any]) -> None:
    """Mescla modelos manuais e descobertos ao catálogo base de cada provedor manual."""
    for prov in MANUAL_PROVIDERS:
        base = _BASE_MODELS[prov]
        known = {m["id"] for m in base}
        prov_cfg = cfg.get("providers", {}).get(prov, {})
        extra = []
        for field, flag in (("customModels", "custom"), ("discoveredModels", "discovered")):
            for m in prov_cfg.get(field, []):
                mid = m.get("id") if isinstance(m, dict) else None
                if mid and mid not in known:
                    known.add(mid)
                    extra.append(dict(m, **{flag: True}))
        AVAILABLE_MODELS[prov] = base + extra


def _is_free_openrouter_model(item: dict[str, Any]) -> bool:
    model_id = str(item.get("id", ""))
    if model_id.endswith(":free"):
        return True
    pricing = item.get("pricing")
    if isinstance(pricing, dict):
        try:
            return float(pricing.get("prompt", 1)) == 0.0 and float(pricing.get("completion", 1)) == 0.0
        except (TypeError, ValueError):
            return False
    return False


def discover_provider_models(
    provider: Optional[str] = None,
    app_cfg: Optional[dict[str, Any]] = None,
    timeout: float = 8.0,
) -> dict[str, Any]:
    """Consulta os endpoints de modelos de cada provedor e registra novos modelos automaticamente."""
    import urllib.error
    import urllib.request

    if app_cfg is None:
        app_cfg = load_app_config()

    targets = [provider] if provider else list(AVAILABLE_MODELS.keys())
    default_urls = {
        "nvidia": "https://integrate.api.nvidia.com/v1",
        "openrouter": "https://openrouter.ai/api/v1",
    }

    added: dict[str, list[dict[str, Any]]] = {}
    errors: dict[str, str] = {}
    changed = False

    for prov in targets:
        if prov not in AVAILABLE_MODELS:
            errors[prov] = "Provedor invalido"
            continue

        if prov in ("opencode", "hermes", "deepai"):
            try:
                if prov == "opencode":
                    from harness import opencode_auth as mod
                    live = mod.fetch_live_free_models()
                elif prov == "hermes":
                    from harness import hermes_auth as mod
                    live = mod.fetch_live_free_models()
                else:
                    from harness import deepai_auth as mod
                    p_key = str(app_cfg.get("providers", {}).get("deepai", {}).get("apiKey") or "").strip()
                    live = mod.fetch_live_free_models(api_key=p_key)
            except Exception as exc:
                errors[prov] = str(exc)
                continue
            if not live:
                continue
            existing_ids = {m["id"] for m in AVAILABLE_MODELS.get(prov, [])}
            prov_added = []
            merged = []
            for m in live:
                entry = dict(m)
                if entry.get("id") and entry["id"] not in existing_ids:
                    entry["discovered"] = True
                    prov_added.append(entry)
                merged.append(entry)
            AVAILABLE_MODELS[prov] = merged
            if prov_added:
                added[prov] = prov_added
            continue

        p_data = app_cfg.setdefault("providers", {}).setdefault(prov, {})
        base_url = str(p_data.get("baseUrl") or default_urls[prov]).rstrip("/")
        url = f"{base_url}/models"
        headers = {"Accept": "application/json", "User-Agent": "harness-workbench/1.0"}
        api_key = str(p_data.get("apiKey") or "").strip()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        try:
            req = urllib.request.Request(url, headers=headers, method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            errors[prov] = f"HTTP {exc.code}"
            continue
        except Exception as exc:
            errors[prov] = str(exc)
            continue

        raw_models = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(raw_models, list):
            errors[prov] = "Resposta /models invalida"
            continue

        existing_ids = {m["id"] for m in AVAILABLE_MODELS.get(prov, [])}
        discovered_list = p_data.setdefault("discoveredModels", [])
        if not isinstance(discovered_list, list):
            discovered_list = []
            p_data["discoveredModels"] = discovered_list

        prov_added = []
        for raw in raw_models:
            if not isinstance(raw, dict):
                continue
            model_id = str(raw.get("id") or "").strip()
            if not model_id or model_id in existing_ids or _UTILITY_MODEL_RE.search(model_id):
                continue
            if prov == "openrouter" and (model_id == "openrouter/free" or not _is_free_openrouter_model(raw)):
                continue

            ctx = raw.get("context_length") or raw.get("max_model_len") or 131072
            try:
                ctx_int = int(ctx)
            except (TypeError, ValueError):
                ctx_int = 131072

            entry = {
                "id": model_id,
                "name": str(raw.get("name") or model_id).strip()[:80],
                "ctx": ctx_int,
                "max_out": 32768,
                "tier": 5,
                "discovered": True,
                "efforts": infer_model_efforts(model_id, raw),
            }
            modalities = raw.get("input") or (raw.get("architecture") or {}).get("input_modalities") or []
            if isinstance(modalities, list) and "image" in modalities:
                entry["vision"] = True
            existing_ids.add(model_id)
            discovered_list.append(entry)
            prov_added.append(entry)
            changed = True

        if prov_added:
            added[prov] = prov_added

    if changed:
        save_app_config(app_cfg)
        apply_manual_models(app_cfg)

    return {
        "success": True,
        "added": added,
        "totalAdded": sum(len(v) for v in added.values()),
        "errors": errors,
    }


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
    ],
    "deepai": [
        "glm-5.3-flash",
        "deepseek-v4.1-flash",
        "qwen-3.8-flash",
        "minimax-m3.1-flash",
        "claude-haiku-5-5"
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
                "opencode": {"enabled": False, "apiKey": "", "baseUrl": "https://opencode.ai/inference/openai/v1", "selectedModels": DEFAULT_SELECTED_MODELS["opencode"], "authMode": "cloud", "sidecarPort": 0, "sidecarPassword": ""},
                "deepai": {"enabled": False, "apiKey": "", "deviceId": "", "deviceSecret": "", "deviceIdentity": "", "baseUrl": "https://api.deepai.org/deepai_code", "selectedModels": DEFAULT_SELECTED_MODELS["deepai"]}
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
        if "pcControlEnabled" not in data:
            data["pcControlEnabled"] = False
        data.pop("godmodeEnabled", None)
        if "superFallbackOrder" not in data or not isinstance(data.get("superFallbackOrder"), list):
            data["superFallbackOrder"] = []
        provs = data.setdefault("providers", {})
        for p in ["nvidia", "openrouter", "hermes", "opencode", "deepai"]:
            p_data = provs.setdefault(p, {})
            if "selectedModels" not in p_data or not isinstance(p_data["selectedModels"], list):
                p_data["selectedModels"] = DEFAULT_SELECTED_MODELS[p]
            if p == "opencode" and p_data.get("baseUrl") in (None, "", "https://opencode.ai/zen/v1"):
                p_data["baseUrl"] = "https://opencode.ai/inference/openai/v1"
            if p == "deepai" and p_data.get("baseUrl") in (None, "", "https://api.deepai.org/deepai_code/connect/"):
                p_data["baseUrl"] = "https://api.deepai.org/deepai_code"
            if not p_data.get('apiKey') and p_data.get('token'):
                p_data['apiKey'] = p_data['token']
            p_data.pop('token', None)
            # Novos campos sidecar
            if "authMode" not in p_data:
                p_data["authMode"] = "cloud"  # "cloud" ou "sidecar"
            if "sidecarPort" not in p_data:
                p_data["sidecarPort"] = 0
            if "sidecarPassword" not in p_data:
                p_data["sidecarPassword"] = ""
            # Descriptografa localmente a apiKey e segredos em memória
            for secret_field in ("apiKey", "refreshToken", "sidecarPassword", "deviceSecret", "deviceIdentity", "connectToken"):
                if secret_field in p_data and isinstance(p_data[secret_field], str):
                    p_data[secret_field] = _decrypt_secret(p_data[secret_field])
        apply_manual_models(data)
        return data
    except Exception as exc:
        raise RuntimeError("Configuracao ilegivel; arquivo preservado: " + str(CONFIG_FILE)) from exc


_CONFIG_LOCK = threading.RLock()
_USAGE_LOCK = threading.Lock()
_config_cache: dict[str, Any] = {"stamp": None, "data": None}


def _atomic_write_text(path: Path, text: str, prefix: str = "tmp.") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_file = tempfile.mkstemp(dir=path.parent, prefix=prefix, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp_file, path)
    finally:
        if os.path.exists(tmp_file):
            try:
                os.unlink(tmp_file)
            except OSError:
                pass


def _config_stamp() -> Optional[tuple[str, int, int]]:
    try:
        st = CONFIG_FILE.stat()
    except OSError:
        return None
    return (str(CONFIG_FILE), st.st_mtime_ns, st.st_size)


def load_app_config() -> dict[str, Any]:
    """Devolve uma cópia da configuração; o arquivo só é lido e decifrado quando muda."""
    with _CONFIG_LOCK:
        stamp = _config_stamp()
        if stamp is None or _config_cache["stamp"] != stamp:
            data = _read_app_config()
            _config_cache.update(stamp=_config_stamp(), data=data)
            return copy.deepcopy(data)
        return copy.deepcopy(_config_cache["data"])


def save_app_config(cfg: dict[str, Any]) -> None:
    # Clona para criptografar as chaves antes de persistir em disco
    disk_cfg = json.loads(json.dumps(cfg))
    provs = disk_cfg.get("providers", {})
    for _, p_data in provs.items():
        if isinstance(p_data, dict):
            p_data.pop("token", None)
        for secret_field in ("apiKey", "refreshToken", "sidecarPassword", "deviceSecret", "deviceIdentity", "connectToken"):
            if isinstance(p_data, dict) and secret_field in p_data and isinstance(p_data[secret_field], str):
                p_data[secret_field] = _encrypt_secret(p_data[secret_field])

    text = json.dumps(disk_cfg, indent=2, ensure_ascii=False) + "\n"
    with _CONFIG_LOCK:
        _atomic_write_text(CONFIG_FILE, text, prefix="cfg.")
        _config_cache.update(stamp=None, data=None)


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
                "efforts": list(item["efforts"]) if isinstance(item.get("efforts"), list) else infer_model_efforts(item["id"], item),
                "vision": item.get("vision"),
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
        p for p in ("nvidia", "openrouter", "hermes", "opencode", "deepai")
        if providers_cfg.get(p, {}).get("enabled")
        and (providers_cfg.get(p, {}).get("apiKey") or (p == "deepai" and providers_cfg.get(p, {}).get("deviceId")))
    ]
    # Se nenhum provedor estiver ativo ainda, expõe todos do catálogo para consulta na API
    source_provs = enabled_provs if enabled_provs else ["nvidia", "openrouter", "hermes", "opencode", "deepai"]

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
        "opencode": "OpenCode Zen",
        "deepai": "DeepAI Code"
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
            "by_provider": {"nvidia": 0, "openrouter": 0, "hermes": 0, "opencode": 0, "deepai": 0}
        }
    by_prov = data.setdefault("by_provider", {})
    if "nous" in by_prov:
        by_prov["hermes"] = by_prov.get("hermes", 0) + by_prov.pop("nous")
    for p in ("nvidia", "openrouter", "hermes", "opencode", "deepai"):
        by_prov.setdefault(p, 0)
    return data

def record_token_usage(provider: str, model: str, input_tokens: int = 0, output_tokens: int = 0) -> dict[str, Any]:
    """Registra uma requisição e incrementa a contagem de tokens (thread-safe + escrita atômica)."""
    with _USAGE_LOCK:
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
        clean_mod = model.removeprefix("opencode/").removeprefix("nvidia/").removeprefix("openrouter/").removeprefix("hermes/").removeprefix("nous/").removeprefix("deepai/")
        if clean_mod.lower() in ("ok", "fail", "empty", "truncated", "test"):
            return usage
        mod_stats = by_mod.setdefault(clean_mod, {"input": 0, "output": 0, "total": 0, "requests": 0, "provider": prov_key})
        mod_stats["input"] += in_tok
        mod_stats["output"] += out_tok
        mod_stats["total"] += total
        mod_stats["requests"] += 1
        mod_stats["provider"] = prov_key

        try:
            _atomic_write_text(USAGE_FILE, json.dumps(usage, indent=2, ensure_ascii=False), prefix="usage.")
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
        "by_provider": {"nvidia": 0, "openrouter": 0, "hermes": 0, "opencode": 0, "deepai": 0}
    }
    with _USAGE_LOCK:
        try:
            _atomic_write_text(USAGE_FILE, json.dumps(blank, indent=2), prefix="usage.")
        except Exception:
            pass
    return blank


_UTILITY_MODEL_RE = re.compile(
    r"(embed|rerank|bge-|e5-|moderation|guard|shield|whisper|tts|flux|sdxl|stable-diffusion|ocr|parse|reward|gliner|pii|detector|nvclip|clip|riva-translate|content-safety|lyria|calibration|(^|[-_/])(1b|1\.7b|2b|3b|4b|e4b|7b|8b|9b|12b|14b|15b)([-_:/]|$)|^openrouter/free$)",
    re.IGNORECASE,
)


def _lookup_model_web_hint(model_id: str, timeout: float = 3.0) -> str:
    """Consulta a API pública do HuggingFace para obter sinais de popularidade/tipo de modelos desconhecidos."""
    import urllib.parse
    import urllib.request

    slug = model_id.split(":", 1)[0].split("/")[-1]
    if not slug:
        return ""
    url = f"https://huggingface.co/api/models?search={urllib.parse.quote(slug)}&limit=1"
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "harness-workbench/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            items = json.loads(resp.read().decode("utf-8"))
        if isinstance(items, list) and items:
            top = items[0]
            return f"hf={top.get('id', '')} likes={top.get('likes', 0)} dl={top.get('downloads', 0)}"
    except Exception:
        pass
    return ""


def _extract_json_object(text: str) -> Optional[dict[str, Any]]:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE | re.DOTALL).strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        obj = json.loads(raw[start : end + 1])
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


_ANALYZE_PROGRESS: dict[str, Any] = {
    "running": False,
    "percent": 0,
    "step": "",
    "message": "",
    "logs": [],
}


def get_smart_analyze_progress() -> dict[str, Any]:
    return dict(_ANALYZE_PROGRESS, logs=list(_ANALYZE_PROGRESS.get("logs", [])))


def _set_analyze_progress(percent: int, step: str, message: str, running: bool = True) -> None:
    _ANALYZE_PROGRESS["running"] = running
    _ANALYZE_PROGRESS["percent"] = percent
    _ANALYZE_PROGRESS["step"] = step
    _ANALYZE_PROGRESS["message"] = message
    logs = _ANALYZE_PROGRESS.setdefault("logs", [])
    logs.append(f"[{step}] {message}")
    if len(logs) > 20:
        del logs[:-20]


def _extract_judge_keys(text: str, valid_keys: set[str]) -> list[str]:
    """Extrai chaves 'prov::id' da resposta do juiz, aceitando JSON objeto, array ou lista."""
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE | re.DOTALL).strip()

    items: list[Any] = []
    obj = _extract_json_object(raw)
    if obj and isinstance(obj.get("keep"), list):
        items = obj["keep"]
    else:
        arr_start, arr_end = raw.find("["), raw.rfind("]")
        if arr_start != -1 and arr_end > arr_start:
            try:
                parsed_arr = json.loads(raw[arr_start : arr_end + 1])
                if isinstance(parsed_arr, list):
                    items = parsed_arr
            except Exception:
                pass

    by_model_id: dict[str, list[str]] = {}
    for vk in valid_keys:
        _, mid = vk.split("::", 1)
        by_model_id.setdefault(mid, []).append(vk)

    ranked: list[str] = []
    seen: set[str] = set()
    for entry in items:
        if not isinstance(entry, str):
            continue
        val = entry.strip()
        if val in valid_keys and val not in seen:
            seen.add(val)
            ranked.append(val)
        elif val in by_model_id:
            for vk in by_model_id[val]:
                if vk not in seen:
                    seen.add(vk)
                    ranked.append(vk)

    return ranked


def _call_judge_proxy(alias: str, prompt: str, timeout: float = 90.0) -> dict[str, Any]:
    """Chama o proxy local para julgamento, aceitando content ou reasoning_content."""
    import urllib.error
    import urllib.request

    payload = {
        "model": alias,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 4096,
        "temperature": 0.1,
        "reasoning_effort": "low",
    }
    req = urllib.request.Request(
        "http://127.0.0.1:10100/v1/chat/completions",
        headers={"Content-Type": "application/json", "Authorization": "Bearer test-free-fallback"},
        data=json.dumps(payload).encode("utf-8"),
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        msg = (data.get("choices") or [{}])[0].get("message", {})
        reply = (msg.get("content") or "").strip()
        if not reply:
            rc = (msg.get("reasoning_content") or "").strip()
            if "{" in rc and "keep" in rc:
                reply = rc
        if not reply:
            return {"success": False, "error": "Resposta vazia do provedor"}
        return {"success": True, "reply": reply, "model_resolved": data.get("model") or alias}
    except urllib.error.HTTPError as exc:
        return {"success": False, "error": f"HTTP {exc.code}"}
    except Exception as exc:
        return {"success": False, "error": str(exc)}


def _probe_candidates_latency(candidates: list[dict[str, Any]], timeout: float = 5.0) -> dict[str, float]:
    """Dispara ping de latência em paralelo para todos os modelos candidatos de uma só vez."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from harness.tester import test_alias

    latencies: dict[str, float] = {}
    if not candidates:
        return latencies

    def _ping(key: str) -> tuple[str, Optional[float]]:
        try:
            res = test_alias(key, test_prompt="OK", timeout=timeout)
            if res.get("success"):
                return key, float(res.get("latency") or 0.0) * 1000.0
        except Exception:
            pass
        return key, None

    with ThreadPoolExecutor(max_workers=min(16, len(candidates))) as pool:
        futs = [pool.submit(_ping, c["key"]) for c in candidates]
        for fut in as_completed(futs):
            try:
                k, ms = fut.result()
                if ms is not None:
                    latencies[k] = ms
            except Exception:
                pass
    return latencies


def smart_analyze_and_reorder_models(app_cfg: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """
    Puxa todos os modelos, testa latência em paralelo de uma só vez e julga tudo em lote único.
    """
    from harness.codex_sync import restart_proxy_service

    _ANALYZE_PROGRESS["logs"] = []
    _set_analyze_progress(10, "1/4", "Puxando catálogo de todos os provedores...")

    if app_cfg is None:
        app_cfg = load_app_config()

    discover_provider_models(app_cfg=app_cfg)
    ok, msg = restart_proxy_service()
    if not ok:
        _set_analyze_progress(100, "erro", msg, running=False)
        return {"success": False, "message": msg}

    provs_cfg = app_cfg.get("providers", {})
    enabled_provs = [p for p, d in provs_cfg.items() if d.get("enabled") and d.get("apiKey")]
    target_provs = enabled_provs or list(AVAILABLE_MODELS.keys())

    candidates: list[dict[str, Any]] = []
    valid_keys: set[str] = set()
    for prov in target_provs:
        for item in AVAILABLE_MODELS.get(prov, []):
            mid = str(item.get("id") or "").strip()
            if not mid or _UTILITY_MODEL_RE.search(mid):
                continue
            key = f"{prov}::{mid}"
            valid_keys.add(key)
            candidates.append({
                "key": key,
                "name": item.get("name", mid),
                "ctx": item.get("ctx", 131072),
                "max_out": item.get("max_out", 32768),
                "latency_ms": None,
            })

    if not candidates:
        _set_analyze_progress(100, "erro", "Nenhum modelo candidato encontrado.", running=False)
        return {"success": False, "message": "Nenhum modelo candidato encontrado."}

    _set_analyze_progress(30, "2/4", f"Testando latência em paralelo ({len(candidates)} modelos)...")
    lat_map = _probe_candidates_latency(candidates, timeout=5.0)
    if lat_map:
        live_candidates = []
        for c in candidates:
            if c["key"] in lat_map:
                c["latency_ms"] = round(lat_map[c["key"]])
                live_candidates.append(c)
        if live_candidates:
            candidates = live_candidates
            valid_keys = {c["key"] for c in candidates}

    lines = [
        f"{c['key']} | {c['name']} (ctx={c['ctx']//1024}k, out={c['max_out']//1024}k"
        + (f", lat={c['latency_ms']}ms)" if c["latency_ms"] is not None else ")")
        for c in candidates
    ]
    prompt = (
        "Você é um arquiteto de LLMs avaliando apenas modelos GRATUITOS para código, raciocínio e agentes.\n"
        "Regras:\n"
        "1. REMOVA modelos pequenos/fracos (1B,1.7B,2B,3B,4B,e4b,7B,8B,9B,12B,14B,15B) e utilitários não-chat (áudio, visão CLIP, tradução, safety, PII, openrouter/free).\n"
        "2. MANTENHA apenas modelos fortes e bem conceituados (incluindo chineses fortes: DeepSeek, Qwen, GLM, Kimi, StepFun, LongCat, MiniMax, ERNIE, MiMo, Claude, GPT).\n"
        "3. ORDENE do MAIS PODEROSO, com MAIOR JANELA DE CONTEXTO e MENOR LATÊNCIA (1º) ao menos capaz.\n"
        "Candidatos:\n" + "\n".join(lines) + "\n\n"
        'Retorne APENAS JSON sem texto extra: {"keep":["prov::id",...]}'
    )

    judge_aliases: list[str] = []
    if provs_cfg.get("nvidia", {}).get("enabled") and provs_cfg.get("nvidia", {}).get("apiKey"):
        judge_aliases.append("nvidia/fallback")
    if provs_cfg.get("deepai", {}).get("enabled") and provs_cfg.get("deepai", {}).get("apiKey"):
        judge_aliases.append("deepai/fallback")
    judge_aliases.append("super/fallback")
    for p in ("openrouter", "hermes", "opencode"):
        if provs_cfg.get(p, {}).get("enabled") and provs_cfg.get(p, {}).get("apiKey"):
            judge_aliases.append(f"{p}/fallback")
    # Remove duplicatas preservando a ordem
    judge_aliases = list(dict.fromkeys(judge_aliases))

    last_err = "Nenhum provedor ativo para julgar os modelos."
    ranked_keys: list[str] = []
    used_judge = ""
    for idx, alias in enumerate(judge_aliases):
        pct = min(85, 50 + idx * 8)
        _set_analyze_progress(pct, "3/4", f"Julgando {len(candidates)} modelos em lote ({alias})...")
        call_timeout = 60.0 if alias == "super/fallback" else 40.0
        res = _call_judge_proxy(alias, prompt, timeout=call_timeout)
        if res.get("success") and res.get("reply"):
            ranked_keys = _extract_judge_keys(res["reply"], valid_keys)
            if ranked_keys:
                used_judge = res.get("model_resolved") or alias
                break
            snippet = res["reply"].replace("\n", " ")[:90]
            last_err = f"Resposta inválida do juiz ({alias}): {snippet}"
        else:
            last_err = res.get("error") or last_err

    if not ranked_keys:
        # Fallback determinístico local se todos os juízes derem timeout/erro:
        # ordena por menor latência medida, maior janela de contexto e maior max_out.
        ordered = sorted(
            candidates,
            key=lambda c: (
                0 if c.get("latency_ms") is not None else 1,
                c.get("latency_ms") if c.get("latency_ms") is not None else 999999,
                -int(c.get("ctx") or 0),
                -int(c.get("max_out") or 0),
            ),
        )
        ranked_keys = [c["key"] for c in ordered]
        used_judge = f"auto-fallback (latência + contexto; juiz: {last_err})"

    _set_analyze_progress(90, "4/4", f"Aplicando ranking ({len(ranked_keys)} modelos) e sincronizando...")
    by_prov: dict[str, list[str]] = {p: [] for p in target_provs}
    for k in ranked_keys:
        prov, mid = k.split("::", 1)
        if prov in by_prov:
            by_prov[prov].append(mid)

    for prov, mids in by_prov.items():
        if mids:
            provs_cfg.setdefault(prov, {})["selectedModels"] = mids

    app_cfg["superFallbackOrder"] = ranked_keys
    save_app_config(app_cfg)

    dropped = len(candidates) - len(ranked_keys)
    _set_analyze_progress(100, "concluído", f"Concluído por {used_judge}: {len(ranked_keys)} mantidos, {dropped} removidos.", running=False)
    return {
        "success": True,
        "judge": used_judge,
        "keptCount": len(ranked_keys),
        "droppedCount": dropped,
        "order": ranked_keys,
    }

