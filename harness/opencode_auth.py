"""
Free Codex Fallback — OpenCode Integration & Web OAuth Flow
Autenticação oficial via Web OAuth (RFC 8628 Device Flow) no OpenCode Console,
detecção de credenciais locais no banco SQLite (~/.local/share/opencode/opencode.db)
e busca dinâmica de modelos gratuitos via API Zen.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
import uuid
import urllib.request
import urllib.error
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

OPENCODE_CONSOLE_BASE = "https://opencode.ai/console"
OPENCODE_CLIENT_ID = "opencode-cli"
OPENCODE_MODELS_URL = "https://opencode.ai/zen/v1/models"
OPENCODE_DB_PATH = Path.home() / ".local" / "share" / "opencode" / "opencode.db"

OPENCODE_USER_AGENT = "opencode/latest/2.1.4/cli"
OPENCODE_DEFAULT_SESSION_ID = f"ses_{uuid.uuid4().hex[:26]}"
OPENCODE_DEFAULT_PROJECT_ID = f"{uuid.uuid4().hex}{uuid.uuid4().hex[:8]}"
OPENCODE_REQUIRED_TOOLS = [
    "edit", "glob", "grep", "question", "read", "shell",
    "skill", "subagent", "webfetch", "websearch", "write", "execute"
]

# Headers oficiais do OpenCode v2.0.32 para contornar o FreeTierError
CLIENT_HEADERS = {
    "User-Agent": OPENCODE_USER_AGENT,
    "x-opencode-client": "cli",
    "x-opencode-project": OPENCODE_DEFAULT_PROJECT_ID,
    "x-opencode-session": OPENCODE_DEFAULT_SESSION_ID,
    "x-opencode-session-id": OPENCODE_DEFAULT_SESSION_ID,
    "x-session-affinity": OPENCODE_DEFAULT_SESSION_ID,
    "x-session-id": OPENCODE_DEFAULT_SESSION_ID,
}


def build_opencode_headers(api_key: str, org_id: str = "") -> Dict[str, str]:
    """Constrói os headers exatos do OpenCode CLI v2.0.32 para a API de inferência."""
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key or 'public'}",
        **CLIENT_HEADERS,
    }
    if org_id:
        headers["x-opencode-org-id"] = org_id
    return headers


def prepare_opencode_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    A API gratuita do OpenCode exige stream=True e a presença das 12 tools nativas
    do harness do OpenCode para não rejeitar a requisição com HTTP 403 FreeTierError.
    """
    out = dict(payload)
    out["stream"] = True
    existing_tools = list(out.get("tools") or [])
    existing_names = {
        t.get("function", {}).get("name")
        for t in existing_tools
        if isinstance(t, dict) and isinstance(t.get("function"), dict)
    }
    for t_name in OPENCODE_REQUIRED_TOOLS:
        if t_name not in existing_names:
            existing_tools.append({
                "type": "function",
                "function": {
                    "name": t_name,
                    "description": "Internal harness stub. Do not call.",
                    "parameters": {"type": "object", "properties": {}}
                }
            })
    out["tools"] = existing_tools
    return out

def start_opencode_device_login() -> Dict[str, Any]:
    """
    Inicia o fluxo OAuth RFC 8628 Device Authorization oficial do OpenCode Console.
    Retorna o user_code (para exibição) e a URL completa para aprovação no navegador.
    """
    url = f"{OPENCODE_CONSOLE_BASE}/auth/device/code"
    data = json.dumps({
        "client_id": OPENCODE_CLIENT_ID,
        "supports_org_scope": True
    }).encode("utf-8")
    
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "opencode/2.1.4"
        }
    )
    
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            res = json.load(resp)
            user_code = res.get("user_code", "")
            device_code = res.get("device_code", "")
            verify_url = f"{OPENCODE_CONSOLE_BASE}/device?user_code={user_code}&client_id={OPENCODE_CLIENT_ID}"
            return {
                "success": True,
                "device_code": device_code,
                "user_code": user_code,
                "verification_uri_complete": verify_url,
                "interval": res.get("interval", 5),
                "expires_in": res.get("expires_in", 600)
            }
    except Exception as e:
        logger.error(f"Erro ao iniciar Device Flow do OpenCode: {e}")
        return {"success": False, "message": str(e)}


