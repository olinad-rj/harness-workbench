"""
DeepAI Code Desktop - Autenticação OAuth 2.0 + PKCE (S256) com callback local
Baseado em server.asar (deepAISignInUrl + exchangeDeepAICode) de deepai-code-desktop.
"""

from __future__ import annotations

import base64
import hashlib
import html
import http.server
import json
import logging
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_pem_private_key,
)

logger = logging.getLogger(__name__)

CONTROL_ORIGIN = "https://api.deepai.org"
CONTROL_PREFIX = "/deepai_code/connect/"
DESKTOP_AUTH_URL = f"{CONTROL_ORIGIN}/deepai_code/desktop_auth/"
EXCHANGE_URL_BASE = f"{CONTROL_ORIGIN}/deepai_code/desktop_auth/exchange/"

DEVICE_ID_RE = re.compile(r"^[0-9a-f-]{36}$")
TOKEN_RE = re.compile(r"^dc_[A-Za-z0-9_-]{43}$")
TOKEN_SEARCH_RE = re.compile(rb"dc_[A-Za-z0-9_-]{43}")

DEEPAI_FREE_MODELS = [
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
]

# Fluxos OAuth PKCE ativos indexados pelo state (64 hex chars)
_pending_auth_flows: Dict[str, Dict[str, Any]] = {}
_flows_lock = threading.Lock()


def create_device_identity() -> Dict[str, Any]:
    """Gera par de chaves Ed25519 (signing) + X25519 (exchange) no formato PEM PKCS8."""
    signing = Ed25519PrivateKey.generate()
    exchange = X25519PrivateKey.generate()
    return {
        "version": 1,
        "signing_private_key": signing.private_bytes(
            Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()
        ).decode("utf-8"),
        "exchange_private_key": exchange.private_bytes(
            Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()
        ).decode("utf-8"),
    }


def get_public_keys(identity: Dict[str, Any]) -> Dict[str, str]:
    """Exporta as chaves públicas em base64 padrão."""
    signing_priv = load_pem_private_key(identity["signing_private_key"].encode("utf-8"), password=None)
    exchange_priv = load_pem_private_key(identity["exchange_private_key"].encode("utf-8"), password=None)
    return {
        "signing_key": base64.b64encode(
            signing_priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        ).decode("ascii"),
        "exchange_key": base64.b64encode(
            exchange_priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        ).decode("ascii"),
    }


def request_proof(
    identity: Dict[str, Any],
    method: str,
    target: str,
    body: str = "",
    device_id: str = "",
    generation: int = 1,
) -> Dict[str, str]:
    """Gera cabeçalhos X-DeepAI-Device/Time/Nonce/Signature no formato deepai-code-control-v1."""
    signing_priv = load_pem_private_key(identity["signing_private_key"].encode("utf-8"), password=None)
    timestamp = str(int(time.time()))
    nonce = base64.urlsafe_b64encode(os.urandom(24)).rstrip(b"=").decode("ascii")
    body_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
    message = "\n".join([
        "deepai-code-control-v1",
        device_id,
        str(generation),
        method,
        target,
        timestamp,
        nonce,
        body_hash,
    ]).encode("utf-8")
    sig = base64.b64encode(signing_priv.sign(message)).decode("ascii")
    return {
        "X-DeepAI-Device": device_id,
        "X-DeepAI-Time": timestamp,
        "X-DeepAI-Nonce": nonce,
        "X-DeepAI-Signature": sig,
    }


def _post_json(url: str, payload: Dict[str, Any], headers: Optional[Dict[str, str]] = None, timeout: int = 30) -> Dict[str, Any]:
    req_headers = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=req_headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def exchange_deepai_code(code: str, verifier: str) -> Dict[str, Any]:
    """Troca o authorization code + code_verifier em /desktop_auth/exchange/v2/ (com fallback v1)."""
    payload: Dict[str, Any] = {"code": code}
    if verifier:
        payload["code_verifier"] = verifier

    try:
        data = _post_json(f"{EXCHANGE_URL_BASE}v2/", payload, timeout=45)
    except urllib.error.HTTPError as exc:
        if exc.code == 404 and verifier:
            data = _post_json(EXCHANGE_URL_BASE, payload, timeout=45)
        else:
            raise

    api_key = data.get("api_key")
    if not isinstance(api_key, str) or not api_key or "\r" in api_key or "\n" in api_key:
        raise RuntimeError("Resposta de login DeepAI inválida (api_key ausente).")

    connect_token = data.get("connect_token") or ""
    if connect_token and (not isinstance(connect_token, str) or not TOKEN_RE.match(connect_token)):
        connect_token = ""

    return {
        "api_key": api_key,
        "connect_token": connect_token,
        "connect_expires_at": data.get("connect_expires_at") or "",
        "account_id": str(data.get("account_id") or ""),
        "username": str(data.get("username") or ""),
        "is_pro": bool(data.get("is_pro") is True),
    }


