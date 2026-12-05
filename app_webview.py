"""
Free Codex Fallback — Desktop App Core (PyWebView)
Executável nativo com interface idêntica ao OpenCodeX (minimalista, dark mode elegante, rápida e autônoma).
"""

from __future__ import annotations

import sys
import json
from pathlib import Path
import webview
import threading
import functools
import time
from concurrent.futures import ThreadPoolExecutor
import inspect

_api_lock = threading.RLock()

def serialized(method):
    @functools.wraps(method)
    def wrapped(*args, **kwargs):
        with _api_lock:
            return method(*args, **kwargs)
    wrapped.__signature__ = inspect.signature(method)
    return wrapped

# Garante path de importação local compatível com PyInstaller
if getattr(sys, 'frozen', False):
    exe_dir = Path(sys.executable).parent
    if (exe_dir / "ui" / "index.html").exists():
        BASE_DIR = exe_dir
    else:
        BASE_DIR = Path(sys._MEIPASS)
else:
    BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

from harness.config_manager import (
    MANUAL_PROVIDERS,
    MODEL_ID_RE,
    apply_manual_models,
    _BASE_MODELS,
    load_app_config,
    save_app_config,
    build_super_fallback_chain,
    AVAILABLE_MODELS,
    DEFAULT_SELECTED_MODELS,
    get_token_usage,
    reset_token_usage,
    discover_provider_models,
    smart_analyze_and_reorder_models,
    get_smart_analyze_progress,
)
from harness.codex_sync import (
    sync_native_codex,
    restart_proxy_service,
    stop_old_proxy,
    sync_and_restart_codex,
    restore_native_codex,
    sync_deepseek_harness
)
from harness.tester import test_alias

def _sync_all():
    """Sincroniza Codex e Harness; devolve (ok, mensagens de falha) sem engolir erros."""
    results = [sync_native_codex(), sync_deepseek_harness()]
    failures = [msg for ok, msg in results if not ok]
    return (not failures), " | ".join(failures)


