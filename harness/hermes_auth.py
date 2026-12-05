"""
Free Codex Fallback — Hermes / Nous Research Device Code OAuth Flow
Implementa o fluxo nativo RFC 8628 (Device Authorization Grant) da Nous Portal.
Gera o código de verificação oficial e abre a página de autenticação no portal do Hermes.
"""

from __future__ import annotations

import json
import logging
import urllib.parse
import urllib.request
import urllib.error
import webbrowser
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

NOUS_PORTAL_URL = "https://portal.nousresearch.com"
NOUS_INFERENCE_URL = "https://inference-api.nousresearch.com/v1"
NOUS_CLIENT_ID = "hermes-cli"
NOUS_SCOPE = "inference:invoke"


def request_nous_device_code(portal_base_url: str = NOUS_PORTAL_URL) -> Dict[str, Any]:
    """
    Inicia o fluxo OAuth Device Code com o portal da Nous Research.
    Retorna o user_code, verification_uri_complete e device_code para polling.
    """
    endpoint = f"{portal_base_url.rstrip('/')}/api/oauth/device/code"
    data = urllib.parse.urlencode({
        "client_id": NOUS_CLIENT_ID,
        "scope": NOUS_SCOPE,
    }).encode("utf-8")

    req = urllib.request.Request(
        endpoint,
        data=data,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": "FreeCodexFallback/3.0",
        },
        method="POST"
    )

    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            return {
                "success": True,
                "device_code": payload.get("device_code"),
                "user_code": payload.get("user_code"),
                "verification_uri": payload.get("verification_uri"),
                "verification_uri_complete": payload.get("verification_uri_complete") or f"{payload.get('verification_uri')}?user_code={payload.get('user_code')}",
                "expires_in": payload.get("expires_in", 600),
                "interval": max(2, payload.get("interval", 5)),
            }
    except Exception as exc:
        logger.error(f"Erro ao solicitar device code da Nous: {exc}")
        return {
            "success": False,
            "error": str(exc),
            "message": "Nao foi possivel conectar ao portal da Nous Research. Verifique sua conexao."
        }


def poll_nous_device_token(device_code: str, portal_base_url: str = NOUS_PORTAL_URL) -> Dict[str, Any]:
    """
    Verifica se o usuário já aprovou o código no navegador.
    Retorna status: 'pending', 'completed' ou 'error'.
    """
    endpoint = f"{portal_base_url.rstrip('/')}/api/oauth/token"
    data = urllib.parse.urlencode({
        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        "client_id": NOUS_CLIENT_ID,
        "device_code": device_code,
    }).encode("utf-8")

    req = urllib.request.Request(
        endpoint,
        data=data,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": "FreeCodexFallback/3.0",
        },
        method="POST"
    )

    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            access_token = payload.get("access_token")
            if not access_token:
                return {"status": "error", "message": "Token de acesso ausente na resposta"}
            return {
                "status": "completed",
                "access_token": access_token,
                "refresh_token": payload.get("refresh_token"),
                "expires_in": payload.get("expires_in"),
            }
    except urllib.error.HTTPError as err:
        try:
            err_data = json.loads(err.read().decode("utf-8"))
            err_code = err_data.get("error", "")
            if err_code in ("authorization_pending", "slow_down"):
                return {"status": "pending"}
            if err_code == "expired_token":
                return {"status": "error", "message": "O codigo expirou. Inicie o login novamente."}
            return {
                "status": "error",
                "message": err_data.get("error_description") or f"Erro {err.code}: {err_code}"
            }
        except Exception:
            return {"status": "error", "message": f"Erro HTTP {err.code}"}
    except Exception as exc:
        return {"status": "error", "message": str(exc)}


def refresh_nous_access_token(refresh_token: str, portal_base_url: str = NOUS_PORTAL_URL) -> Optional[Dict[str, str]]:
    """
    Renova o token JWT de acesso utilizando o refresh_token da Nous.
    """
    if not refresh_token:
        return None

    endpoint = f"{portal_base_url.rstrip('/')}/api/oauth/token"
    data = urllib.parse.urlencode({
        "grant_type": "refresh_token",
        "client_id": NOUS_CLIENT_ID,
    }).encode("utf-8")

    req = urllib.request.Request(
        endpoint,
        data=data,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "x-nous-refresh-token": refresh_token,
            "User-Agent": "FreeCodexFallback/3.0",
        },
        method="POST"
    )

    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            access_token = payload.get("access_token")
            if access_token:
                return {
                    "access_token": access_token,
                    "refresh_token": payload.get("refresh_token") or refresh_token,
                }
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        logger.warning(f"Falha ao renovar token da Nous: HTTP {exc.code} {body[:140]}")
        if exc.code in (400, 401) and "invalid_grant" in body.lower():
            return {"error": "invalid_grant"}
    except Exception as exc:
        logger.warning(f"Falha ao renovar token da Nous: {exc}")
    return None