def _cleanup_flow(state: str) -> None:
    with _flows_lock:
        flow = _pending_auth_flows.pop(state, None)
    if flow and flow.get("server"):
        try:
            flow["server"].shutdown()
            flow["server"].server_close()
        except Exception:
            pass


def _make_callback_handler(expected_state: str):
    class CallbackHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            params = urllib.parse.parse_qs(parsed.query)
            code = (params.get("code") or [""])[0]
            state = (params.get("state") or [""])[0]
            err = (params.get("error") or [""])[0]

            if err:
                with _flows_lock:
                    flow = _pending_auth_flows.get(expected_state)
                    if flow:
                        flow["status"] = "error"
                        flow["error"] = f"Autenticação cancelada ou recusada ({err})."
                self._send_html(400, f"<h2>Login DeepAI falhou</h2><p>{html.escape(err)}</p>")
                return

            if state != expected_state or not code:
                self._send_html(400, "<h2>Requisição inválida</h2><p>State ou code ausente.</p>")
                return

            with _flows_lock:
                flow = _pending_auth_flows.get(expected_state)
                verifier = flow.get("verifier", "") if flow else ""

            try:
                result = exchange_deepai_code(code, verifier)
                with _flows_lock:
                    flow = _pending_auth_flows.get(expected_state)
                    if flow:
                        flow["status"] = "completed"
                        flow["result"] = result
                self._send_html(
                    200,
                    "<h2>Login DeepAI Code concluído!</h2>"
                    "<p>Pode fechar esta aba e voltar ao Harness Workbench.</p>",
                )
            except Exception as exc:
                with _flows_lock:
                    flow = _pending_auth_flows.get(expected_state)
                    if flow:
                        flow["status"] = "error"
                        flow["error"] = str(exc)
                self._send_html(500, f"<h2>Erro ao finalizar login</h2><p>{html.escape(str(exc))}</p>")

        def _send_html(self, status: int, body_html: str) -> None:
            doc = (
                "<!doctype html><html><head><meta charset='utf-8'>"
                "<title>DeepAI Code Login</title></head>"
                "<body style='font-family:sans-serif;background:#111;color:#eee;padding:40px;text-align:center;'>"
                f"{body_html}</body></html>"
            ).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(doc)))
            self.end_headers()
            self.wfile.write(doc)

    return CallbackHandler