class AppAPI:
    def __init__(self):
        pass

    def apply_all(self):
        return self.sync_codex()

    def get_state(self):
        """Retorna o estado consolidado das chaves, modelos selecionados e do super-fallback."""
        cfg = load_app_config()
        providers = cfg.get("providers", {})
        
        enabled_provs = [
            p for p, data in providers.items()
            if data.get("enabled") and (data.get("apiKey") or (p == "deepai" and data.get("deviceId")))
        ]
        super_chain = build_super_fallback_chain(enabled_provs, cfg)
        chain_names = [f"{t.get('prov_key', t['provider'])}/{t['name']}" for t in super_chain]
        
        _secret_keys = ('apiKey', 'token', 'refreshToken', 'sidecarPassword', 'deviceSecret', 'deviceIdentity', 'connectToken')
        return {
            "providers": {
                p: {
                    **{k: v for k, v in d.items() if k not in _secret_keys},
                    'hasKey': bool(d.get('apiKey') or (p == 'deepai' and d.get('deviceId'))),
                    'hasDevice': bool(d.get('deviceId')),
                    'hasToken': bool(d.get('apiKey')),
                }
                for p, d in providers.items()
            },
            "superFallbackEnabled": cfg.get("superFallbackEnabled", True),
            "multiAgentsEnabled": cfg.get("multiAgentsEnabled", True),
            "pcControlEnabled": cfg.get("pcControlEnabled", False),
            "catalog": AVAILABLE_MODELS,
            "activeTargetsCount": len(super_chain),
            "chainPreview": " -> ".join(chain_names) if chain_names else "Nenhum modelo ativo",
            "usage": get_token_usage(),
            "superChain": [
                {
                    "key": t.get("key", f"{t.get('prov_key', t['provider'])}::{t['model']}"),
                    "provider": t.get("prov_key", t["provider"]),
                    "model": t["model"],
                    "name": t["name"],
                    "ctx": t["ctx"],
                    "tier": t.get("tier", 1)
                }
                for t in super_chain
            ]
        }

    @serialized
    def reset_usage(self):
        """Zera as estatísticas de telemetria de tokens consumidos."""
        return {"success": True, "usage": reset_token_usage()}

    @serialized
    def toggle_multi_agents(self, is_enabled: bool):
        """Liga ou desliga o MCP de Multi-Agentes para DeepSeek Harness e Codex."""
        try:
            cfg = load_app_config()
            cfg["multiAgentsEnabled"] = bool(is_enabled)
            save_app_config(cfg)
            ok, msg = _sync_all()
            if not ok:
                return {"success": False, "message": "Configuracao salva, mas falhou: " + msg}
            status_text = "ativado no Harness e Codex" if is_enabled else "desativado"
            return {"success": True, "message": f"Multi-Agentes (MCP) {status_text}."}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @serialized
    def toggle_pc_control(self, is_enabled: bool):
        """Liga ou desliga o MCP de Controle do PC para DeepSeek Harness e Codex."""
        try:
            cfg = load_app_config()
            cfg["pcControlEnabled"] = bool(is_enabled)
            save_app_config(cfg)
            ok, msg = _sync_all()
            if not ok:
                return {"success": False, "message": "Configuracao salva, mas falhou: " + msg}
            status_text = "ativado no Harness e Codex" if is_enabled else "desativado"
            return {"success": True, "message": f"Controle do PC (MCP) {status_text}."}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @serialized
    def set_super_fallback_order(self, order: list[str]):
        """Salva a ordem personalizada de prioridade de modelos no Super Fallback."""
        try:
            if not isinstance(order, list):
                raise ValueError("Lista de ordenacao invalida")
            cfg = load_app_config()
            cfg["superFallbackOrder"] = order
            save_app_config(cfg)
            ok, msg = _sync_all()
            if not ok:
                return {"success": False, "message": "Configuracao salva. " + msg}
            return {"success": True, "message": "Ordem de prioridade do Super Fallback atualizada."}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @serialized
    def toggle_provider(self, provider: str, is_enabled: bool):
        """Liga ou desliga um provedor diretamente pelo switch da tela principal."""
        if provider not in AVAILABLE_MODELS:
            return {"success": False, "message": "Provedor invalido"}
        try:
            cfg = load_app_config()
            providers = cfg.setdefault("providers", {})
            p_data = providers.setdefault(provider, {})
            p_data["enabled"] = bool(is_enabled)
            save_app_config(cfg)
            ok, msg = _sync_all()
            if not ok:
                return {"success": False, "message": "Configuracao salva. " + msg}
            return {"success": True, "message": f"Provedor {provider} {'ativado' if is_enabled else 'desativado'}."}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @serialized
    def toggle_super_fallback(self, is_enabled: bool):
        """Liga ou desliga o Super Fallback pelo switch da tela principal."""
        try:
            cfg = load_app_config()
            cfg["superFallbackEnabled"] = bool(is_enabled)
            save_app_config(cfg)
            ok, msg = _sync_all()
            if not ok:
                return {"success": False, "message": "Configuracao salva. " + msg}
            return {"success": True, "message": f"Super Fallback {'ativado' if is_enabled else 'desativado'}."}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @serialized
    def save_key(self, provider: str, api_key: str):
        try:
            if provider not in AVAILABLE_MODELS:
                raise ValueError("Provedor invalido")
            cleaned_key = api_key.strip()
            cfg = load_app_config()
            providers = cfg.setdefault("providers", {})
            if provider not in providers:
                providers[provider] = {"enabled": True, "apiKey": "", "selectedModels": DEFAULT_SELECTED_MODELS.get(provider, [])}

            providers[provider]["apiKey"] = cleaned_key
            providers[provider]["enabled"] = bool(cleaned_key)
            save_app_config(cfg)
            
            # Sincroniza nativamente com o Codex Desktop e DeepSeek Harness
            ok, msg = _sync_all()
            if not ok:
                return {"success": False, "message": "Configuracao salva. " + msg}
            return {"success": True, "message": "Chave atualizada e sincronizada com sucesso!"}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @serialized
    def toggle_model(self, provider: str, model_id: str, is_selected: bool):
        """Ativa ou desativa um modelo específico no fallback daquele provedor."""
        if provider not in AVAILABLE_MODELS:
            return {"success": False, "message": "Provedor invalido"}
        try:
            if model_id not in {m["id"] for m in AVAILABLE_MODELS[provider]}:
                raise ValueError("Modelo invalido")
            cfg = load_app_config()
            providers = cfg.setdefault("providers", {})
            p_data = providers.setdefault(provider, {})
            current_selected = p_data.get("selectedModels", list(DEFAULT_SELECTED_MODELS.get(provider, [])))
            
            if is_selected and model_id not in current_selected:
                current_selected.append(model_id)
            elif not is_selected and model_id in current_selected:
                current_selected.remove(model_id)

            p_data["selectedModels"] = current_selected
            save_app_config(cfg)
            
            # Sincroniza nativamente no Codex e no DeepSeek Harness
            ok, msg = _sync_all()
            if not ok:
                return {"success": False, "message": "Configuracao salva. " + msg}
            return {"success": True, "message": "Seleção de modelo atualizada."}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @serialized
    def start_hermes_device_login(self):
        """Inicia o fluxo oficial de login via Device Code no portal da Nous Research."""
        try:
            from harness import hermes_auth
            res = hermes_auth.request_nous_device_code()
            if res.get("success") and res.get("verification_uri_complete"):
                hermes_auth.open_verification_page(res["verification_uri_complete"])
            return res
        except Exception as e:
            return {"success": False, "message": str(e)}

    @serialized
    def poll_hermes_device_login(self, device_code: str):
        """Verifica se o usuário já aprovou o código no portal da Nous."""
        try:
            from harness import hermes_auth
            poll = hermes_auth.poll_nous_device_token(device_code)
            if poll.get("status") == "completed":
                access_token = poll["access_token"]
                refresh_token = poll.get("refresh_token", "")
                
                cfg = load_app_config()
                p_hermes = cfg.setdefault("providers", {}).setdefault("hermes", {})
                p_hermes["enabled"] = True
                p_hermes["apiKey"] = access_token
                if refresh_token:
                    p_hermes["refreshToken"] = refresh_token
                p_hermes["authType"] = "Nous Portal Device OAuth"
                if "selectedModels" not in p_hermes:
                    p_hermes["selectedModels"] = DEFAULT_SELECTED_MODELS["hermes"]
                
                save_app_config(cfg)
                ok, msg = _sync_all()
                if not ok:
                    return {"status": "error", "message": "Autenticado, mas erro ao sincronizar: " + msg}
                return {"status": "completed", "message": "Autenticado com sucesso no Nous Portal!"}
            return poll
        except Exception as e:
            return {"status": "error", "message": str(e)}

    @serialized
    def detect_opencode(self):
        """Detecta automaticamente as credenciais salvas no banco SQLite do OpenCode."""
        try:
            from harness import opencode_auth
            cred = opencode_auth.detect_local_opencode_credential()
            if not cred:
                return {"success": False, "message": "Nenhuma credencial do OpenCode detectada em ~/.local/share/opencode."}

            cfg = load_app_config()
            p_opencode = cfg.setdefault("providers", {}).setdefault("opencode", {})
            p_opencode["enabled"] = True
            p_opencode["apiKey"] = cred["token"]
            if cred.get("refresh"):
                p_opencode["refreshToken"] = cred["refresh"]
            if cred.get("orgId"):
                p_opencode["orgId"] = cred["orgId"]
            p_opencode["email"] = cred.get("email", "")
            p_opencode["authType"] = "OpenCode Native OAuth"
            if "selectedModels" not in p_opencode or not p_opencode["selectedModels"]:
                p_opencode["selectedModels"] = DEFAULT_SELECTED_MODELS["opencode"]
            save_app_config(cfg)
            ok, msg = _sync_all()
            if not ok:
                return {"success": False, "message": "Configuracao salva. " + msg}
            return {"success": True, "message": f"Conectado com OpenCode ({cred.get('email', 'Personal')})!"}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @serialized
    def start_opencode_device_login(self):
        """Inicia o fluxo OAuth via navegador oficial do OpenCode Console."""
        try:
            from harness import opencode_auth
            res = opencode_auth.start_opencode_device_login()
            if res.get("success") and res.get("verification_uri_complete"):
                import webbrowser
                webbrowser.open(res["verification_uri_complete"])
            return res
        except Exception as e:
            return {"success": False, "message": str(e)}

    @serialized
    def poll_opencode_device_login(self, device_code: str):
        """Verifica se o usuário já aprovou a conexão no OpenCode Console."""
        try:
            from harness import opencode_auth
            poll = opencode_auth.poll_opencode_device_login(device_code)
            if poll.get("status") == "completed":
                ok, msg = _sync_all()
                if not ok:
                    return {"status": "error", "message": "Autenticado, mas erro ao sincronizar: " + msg}
                email_text = f" ({poll.get('email')})" if poll.get("email") else ""
                return {"status": "completed", "message": f"Autenticado com sucesso no OpenCode Console{email_text}!"}
            return poll
        except Exception as e:
            return {"status": "error", "message": str(e)}

    @serialized
    def refresh_opencode_models(self):
        """Puxa a lista dinâmica atualizada de modelos gratuitos diretamente da API do OpenCode."""
        try:
            from harness import opencode_auth
            models = opencode_auth.fetch_live_free_models()
            AVAILABLE_MODELS["opencode"] = models
            ok, msg = _sync_all()
            if not ok:
                return {"success": False, "message": "Configuracao salva. " + msg}
            return {"success": True, "count": len(models), "models": models}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @serialized
    def start_deepai_device_login(self):
        """Inicia o enrolamento do dispositivo e login OAuth no DeepAI Code."""
        try:
            from harness import deepai_auth
            res = deepai_auth.start_deepai_device_login()
            if res.get("success") and res.get("verification_uri_complete"):
                import webbrowser
                webbrowser.open(res["verification_uri_complete"])
            return res
        except Exception as e:
            return {"success": False, "message": str(e)}

    @serialized
    def poll_deepai_device_login(self, enrollment_id: str):
        """Verifica se o usuário já concluiu o login OAuth PKCE no navegador."""
        try:
            from harness import deepai_auth
            poll = deepai_auth.poll_deepai_device_login(enrollment_id)
            if poll.get("status") == "completed":
                cfg = load_app_config()
                p_deepai = cfg.setdefault("providers", {}).setdefault("deepai", {})
                p_deepai["enabled"] = True
                p_deepai["apiKey"] = poll["api_key"]
                if poll.get("connect_token"):
                    p_deepai["connectToken"] = poll["connect_token"]
                if poll.get("username"):
                    p_deepai["username"] = poll["username"]
                if poll.get("account_id"):
                    p_deepai["accountId"] = poll["account_id"]
                p_deepai["isPro"] = bool(poll.get("is_pro"))
                p_deepai["authType"] = "DeepAI Code OAuth PKCE"
                if not p_deepai.get("selectedModels"):
                    p_deepai["selectedModels"] = DEFAULT_SELECTED_MODELS["deepai"]
                save_app_config(cfg)
                try:
                    discover_provider_models("deepai", cfg)
                except Exception:
                    pass
                ok, msg = _sync_all()
                if not ok:
                    return {"status": "error", "message": "Autenticado, mas erro ao sincronizar: " + msg}
                user_label = f" ({poll['username']})" if poll.get("username") else ""
                return {
                    "status": "completed",
                    "username": poll.get("username", ""),
                    "has_token": bool(p_deepai.get("apiKey")),
                    "message": f"Conectado ao DeepAI Code{user_label}!",
                }
            return poll
        except Exception as e:
            return {"status": "error", "message": str(e)}

    @serialized
    def cancel_deepai_device_login(self, enrollment_id: str = ""):
        """Cancela o fluxo de login PKCE e fecha o servidor de callback local."""
        try:
            from harness import deepai_auth
            deepai_auth.cancel_deepai_device_login(enrollment_id or None)
            return {"success": True}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @serialized
    def detect_deepai(self):
        """Detecta identidade e/ou token dc_... local do DeepAI Code Desktop."""
        try:
            from harness import deepai_auth
            cred = deepai_auth.detect_local_deepai_credential()
            if not cred:
                return {"success": False, "message": "Nenhuma credencial local encontrada em %APPDATA%\\deepai-code-v2."}
            cfg = load_app_config()
            p_deepai = cfg.setdefault("providers", {}).setdefault("deepai", {})
            if cred.get("identity"):
                p_deepai["deviceIdentity"] = json.dumps(cred["identity"])
            if cred.get("device_id"):
                p_deepai["deviceId"] = cred["device_id"]
            if cred.get("access_token"):
                p_deepai["apiKey"] = cred["access_token"]
            if p_deepai.get("apiKey") or p_deepai.get("deviceId"):
                p_deepai["enabled"] = True
            p_deepai["authType"] = "DeepAI Desktop Local"
            if not p_deepai.get("selectedModels"):
                p_deepai["selectedModels"] = DEFAULT_SELECTED_MODELS["deepai"]
            save_app_config(cfg)
            ok, msg = _sync_all()
            if not ok:
                return {"success": False, "message": "Configuracao salva. " + msg}
            return {"success": True, "message": "Credenciais locais do DeepAI Code importadas!"}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @serialized
    def refresh_deepai_providers(self):
        """Consulta /deepai_code/connect/providers/ usando as credenciais DeepAI salvas."""
        try:
            from harness import deepai_auth
            cfg = load_app_config()
            p_deepai = cfg.get("providers", {}).get("deepai", {})
            data = deepai_auth.fetch_live_providers(p_deepai)
            return {"success": True, "data": data}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @serialized
    def refresh_deepai_models(self):
        """Puxa a lista dinâmica atualizada de modelos diretamente da API do DeepAI Code."""
        try:
            from harness import deepai_auth
            cfg = load_app_config()
            api_key = str(cfg.get("providers", {}).get("deepai", {}).get("apiKey") or "").strip()
            models = deepai_auth.fetch_live_free_models(api_key=api_key)
            if not models:
                return {"success": False, "message": "Conecte sua conta DeepAI Code primeiro."}
            AVAILABLE_MODELS["deepai"] = models
            ok, msg = _sync_all()
            if not ok:
                return {"success": False, "message": "Modelos atualizados. " + msg}
            return {"success": True, "count": len(models), "models": models}
        except Exception as e:
            return {"success": False, "message": str(e)}

    def open_browser_url(self, url: str):
        try:
            from harness import hermes_auth
            return {"success": hermes_auth.open_verification_page(url)}
        except Exception as e:
            return {"success": False, "message": str(e)}

    def test_single_model(self, provider: str, model_id: str):
        """Testa um modelo individual para checklist visual no modal com roteamento correto."""
        try:
            target_slug = f"{provider}::{model_id}"
            res = test_alias(target_slug, test_prompt="Responda 'OK' em 1 palavra.")
            return res
        except Exception as e:
            return {"success": False, "alias": model_id, "error": str(e)}

    def test_alias(self, alias: str):
        try:
            res = test_alias(alias, test_prompt="Responda apenas 'OK' em 1 palavra.")
            if res.get("success"):
                reply = res.get("reply", "OK")
                return {"success": True, "reply": reply}
            else:
                return {"success": False, "reply": res.get("error", "Erro desconhecido")}
        except Exception as e:
            return {"success": False, "reply": str(e)}

    @serialized
    def sync_codex(self):
        """Sincroniza com o Codex e recarrega seus modelos."""
        try:
            ok, msg = sync_and_restart_codex()
            return {"success": ok, "message": msg}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @serialized
    def restore_codex(self):
        """Restaura o Codex ao seu estado original nativo."""
        try:
            ok, msg = restore_native_codex()
            return {"success": ok, "message": msg}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @serialized
    def sync_deepseek_harness(self):
        """Injeta a orquestração multi-agente e sincroniza modelos 1M no DeepSeek Harness."""
        try:
            ok, msg = sync_deepseek_harness()
            return {"success": ok, "message": msg}
        except Exception as e:
            return {"success": False, "message": str(e)}

    def run_benchmark(self):
        """Executa um benchmark de latência nos modelos ativos da cascata, em paralelo e sem travar a API."""
        try:
            from harness.codex_sync import restart_proxy_service
            ok, message = restart_proxy_service()
            if not ok:
                return {"success": False, "message": message}
            cfg = load_app_config()
            providers = cfg.get("providers", {})
            enabled_provs = [p for p, data in providers.items() if data.get("enabled") and data.get("apiKey")]
            super_chain = build_super_fallback_chain(enabled_provs, cfg)
            targets = super_chain[:8] if super_chain else []
            if not targets:
                return {"success": False, "message": "Nenhum modelo ativo na cascata para testar."}

            def probe(t):
                prov = t.get("prov_key", t.get("provider", "nvidia"))
                m_id = t["model"]
                res = test_alias(f"{prov}::{m_id}", test_prompt="Diga 'OK' em 1 palavra.", max_tokens=16, timeout=45, ensure_proxy=False)
                return {
                    "key": f"{prov}:{m_id}",
                    "provider": prov,
                    "model": m_id,
                    "name": t.get("name", m_id),
                    "success": bool(res.get("success")),
                    "latency": float(res.get("latency", 0.0)),
                    "error": res.get("error", "")
                }

            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(probe, targets))
            return {"success": True, "results": results}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @serialized
    def add_manual_model(self, provider: str, model_id: str, name: str = ""):
        """Adiciona um modelo digitado pelo usuário no NVIDIA NIM ou no OpenRouter, já selecionado."""
        try:
            if provider not in MANUAL_PROVIDERS:
                return {"success": False, "message": "Este provedor não aceita modelos manuais."}
            mid = (model_id or "").strip()
            if not MODEL_ID_RE.match(mid):
                return {"success": False, "message": "ID inválido. Use o ID exato do provedor, por exemplo meta/llama-3.1-405b-instruct."}
            cfg = load_app_config()
            p_data = cfg.setdefault("providers", {}).setdefault(provider, {})
            custom = p_data.setdefault("customModels", [])
            known = {m["id"] for m in _BASE_MODELS[provider]} | {m["id"] for m in custom}
            if mid in known:
                return {"success": False, "message": "Esse modelo já está na lista."}
            custom.append({"id": mid, "name": (name or "").strip()[:80] or mid, "ctx": 131072, "max_out": 32768, "tier": 3})
            selected = p_data.setdefault("selectedModels", list(DEFAULT_SELECTED_MODELS.get(provider, [])))
            if mid not in selected:
                selected.append(mid)
            save_app_config(cfg)
            apply_manual_models(cfg)
            ok, msg = _sync_all()
            if not ok:
                return {"success": False, "message": "Modelo adicionado, mas falhou ao sincronizar: " + msg}
            return {"success": True, "message": f"Modelo {mid} adicionado e selecionado."}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @serialized
    def remove_manual_model(self, provider: str, model_id: str):
        """Remove um modelo adicionado manualmente e tira ele da cascata."""
        try:
            if provider not in MANUAL_PROVIDERS:
                return {"success": False, "message": "Este provedor não aceita modelos manuais."}
            cfg = load_app_config()
            p_data = cfg.setdefault("providers", {}).setdefault(provider, {})
            p_data["customModels"] = [m for m in p_data.get("customModels", []) if m.get("id") != model_id]
            p_data["selectedModels"] = [m for m in p_data.get("selectedModels", []) if m != model_id]
            save_app_config(cfg)
            apply_manual_models(cfg)
            ok, msg = _sync_all()
            if not ok:
                return {"success": False, "message": "Modelo removido, mas falhou ao sincronizar: " + msg}
            return {"success": True, "message": f"Modelo {model_id} removido."}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @serialized
    def discover_models(self, provider: str | None = None):
        """Consulta os provedores e detecta novos modelos disponiveis automaticamente."""
        try:
            return discover_provider_models(provider=provider)
        except Exception as e:
            return {"success": False, "totalAdded": 0, "added": {}, "errors": {}, "message": str(e)}

    def get_smart_analyze_status(self):
        """Retorna o progresso atual da auto-análise de modelos."""
        return get_smart_analyze_progress()

    @serialized
    def smart_analyze_models(self):
        """Usa NVIDIA NIM / Super Fallback para filtrar modelos fracos e reordenar por inteligência."""
        try:
            res = smart_analyze_and_reorder_models()
            if res.get("success"):
                ok, msg = _sync_all()
                if not ok:
                    res["syncWarning"] = msg
            return res
        except Exception as e:
            return {"success": False, "message": str(e)}

    def restart_proxy(self):
        try:
            ok, msg = restart_proxy_service()
            return {"success": ok, "message": msg}
        except Exception as e:
            return {"success": False, "message": str(e)}