def open_verification_page(url: str) -> bool:
    """Abre a página de verificação oficial no navegador padrão do usuário."""
    try:
        return webbrowser.open(url)
    except Exception as exc:
        logger.error(f"Erro ao abrir navegador: {exc}")
        return False


_last_failed_refresh_time = 0.0

def ensure_valid_hermes_token(app_cfg: dict) -> str:
    """Verifica se o token da Nous está prestes a expirar e o renova automaticamente."""
    global _last_failed_refresh_time
    import time
    hermes_data = app_cfg.get("providers", {}).get("hermes", {})
    token = hermes_data.get("apiKey", "")
    refresh_token = hermes_data.get("refreshToken", "")
    if not refresh_token:
        return token

    # Shortcut: Se falhou recentemente (ex: HTTP 429), aguarda 60s antes de tentar novamente para não travar
    if time.time() - _last_failed_refresh_time < 60:
        return token

    needs_refresh = False
    try:
        parts = token.split(".")
        if len(parts) >= 2:
            import base64
            payload_b64 = parts[1] + "=" * ((4 - len(parts[1]) % 4) % 4)
            claims = json.loads(base64.urlsafe_b64decode(payload_b64))
            exp = claims.get("exp", 0)
            if exp and time.time() > (exp - 120):
                needs_refresh = True
    except Exception:
        pass

    if needs_refresh:
        new_tokens = refresh_nous_access_token(refresh_token)
        if new_tokens and new_tokens.get("access_token"):
            hermes_data["apiKey"] = new_tokens["access_token"]
            if new_tokens.get("refresh_token"):
                hermes_data["refreshToken"] = new_tokens["refresh_token"]
            from harness.config_manager import save_app_config
            save_app_config(app_cfg)
            return new_tokens["access_token"]
        elif new_tokens and new_tokens.get("error") == "invalid_grant":
            # Refresh token revogado: limpa para parar o loop de HTTP 400 e pedir re-autenticação na UI
            hermes_data["refreshToken"] = ""
            hermes_data["apiKey"] = ""
            from harness.config_manager import save_app_config
            save_app_config(app_cfg)
            return ""
        else:
            _last_failed_refresh_time = time.time()
    return token



def parse_free_models(payload: Dict[str, Any], known: Dict[str, Dict[str, Any]]) -> list[Dict[str, Any]]:
    """Filtra a lista da Nous mantendo só modelos gratuitos (sufixo ':free' e preço zero)."""
    free = []
    for m in payload.get("data", []):
        mid = m.get("id", "")
        if not mid.endswith(":free"):
            continue
        price = m.get("pricing") or {}
        try:
            zero = float(price.get("prompt", 1)) == 0 and float(price.get("completion", 1)) == 0
        except (TypeError, ValueError):
            zero = False
        if not zero:
            continue
        from harness.config_manager import infer_model_efforts
        efforts = infer_model_efforts(mid, m)
        if mid in known:
            entry = dict(known[mid])
            entry["efforts"] = efforts
            free.append(entry)
        else:
            top = m.get("top_provider") or {}
            free.append({
                "id": mid,
                "name": m.get("name", mid),
                "ctx": int(m.get("context_length") or 131072),
                "max_out": int(top.get("max_completion_tokens") or 32768),
                "tier": 2,
                "efforts": efforts,
            })
    return free


def fetch_live_free_models() -> list[Dict[str, Any]]:
    """Consulta a lista pública de modelos da Nous e devolve só os gratuitos (vazio em caso de falha)."""
    from harness.config_manager import AVAILABLE_MODELS
    known = {m["id"]: m for m in AVAILABLE_MODELS.get("hermes", [])}
    req = urllib.request.Request(
        f"{NOUS_INFERENCE_URL}/models",
        headers={"Accept": "application/json", "User-Agent": "free-codex-fallback"}
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        return parse_free_models(payload, known)
    except Exception as e:
        logger.warning(f"Erro ao buscar modelos gratuitos da Nous: {e}")
        return []