def start_deepai_device_login() -> Dict[str, Any]:
    """Inicia servidor de callback local + URL PKCE /deepai_code/desktop_auth/."""
    # Encerra fluxos antigos pendentes para não acumular portas abertas
    with _flows_lock:
        old_states = list(_pending_auth_flows.keys())
    for st in old_states:
        _cleanup_flow(st)

    state = secrets.token_hex(32)
    verifier = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode("ascii")
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).rstrip(b"=").decode("ascii")

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _make_callback_handler(state))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    query = urllib.parse.urlencode({
        "state": state,
        "port": str(port),
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    auth_url = f"{DESKTOP_AUTH_URL}?{query}"

    with _flows_lock:
        _pending_auth_flows[state] = {
            "state": state,
            "verifier": verifier,
            "port": port,
            "server": server,
            "status": "pending",
            "created_at": time.time(),
        }

    return {
        "success": True,
        "enrollment_id": state,
        "port": port,
        "verification_uri": auth_url,
        "verification_uri_complete": auth_url,
        "expires_in": 300,
        "interval": 2,
    }


def poll_deepai_device_login(enrollment_id: str) -> Dict[str, Any]:
    """Verifica o status do callback OAuth PKCE local."""
    with _flows_lock:
        flow = _pending_auth_flows.get(enrollment_id)
        if not flow:
            return {"status": "error", "message": "Fluxo de login expirado ou cancelado."}
        status = flow.get("status", "pending")
        created_at = flow.get("created_at", 0.0)
        result = flow.get("result")
        error = flow.get("error")

    if status == "pending":
        if time.time() - created_at > 300:
            _cleanup_flow(enrollment_id)
            return {"status": "error", "message": "Tempo esgotado aguardando login no navegador."}
        return {"status": "pending"}

    _cleanup_flow(enrollment_id)
    if status == "error":
        return {"status": "error", "message": error or "Falha na autenticação DeepAI."}
    if status == "completed" and isinstance(result, dict):
        return {"status": "completed", **result}
    return {"status": "error", "message": "Estado de login inválido."}


def cancel_deepai_device_login(enrollment_id: Optional[str] = None) -> None:
    """Cancela e fecha o servidor de callback local."""
    if enrollment_id:
        _cleanup_flow(enrollment_id)
        return
    with _flows_lock:
        states = list(_pending_auth_flows.keys())
    for st in states:
        _cleanup_flow(st)


def _deepai_state_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "deepai-code-v2"
    return Path.home() / "AppData" / "Roaming" / "deepai-code-v2"


def detect_local_deepai_credential() -> Optional[Dict[str, Any]]:
    """Tenta detectar identidade e/ou token dc_... na instalação local do DeepAI Code Desktop."""
    state_dir = _deepai_state_dir()
    if not state_dir.exists():
        return None

    result: Dict[str, Any] = {}
    ident_file = state_dir / "identity.json"
    if ident_file.exists():
        try:
            raw = json.loads(ident_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if raw.get("signing_private_key") and raw.get("exchange_private_key"):
                    result["identity"] = raw
                elif raw.get("signingPrivateKey") and raw.get("exchangePrivateKey"):
                    result["identity"] = {
                        "version": int(raw.get("version", 1)),
                        "signing_private_key": raw["signingPrivateKey"],
                        "exchange_private_key": raw["exchangePrivateKey"],
                    }
                if isinstance(raw.get("device_id") or raw.get("deviceId"), str):
                    result["device_id"] = raw.get("device_id") or raw.get("deviceId")
        except Exception:
            pass

    for secret_name in ("deepai-account-user-managed.bin", "deepai-account.bin"):
        secret_file = state_dir / "secrets" / secret_name
        if secret_file.exists():
            try:
                match = TOKEN_SEARCH_RE.search(secret_file.read_bytes())
                if match:
                    result["access_token"] = match.group(0).decode("ascii")
                    break
            except Exception:
                pass

    return result if result else None


def build_deepai_headers(
    method: str,
    target: str,
    body: str = "",
    deepai_cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """Monta cabeçalhos autenticados para chamadas ao serviço DeepAI."""
    cfg = deepai_cfg or {}
    headers = {
        "Content-Type": "application/json",
        "X-DeepAI-Protocol": "1",
    }
    token = str(cfg.get("connectToken") or cfg.get("apiKey") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    device_id = str(cfg.get("deviceId") or "").strip()
    ident_raw = cfg.get("deviceIdentity")
    if isinstance(ident_raw, str) and ident_raw.startswith("{"):
        try:
            ident_raw = json.loads(ident_raw)
        except Exception:
            ident_raw = None

    if device_id and isinstance(ident_raw, dict) and ident_raw.get("signing_private_key"):
        generation = int(cfg.get("generation") or 1)
        headers.update(request_proof(ident_raw, method, target, body, device_id=device_id, generation=generation))
    return headers


def fetch_live_providers(deepai_cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Consulta POST /deepai_code/connect/providers/ usando credenciais registradas."""
    target = f"{CONTROL_PREFIX}providers/"
    headers = build_deepai_headers("POST", target, "{}", deepai_cfg)
    return _post_json(f"{CONTROL_ORIGIN}{target}", {}, headers)


def fetch_live_free_models(api_key: str = "") -> list[Dict[str, Any]]:
    """Consulta GET /deepai_code/models e retorna o catálogo real da conta DeepAI Code."""
    if not api_key:
        try:
            from harness.config_manager import load_app_config
            api_key = str(load_app_config().get("providers", {}).get("deepai", {}).get("apiKey") or "").strip()
        except Exception:
            api_key = ""
    if not api_key:
        return []

    req = urllib.request.Request(
        f"{CONTROL_ORIGIN}/deepai_code/models",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Api-Key": api_key,
            "X-DeepAI-Code-Theos": "8",
            "X-DeepAI-Code-Instance": secrets.token_hex(16),
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    models: list[Dict[str, Any]] = []
    for m in payload.get("models", []):
        if not isinstance(m, dict) or m.get("premier"):
            continue
        try:
            if float(m.get("theosPerRequest") or 0) != 0:
                continue
        except (TypeError, ValueError):
            continue
        mid = str(m.get("id") or "").strip()
        if not mid or mid == "gpt-oss-120b":
            continue
        from harness.config_manager import infer_model_efforts
        modalities = m.get("input") if isinstance(m.get("input"), list) else []
        models.append({
            "id": mid,
            "name": str(m.get("name") or mid).strip()[:80],
            "ctx": int(m.get("contextWindow") or 131072),
            "max_out": int(m.get("maxTokens") or 32768),
            "tier": 1,
            "efforts": infer_model_efforts(mid, m),
            "vision": "image" in modalities,
        })
    return models
