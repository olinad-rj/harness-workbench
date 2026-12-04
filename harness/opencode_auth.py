"""
OpenCode Desktop - Método de Autenticação Completo
=================================================
Suporte a LOCAL SIDECAR (pairing) e CLOUD OAuth.
Baseado em engenharia reversa do app OpenCode Desktop v2.1.4.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import secrets
import sqlite3
import time
import uuid
import urllib.request
import urllib.error
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, AsyncGenerator, Union
from urllib.parse import urljoin

try:
    import aiohttp
except ImportError:
    aiohttp = None

logger = logging.getLogger(__name__)

# ============================================================================
# CONSTANTES - CLOUD OAuth (OpenCode Console)
# ============================================================================
OPENCODE_CONSOLE_BASE = "https://opencode.ai/console"
OPENCODE_CLIENT_ID = "opencode-cli"
OPENCODE_MODELS_URL = "https://opencode.ai/zen/v1/models"
OPENCODE_DB_PATH = Path.home() / ".local" / "share" / "opencode" / "opencode.db"

OPENCODE_USER_AGENT = "opencode/latest/2.1.4/cli"
OPENCODE_DEFAULT_SESSION_ID = f"ses_{uuid.uuid4().hex[:26]}"
OPENCODE_DEFAULT_PROJECT_ID = f"{uuid.uuid4().hex}{uuid.uuid4().hex[:8]}"
OPENCODE_REQUIRED_TOOLS = [
    "edit", "glob", "grep", "question", "read", "shell",
    "skill", "subagent", "webfetch", "websearch", "write", "execute",
]

CLIENT_HEADERS = {
    "User-Agent": OPENCODE_USER_AGENT,
    "x-opencode-client": "cli",
    "x-opencode-project": OPENCODE_DEFAULT_PROJECT_ID,
    "x-opencode-session": OPENCODE_DEFAULT_SESSION_ID,
    "x-opencode-session-id": OPENCODE_DEFAULT_SESSION_ID,
    "x-session-affinity": OPENCODE_DEFAULT_SESSION_ID,
    "x-session-id": OPENCODE_DEFAULT_SESSION_ID,
}

# ============================================================================
# CONSTANTES - LOCAL SIDECAR (OpenCode Desktop)
# ============================================================================
SIDECAR_DEFAULT_PORTS = [9222, 9223, 9230, 8765, 7777, 6463]
SIDECAR_ENDPOINTS = {
    "info": "/api/info",
    "pair": "/api/pair",
    "connect": "/auth/connect/{code}",
    "session": "/api/session",
    "session_prompt": "/api/session/{session_id}/prompt",
}
SIDECAR_HEALTH_TIMEOUT = 3.0
SIDECAR_REQUEST_TIMEOUT = 30.0
SIDECAR_CONNECT_POLL_INTERVAL = 1.0
SIDECAR_PAIR_CODE_EXPIRY = 300
SIDECAR_TIMEOUTS = {
    "health": SIDECAR_HEALTH_TIMEOUT,
    "request": SIDECAR_REQUEST_TIMEOUT,
    "poll_interval": SIDECAR_CONNECT_POLL_INTERVAL,
    "pair_expiry": SIDECAR_PAIR_CODE_EXPIRY,
}

OPENCODE_USER_AGENT_DESKTOP = "OpenCode/2.1.4 (Electron; Node.js 20.x)"

SIDECAR_HEADERS = {
    "User-Agent": OPENCODE_USER_AGENT_DESKTOP,
    "Accept": "application/json",
    "Content-Type": "application/json",
}

OPENCODE_FREE_MODELS = [
    {"id": "opencode/big-pickle", "name": "Big Pickle Agent Coding (200k)", "ctx": 200000, "max_out": 32000, "tier": 1},
    {"id": "opencode/nemotron-3-ultra-free", "name": "Nemotron 3 Ultra Free (1M)", "ctx": 1000000, "max_out": 128000, "tier": 1},
    {"id": "opencode/longcat-2.5-preview-free", "name": "LongCat 2.5 Preview Free (1M)", "ctx": 1000000, "max_out": 131072, "tier": 1},
    {"id": "opencode/nemotron-3.5-super-vl-free", "name": "Nemotron 3.5 Super VL Free (1M)", "ctx": 1048576, "max_out": 131072, "tier": 2},
    {"id": "opencode/beam-free", "name": "Beam Free (1M)", "ctx": 1048576, "max_out": 131072, "tier": 2},
    {"id": "opencode/space-bunny-free", "name": "Space Bunny Free (1M)", "ctx": 1048576, "max_out": 524288, "tier": 1},
    {"id": "opencode/nemotron-3.5-lightning-free", "name": "Nemotron 3.5 Lightning Free (262k)", "ctx": 262144, "max_out": 262144, "tier": 2},
    {"id": "opencode/deepseek-v4.1-flash-free", "name": "DeepSeek V4.1 Flash Free (200k)", "ctx": 200000, "max_out": 32000, "tier": 2},
    {"id": "opencode/mimo-v2.6-flash-free", "name": "Xiaomi MiMo V2.6 Flash Free (200k)", "ctx": 200000, "max_out": 32000, "tier": 3},
    {"id": "opencode/glm-5.3-flash-free", "name": "GLM 5.3 Flash Free (200k)", "ctx": 200000, "max_out": 32000, "tier": 3},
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
]

JSON_DUMPS = lambda obj: json.dumps(obj, separators=(',', ':'), ensure_ascii=False)


class ClientError(Exception):
    def __init__(self, reason: str, detail: str = "", status: int = 0):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail
        self.status = status


class PairResult:
    def __init__(self, code: str, expires_in: int = 300):
        self.code = code
        self.expires_in = expires_in


class ConnectResult:
    def __init__(self, session_id: str, token: Optional[str] = None):
        self.session_id = session_id
        self.token = token


class ServerInfo:
    def __init__(self, version: str, status: str = "ok", pid: Optional[int] = None,
                 urls: Optional[List[str]] = None, paths: Optional[Dict] = None,
                 capabilities: Optional[Dict] = None, extra: Dict = None):
        self.version = version
        self.status = status
        self.pid = pid
        self.urls = urls
        self.paths = paths
        self.capabilities = capabilities
        self.extra = extra or {}


# ============================================================================
# CLIENTE SIDECAR
# ============================================================================

class OpenCodeSidecarClient:
    """
    Cliente para o servidor sidecar local do OpenCode Desktop.
    """

    def __init__(self, base_url: str, password: str = "", session_id: str = ""):
        if aiohttp is None:
            raise RuntimeError("aiohttp nao instalado; instale com: pip install aiohttp")
        self.base_url = base_url.rstrip('/') + '/'
        self.password = password
        self.session_id = session_id
        self._session: Optional[aiohttp.ClientSession] = None
        self._timeout = aiohttp.ClientTimeout(
            total=SIDECAR_REQUEST_TIMEOUT,
            connect=SIDECAR_HEALTH_TIMEOUT,
            sock_read=SIDECAR_REQUEST_TIMEOUT,
            sock_connect=SIDECAR_HEALTH_TIMEOUT,
        )
        self._connector = aiohttp.TCPConnector(limit=10, limit_per_host=5, keepalive_timeout=30)

    def _build_auth_header(self) -> Dict[str, str]:
        credentials = f"opencode:{self.password}"
        encoded = base64.b64encode(credentials.encode()).decode()
        return {"Authorization": f"Basic {encoded}"}

    def _build_headers(self, extra: Dict = None) -> Dict[str, str]:
        headers = {
            **SIDECAR_HEADERS,
            **self._build_auth_header(),
        }
        if self.session_id:
            headers["x-session-id"] = self.session_id
        if extra:
            headers.update(extra)
        return headers

    def _build_url(self, path: str, params: Dict = None) -> str:
        url = urljoin(self.base_url, path.lstrip('/'))
        if params:
            url += '?' + urllib.parse.urlencode(params)
        return url

    def _json_dumps(self, obj) -> str:
        return JSON_DUMPS(obj)

    async def __aenter__(self):
        self._session = aiohttp.ClientSession(
            timeout=self._timeout,
            connector=self._connector,
            json_serialize=self._json_dumps,
        )
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self._session:
            await self._session.close()
        if self._connector:
            await self._connector.close()

    async def _request(self, method: str, path: str,
                       expected_statuses: List[int] = None,
                       **kwargs) -> Any:
        if not self._session:
            raise RuntimeError("Client not initialized. Use async with.")

        url = self._build_url(path, kwargs.pop('params', None))
        headers = self._build_headers(kwargs.pop('headers', None))
        json_data = kwargs.pop('json', None)
        if json_data is not None:
            kwargs['data'] = self._json_dumps(json_data)
            headers["Content-Type"] = "application/json"
        if 'json' in kwargs:
            headers["Content-Type"] = "application/json"

        timeout = aiohttp.ClientTimeout(total=SIDECAR_REQUEST_TIMEOUT)
        async with self._session.request(method, url, headers=headers,
                                         timeout=timeout, **kwargs) as resp:
            return await self._handle_response(resp, expected_statuses)

    async def _handle_response(self, resp: aiohttp.ClientResponse,
                               expected_statuses: List[int] = None) -> Any:
        if expected_statuses and resp.status not in expected_statuses:
            text = await resp.text()
            raise ClientError(f"HTTP {resp.status}", detail=text, status=resp.status)
        content_type = resp.headers.get('Content-Type', '')
        if 'text/event-stream' in content_type:
            return resp
        if 'application/json' in content_type:
            return await resp.json()
        text = await resp.text()
        try:
            return json.loads(text)
        except Exception:
            return text

    # ---- Endpoints ----
    async def server_info(self) -> ServerInfo:
        old_timeout = self._timeout
        self._timeout = aiohttp.ClientTimeout(total=SIDECAR_HEALTH_TIMEOUT)
        try:
            data = await self._request('GET', '/api/info',
                                       expected_statuses=[200, 400, 401])
            known = {'version', 'status', 'pid', 'urls', 'paths', 'capabilities'}
            filtered = {k: v for k, v in data.items() if k in known}
            extra = {k: v for k, v in data.items() if k not in known}
            server_info = ServerInfo(**filtered)
            server_info.extra = extra
            return server_info
        finally:
            self._timeout = aiohttp.ClientTimeout(total=SIDECAR_REQUEST_TIMEOUT)

    async def pair(self) -> PairResult:
        data = await self._request('POST', '/api/pair',
                                   expected_statuses=[200, 400, 401])
        known = {'code', 'expires_in'}
        filtered = {k: v for k, v in data.items() if k in known}
        return PairResult(**filtered)

    async def connect(self, code: str) -> ConnectResult:
        path = f'/auth/connect/{code}'
        data = await self._request('GET', path,
                                   expected_statuses=[200, 400, 401])
        token = data.get('token', '')
        session_id = data.get('session_id', token)
        return ConnectResult(session_id=session_id, token=token)

    async def create_session(self) -> Dict:
        """POST /api/session - Cria uma nova sessão"""
        data = await self._request('POST', '/api/session',
                                   expected_statuses=[200, 201, 400, 401])
        return data

    async def send_prompt(self, session_id: str, prompt: List[Dict],
                          model_id: str, provider_id: str = "opencode",
                          context: Dict = None, stream: bool = False
                          ) -> Union[Dict, AsyncGenerator]:
        payload = {
            "prompt": prompt,
            "model": {"providerID": provider_id, "modelID": model_id},
            "context": context or {"items": []}
        }
        path = f'/api/session/{session_id}/prompt'
        if stream:
            return self._stream_prompt(path, payload)
        return await self._request('POST', path, json=payload, expected_statuses=[200, 400, 401])

    async def _stream_prompt(self, path: str, payload: Dict) -> AsyncGenerator[Dict, None]:
        if not self._session:
            raise RuntimeError("Client not initialized. Use async with.")
        url = self._build_url(path)
        headers = self._build_headers({"Accept": "text/event-stream", "Content-Type": "application/json"})
        timeout = aiohttp.ClientTimeout(total=SIDECAR_REQUEST_TIMEOUT)
        async with self._session.post(url, data=self._json_dumps(payload), headers=headers, timeout=timeout) as resp:
            if resp.status not in (200, 400, 401):
                raise ClientError(f"HTTP {resp.status}", detail=await resp.text(), status=resp.status)
            async for raw_line in resp.content:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("data: "):
                    continue
                data = line[6:].strip()
                if data == "[DONE]":
                    return
                try:
                    yield json.loads(data)
                except Exception:
                    pass


# ============================================================================
# AUTO-DETECÇÃO E FLUXO COMPLETO
# ============================================================================

def discover_sidecar_port() -> Optional[int]:
    import socket
    for port in SIDECAR_DEFAULT_PORTS:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/info",
                    headers={"User-Agent": "OpenCode/2.1.4"}, method="GET")
                with urllib.request.urlopen(req, timeout=SIDECAR_HEALTH_TIMEOUT) as resp:
                    if resp.status == 200:
                        data = json.load(resp)
                        if "version" in data:
                            return port
        except Exception:
            pass
    return None


async def start_sidecar_server(port: int = 0, password: str = "") -> Tuple[str, str]:
    if aiohttp is None:
        raise RuntimeError("aiohttp nao instalado; instale com: pip install aiohttp")
    cli_paths = [
        str(Path.home() / "AppData" / "Local" / "Programs" / "@opencodedesktop" / "resources" / "opencode-cli.exe"),
        "opencode-cli.exe",
    ]
    cli_path = None
    for path in cli_paths:
        if Path(path).exists() or path == "opencode-cli.exe":
            cli_path = path
            break
    if not cli_path:
        raise RuntimeError("opencode-cli.exe não encontrado")

    if port == 0:
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(('', 0))
            port = s.getsockname()[1]
    base_url = f"http://127.0.0.1:{port}"
    if not password:
        password = secrets.token_urlsafe(32)

    proc = await asyncio.create_subprocess_exec(
        cli_path, "serve", f"--port={port}",
        env={**os.environ, "OPENCODE_PASSWORD": password},
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    auth_header = {"Authorization": f"Basic {base64.b64encode(f'opencode:{password}'.encode()).decode()}"}
    start_time = time.time()
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=SIDECAR_HEALTH_TIMEOUT)) as session:
        while time.time() - start_time < 30:
            try:
                async with session.get(f"{base_url}/api/info", headers=auth_header,
                                       timeout=aiohttp.ClientTimeout(total=SIDECAR_HEALTH_TIMEOUT)) as resp:
                    if resp.status == 200:
                        return base_url, password
            except Exception:
                pass
            await asyncio.sleep(0.1)
    proc.terminate()
    raise TimeoutError("Sidecar server failed to start within 30s")


async def full_auth_flow(port: int = None, password: str = "") -> Tuple[str, str]:
    if port is None:
        discovered = discover_sidecar_port()
        if discovered:
            actual_port = discovered
        else:
            base_url, pwd = await start_sidecar_server(0, password)
            actual_port = int(base_url.split(':')[-1])
            password = pwd
    else:
        actual_port = port
    base_url = f"http://127.0.0.1:{actual_port}"
    async with OpenCodeSidecarClient(base_url, password=password) as client:
        try:
            info = await client.server_info()
            print(f"✅ Sidecar rodando: v{info.version}")
        except Exception as e:
            raise RuntimeError(f"Sidecar não está rodando na porta {actual_port}: {e}")
        print("🔄 Iniciando pairing...")
        pair_result = await client.pair()
        code = pair_result.code
        expires_in = pair_result.expires_in
        print(f"📋 Código de pairing: {code}")
        print(f"⏰ Expira em: {expires_in}s ({expires_in//60}min)")
        print(f"👉 Insira este código no OpenCode Desktop (Settings > Pairing)")
        print(f"   Ou acesse: http://localhost:{actual_port}/pair?code={code}")
        print("⏳ Aguardando autorização...")
        start_time = time.time()
        while time.time() - start_time < 300:
            try:
                connect_result = await client.connect(code)
                session_id = connect_result.session_id
                print(f"✅ Conectado! Session ID: {session_id}")
                return session_id, f"http://127.0.0.1:{actual_port}"
            except ClientError as e:
                if e.status in (401, 400):
                    await asyncio.sleep(SIDECAR_CONNECT_POLL_INTERVAL)
                    continue
                raise
            except Exception:
                await asyncio.sleep(SIDECAR_CONNECT_POLL_INTERVAL)
        raise TimeoutError("Código de pairing expirou (5 min)")


def run_sidecar_auth(port: int = None, password: str = "") -> Tuple[str, str]:
    return asyncio.run(full_auth_flow(port, password))


def get_opencode_auth_method() -> Dict[str, Any]:
    port = discover_sidecar_port()
    if port:
        return {"method": "sidecar", "port": port,
                "base_url": f"http://127.0.0.1:{port}",
                "description": "OpenCode Desktop sidecar server detectado"}
    try:
        from harness.opencode_auth import detect_local_opencode_credential
        cred = detect_local_opencode_credential()
        if cred and cred.get("token"):
            return {"method": "sqlite", "token": cred["token"],
                    "description": "Credencial local SQLite detectada"}
    except Exception:
        pass
    return {"method": "cloud_oauth",
            "description": "OpenCode Console OAuth Device Flow"}


def get_best_opencode_models() -> List[Dict[str, Any]]:
    models = []
    known_ids = {m["id"] for m in models}
    for m in OPENCODE_FREE_MODELS:
        if m["id"] not in known_ids:
            models.append(m)
    return models


def fetch_live_free_models() -> List[Dict[str, Any]]:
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
                    from harness.config_manager import infer_model_efforts
                    efforts = infer_model_efforts(full_id, m)
                    if full_id in known:
                        entry = dict(known[full_id])
                        entry["efforts"] = efforts
                        free_models.append(entry)
                    else:
                        clean_name = m_id.replace("-free", "").replace("-", " ").title()
                        free_models.append({
                            "id": full_id,
                            "name": f"{clean_name} Free (200k)",
                            "ctx": 200000,
                            "max_out": 32000,
                            "tier": 2,
                            "efforts": efforts,
                        })
            if free_models:
                return free_models
    except Exception as e:
        logger.warning(f"Erro ao buscar modelos da API Zen: {e}")
    return list(AVAILABLE_MODELS.get("opencode", []))


def build_opencode_headers(api_key: str, org_id: str = "") -> Dict[str, str]:
    """Constrói os headers exatos do OpenCode CLI para a API de inferência."""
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
    """Inicia o fluxo OAuth RFC 8628 Device Authorization oficial do OpenCode Console."""
    url = f"{OPENCODE_CONSOLE_BASE}/auth/device/code"
    data = json.dumps({
        "client_id": OPENCODE_CLIENT_ID,
        "supports_org_scope": True
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "User-Agent": "opencode/2.1.4"}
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
    """Consulta o endpoint de token do OpenCode Console até o usuário aprovar no navegador."""
    url = f"{OPENCODE_CONSOLE_BASE}/auth/device/token"
    data = json.dumps({
        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        "device_code": device_code,
        "client_id": OPENCODE_CLIENT_ID
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "User-Agent": "opencode/2.1.4"}
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            tokens = json.load(resp)
            access_token = tokens.get("access_token")
            refresh_token = tokens.get("refresh_token", "")
            org_id = tokens.get("org_id", "")

            email = ""
            org_name = "Personal"
            try:
                user_req = urllib.request.Request(
                    f"{OPENCODE_CONSOLE_BASE}/api/user",
                    headers={"Authorization": f"Bearer {access_token}", "User-Agent": OPENCODE_USER_AGENT}
                )
                with urllib.request.urlopen(user_req, timeout=10) as u_resp:
                    email = json.load(u_resp).get("email", "")
            except Exception:
                pass
            try:
                orgs_req = urllib.request.Request(
                    f"{OPENCODE_CONSOLE_BASE}/api/orgs",
                    headers={"Authorization": f"Bearer {access_token}", "User-Agent": OPENCODE_USER_AGENT}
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
            if not p_oc.get("selectedModels"):
                p_oc["selectedModels"] = DEFAULT_SELECTED_MODELS.get("opencode", [])
            save_app_config(cfg)
            update_local_opencode_db(access_token, refresh_token, email, org_id, org_name)
            return {
                "status": "completed",
                "email": email,
                "orgName": org_name,
                "access_token": access_token
            }
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        if "authorization_pending" in body:
            return {"status": "pending"}
        return {"status": "error", "message": f"Erro OAuth ({e.code}): {body}"}
    except Exception as e:
        return {"status": "error", "message": str(e)}


def refresh_opencode_token(refresh_token: str) -> Optional[Dict[str, str]]:
    """Renova o token de acesso usando o refresh_token no OpenCode Console."""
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
        headers={"Content-Type": "application/json", "User-Agent": OPENCODE_USER_AGENT}
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            tokens = json.load(resp)
            access_token = tokens.get("access_token")
            new_refresh = tokens.get("refresh_token") or refresh_token
            if access_token:
                return {"access_token": access_token, "refresh_token": new_refresh}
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
        with sqlite3.connect(OPENCODE_DB_PATH, timeout=5) as conn:
            cur = conn.cursor()
            cur.execute("SELECT id, value FROM credential WHERE integration_id='opencode';")
            for cid, val_str in cur.fetchall():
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
    except Exception as e:
        logger.warning(f"Erro ao atualizar SQLite do OpenCode: {e}")


def detect_local_opencode_credential() -> Optional[Dict[str, Any]]:
    """Detecta automaticamente as credenciais salvas em ~/.local/share/opencode/opencode.db."""
    if not OPENCODE_DB_PATH.exists():
        return None
    try:
        with sqlite3.connect(f"file:{OPENCODE_DB_PATH}?mode=ro", uri=True, timeout=5) as conn:
            cur = conn.cursor()
            cur.execute("SELECT value FROM credential WHERE integration_id='opencode' AND active=1;")
            row = cur.fetchone()
            if not row:
                cur.execute("SELECT value FROM credential WHERE integration_id='opencode';")
                row = cur.fetchone()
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


__all__ = [
    "OpenCodeSidecarClient",
    "PairResult",
    "ConnectResult",
    "ServerInfo",
    "ClientError",
    "discover_sidecar_port",
    "start_sidecar_server",
    "run_sidecar_auth",
    "full_auth_flow",
    "get_opencode_auth_method",
    "get_best_opencode_models",
    "fetch_live_free_models",
    "build_opencode_headers",
    "prepare_opencode_payload",
    "start_opencode_device_login",
    "poll_opencode_device_login",
    "refresh_opencode_token",
    "ensure_valid_opencode_token",
    "update_local_opencode_db",
    "detect_local_opencode_credential",
    "OPENCODE_FREE_MODELS",
    "OPENCODE_USER_AGENT_DESKTOP",
    "SIDECAR_HEADERS",
    "SIDECAR_TIMEOUTS",
]