def poll_opencode_device_login(device_code: str) -> Dict[str, Any]:
    """
    Consulta o endpoint de token do OpenCode Console até o usuário aprovar no navegador.
    Ao aprovar, salva as credenciais e obtém dados de usuário e organização.
    """
    url = f"{OPENCODE_CONSOLE_BASE}/auth/device/token"
    data = json.dumps({
        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        "device_code": device_code,
        "client_id": OPENCODE_CLIENT_ID
    }).encode("utf-8")
    
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "opencode/2.1.4"
        }
    )
    
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            tokens = json.load(resp)
            access_token = tokens.get("access_token")
            refresh_token = tokens.get("refresh_token", "")
            org_id = tokens.get("org_id", "")

            email = ""
            org_name = "Personal"

            # Busca perfil do usuário
            try:
                user_req = urllib.request.Request(
                    f"{OPENCODE_CONSOLE_BASE}/api/user",
                    headers={"Authorization": f"Bearer {access_token}", "User-Agent": "opencode/2.0.32"}
                )
                with urllib.request.urlopen(user_req, timeout=10) as u_resp:
                    user_info = json.load(u_resp)
                    email = user_info.get("email", "")
            except Exception:
                pass

            # Busca organizações
            try:
                orgs_req = urllib.request.Request(
                    f"{OPENCODE_CONSOLE_BASE}/api/orgs",
                    headers={"Authorization": f"Bearer {access_token}", "User-Agent": "opencode/2.0.32"}
                )
                with urllib.request.urlopen(orgs_req, timeout=10) as o_resp:
                    orgs = json.load(o_resp)
                    if isinstance(orgs, list) and orgs:
                        matched = next((o for o in orgs if o.get("id") == org_id), orgs[0])
                        org_name = matched.get("name", "Personal")
                        if not org_id:
                            org_id = matched.get("id", "")
            except Exception:
                pass

            # Salva na configuração global do Workbench
            from harness.config_manager import load_app_config, save_app_config, DEFAULT_SELECTED_MODELS
            cfg = load_app_config()
            p_oc = cfg.setdefault("providers", {}).setdefault("opencode", {})
            p_oc["enabled"] = True
            p_oc["apiKey"] = access_token
            p_oc["refreshToken"] = refresh_token
            p_oc["orgId"] = org_id
            p_oc["email"] = email
            p_oc["orgName"] = org_name
            p_oc["authType"] = "OpenCode Web OAuth"
            if "selectedModels" not in p_oc or not p_oc["selectedModels"]:
                p_oc["selectedModels"] = DEFAULT_SELECTED_MODELS.get("opencode", [])
            save_app_config(cfg)

            # Atualiza banco SQLite local do OpenCode se existir
            update_local_opencode_db(access_token, refresh_token, email, org_id, org_name)

            return {
                "status": "completed",
                "email": email,
                "orgName": org_name,
                "access_token": access_token
            }
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8")
        if "authorization_pending" in body:
            return {"status": "pending"}
        return {"status": "error", "message": f"Erro OAuth ({e.code}): {body}"}
    except Exception as e:
        return {"status": "error", "message": str(e)}


