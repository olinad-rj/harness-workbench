"""
Free Codex Fallback — Embedded Native Proxy Server
Servidor proxy local e independente em Python puro (HTTP + SSE Streaming).
Roteia requisições do Codex Desktop diretamente para NVIDIA NIM, OpenRouter e Hermes/Nous
com failover automático, streaming token-a-token e suporte completo tanto para /v1/chat/completions
quanto para a Responses API nativa (/v1/responses) do Codex Desktop.
"""

from __future__ import annotations

import json
import socketserver
import socket
import threading
import time
import urllib.request
import urllib.error
import uuid
import io
import gzip
import zlib
import zstandard
from urllib.parse import urlsplit
from harness.responses_bridge import ResponseBridge, stream_chunks, translate_tools, normalize_tool_arguments
from harness.websocket_bridge import serve_websocket
from harness.compaction_bridge import expand_input, serve_compaction
from harness.routing import resolve_target_chain
from harness.translate import parse_responses_to_chat_messages
from harness.streaming import ToolCallBuffer, sse_data
from harness.upstream import PROVIDER_ENDPOINTS, format_error_detail, prepare_request, provider_key, read_http_error
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Dict, Optional

from harness.config_manager import load_app_config, get_exposed_api_models

PROXY_VERSION = "1.0.1"


class ThreadingHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

_STATE_LOCK = threading.Lock()
_RESPONSE_STATE_CACHE: Dict[str, list[Any]] = {}


def _save_response_state(resp_id: Optional[str], items: list[Any]) -> None:
    if not resp_id:
        return
    with _STATE_LOCK:
        if len(_RESPONSE_STATE_CACHE) >= 256:
            _RESPONSE_STATE_CACHE.pop(next(iter(_RESPONSE_STATE_CACHE)), None)
        _RESPONSE_STATE_CACHE[resp_id] = list(items)


def _get_response_state(resp_id: Optional[str]) -> Optional[list[Any]]:
    if not resp_id:
        return None
    with _STATE_LOCK:
        items = _RESPONSE_STATE_CACHE.get(resp_id)
        return list(items) if items is not None else None


class ProxyRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        pass

    def do_OPTIONS(self):
        self.send_response(403 if self.headers.get('Origin') else 204)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        self.path = urlsplit(self.path).path
        if self.path in ('/v1/responses', '/responses') and self.headers.get('Upgrade', '').lower() == 'websocket':
            if self.headers.get('Origin'):
                self._send_json_error(403, 'WebSocket reservado ao cliente local Codex')
                return
            serve_websocket(self)
            return
        # Health check endpoint
        if self.path in ("/healthz", "/health"):
            body = json.dumps({'status': 'ok', 'proxy': 'free-codex-fallback-native', 'version': PROXY_VERSION, 'capabilities': ['responses', 'tools', 'sse']}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        # Model catalog endpoint compatível com OpenAI (Fallbacks + Modelos Puros com Context Window)
        if self.path in ("/v1/models", "/models"):
            try:
                models_list = get_exposed_api_models(load_app_config())
            except Exception:
                models_list = get_exposed_api_models({})
            body = json.dumps({"object": "list", "data": models_list}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        self.send_error(404, "Endpoint nao encontrado")

    def do_POST(self):
        self._stream_started = False
        self._last_failover_err = 'Nenhum modelo disponivel'
        self._failed_providers = set()
        self._request_deadline = time.monotonic() + 300
        self.path = urlsplit(self.path).path
        try:
            content_len = int(self.headers.get('Content-Length', 0))
            if not 0 < content_len <= 32 * 1024 * 1024:
                raise ValueError('Tamanho de requisicao invalido')
        except ValueError as exc:
            self.close_connection = True
            self._send_json_error(400, str(exc))
            return
        post_body = self.rfile.read(content_len)

        try:
            encoding = self.headers.get('Content-Encoding', 'identity').lower().strip()
            if encoding == 'zstd':
                with zstandard.ZstdDecompressor().stream_reader(io.BytesIO(post_body)) as reader:
                    post_body = reader.read(32 * 1024 * 1024 + 1)
            elif encoding == 'gzip':
                with gzip.GzipFile(fileobj=io.BytesIO(post_body)) as reader:
                    post_body = reader.read(32 * 1024 * 1024 + 1)
            elif encoding == 'deflate':
                decoder = zlib.decompressobj()
                post_body = decoder.decompress(post_body, 32 * 1024 * 1024 + 1)
                if decoder.unconsumed_tail:
                    raise ValueError('Corpo descomprimido excede o limite')
            elif encoding != 'identity':
                raise ValueError('Content-Encoding nao suportado')
            if len(post_body) > 32 * 1024 * 1024:
                raise ValueError('Corpo descomprimido excede o limite')
            payload = json.loads(post_body.decode("utf-8"))
        except Exception as e:
            self._send_json_error(400, f"JSON invalido: {e}")
            return

        if not isinstance(payload, dict) or not isinstance(payload.get('model', 'super/fallback'), str):
            self._send_json_error(400, 'Payload deve ser um objeto com model textual')
            return
        routes = ('/v1/responses', '/responses', '/v1/responses/compact', '/responses/compact', '/v1/chat/completions', '/chat/completions')
        if self.path not in routes:
            self._send_json_error(404, 'Endpoint nao encontrado')
            return
        if self._is_openai_model(payload.get('model', 'super/fallback')):
            if self.path.endswith('/chat/completions'):
                self._send_json_error(400, 'Modelos oficiais usam Responses API neste proxy')
                return
            try:
                payload['input'] = expand_input(payload.get('input', []))
                self._forward_to_openai(payload)
            except ValueError:
                self._send_json_error(400, 'Resumo FCF invalido')
            return
        raw_input = payload.get('input', [])
        if self.path.endswith('/compact') or (isinstance(raw_input, list) and any(isinstance(item, dict) and item.get('type') == 'compaction_trigger' for item in raw_input)):
            try:
                serve_compaction(self, payload)
            except ValueError as exc:
                self._send_json_error(400, str(exc))
            return
        if payload.get('previous_response_id'):
            prev_items = _get_response_state(payload.get('previous_response_id'))
            if prev_items is not None:
                payload = dict(payload)
                payload.pop('previous_response_id', None)
                curr_in = [{'role': 'user', 'content': raw_input}] if isinstance(raw_input, str) else (list(raw_input) if isinstance(raw_input, list) else [])
                payload['input'] = prev_items + curr_in
            else:
                self._send_json_error(400, 'Proxy stateless: envie o historico completo em input')
                return
        # 1. Rota Responses API (/v1/responses ou /v1/responses/compact)
        if self.path in ("/v1/responses", "/responses"):
            try:
                self._handle_responses_api(payload)
            except Exception as exc:
                if not self._stream_started:
                    self._send_json_error(500, f'Falha local: {type(exc).__name__}; verifique configuracao e logs')
                self.close_connection = True
            return

        # 2. Rota Chat Completions (/v1/chat/completions)
        if self.path in ("/v1/chat/completions", "/chat/completions"):
            try:
                self._handle_chat_completions(payload)
            except Exception as exc:
                if not self._stream_started:
                    self._send_json_error(500, f'Falha local: {type(exc).__name__}; verifique configuracao e logs')
                self.close_connection = True
            return

    def _is_openai_model(self, model_name: str) -> bool:
        if not model_name:
            return False
        if model_name.startswith("fcf-") or model_name.startswith("super/") or model_name in ("super/fallback", "super-fallback", "nvidia-fallback", "openrouter-fallback-free", "hermes-fallback", "opencode-fallback", "deepai-fallback"):
            return False
        if any(model_name.startswith(p + "/") for p in ("nvidia", "openrouter", "hermes", "nous", "opencode", "deepai")):
            return False
        if "::" in model_name:
            return False
        return model_name.startswith(('gpt-', 'o1', 'o3', 'o4', 'codex-'))

    def _forward_to_openai(self, payload: dict[str, Any]) -> bool:
        # Forward only the caller's credentials; never load the local user's login.
        if not self.headers.get('Authorization', '').startswith('Bearer '):
            self._send_json_error(401, 'Autenticacao do Codex ausente')
            return False
        forwarded = ('authorization', 'chatgpt-account-id', 'openai-beta', 'originator', 'session_id', 'session-id', 'thread-id', 'user-agent', 'accept', 'x-client-request-id', 'x-codex-beta-features', 'x-codex-installation-id', 'x-codex-parent-thread-id', 'x-codex-turn-metadata', 'x-codex-turn-state', 'x-codex-window-id', 'x-oai-attestation', 'x-openai-subagent', 'x-responsesapi-include-timing-metrics', 'x-openai-internal-codex-responses-lite', 'x-codex-routing-hint')
        headers = {name: self.headers[name] for name in forwarded if self.headers.get(name)}
        headers.update({'Content-Type': 'application/json', 'Accept-Encoding': 'identity'})
        endpoint = 'https://chatgpt.com/backend-api/codex/responses'
        if self.path.endswith('/compact'):
            endpoint += '/compact'
        req = urllib.request.Request(endpoint, data=json.dumps(payload).encode('utf-8'), headers=headers, method='POST')
        try:
            try:
                resp = urllib.request.urlopen(req, timeout=90)
            except urllib.error.HTTPError as error:
                resp = error
            self._stream_started = True
            self.send_response(resp.status)
            for h_name, h_val in resp.headers.items():
                if h_name.lower() in ('content-type', 'cache-control', 'content-encoding', 'x-request-id', 'retry-after') or h_name.lower().startswith('x-codex-'):
                    self.send_header(h_name, h_val)
            self.send_header("Connection", "close")
            self.end_headers()
            with resp:
                while True:
                    chunk = resp.read1(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            self.close_connection = True
            return True
        except Exception:
            if not self._stream_started:
                self._send_json_error(502, 'Falha de conexao com a OpenAI')
            self.close_connection = True
            return False

    def _handle_chat_completions(self, payload: dict[str, Any]):
        requested_model = payload.get("model", "super/fallback")
        app_cfg = load_app_config()
        is_stream = bool(payload.get("stream", False))

        targets = resolve_target_chain(requested_model, app_cfg)
        if not targets:
            self._send_json_error(
                503,
                f"Nenhum provedor ativo ou modelo disponivel para '{requested_model}'. Ative ao menos um provedor no Free Codex Fallback."
            )
            return

        for target in targets:
            prov = target["provider"]
            if time.monotonic() >= self._request_deadline:
                self._last_failover_err = 'Tempo limite total de fallback atingido'
                break
            if prov in self._failed_providers:
                continue
            model_id = target["model"]
            cfg_prov_key = "hermes" if prov == "nous" else prov
            api_key = app_cfg.get("providers", {}).get(cfg_prov_key, {}).get("apiKey", "")
            if cfg_prov_key == "hermes":
                try:
                    from harness.hermes_auth import ensure_valid_hermes_token
                    api_key = ensure_valid_hermes_token(app_cfg)
                except Exception:
                    pass
            elif cfg_prov_key == "opencode":
                # Verifica se está em modo sidecar
                from harness.opencode_sidecar import get_opencode_status
                opencode_status = get_opencode_status(app_cfg)
                if opencode_status.get("authMode") == "sidecar" and opencode_status.get("sidecarPort"):
                    # Modo sidecar: usa porta local e senha do sidecar
                    api_key = ""  # Sidecar usa Basic Auth, não Bearer
                else:
                    # Modo cloud (original)
                    try:
                        from harness.opencode_auth import ensure_valid_opencode_token
                        api_key = ensure_valid_opencode_token(app_cfg)
                    except Exception:
                        pass
            
            if not api_key:
                continue

            target_payload = dict(payload)
            target_payload["model"] = model_id.removeprefix("opencode/") if prov == "opencode" else model_id
            # Não injeta limite arbitrário de max_tokens se o cliente não especificou;
            # deixa o modelo usar sua capacidade máxima real de contexto/geração.
            
            # Determina endpoint baseado no modo (sidecar vs cloud)
            opencode_status = {}
            if prov == "opencode":
                from harness.opencode_sidecar import get_opencode_status
                opencode_status = get_opencode_status(app_cfg)
            if prov == "opencode" and opencode_status.get("authMode") == "sidecar" and opencode_status.get("sidecarPort"):
                # Modo sidecar: endpoint local com session_id
                session_id = app_cfg.get("providers", {}).get("opencode", {}).get("sessionId", "")
                if not session_id:
                    # Tenta obter session_id do status
                    from harness.opencode_sidecar import get_opencode_status
                    status = get_opencode_status(app_cfg)
                    session_id = status.get("sessionId", "")
                if session_id:
                    endpoint = f"http://127.0.0.1:{opencode_status.get('sidecarPort')}/api/session/{session_id}/prompt"
                else:
                    # Fallback para cloud se não tem session_id
                    base = app_cfg.get('providers', {}).get(cfg_prov_key, {}).get('baseUrl')
                    endpoint = base.rstrip('/') + '/chat/completions' if base else PROVIDER_ENDPOINTS[prov]
            else:
                base = app_cfg.get('providers', {}).get(cfg_prov_key, {}).get('baseUrl')
                endpoint = base.rstrip('/') + '/chat/completions' if base else PROVIDER_ENDPOINTS[prov]

            success = self._forward_chat_request(
                endpoint=endpoint,
                api_key=api_key,
                payload=target_payload,
                is_stream=is_stream,
                target_desc=f"{prov}/{model_id}"
            )
            if success:
                return

        last_error = getattr(self, "_last_failover_err", "Falha de comunicacao com os provedores")
        self._send_json_error(503, f"Todos os modelos do fallback falharam. Ultimo erro: {last_error}")

    def _handle_responses_api(self, payload: dict[str, Any]):
        """Manipula requisições da Responses API nativa do Codex Desktop e emite SSE compatível."""
        requested_model = payload.get("model", "super/fallback")
        app_cfg = load_app_config()
        is_stream = bool(payload.get("stream", True)) # Padrão do Codex é streaming

        targets = resolve_target_chain(requested_model, app_cfg)
        if not targets:
            self._send_json_error(
                503,
                f"Nenhum provedor ativo para o modelo '{requested_model}'. Ative ao menos uma chave de API no Free Codex Fallback."
            )
            return

        try:
            tools, custom = translate_tools(payload)
            chat_messages = parse_responses_to_chat_messages(payload)
        except (ValueError, KeyError, TypeError) as exc:
            self._send_json_error(400, str(exc))
            return
        
        for target in targets:
            prov = target["provider"]
            if time.monotonic() >= self._request_deadline:
                self._last_failover_err = 'Tempo limite total de fallback atingido'
                break
            if prov in self._failed_providers:
                continue
            model_id = target["model"]
            cfg_prov_key = "hermes" if prov == "nous" else prov
            api_key = app_cfg.get("providers", {}).get(cfg_prov_key, {}).get("apiKey", "")
            if cfg_prov_key == "hermes":
                try:
                    from harness.hermes_auth import ensure_valid_hermes_token
                    api_key = ensure_valid_hermes_token(app_cfg)
                except Exception:
                    pass
            elif cfg_prov_key == "opencode":
                # Verifica se está em modo sidecar
                from harness.opencode_sidecar import get_opencode_status
                opencode_status = get_opencode_status(app_cfg)
                if opencode_status.get("authMode") == "sidecar" and opencode_status.get("sidecarPort"):
                    # Modo sidecar: usa porta local e senha do sidecar
                    api_key = ""  # Sidecar usa Basic Auth, não Bearer
                else:
                    # Modo cloud (original)
                    try:
                        from harness.opencode_auth import ensure_valid_opencode_token
                        api_key = ensure_valid_opencode_token(app_cfg)
                    except Exception:
                        pass

            if not api_key:
                continue

            chat_payload: dict[str, Any] = {
                "model": model_id.removeprefix("opencode/") if prov == "opencode" else model_id,
                "messages": chat_messages,
                "stream": is_stream
            }
            if tools:
                chat_payload['tools'] = tools
                if 'parallel_tool_calls' in payload:
                    chat_payload['parallel_tool_calls'] = payload['parallel_tool_calls']
                if 'tool_choice' in payload:
                    tc = payload['tool_choice']
                    chat_payload['tool_choice'] = {'type': 'function', 'function': {'name': tc['name']}} if isinstance(tc, dict) else tc
            chat_payload['_custom_tools'] = custom
            raw_in = payload.get('input', [])
            chat_payload['_raw_input'] = [{'role': 'user', 'content': raw_in}] if isinstance(raw_in, str) else (list(raw_in) if isinstance(raw_in, list) else [])
            if "temperature" in payload:
                chat_payload["temperature"] = payload["temperature"]
            max_out = payload.get("max_tokens") or payload.get("max_output_tokens")
            chat_payload["max_tokens"] = max_out if max_out is not None else 8192

            # Determina endpoint baseado no modo (sidecar vs cloud)
            opencode_status = {}
            if prov == "opencode":
                from harness.opencode_sidecar import get_opencode_status
                opencode_status = get_opencode_status(app_cfg)
            if prov == "opencode" and opencode_status.get("authMode") == "sidecar" and opencode_status.get("sidecarPort"):
                # Modo sidecar: endpoint local com session_id
                session_id = app_cfg.get("providers", {}).get("opencode", {}).get("sessionId", "")
                if not session_id:
                    # Tenta obter session_id do status
                    from harness.opencode_sidecar import get_opencode_status
                    status = get_opencode_status(app_cfg)
                    session_id = status.get("sessionId", "")
                if session_id:
                    endpoint = f"http://127.0.0.1:{opencode_status.get('sidecarPort')}/api/session/{session_id}/prompt"
                else:
                    # Fallback para cloud se não tem session_id
                    base = app_cfg.get('providers', {}).get(cfg_prov_key, {}).get('baseUrl')
                    endpoint = base.rstrip('/') + '/chat/completions' if base else PROVIDER_ENDPOINTS[prov]
            else:
                base = app_cfg.get('providers', {}).get(cfg_prov_key, {}).get('baseUrl')
                endpoint = base.rstrip('/') + '/chat/completions' if base else PROVIDER_ENDPOINTS[prov]

            success = self._forward_responses_bridge(
                endpoint=endpoint,
                api_key=api_key,
                chat_payload=chat_payload,
                requested_model=requested_model,
                is_stream=is_stream,
                target_desc=f"{prov}/{model_id}"
            )
            if success:
                return

        last_error = getattr(self, "_last_failover_err", "Falha de comunicacao com os provedores")
        self._send_json_error(503, f"Todos os modelos do fallback falharam na Responses API. Ultimo erro: {last_error}")

    def _forward_chat_request(self, endpoint: str, api_key: str, payload: dict[str, Any], is_stream: bool, target_desc: str) -> bool:
        headers, payload = prepare_request(endpoint, api_key, payload, target_desc)
        is_opencode = "opencode" in endpoint or target_desc.startswith("opencode/")

        data_bytes = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(endpoint, data=data_bytes, headers=headers, method="POST")

        try:
            resp = urllib.request.urlopen(req, timeout=min(120, max(5, self._request_deadline - time.monotonic())))
            if resp.status != 200:
                self._last_failover_err = f"{target_desc} retornou HTTP {resp.status}"
                return False

            tool_schemas = {
                t["function"]["name"]: t["function"].get("parameters")
                for t in (payload.get("tools") or [])
                if isinstance(t, dict) and isinstance(t.get("function"), dict) and t["function"].get("name")
            }

            if is_stream:
                self._stream_started = True
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()

                out_bytes = 0
                captured_usage = None

                if not tool_schemas:
                    while True:
                        line = resp.readline()
                        if not line:
                            break
                        out_bytes += len(line)
                        if b'"usage"' in line:
                            try:
                                s = line.decode('utf-8', errors='ignore')
                                if s.startswith('data: '):
                                    pj = json.loads(s[6:])
                                    if 'usage' in pj and isinstance(pj['usage'], dict):
                                        captured_usage = pj['usage']
                            except Exception:
                                pass
                        self.wfile.write(line)
                        self.wfile.flush()
                else:
                    tool_buf = ToolCallBuffer()
                    last_meta: Dict[str, Any] = {"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion.chunk", "created": int(time.time()), "model": payload.get("model", target_desc)}

                    def _flush_tc_calls(finish_reason: Optional[str] = None) -> None:
                        frame = tool_buf.flush(tool_schemas, last_meta, finish_reason)
                        if frame is not None:
                            self.wfile.write(sse_data(frame))
                            self.wfile.flush()

                    for chunk in stream_chunks(resp):
                        if not isinstance(chunk, dict):
                            continue
                        for k in ("id", "object", "created", "model"):
                            if chunk.get(k) is not None:
                                last_meta[k] = chunk[k]
                        if chunk.get("usage") and isinstance(chunk["usage"], dict):
                            captured_usage = chunk["usage"]
                        choices = chunk.get("choices") or []
                        if not choices:
                            self.wfile.write(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode("utf-8"))
                            self.wfile.flush()
                            continue
                        choice = choices[0] if isinstance(choices[0], dict) else {}
                        delta = dict(choice.get("delta") or {})
                        finish_reason = choice.get("finish_reason")
                        tool_buf.add(delta.pop("tool_calls", None))
                        if delta:
                            content = delta.get("content") or delta.get("reasoning_content") or ""
                            out_bytes += len(content)
                            passthrough = {**chunk, "choices": [{**choice, "delta": delta, "finish_reason": None if tool_buf.pending else finish_reason}]}
                            self.wfile.write(f"data: {json.dumps(passthrough, ensure_ascii=False)}\n\n".encode("utf-8"))
                            self.wfile.flush()
                        if finish_reason:
                            if tool_buf.pending:
                                _flush_tc_calls(finish_reason)
                            elif not delta:
                                self.wfile.write(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode("utf-8"))
                                self.wfile.flush()
                    _flush_tc_calls("tool_calls")
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                self.close_connection = True
                try:
                    from harness.config_manager import record_token_usage
                    raw_messages = payload.get("messages", [])
                    in_est = max(1, len(json.dumps(raw_messages, ensure_ascii=False)) // 4)
                    if captured_usage:
                        in_tok = captured_usage.get("prompt_tokens", in_est)
                        out_tok = captured_usage.get("completion_tokens", max(1, out_bytes // 4))
                    else:
                        in_tok = in_est
                        out_tok = max(1, out_bytes // 4) if out_bytes > 0 else 64
                    prov_key = target_desc.split('/', 1)[0]
                    record_token_usage(prov_key, payload.get('model', target_desc), in_tok, out_tok)
                except Exception:
                    pass
                return True
            elif is_opencode or "text/event-stream" in resp.headers.get("Content-Type", "").lower():
                content_parts: list[str] = []
                reasoning_parts: list[str] = []
                tc_buf_ns: Dict[int, Dict[str, Any]] = {}
                chunk_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
                model_name = payload.get("model", target_desc)
                finish_reason = "stop"
                for chunk in stream_chunks(resp):
                    if not isinstance(chunk, dict):
                        continue
                    chunk_id = chunk.get("id") or chunk_id
                    model_name = chunk.get("model") or model_name
                    for choice in chunk.get("choices") or []:
                        if not isinstance(choice, dict):
                            continue
                        if choice.get("finish_reason"):
                            finish_reason = choice["finish_reason"]
                        delta = choice.get("delta") or {}
                        if isinstance(delta.get("content"), str) and delta["content"]:
                            content_parts.append(delta["content"])
                        if isinstance(delta.get("reasoning_content"), str) and delta["reasoning_content"]:
                            reasoning_parts.append(delta["reasoning_content"])
                        for tc in delta.get("tool_calls") or []:
                            if not isinstance(tc, dict):
                                continue
                            idx = tc.get("index", 0)
                            entry = tc_buf_ns.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                            if tc.get("id"):
                                entry["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                entry["name"] += fn["name"]
                            if fn.get("arguments"):
                                entry["arguments"] += fn["arguments"]
                final_text = "".join(content_parts).strip() or "".join(reasoning_parts).strip()
                msg_obj: Dict[str, Any] = {"role": "assistant", "content": final_text or None}
                if tc_buf_ns:
                    msg_obj["tool_calls"] = [
                        {
                            "id": tc_buf_ns[idx]["id"] or f"call_{uuid.uuid4().hex[:12]}",
                            "type": "function",
                            "function": {
                                "name": tc_buf_ns[idx]["name"],
                                "arguments": normalize_tool_arguments(tc_buf_ns[idx]["arguments"], tool_schemas.get(tc_buf_ns[idx]["name"])),
                            },
                        }
                        for idx in sorted(tc_buf_ns.keys())
                    ]
                synthesized = {
                    "id": chunk_id,
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": model_name,
                    "choices": [{
                        "index": 0,
                        "message": msg_obj,
                        "finish_reason": finish_reason
                    }]
                }
                body = json.dumps(synthesized).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                try:
                    from harness.config_manager import record_token_usage
                    in_est = max(1, len(json.dumps(payload.get("messages", []))) // 4)
                    out_est = max(1, len(final_text) // 4)
                    prov_key = target_desc.split('/', 1)[0]
                    record_token_usage(prov_key, payload.get('model', target_desc), in_est, out_est)
                except Exception:
                    pass
                return True
            else:
                body = resp.read()
                try:
                    parsed_body = json.loads(body.decode("utf-8"))
                    changed_body = False
                    for ch in parsed_body.get("choices") or []:
                        msg = ch.get("message") or {}
                        if not msg.get("content") and isinstance(msg.get("reasoning_content"), str) and msg["reasoning_content"].strip() and not msg.get("tool_calls"):
                            msg["content"] = msg["reasoning_content"].strip()
                            changed_body = True
                        if tool_schemas:
                            for tc in msg.get("tool_calls") or []:
                                fn = tc.get("function") or {}
                                if fn.get("arguments"):
                                    fn["arguments"] = normalize_tool_arguments(fn["arguments"], tool_schemas.get(fn.get("name")))
                                    changed_body = True
                    if changed_body:
                        body = json.dumps(parsed_body, ensure_ascii=False).encode("utf-8")
                except Exception:
                    pass
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                try:
                    from harness.config_manager import record_token_usage
                    parsed_usage = None
                    try:
                        parsed_resp = json.loads(body.decode("utf-8"))
                        parsed_usage = parsed_resp.get("usage")
                    except Exception:
                        pass
                    in_est = max(1, len(json.dumps(payload.get("messages", []))) // 4)
                    out_est = max(1, len(body) // 4)
                    if parsed_usage and isinstance(parsed_usage, dict):
                        in_tok = parsed_usage.get("prompt_tokens", in_est)
                        out_tok = parsed_usage.get("completion_tokens", out_est)
                    else:
                        in_tok = in_est
                        out_tok = out_est
                    prov_key = target_desc.split('/', 1)[0]
                    record_token_usage(prov_key, payload.get('model', target_desc), in_tok, out_tok)
                except Exception:
                    pass
                return True

        except urllib.error.HTTPError as e:
            err_msg = read_http_error(e)
            if e.code in (401, 403):
                self._failed_providers.add(provider_key(target_desc))
            self._last_failover_err = f"{target_desc} falhou (HTTP {e.code}{format_error_detail(err_msg)})"
            return False
        except Exception as e:
            if self._stream_started:
                self.close_connection = True
                return True
            self._last_failover_err = f"{target_desc} erro: {e}"
            return False

    def _forward_responses_bridge(self, endpoint, api_key, chat_payload, requested_model, is_stream, target_desc):
        custom = chat_payload.pop('_custom_tools', [])
        raw_input_items = chat_payload.pop('_raw_input', [])
        headers, chat_payload = prepare_request(endpoint, api_key, chat_payload, target_desc)
        is_opencode = "opencode" in endpoint or target_desc.startswith("opencode/")
        request = urllib.request.Request(endpoint, data=json.dumps(chat_payload).encode(), headers=headers)
        upstream = None
        seq = 0
        def emit(name, data):
            nonlocal seq
            event = {'type': name, 'sequence_number': seq, **data}
            seq += 1
            self.wfile.write(f'event: {name}\ndata: {json.dumps(event)}\n\n'.encode())
            self.wfile.flush()
        try:
            upstream = urllib.request.urlopen(request, timeout=min(120, max(5, self._request_deadline - time.monotonic())))
            bridge = ResponseBridge(requested_model, custom)
            if is_stream:
                chunks = iter(stream_chunks(upstream))
                # Failover remains possible until meaningful output or active thinking starts.
                pending = []
                wait_start = time.monotonic()
                while not bridge.items:
                    try:
                        chunk = next(chunks)
                    except StopIteration:
                        if bridge.has_activity:
                            break
                        raise
                    pending.extend(bridge.consume(chunk))
                    if bridge.has_activity and (time.monotonic() - wait_start) >= 1.5:
                        break
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Cache-Control', 'no-cache')
                self.send_header('Connection', 'close')
                self.end_headers()
                self._stream_started = True
                last_emit = time.monotonic()
                for name, data in bridge.initial() + pending:
                    emit(name, data)
                    last_emit = time.monotonic()
                for chunk in chunks:
                    evs = bridge.consume(chunk)
                    if evs:
                        for name, data in evs:
                            emit(name, data)
                        last_emit = time.monotonic()
                    elif (time.monotonic() - last_emit) >= 2.0:
                        self.wfile.write(b'event: response.heartbeat\ndata: {"type":"response.heartbeat"}\n\n')
                        self.wfile.flush()
                        last_emit = time.monotonic()
                for name, data in bridge.complete():
                    emit(name, data)
                self.close_connection = True
            elif is_opencode or "text/event-stream" in upstream.headers.get("Content-Type", "").lower():
                for chunk in stream_chunks(upstream):
                    bridge.consume(chunk)
                bridge.complete()
                body = json.dumps(bridge.response).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                chunk = json.loads(upstream.read())
                if 'error' in chunk:
                    raise ValueError('Erro retornado pelo provedor')
                bridge.consume(chunk)
                bridge.complete()
                body = json.dumps(bridge.response).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            _save_response_state(bridge.response.get('id'), raw_input_items + list(bridge.response.get('output', [])))
            try:
                from harness.config_manager import record_token_usage
                u = getattr(bridge, "usage", None) or {}
                in_tok = u.get("input_tokens") or max(1, len(json.dumps(chat_payload.get("messages", []))) // 4)
                out_tok = u.get("output_tokens") or 50
                record_token_usage(target_desc.split('/', 1)[0], chat_payload.get('model', target_desc), in_tok, out_tok)
            except Exception:
                pass
            return True
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
            return True
        except Exception as exc:
            code = getattr(exc, 'code', None)
            err_msg = read_http_error(exc) if isinstance(exc, urllib.error.HTTPError) else ""
            if code in (401, 403):
                self._failed_providers.add(provider_key(target_desc))
            detail = format_error_detail(err_msg)
            self._last_failover_err = f'{target_desc}: HTTP {code}{detail}' if code else f'{target_desc}: {type(exc).__name__}'
            if self._stream_started:
                try:
                    emit('response.failed', {'response': {**bridge.response, 'status': 'failed', 'error': {'code': 'upstream_error', 'message': 'Stream do provedor interrompido'}}})
                except OSError:
                    pass
                self.close_connection = True
                return True
            return False
        finally:
            if upstream is not None:
                upstream.close()

    def _send_json_error(self, code: int, msg: str):
        err_body = json.dumps({
            "error": {
                "message": msg,
                "type": "free_codex_fallback_error",
                "code": code
            }
        }).encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(err_body)))
            self.end_headers()
            self.wfile.write(err_body)
        except Exception:
            pass

_server_instance: Optional[ThreadingHTTPServer] = None
_server_thread: Optional[threading.Thread] = None

def start_embedded_proxy(host: str = "127.0.0.1", port: int = 10100) -> bool:
    """Inicia o proxy HTTP em background em uma thread daemon."""
    global _server_instance, _server_thread

    # Testa se a porta já está respondendo ao nosso proxy
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/healthz", timeout=0.8) as r:
            info = json.loads(r.read())
            if r.status == 200 and info.get('proxy') == 'free-codex-fallback-native' and info.get('version') == PROXY_VERSION:
                return True
    except Exception:
        pass

    try:
        _server_instance = ThreadingHTTPServer((host, port), ProxyRequestHandler)
        _server_thread = threading.Thread(target=_server_instance.serve_forever, daemon=True)
        _server_thread.start()
        return True
    except Exception:
        return False

def stop_embedded_proxy():
    global _server_instance
    if _server_instance:
        try:
            _server_instance.shutdown()
            _server_instance.server_close()
        except Exception:
            pass
        _server_instance = None