def _refresh_free_models_once():
    """Atualiza a lista de modelos de todos os provedores; falha mantém o catálogo atual."""
    discover_provider_models()


def _refresh_free_models_loop(interval_seconds: int = 6 * 3600):
    """Roda ao abrir o app e depois periodicamente, em segundo plano, sem bloquear a interface."""
    while True:
        try:
            _refresh_free_models_once()
        except Exception:
            pass
        time.sleep(interval_seconds)


def main():
    lock_file = None
    try:
        # One UI owns configuration updates; the proxy has a separate lifetime.
        import msvcrt
        lock_path = Path.home() / '.free-codex-fallback' / 'ui.lock'
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_file = lock_path.open('a+b')
        if lock_file.tell() == 0:
            lock_file.write(b'0')
            lock_file.flush()
        lock_file.seek(0)
        try:
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            try:
                import ctypes
                user32 = ctypes.windll.user32
                hwnd = user32.FindWindowW(None, "Harness Workbench") or user32.FindWindowW(None, "Open Harness Workbench — Zero-token failover with 100% free models") or user32.FindWindowW(None, "Codex Free Workbench — Zero-token failover with 100% free models") or user32.FindWindowW(None, "Free Codex Fallback")
                if hwnd:
                    user32.ShowWindow(hwnd, 9)
                    user32.SetForegroundWindow(hwnd)
            except Exception:
                pass
            return
        # Inicia o proxy nativo embutido e sincroniza Codex + DeepSeek Harness no boot
        ok, msg = restart_proxy_service()
        if not ok:
            raise RuntimeError(msg)
        threading.Thread(target=_sync_all, daemon=True).start()

        api = AppAPI()
        threading.Thread(target=_refresh_free_models_loop, daemon=True).start()
        html_path = BASE_DIR / "ui" / "index.html"
        
        # Inicia a janela PyWebView com dimensões horizontais tipo Developer Dashboard
        webview.create_window(
            title="Harness Workbench",
            url=str(html_path.resolve()),
            js_api=api,
            width=1320,
            height=720,
            resizable=True,
            min_size=(1080, 580),
            background_color='#161616'
        )
        
        try:
            webview.start(gui='edgechromium', debug=False)
        except Exception:
            webview.start(debug=False)
    except Exception as e:
        log_file = Path.home() / ".free-codex-fallback" / "error.log"
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_file.write_text(f"Erro ao iniciar GUI: {e}\n", encoding="utf-8")
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, f'{e}\n\nDetalhes: {log_file}', 'Free Codex Fallback', 0x10)
    finally:
        # O proxy tem ciclo de vida independente para manter Codex e DSH conectados apos fechar a UI.
        if lock_file is not None:
            lock_file.close()

if __name__ == "__main__":
    if '--start-proxy' in sys.argv:
        ok, message = restart_proxy_service()
        # Maintenance entrypoint to verify that the proxy outlives its launcher.
        diagnostic = Path.home() / '.free-codex-fallback' / 'proxy-launch-check.json'
        diagnostic.write_text(json.dumps({'success': ok, 'message': message}), encoding='utf-8')
        raise SystemExit(0 if ok else 1)
    elif '--proxy' in sys.argv:
        from harness import proxy_server
        if not proxy_server.start_embedded_proxy():
            raise SystemExit(1)
        if proxy_server._server_thread:
            proxy_server._server_thread.join()
    elif '--mcp' in sys.argv:
        import mcp_multiagent
        mcp_multiagent.main()
    elif '--mcp-pc' in sys.argv:
        import mcp_pc_control
        mcp_pc_control.main()
    else:
        main()

