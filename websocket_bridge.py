"""Codex response.create WebSocket transport over the tested HTTP/SSE routes."""
import json
import urllib.request
import urllib.error
from wsproto import WSConnection, ConnectionType
from wsproto.events import AcceptConnection, Request, TextMessage, BytesMessage, Ping, CloseConnection

MAX_BODY = 32 * 1024 * 1024

def serve_websocket(handler):
    connection = WSConnection(ConnectionType.SERVER)
    request = f'GET {handler.path} HTTP/1.1\r\n' + ''.join(f'{k}: {v}\r\n' for k, v in handler.headers.items()) + '\r\n'
    connection.receive_data(request.encode('latin-1'))
    for event in connection.events():
        if isinstance(event, Request):
            handler.connection.sendall(connection.send(AcceptConnection()))
    handler.close_connection = True
    handler.connection.settimeout(120)
    fragments = []
    size = 0
    last_id = None
    history = []
    def send(value):
        handler.connection.sendall(connection.send(TextMessage(data=json.dumps(value))))
    def error(message, status=400):
        observe({'phase': 'error', 'status': status, 'message': message})
        send({'type': 'error', 'status': status, 'error': {'type': 'invalid_request_error', 'code': 'invalid_request', 'message': message}})
    def observe(value):
        callback = getattr(handler.server, 'observe_websocket', None)
        if callback:
            callback(value)
    try:
        while True:
            incoming = handler.rfile.read1(65536)
            if not incoming:
                return
            connection.receive_data(incoming)
            for event in connection.events():
                if isinstance(event, Ping):
                    handler.connection.sendall(connection.send(event.response()))
                elif isinstance(event, CloseConnection):
                    handler.connection.sendall(connection.send(event.response()))
                    return
                elif isinstance(event, BytesMessage):
                    error('Envie mensagens JSON em texto')
                    return
                elif isinstance(event, TextMessage):
                    size += len(event.data.encode('utf-8'))
                    if size > MAX_BODY:
                        error('Mensagem excede o limite')
                        return
                    fragments.append(event.data)
                    if not event.message_finished:
                        continue
                    try:
                        payload = json.loads(''.join(fragments))
                    except ValueError:
                        error('JSON invalido')
                        fragments, size = [], 0
                        continue
                    fragments, size = [], 0
                    observe({'phase': 'request', 'type': payload.get('type') if isinstance(payload, dict) else None, 'model': payload.get('model') if isinstance(payload, dict) else None, 'previous': bool(payload.get('previous_response_id')) if isinstance(payload, dict) else False})
                    if not isinstance(payload, dict) or payload.get('type') != 'response.create':
                        error('Tipo esperado: response.create')
                        continue
                    payload = {k: v for k, v in payload.items() if k not in ('type', 'generate')}
                    previous = payload.pop('previous_response_id', None)
                    raw_input = payload.get('input', [])
                    if isinstance(raw_input, str):
                        raw_input = [{'role': 'user', 'content': raw_input}]
                    if not isinstance(raw_input, list):
                        error('input deve ser texto ou lista')
                        continue
                    if previous:
                        if previous != last_id:
                            error('Resposta anterior ausente nesta conexao; envie o historico completo')
                            continue
                        raw_input = history + raw_input
                    payload['input'] = raw_input
                    payload['stream'] = True
                    body = json.dumps(payload).encode('utf-8')
                    if len(body) > MAX_BODY:
                        error('Historico excede o limite; abra uma nova conversa')
                        continue
                    headers = {k: v for k, v in handler.headers.items() if k.lower() in ('authorization', 'chatgpt-account-id', 'user-agent', 'originator', 'openai-beta', 'session_id', 'session-id', 'thread-id', 'x-client-request-id') or k.lower().startswith(('x-codex-', 'x-openai-', 'x-oai-', 'x-responsesapi-'))}
                    headers['Content-Type'] = 'application/json'
                    req = urllib.request.Request(f'http://127.0.0.1:{handler.server.server_port}/v1/responses', data=body, headers=headers)
                    try:
                        output_items = {}
                        with urllib.request.urlopen(req, timeout=100) as response:
                            for line in response:
                                if line.startswith(b'data: '):
                                    data = line[6:].strip()
                                    if data == b'[DONE]':
                                        continue
                                    item = json.loads(data)
                                    if item.get('type') == 'response.output_item.done':
                                        output_items[item.get('output_index', len(output_items))] = item['item']
                                    if item.get('type') == 'response.completed':
                                        result = item.get('response', {})
                                        observe({'phase': 'completed', 'output_types': [entry.get('type') for entry in result.get('output', [])]})
                                        output = result.get('output') or [output_items[index] for index in sorted(output_items)]
                                        last_id = result.get('id')
                                        if any(isinstance(entry, dict) and entry.get('type') == 'compaction_trigger' for entry in raw_input):
                                            history = output
                                        else:
                                            history = raw_input + output
                                    send(item)
                                    if item.get('type') in ('response.completed', 'response.failed', 'response.incomplete', 'error'):
                                        break
                    except urllib.error.HTTPError as exc:
                        with exc:
                            try:
                                details = json.loads(exc.read(MAX_BODY)).get('error', {})
                            except ValueError:
                                details = {}
                        error(details.get('message', f'HTTP {exc.code}'), exc.code)
                    except (ValueError, OSError):
                        error('Conexao de inferencia interrompida')
    except Exception:
        # A disconnected peer must never receive a second HTTP response.
        return
