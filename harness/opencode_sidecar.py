"""
OpenCode Sidecar Integration — Auto-detection & Unified Interface
================================================================
Módulo de alto nível que detecta e usa automaticamente:
1. LOCAL SIDECAR (Desktop app) — Pairing flow via local HTTP server
2. CLOUD OAUTH (Console) — RFC 8628 Device Flow via opencode.ai/console
3. LOCAL SQLITE — Credenciais salvas no banco SQLite

Prioridade: Sidecar > SQLite > Cloud OAuth
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import secrets
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, AsyncGenerator

try:
    import aiohttp
except ImportError:
    aiohttp = None

from harness.config_manager import load_app_config, save_app_config
from harness.opencode_auth import (
    discover_sidecar_port,
    OpenCodeSidecarClient,
    run_sidecar_auth,
    OPENCODE_FREE_MODELS,
    SIDECAR_TIMEOUTS,
    SIDECAR_HEADERS,
)

logger = logging.getLogger(__name__)


class OpenCodeUnifiedClient:
    """
    Cliente unificado que abstrai os 3 modos de autenticação.
    Detecta automaticamente o melhor método disponível.
    """
    
    def __init__(self, app_cfg: Optional[dict] = None):
        self.app_cfg = app_cfg or load_app_config()
        self.opencode_cfg = self.app_cfg.get("providers", {}).get("opencode", {})
        self.auth_mode = self.opencode_cfg.get("authMode", "cloud")  # "sidecar" | "cloud" | "sqlite"
        self.sidecar_port = self.opencode_cfg.get("sidecarPort", 0)
        self.sidecar_password = self.opencode_cfg.get("sidecarPassword", "")
        self.base_url = self.opencode_cfg.get("baseUrl", "https://opencode.ai/inference/openai/v1")
        self.org_id = self.opencode_cfg.get("orgId", "")
        
        # Estado runtime
        self._sidecar_client: Optional[OpenCodeSidecarClient] = None
        self._session_id: Optional[str] = None
        self._base_url: Optional[str] = None
        self._auth_method: Optional[str] = None  # "sidecar" | "cloud" | "sqlite"
    
    async def initialize(self) -> Dict[str, Any]:
        """
        Inicializa o cliente detectando e configurando o melhor método disponível.
        Retorna info sobre o método ativado.
        """
        # 1. Tenta sidecar local
        if self.opencode_cfg.get("authMode") == "sidecar" or self.opencode_cfg.get("sidecarPort"):
            result = await self._try_sidecar()
            if result["success"]:
                return result
        
        # 2. Tenta SQLite local
        if self.opencode_cfg.get("apiKey") and self._detect_sqlite_credential():
            self._auth_method = "sqlite"
            return {"success": True, "method": "sqlite", "description": "Credencial SQLite local detectada"}
        
        # 3. Cloud OAuth (fallback)
        self._auth_method = "cloud"
        return {"success": True, "method": "cloud", "description": "OpenCode Console OAuth Device Flow"}
    
    async def _try_sidecar(self) -> Dict[str, Any]:
        """Tenta conectar/usar sidecar local."""
        port = self.opencode_cfg.get("sidecarPort", 0)
        
        # Se porta não configurada, tenta descobrir
        if not self.sidecar_port:
            discovered = discover_sidecar_port()
            if discovered:
                self.sidecar_port = discovered
                self.opencode_cfg["sidecarPort"] = discovered
                save_app_config(self.app_cfg)
            else:
                return {"success": False, "reason": "Sidecar não encontrado"}
        
        base_url = f"http://127.0.0.1:{self.sidecar_port}"
        password = self.opencode_cfg.get("sidecarPassword", "")
        
        # Se não tem senha, tenta iniciar sidecar
        if not password:
            try:
                from harness.opencode_auth import start_sidecar_server
                base_url, password = await start_sidecar_server(0, "")
                self.sidecar_port = int(base_url.split(':')[-1])
                self.sidecar_password = password
                self.opencode_cfg["sidecarPort"] = self.sidecar_port
                self.opencode_cfg["sidecarPassword"] = password
                self.opencode_cfg["authMode"] = "sidecar"
                save_app_config(self.app_cfg)
            except Exception as e:
                logger.warning(f"Não foi possível iniciar sidecar: {e}")
                return {"success": False, "reason": f"Falha ao iniciar sidecar: {e}"}
        
        # Testa conexão
        self._base_url = f"http://127.0.0.1:{self.sidecar_port}"
        self._sidecar_client = OpenCodeSidecarClient(self._base_url, password=self.sidecar_password)
        
        async with self._sidecar_client as client:
            try:
                info = await client.server_info()
                logger.info(f"✅ Sidecar conectado: v{getattr(info, 'version', 'unknown')}")
                
                # Se não tem session_id, inicia pairing
                if not self.opencode_cfg.get("sessionId"):
                    from harness.opencode_auth import full_auth_flow
                    session_id, base_url = await full_auth_flow(self.sidecar_port, self.sidecar_password)
                    self.opencode_cfg["sessionId"] = session_id
                    self.opencode_cfg["authMode"] = "sidecar"
                    save_app_config(self.app_cfg)
                
                self._auth_method = "sidecar"
                self._session_id = self.opencode_cfg.get("sessionId")
                self._base_url = f"http://127.0.0.1:{self.sidecar_port}"
                return {"success": True, "method": "sidecar", "port": self.sidecar_port, "session_id": self._session_id}
                
            except Exception as e:
                logger.warning(f"Falha ao conectar sidecar: {e}")
                return {"success": False, "reason": f"Sidecar inacessível: {e}"}
        
        return {"success": False, "reason": "Sidecar não configurado"}
    
    def _detect_sqlite_credential(self) -> bool:
        """Verifica se há credencial válida no SQLite local."""
        from harness.opencode_auth import detect_local_opencode_credential
        cred = detect_local_opencode_credential()
        if cred and cred.get("token"):
            # Atualiza config com token do SQLite
            self.opencode_cfg["apiKey"] = cred["token"]
            if cred.get("refresh"):
                self.opencode_cfg["refreshToken"] = cred["refresh"]
            if cred.get("orgId"):
                self.opencode_cfg["orgId"] = cred["orgId"]
            save_app_config(self.app_cfg)
            return True
        return False
    
    @property
    def is_sidecar(self) -> bool:
        return self._auth_method == "sidecar"
    
    @property
    def is_cloud(self) -> bool:
        return self._auth_method == "cloud"
    
    @property
    def auth_method(self) -> Optional[str]:
        return self._auth_method
    
    def get_base_url(self) -> str:
        """Retorna base URL correta baseada no modo."""
        if self.is_sidecar and self.sidecar_port:
            return f"http://127.0.0.1:{self.sidecar_port}"
        return "https://opencode.ai/inference/openai/v1"
    
    def get_endpoint(self) -> str:
        """Retorna endpoint correto para chat/completions."""
        if self.is_sidecar and self.sidecar_port:
            sid = self.opencode_cfg.get("sessionId", "")
            return f"http://127.0.0.1:{self.sidecar_port}/api/session/{sid}/prompt"
        return "https://opencode.ai/inference/openai/v1/chat/completions"
    
    def get_auth_headers(self, api_key: str = "") -> Dict[str, str]:
        """Retorna headers de autenticação corretos."""
        if self.is_sidecar:
            # Sidecar usa Basic Auth
            pwd = self.opencode_cfg.get("sidecarPassword", "")
            if not pwd:
                return {}
            import base64
            credentials = f"opencode:{self.opencode_cfg.get('sidecarPassword', '')}"
            encoded = base64.b64encode(credentials.encode()).decode()
            return {"Authorization": f"Basic {encoded}"}
        else:
            # Cloud usa Bearer token
            from harness.opencode_auth import build_opencode_headers
            return build_opencode_headers(self.opencode_cfg.get("apiKey", ""), self.opencode_cfg.get("orgId", ""))
    
    def get_payload_preparer(self):
        """Retorna função de preparação de payload correta."""
        if self.is_sidecar:
            # Sidecar não precisa das 12 tools obrigatórias
            return lambda payload: {**payload, "stream": True}
        else:
            from harness.opencode_auth import prepare_opencode_payload
            return prepare_opencode_payload
    
    def get_free_models(self) -> List[Dict[str, Any]]:
        """Retorna lista de modelos gratuitos (prioriza locais)."""
        from harness.opencode_auth import get_best_opencode_models
        return get_best_opencode_models()
    
    async def send_prompt(self, prompt: List[Dict], model_id: str, 
                          context: Dict = None, stream: bool = False) -> AsyncGenerator:
        """Envia prompt usando o método ativo."""
        if self.is_sidecar and self._sidecar_client and self._session_id:
            async with OpenCodeSidecarClient(self._base_url, password=self.opencode_cfg.get("sidecarPassword", "")) as client:
                async for chunk in client.send_prompt(
                    self._session_id, prompt, model_id, "opencode", context, stream
                ):
                    yield chunk
        else:
            raise NotImplementedError("Cloud mode usa proxy_server.py existente")
    
    def get_status(self) -> Dict[str, Any]:
        """Retorna status atual do cliente."""
        return {
            "auth_method": self._auth_method,
            "sidecar_port": self.sidecar_port if self.is_sidecar else None,
            "session_id": self.opencode_cfg.get("sessionId") if self.is_sidecar else None,
            "base_url": self.get_base_url(),
            "endpoint": self.get_endpoint(),
        }


async def auto_setup_opencode(app_cfg: Optional[dict] = None) -> Dict[str, Any]:
    """
    Função de alto nível que configura automaticamente o OpenCode
    da melhor forma possível.
    
    Returns:
        Dict com status e método usado.
    """
    client = OpenCodeUnifiedClient(app_cfg)
    return await client.initialize()


def get_opencode_status(app_cfg: Optional[dict] = None) -> Dict[str, Any]:
    """Retorna status atual da configuração OpenCode sem inicializar."""
    cfg = app_cfg or load_app_config()
    opencode_cfg = cfg.get("providers", {}).get("opencode", {})
    
    return {
        "authMode": opencode_cfg.get("authMode", "cloud"),
        "sidecarPort": opencode_cfg.get("sidecarPort", 0),
        "sessionId": opencode_cfg.get("sessionId", ""),
        "hasSession": bool(opencode_cfg.get("sessionId")),
        "hasApiKey": bool(opencode_cfg.get("apiKey")),
        "hasSidecarPassword": bool(opencode_cfg.get("sidecarPassword")),
        "baseUrl": opencode_cfg.get("baseUrl", "https://opencode.ai/inference/openai/v1"),
    }