def refresh_opencode_token(refresh_token: str) -> Optional[Dict[str, str]]:
    """Renova o token de acesso usando o refresh_token no OpenCode Console (/auth/device/token)."""
    if not refresh_token:
        return None
    url = f"{OPENCODE_CONSOLE_BASE}/auth/device/token"
    data = json.dumps({
        "client_id": OPENCODE_CLIENT_ID,
        "grant_type": "refresh_token",
        "refresh_token": refresh_token
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "User-Agent": OPENCODE_USER_AGENT
        }
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            tokens = json.load(resp)
            access_token = tokens.get("access_token")
            new_refresh = tokens.get("refresh_token") or refresh_token
            if access_token:
                return {
                    "access_token": access_token,
                    "refresh_token": new_refresh
                }
    except Exception as e:
        logger.warning(f"Erro ao renovar token OpenCode: {e}")
    return None


def ensure_valid_opencode_token(app_cfg: dict) -> str:
    """Verifica se o token do OpenCode está prestes a expirar e renova automaticamente."""
    opencode_data = app_cfg.get("providers", {}).get("opencode", {})
    token = opencode_data.get("apiKey", "")
    refresh_token = opencode_data.get("refreshToken", "")
    if not refresh_token:
        return token

    needs_refresh = False
    try:
        parts = token.split(".")
        if len(parts) >= 2:
            import base64, time
            payload_b64 = parts[1] + "=" * ((4 - len(parts[1]) % 4) % 4)
            claims = json.loads(base64.urlsafe_b64decode(payload_b64))
            exp = claims.get("exp", 0)
            if exp and time.time() > (exp - 120):
                needs_refresh = True
    except Exception:
        pass

    if needs_refresh:
        new_tokens = refresh_opencode_token(refresh_token)
        if new_tokens and new_tokens.get("access_token"):
            opencode_data["apiKey"] = new_tokens["access_token"]
            if new_tokens.get("refresh_token"):
                opencode_data["refreshToken"] = new_tokens["refresh_token"]
            from harness.config_manager import save_app_config
            save_app_config(app_cfg)
            update_local_opencode_db(
                new_tokens["access_token"],
                new_tokens.get("refresh_token", ""),
                opencode_data.get("email", ""),
                opencode_data.get("orgId", ""),
                opencode_data.get("orgName", "Personal")
            )
            return new_tokens["access_token"]
    return token


def update_local_opencode_db(access: str, refresh: str, email: str, org_id: str, org_name: str) -> None:
    """Atualiza o banco SQLite local do OpenCode com o novo token válido."""
    if not OPENCODE_DB_PATH.exists():
        return
    try:
        conn = sqlite3.connect(OPENCODE_DB_PATH, timeout=5)
        cur = conn.cursor()
        cur.execute("SELECT id, value FROM credential WHERE integration_id='opencode';")
        rows = cur.fetchall()
        for cid, val_str in rows:
            data = json.loads(val_str) if val_str else {}
            data["access"] = access
            if refresh:
                data["refresh"] = refresh
            meta = data.setdefault("metadata", {})
            if email:
                meta["email"] = email
            if org_id:
                meta["orgID"] = org_id
            if org_name:
                meta["orgName"] = org_name
            now_ms = int(time.time() * 1000)
            cur.execute("UPDATE credential SET value=?, time_updated=? WHERE id=?;", (json.dumps(data), now_ms, cid))
        conn.commit()
        conn.close()
    except Exception as e:
        logger.warning(f"Erro ao atualizar SQLite do OpenCode: {e}")


def detect_local_opencode_credential() -> Optional[Dict[str, Any]]:
    """
    Detecta automaticamente as credenciais salvas em ~/.local/share/opencode/opencode.db.
    """
    if not OPENCODE_DB_PATH.exists():
        return None

    try:
        conn = sqlite3.connect(f"file:{OPENCODE_DB_PATH}?mode=ro", uri=True, timeout=5)
        cur = conn.cursor()
        cur.execute("SELECT value FROM credential WHERE integration_id='opencode' AND active=1;")
        row = cur.fetchone()
        if not row:
            cur.execute("SELECT value FROM credential WHERE integration_id='opencode';")
            row = cur.fetchone()
        conn.close()

        if row and row[0]:
            data = json.loads(row[0])
            access_token = data.get("access")
            if access_token:
                meta = data.get("metadata", {})
                return {
                    "token": access_token,
                    "refresh": data.get("refresh", ""),
                    "email": meta.get("email", ""),
                    "orgId": meta.get("orgID", ""),
                    "orgName": meta.get("orgName", "Personal"),
                    "connected": True
                }
    except Exception as e:
        logger.warning(f"Nao foi possivel ler credenciais locais do OpenCode: {e}")

    return None


def fetch_live_free_models() -> List[Dict[str, Any]]:
    """
    Consulta o endpoint oficial da OpenCode Zen e retorna todos os modelos
    gratuitos ativos no momento com suas janelas de contexto reais.
    """
    from harness.config_manager import AVAILABLE_MODELS
    known = {m["id"]: m for m in AVAILABLE_MODELS.get("opencode", [])}
    req = urllib.request.Request(
        OPENCODE_MODELS_URL,
        headers={"User-Agent": "opencode/2.1.4", "Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            raw_models = data.get("data", [])
            free_models = []
            for m in raw_models:
                m_id = m.get("id", "")
                if "-free" in m_id or m_id == "big-pickle":
                    full_id = m_id if m_id.startswith("opencode/") else f"opencode/{m_id}"
                    if full_id in known:
                        free_models.append(dict(known[full_id]))
                    else:
                        clean_name = m_id.replace("-free", "").replace("-", " ").title()
                        free_models.append({
                            "id": full_id,
                            "name": f"{clean_name} Free (200k)",
                            "ctx": 200000,
                            "max_out": 32000,
                            "tier": 2
                        })
            if free_models:
                return free_models
    except Exception as e:
        logger.warning(f"Erro ao buscar modelos dinâmicos do OpenCode: {e}")

    return list(AVAILABLE_MODELS.get("opencode", []))

