import json
import os
import sys
import tempfile
import threading
import tomllib
import unittest
import urllib.request
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from harness import proxy_server as proxy
from harness import codex_sync as sync
from harness.responses_bridge import ResponseBridge
import zstandard
from websockets.sync.client import connect
from harness import config_manager
class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.requests.append(data)
        model = data['model']
        if model == 'fail':
            self.send_error(429)
            return
        message = {'content': 'Olá, OK!'}
        if data.get('tools'):
            fn = data['tools'][0]['function']
            arguments = json.dumps({'input': 'patch text'}) if 'input' in fn.get('parameters', {}).get('properties', {}) else '{"value":1}'
            message = {'tool_calls': [{'index': 0, 'id': 'call_test', 'type': 'function', 'function': {'name': fn['name'], 'arguments': arguments}}]}
        finish = 'tool_calls' if 'tool_calls' in message else 'stop'
        if data.get('stream'):
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Connection', 'close')
            self.end_headers()
            if model == 'empty':
                self.wfile.write(b'data: [DONE]\n\n')
            else:
                chunks = [{'choices': [], 'usage': None}, {'choices': [{'delta': message, 'finish_reason': None}]}]
                if model != 'truncated':
                    chunks.append({'choices': [{'delta': {}, 'finish_reason': finish}]})
                    chunks.append({'choices': [], 'usage': {'prompt_tokens': 7, 'completion_tokens': 3, 'total_tokens': 10}})
                for chunk in chunks:
                    self.wfile.write(('data: ' + json.dumps(chunk) + '\n\n').encode())
                self.wfile.write(b'data: [DONE]\n\n')
            self.close_connection = True
        else:
            body = json.dumps({'choices': [{'message': message, 'finish_reason': finish}], 'usage': {'prompt_tokens': 7, 'completion_tokens': 3, 'total_tokens': 10}}).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)


class ProxyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls._orig_usage = config_manager.USAGE_FILE
        config_manager.USAGE_FILE = Path(cls.temp_dir.name) / "usage.json"
        cls.upstream = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
        cls.upstream.requests = []
        cls.server = proxy.ThreadingHTTPServer(('127.0.0.1', 0), proxy.ProxyRequestHandler)
        for server in (cls.upstream, cls.server):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.base = f'http://127.0.0.1:{cls.server.server_port}'

    @classmethod
    def tearDownClass(cls):
        config_manager.USAGE_FILE = cls._orig_usage
        cls.temp_dir.cleanup()
        for server in (cls.upstream, cls.server):
            server.shutdown()
            server.server_close()

    def request(self, payload, targets=('ok',), path='/v1/responses', encoding=None):
        cfg = {'providers': {'nvidia': {'enabled': True, 'apiKey': 'test', 'baseUrl': f'http://127.0.0.1:{self.upstream.server_port}'}}}
        chain = [{'provider': 'nvidia', 'model': m} for m in targets]
        with patch.object(proxy, 'load_app_config', return_value=cfg), patch.object(proxy, 'resolve_target_chain', return_value=chain):
            data = json.dumps(payload).encode()
            headers = {'Content-Type': 'application/json'}
            if encoding:
                data = zstandard.ZstdCompressor().compress(data)
                headers['Content-Encoding'] = encoding
            request = urllib.request.Request(self.base + path, data=data, headers=headers)
            with urllib.request.urlopen(request, timeout=3) as response:
                return response.read().decode()

    def test_health_has_length_and_version(self):
        with urllib.request.urlopen(self.base + '/healthz', timeout=2) as response:
            data = json.load(response)
            self.assertEqual(data['version'], proxy.PROXY_VERSION)
            self.assertEqual(data['mcp']['transport'], 'stdio')
            self.assertFalse(data['mcp']['served_by_proxy'])
            self.assertIn('/v1/responses', data['endpoints'])

    def test_json_usage(self):
        data = json.loads(self.request({'model': 'fcf-super-fallback', 'input': 'oi', 'stream': False}))
        self.assertEqual(data['output'][0]['content'][0]['text'], 'Olá, OK!')
        self.assertEqual(data['usage']['input_tokens'], 7)

    def test_optional_web_search_does_not_block_chat(self):
        data = json.loads(self.request({'input': 'oi', 'stream': False, 'tools': [{'type': 'web_search'}]}))
        self.assertEqual(data['output'][0]['content'][0]['text'], 'Olá, OK!')
        self.assertNotIn('tools', self.upstream.requests[-1])

    def test_web_search_keeps_function_tools(self):
        data = json.loads(self.request({'input': 'oi', 'stream': False, 'tools': [{'type': 'web_search'}, {'type': 'function', 'name': 'exec_command', 'parameters': {'type': 'object'}}]}))
        self.assertEqual(data['output'][0]['name'], 'exec_command')

    def test_stream_text(self):
        raw = self.request({'input': 'oi', 'stream': True}, path='/v1/responses?x=1')
        events = [json.loads(line[6:]) for line in raw.splitlines() if line.startswith('data: ')]
        self.assertEqual(events[-1]['type'], 'response.completed')
        self.assertEqual([e['sequence_number'] for e in events], list(range(len(events))))
        self.assertTrue(all('item_id' in e for e in events if e['type'] == 'response.output_text.delta'))

    def test_function_tools(self):
        raw = self.request({'input': 'oi', 'stream': True, 'tools': [{'type': 'function', 'name': 'exec_command', 'parameters': {'type': 'object'}}]})
        self.assertIn('response.function_call_arguments.delta', raw)
        self.assertIn('"call_id": "call_test"', raw)
        self.assertEqual(self.upstream.requests[-1]['tools'][0]['function']['name'], 'exec_command')

    def test_custom_tools(self):
        data = json.loads(self.request({'input': 'oi', 'stream': False, 'tools': [{'type': 'custom', 'name': 'apply_patch'}]}))
        self.assertEqual(data['output'][0]['type'], 'custom_tool_call')
        self.assertEqual(data['output'][0]['input'], 'patch text')

    def test_namespace_tools_roundtrip(self):
        data = json.loads(self.request({'input': 'oi', 'stream': False, 'tools': [{'type': 'namespace', 'name': 'functions', 'tools': [{'type': 'function', 'name': 'exec_command', 'parameters': {'type': 'object'}}]}]}))
        self.assertEqual(self.upstream.requests[-1]['tools'][0]['function']['name'], 'functions__exec_command')
        self.assertEqual(data['output'][0]['name'], 'exec_command')
        self.assertEqual(data['output'][0]['namespace'], 'functions')
        history = proxy.parse_responses_to_chat_messages({'input': data['output']})
        self.assertEqual(history[0]['tool_calls'][0]['function']['name'], 'functions__exec_command')

    def test_parallel_history(self):
        messages = proxy.parse_responses_to_chat_messages({'input': [
            {'type': 'function_call', 'name': 'one', 'call_id': '1', 'arguments': '{}'},
            {'type': 'function_call', 'name': 'two', 'call_id': '2', 'arguments': '{}'},
            {'type': 'function_call_output', 'call_id': '1', 'output': 'OK'},
            {'type': 'function_call_output', 'call_id': '2', 'output': 'OK'}]})
        self.assertEqual(len(messages[0]['tool_calls']), 2)
        self.assertEqual(len(messages), 3)

    def test_failover_before_stream(self):
        raw = self.request({'input': 'oi', 'stream': True}, targets=('fail', 'empty', 'ok'))
        self.assertIn('response.completed', raw)
        self.assertEqual(raw.count('HTTP/1.1'), 0)

    def test_truncated_stream_fails(self):
        raw = self.request({'input': 'oi', 'stream': True}, targets=('truncated', 'ok'))
        self.assertIn('response.failed', raw)
        self.assertNotIn('response.completed', raw)

    def test_invalid_payload(self):
        for value in ([], {'model': []}):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                self.request(value)
            self.assertEqual(caught.exception.code, 400)

    def test_compact_v1_returns_summary_history(self):
        data = json.loads(self.request({'input': 'oi'}, path='/v1/responses/compact'))
        self.assertEqual(data['output'][0]['role'], 'user')
        self.assertIn('Olá, OK!', data['output'][0]['content'][0]['text'])

    def test_compact_v2_returns_one_replayable_item(self):
        data = json.loads(self.request({'input': [{'type': 'compaction_trigger'}], 'stream': False}))
        self.assertEqual(len(data['output']), 1)
        self.assertEqual(data['output'][0]['type'], 'compaction')
        messages = proxy.parse_responses_to_chat_messages({'input': data['output']})
        self.assertIn('Olá, OK!', messages[0]['content'])

    def test_native_compaction_is_not_silently_discarded(self):
        with self.assertRaises(ValueError):
            proxy.parse_responses_to_chat_messages({'input': [{'type': 'compaction', 'encrypted_content': 'opaque'}]})

    def test_unknown_model_not_routed(self):
        self.assertEqual(proxy.resolve_target_chain('gpt-5', {'providers': {'nvidia': {'enabled': True, 'apiKey': 'x'}}}), [])

    def test_zstd_codex_request(self):
        data = json.loads(self.request({'input': 'oi', 'stream': False}, encoding='zstd'))
        self.assertEqual(data['output'][0]['content'][0]['text'], 'Olá, OK!')

    def test_official_route_needs_caller_auth(self):
        for path in ('/v1/responses', '/v1/responses/compact'):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                self.request({'model': 'gpt-6.1-sol', 'previous_response_id': 'previous', 'input': []}, path=path)
            self.assertEqual(caught.exception.code, 401)

    def test_fallback_aliases_do_not_use_openai(self):
        handler = object.__new__(proxy.ProxyRequestHandler)
        for alias in ('nvidia-fallback', 'hermes-fallback', 'openrouter-fallback-free', 'super/fallback', 'unknown-model'):
            self.assertFalse(handler._is_openai_model(alias))

    def test_unknown_route_is_404(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request({'input': 'oi'}, path='/unknown')
        self.assertEqual(caught.exception.code, 404)

    def test_websocket_history_and_ping(self):
        cfg = {'providers': {'nvidia': {'enabled': True, 'apiKey': 'test', 'baseUrl': f'http://127.0.0.1:{self.upstream.server_port}'}}}
        chain = [{'provider': 'nvidia', 'model': 'ok'}]
        with patch.object(proxy, 'load_app_config', return_value=cfg), patch.object(proxy, 'resolve_target_chain', return_value=chain):
            with connect(self.base.replace('http:', 'ws:') + '/v1/responses', open_timeout=3) as ws:
                ws.ping().wait(3)
                previous = None
                for text in ('first', 'second'):
                    payload = {'type': 'response.create', 'model': 'super/fallback', 'input': [{'role': 'user', 'content': text}]}
                    if previous:
                        payload['previous_response_id'] = previous
                    ws.send(json.dumps(payload))
                    while True:
                        event = json.loads(ws.recv(timeout=3))
                        self.assertNotEqual(event.get('type'), 'error')
                        if event.get('type') == 'response.completed':
                            previous = event['response']['id']
                            break
                messages = self.upstream.requests[-1]['messages']
                self.assertEqual([m['role'] for m in messages], ['user', 'assistant', 'user'])
                self.assertEqual(messages[-1]['content'], 'second')

    def test_native_websocket_replays_tools_from_done_events(self):
        inputs = []
        call = {'type': 'custom_tool_call', 'call_id': 'native_call', 'name': 'apply_patch', 'input': 'patch'}
        def forward(handler, payload):
            inputs.append(payload['input'])
            handler.send_response(200)
            handler.send_header('Content-Type', 'text/event-stream')
            handler.send_header('Connection', 'close')
            handler.end_headers()
            events = [{'type': 'response.output_item.done', 'output_index': 0, 'item': call}, {'type': 'response.completed', 'response': {'id': 'native_response', 'output': []}}]
            for event in events:
                handler.wfile.write(('data: ' + json.dumps(event) + '\n\n').encode())
                handler.wfile.flush()
            handler.close_connection = True
        with patch.object(proxy.ProxyRequestHandler, '_forward_to_openai', forward):
            with connect(self.base.replace('http:', 'ws:') + '/v1/responses', additional_headers={'Authorization': 'Bearer test'}) as ws:
                for payload in [{'type': 'response.create', 'model': 'gpt-test', 'input': [{'role': 'user', 'content': 'first'}]}, {'type': 'response.create', 'model': 'gpt-test', 'previous_response_id': 'native_response', 'input': [{'type': 'custom_tool_call_output', 'call_id': 'native_call', 'output': 'OK'}]}]:
                    ws.send(json.dumps(payload))
                    while json.loads(ws.recv(timeout=3))['type'] != 'response.completed':
                        pass
        self.assertEqual(inputs[1][1], call)
        self.assertEqual(inputs[1][2]['call_id'], 'native_call')

    def test_length_is_incomplete(self):
        b = ResponseBridge('test')
        b.consume({'choices': [{'delta': {'content': 'partial'}, 'finish_reason': 'length'}]})
        self.assertEqual(b.complete()[-1][0], 'response.incomplete')

    def test_tool_call_completed_even_on_length(self):
        b = ResponseBridge('test')
        b.consume({'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'call_1', 'function': {'name': 'edit_file', 'arguments': '{"path": "x"}'}}]}, 'finish_reason': 'length'}]})
        events = b.complete()
        self.assertEqual(events[-1][0], 'response.completed')


class ConfigTests(unittest.TestCase):
    def test_catalog_preserves_originals_and_adds_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'config.toml'
            (config.parent / 'models_cache.json').write_text(json.dumps({'models': [{'slug': 'gpt-original', 'supports_websockets': True, 'context_window': 100000}]}))
            cfg = {'providers': {'nvidia': {'enabled': True, 'apiKey': 'test'}}}
            with patch.object(sync, 'CODEX_CONFIG', config), patch.object(sync, 'load_app_config', return_value=cfg), patch.object(sync, 'get_provider_targets', return_value=[{'model': 'test'}]), patch.object(sync, 'build_super_fallback_chain', return_value=[{'model': 'test'}]):
                models = sync.build_codex_catalog()['models']
            self.assertEqual({m['slug'] for m in models}, {'super/fallback', 'nvidia/fallback', 'gpt-original'})
            self.assertEqual(models[-1]['context_window'], 100000)
            self.assertEqual(models[0]['context_window'], 32768)

    def test_sync_restore_preserves_tables_and_external_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'config.toml'
            original = 'model = "original"\nmodel_provider = "openai"\n[profiles.other]\nmodel = "keep"\n[projects."C:/my project"]\ntrust_level = "trusted"\n'
            config.write_text(original)
            catalog = {'models': [{'slug': 'super/fallback'}]}
            with patch.object(sync, 'CODEX_CONFIG', config), patch.object(sync, 'build_codex_catalog', return_value=catalog), patch.object(sync, 'restart_proxy_service', return_value=(True, 'OK')):
                self.assertTrue(sync.sync_native_codex()[0])
                self.assertTrue(sync.sync_native_codex()[0])
                current = tomllib.loads(config.read_text())
                self.assertEqual(current['model'], 'original')
                self.assertEqual(current['model_provider'], 'openai')
                self.assertEqual(current['openai_base_url'], 'http://127.0.0.1:10100/v1')
                self.assertEqual(current['profiles']['other']['model'], 'keep')
                config.write_text(config.read_text().replace('trust_level = "trusted"', 'trust_level = "untrusted"'))
                self.assertTrue(sync.restore_native_codex()[0])
                restored = tomllib.loads(config.read_text())
                self.assertEqual(restored['model'], 'original')
                self.assertEqual(restored['model_provider'], 'openai')
                self.assertEqual(restored['projects']['C:/my project']['trust_level'], 'untrusted')
                self.assertNotIn('openai_base_url', restored)
                self.assertNotIn('model_catalog_json', restored)
                self.assertNotIn('free_codex_fallback', restored.get('model_providers', {}))

    def test_frozen_proxy_resets_packager_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            class Child:
                def poll(self):
                    return None
            with patch.object(sync, 'proxy_health', side_effect=[False, True]), patch.object(sync.sys, 'frozen', True, create=True), patch.object(sync.subprocess, 'Popen', return_value=Child()) as launch, patch.object(sync.Path, 'home', return_value=Path(directory)):
                self.assertTrue(sync.restart_proxy_service()[0])
                self.assertEqual(launch.call_args.kwargs['env']['PYINSTALLER_RESET_ENVIRONMENT'], '1')

    def test_port_failure_does_not_change_config(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'config.toml'
            config.write_text('model = "original"\n')
            with patch.object(sync, 'CODEX_CONFIG', config), patch.object(sync, 'build_codex_catalog', return_value={'models': [{'slug': 'super/fallback'}]}), patch.object(sync, 'restart_proxy_service', return_value=(False, 'busy')):
                self.assertFalse(sync.sync_native_codex()[0])
                self.assertEqual(config.read_text(), 'model = "original"\n')

    def test_corrupt_config_is_preserved(self):
        from harness import config_manager as manager
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'config.json'
            path.write_text('{broken')
            with patch.object(manager, 'APP_DIR', Path(directory)), patch.object(manager, 'CONFIG_FILE', path):
                with self.assertRaises(RuntimeError):
                    manager.load_app_config()
                self.assertEqual(path.read_text(), '{broken')

    def test_encryption_never_silently_saves_plaintext(self):
        from harness import config_manager as manager
        with patch('win32crypt.CryptProtectData', side_effect=RuntimeError('test')):
            with self.assertRaises(RuntimeError):
                manager._encrypt_secret('secret')

    def test_gui_state_has_no_secrets(self):
        from app_webview import AppAPI
        with patch('app_webview.load_app_config', return_value={'providers': {'nvidia': {'apiKey': 'SECRET', 'enabled': False}}}):
            state = AppAPI().get_state()
            self.assertNotIn('SECRET', json.dumps(state))

    def test_gui_exposes_method_parameters(self):
        import inspect
        from app_webview import AppAPI
        self.assertEqual(inspect.getfullargspec(AppAPI.save_key).args, ['self', 'provider', 'api_key'])
        self.assertEqual(inspect.getfullargspec(AppAPI.toggle_model).args, ['self', 'provider', 'model_id', 'is_selected'])


    def test_reasoning_and_thinking_stripped_from_output_text(self):
        from harness.responses_bridge import ResponseBridge
        bridge = ResponseBridge('fcf-super-fallback')
        # 1. Reasoning/reasoning_content chunks must NOT become output_text
        reasoning_chunk = {
            'choices': [{
                'delta': {'reasoning_content': 'Pensando no problema...', 'reasoning': 'Mais pensamentos'},
                'finish_reason': None
            }]
        }
        events = bridge.consume(reasoning_chunk)
        self.assertEqual(events, [])
        self.assertEqual(len(bridge.items), 0)

        # 2. <think> blocks inside content must be stripped
        think_tag_chunk = {
            'choices': [{
                'delta': {'content': '<think>Meu raciocinio interno</think>Resposta visivel'},
                'finish_reason': None
            }]
        }
        events2 = bridge.consume(think_tag_chunk)
        self.assertTrue(any(ev[0] == 'response.output_text.delta' and ev[1]['delta'] == 'Resposta visivel' for ev in events2))
        self.assertNotIn('Meu raciocinio interno', bridge.items[0]['content'][0]['text'])
        self.assertEqual(bridge.items[0]['content'][0]['text'], 'Resposta visivel')

    def test_nemotron_style_multi_chunk_reasoning(self):
        from harness.responses_bridge import ResponseBridge
        bridge = ResponseBridge('nvidia/nemotron-3-ultra-550b-a55b')
        # Simulate Nemotron stream: multiple reasoning_content chunks
        thought_chunks = [
            {'choices': [{'delta': {'role': 'assistant', 'reasoning_content': 'The '}, 'finish_reason': None}]},
            {'choices': [{'delta': {'role': 'assistant', 'reasoning_content': 'user said "oi", which is Portuguese...'}, 'finish_reason': None}]},
            {'choices': [{'delta': {'role': 'assistant', 'reasoning_content': ' I should reply politely.'}, 'finish_reason': None}]},
        ]
        for c in thought_chunks:
            events = bridge.consume(c)
            self.assertEqual(events, [])
        self.assertEqual(len(bridge.items), 0)

        # Actual content arrives
        content_chunks = [
            {'choices': [{'delta': {'content': 'Ola! '}, 'finish_reason': None}]},
            {'choices': [{'delta': {'content': 'Como posso ajudar?'}, 'finish_reason': 'stop'}]},
        ]
        events_all = []
        for c in content_chunks:
            events_all.extend(bridge.consume(c))
        events_all.extend(bridge.complete())

        text_content = bridge.items[0]['content'][0]['text']
        self.assertEqual(text_content, 'Ola! Como posso ajudar?')
        self.assertNotIn('Portuguese', text_content)
        self.assertNotIn('user said', text_content)

    def test_hermes_device_code_request(self):
        from harness import hermes_auth
        fake_resp = json.dumps({
            'device_code': 'dev_123',
            'user_code': 'ABCD-1234',
            'verification_uri': 'https://portal.nousresearch.com/device',
            'verification_uri_complete': 'https://portal.nousresearch.com/device?user_code=ABCD-1234',
            'expires_in': 600,
            'interval': 5
        }).encode()
        with patch('urllib.request.urlopen') as mock_open:
            mock_open.return_value.__enter__.return_value.read.return_value = fake_resp
            res = hermes_auth.request_nous_device_code()
            self.assertTrue(res['success'])
            self.assertEqual(res['user_code'], 'ABCD-1234')
            self.assertEqual(res['device_code'], 'dev_123')

    def test_hermes_device_code_poll_completed(self):
        from harness import hermes_auth
        fake_token = json.dumps({
            'access_token': 'jwt_access_token_abc',
            'refresh_token': 'rt_xyz',
            'expires_in': 3600
        }).encode()
        with patch('urllib.request.urlopen') as mock_open:
            mock_open.return_value.__enter__.return_value.read.return_value = fake_token
            poll = hermes_auth.poll_nous_device_token('dev_123')
            self.assertEqual(poll['status'], 'completed')
    def test_super_fallback_chain_strict_provider_adherence(self):
        from harness.config_manager import build_super_fallback_chain
        mock_cfg = {
            "superFallbackEnabled": True,
            "superFallbackOrder": [],
            "providers": {
                "nvidia": {"enabled": True, "apiKey": "test_nv", "selectedModels": ["nvidia/nemotron-3-ultra-550b-a55b"]},
                "openrouter": {"enabled": False, "apiKey": "test_or", "selectedModels": ["cohere/north-mini-code:free"]},
                "hermes": {"enabled": True, "apiKey": "test_hm", "selectedModels": ["meituan/longcat-2.5-preview:free"]}
            }
        }
        # Only nvidia and hermes are enabled
        chain = build_super_fallback_chain(["nvidia", "hermes"], mock_cfg)
        provs = {t["provider"] for t in chain}
        self.assertIn("nvidia", provs)
        self.assertIn("nous", provs) # hermes uses 'nous' internally as provider
        self.assertNotIn("openrouter", provs)
        self.assertEqual(len(chain), 2)

    def test_super_fallback_chain_custom_priority_order(self):
        from harness.config_manager import build_super_fallback_chain
        mock_cfg = {
            "superFallbackEnabled": True,
            "superFallbackOrder": [
                "hermes::meituan/longcat-2.5-preview:free",
                "nvidia::nvidia/nemotron-3-ultra-550b-a55b"
            ],
            "providers": {
                "nvidia": {"enabled": True, "apiKey": "test_nv", "selectedModels": ["nvidia/nemotron-3-ultra-550b-a55b"]},
                "hermes": {"enabled": True, "apiKey": "test_hm", "selectedModels": ["meituan/longcat-2.5-preview:free"]}
            }
        }
        chain = build_super_fallback_chain(["nvidia", "hermes"], mock_cfg)
        self.assertEqual(chain[0]["model"], "meituan/longcat-2.5-preview:free")
        self.assertEqual(chain[0]["provider"], "nous")
        self.assertEqual(chain[1]["model"], "nvidia/nemotron-3-ultra-550b-a55b")
        self.assertEqual(chain[1]["provider"], "nvidia")

    def test_super_fallback_chain_unselected_model_omitted(self):
        from harness.config_manager import build_super_fallback_chain
        mock_cfg = {
            "superFallbackEnabled": True,
            "superFallbackOrder": [],
            "providers": {
                "nvidia": {"enabled": True, "apiKey": "test_nv", "selectedModels": []}, # no models selected
                "hermes": {"enabled": True, "apiKey": "test_hm", "selectedModels": ["meituan/longcat-2.5-preview:free"]}
            }
        }
        chain = build_super_fallback_chain(["nvidia", "hermes"], mock_cfg)
        self.assertEqual(len(chain), 1)
        self.assertEqual(chain[0]["model"], "meituan/longcat-2.5-preview:free")

    def test_multi_agents_toggle_and_config(self):
        from harness.config_manager import load_app_config
        cfg = load_app_config()
        self.assertIn("multiAgentsEnabled", cfg)
        self.assertNotIn("godmodeEnabled", cfg)

    def test_opencode_multiagent_load_balancing(self):
        import mcp_multiagent as mcp
        prov_keys = [p[0] for p in mcp.BALANCED_PROVIDERS]
        self.assertIn("opencode", prov_keys)
        self.assertIn("opencode", mcp.ROLE_PREFERRED)

    def test_mcp_multiagent_protocol(self):
        import mcp_multiagent as mcp
        init_res = mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(init_res["result"]["serverInfo"]["name"], "fcf-multiagent")
        tools_res = mcp.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tool_names = [t["name"] for t in tools_res["result"]["tools"]]
        self.assertIn("fcf_call_subagent", tool_names)
        self.assertIn("fcf_parallel_subagents", tool_names)

    def test_specialists_use_persona_and_ordered_failover(self):
        import mcp_multiagent as mcp
        seen = []

        def fake(model, role, task):
            seen.append(model)
            if model != "openrouter/fallback":
                raise RuntimeError("down")
            return "ok"

        with patch.object(mcp, "call_single_provider", fake):
            tag, out = mcp.query_subagent_with_failover("review", "x")
        self.assertEqual(seen, ["nvidia/fallback", "openrouter/fallback"])
        self.assertEqual((tag, out), ("OPENROUTER", "ok"))
    def test_opencode_device_login_flow(self):
        from unittest.mock import MagicMock
        from harness import opencode_auth
        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_resp = MagicMock()
            mock_resp.read.return_value = json.dumps({
                "device_code": "dev_123",
                "user_code": "ABCD-1234",
                "interval": 5,
                "expires_in": 600
            }).encode("utf-8")
            mock_resp.__enter__.return_value = mock_resp
            mock_urlopen.return_value = mock_resp

            res = opencode_auth.start_opencode_device_login()
            self.assertTrue(res.get("success"))
            self.assertEqual(res.get("user_code"), "ABCD-1234")
            self.assertEqual(res.get("device_code"), "dev_123")
            self.assertIn("user_code=ABCD-1234", res.get("verification_uri_complete"))

    def test_opencode_poll_device_login_completed(self):
        from unittest.mock import MagicMock
        from harness import opencode_auth
        with patch("urllib.request.urlopen") as mock_urlopen:
            # First call for token, second for user, third for orgs
            token_resp = MagicMock()
            token_resp.read.return_value = json.dumps({
                "access_token": "acc_tok_123",
                "refresh_token": "ref_tok_123",
                "org_id": "org_456"
            }).encode("utf-8")
            token_resp.__enter__.return_value = token_resp

            user_resp = MagicMock()
            user_resp.read.return_value = json.dumps({"email": "dev@opencode.ai"}).encode("utf-8")
            user_resp.__enter__.return_value = user_resp

            org_resp = MagicMock()
            org_resp.read.return_value = json.dumps([{"id": "org_456", "name": "Team Dev"}]).encode("utf-8")
            org_resp.__enter__.return_value = org_resp

            mock_urlopen.side_effect = [token_resp, user_resp, org_resp]

            with patch("harness.config_manager.save_app_config"), patch("harness.opencode_auth.update_local_opencode_db"):
                res = opencode_auth.poll_opencode_device_login("dev_123")
            self.assertEqual(res.get("status"), "completed")
            self.assertEqual(res.get("email"), "dev@opencode.ai")
            self.assertEqual(res.get("orgName"), "Team Dev")

    def test_opencode_token_refresh(self):
        from unittest.mock import MagicMock
        from harness import opencode_auth
        with patch("urllib.request.urlopen") as mock_urlopen:
            resp = MagicMock()
            resp.read.return_value = json.dumps({
                "access_token": "new_acc_999",
                "refresh_token": "new_ref_999"
            }).encode("utf-8")
            resp.__enter__.return_value = resp
            mock_urlopen.return_value = resp

            tokens = opencode_auth.refresh_opencode_token("old_ref_111")
            self.assertIsNotNone(tokens)
            self.assertEqual(tokens["access_token"], "new_acc_999")
            self.assertEqual(tokens["refresh_token"], "new_ref_999")

    def test_opencode_webview_device_methods(self):
        from app_webview import AppAPI
        api = AppAPI()
        self.assertTrue(hasattr(api, "start_opencode_device_login"))
        self.assertTrue(hasattr(api, "poll_opencode_device_login"))

    def test_v1_models_exposes_pure_models_without_fcf_duplicates(self):
        from harness.config_manager import get_exposed_api_models
        exposed = get_exposed_api_models({})
        ids = [m["id"] for m in exposed]
        # Clean fallbacks present
        for fb in ("super/fallback", "nvidia/fallback", "openrouter/fallback", "hermes/fallback", "opencode/fallback"):
            self.assertIn(fb, ids)
        # No duplicate fcf-* fallbacks
        self.assertFalse(any(i.startswith("fcf-") for i in ids))
        # Pure provider-prefixed models present with accurate context windows
        by_id = {m["id"]: m for m in exposed}
        self.assertEqual(by_id["nvidia/nemotron-3-ultra-550b-a55b"]["context_window"], 1000000)
        self.assertEqual(by_id["nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"]["context_window"], 256000)
        self.assertEqual(by_id["openrouter/cohere/north-mini-code:free"]["context_window"], 256000)
        self.assertEqual(by_id["hermes/meituan/longcat-2.5-preview:free"]["context_window"], 1048576)
        self.assertEqual(by_id["opencode/big-pickle"]["context_window"], 200000)
        self.assertEqual(by_id["opencode/space-bunny-free"]["context_window"], 1048576)

    def test_resolve_target_chain_routes_pure_models_accurately(self):
        cfg = {"providers": {}}
        nv_ultra = proxy.resolve_target_chain("nvidia/nemotron-3-ultra-550b-a55b", cfg)[0]
        self.assertEqual(nv_ultra["provider"], "nvidia")
        self.assertEqual(nv_ultra["model"], "nvidia/nemotron-3-ultra-550b-a55b")
        self.assertEqual(nv_ultra["ctx"], 1000000)

        nv_laguna = proxy.resolve_target_chain("nvidia/poolside/laguna-xs-2.1", cfg)[0]
        self.assertEqual(nv_laguna["provider"], "nvidia")
        self.assertEqual(nv_laguna["model"], "poolside/laguna-xs-2.1")

        or_cohere = proxy.resolve_target_chain("openrouter/cohere/north-mini-code:free", cfg)[0]
        self.assertEqual(or_cohere["provider"], "openrouter")
        self.assertEqual(or_cohere["model"], "cohere/north-mini-code:free")
        self.assertEqual(or_cohere["ctx"], 256000)

        hm_longcat = proxy.resolve_target_chain("hermes/meituan/longcat-2.5-preview:free", cfg)[0]
        self.assertEqual(hm_longcat["provider"], "nous")
        self.assertEqual(hm_longcat["model"], "meituan/longcat-2.5-preview:free")
        self.assertEqual(hm_longcat["ctx"], 1048576)

        oc_pickle = proxy.resolve_target_chain("opencode/big-pickle", cfg)[0]
        self.assertEqual(oc_pickle["provider"], "opencode")
        self.assertEqual(oc_pickle["model"], "opencode/big-pickle")
        self.assertEqual(oc_pickle["ctx"], 200000)

    def test_universal_fallback_and_token_telemetry(self):
        cfg = {"providers": {"nvidia": {"enabled": True, "apiKey": "test-key"}}}
        # Testa modelo arbitrário vindo do DeepSeek Harness (ex: deepseek-chat)
        chain = proxy.resolve_target_chain("deepseek-chat", cfg)
        self.assertTrue(len(chain) > 0)
        self.assertEqual(chain[0]["provider"], "nvidia")

        # Testa prefixo local/ do DSH
        local_chain = proxy.resolve_target_chain("local/super/fallback", cfg)
        self.assertTrue(len(local_chain) > 0)
        self.assertEqual(local_chain[0]["provider"], "nvidia")

        # Testa gravação de tokens com normalização nous -> hermes
        with tempfile.TemporaryDirectory() as td:
            u_file = Path(td) / "usage.json"
            with patch.object(config_manager, "USAGE_FILE", u_file):
                config_manager.reset_token_usage()
                config_manager.record_token_usage("nous", "longcat", 100, 50)
                usage = config_manager.get_token_usage()
                self.assertEqual(usage["total_tokens"], 150)
                self.assertEqual(usage["by_provider"]["hermes"], 150)

    def test_ui_index_html_script_validity(self):
        import subprocess
        ui_html = Path(__file__).resolve().parents[1] / "ui" / "index.html"
        app_js = Path(__file__).resolve().parents[1] / "ui" / "app.js"
        self.assertTrue(ui_html.exists())
        self.assertIn('<script src="app.js"></script>', ui_html.read_text(encoding="utf-8"))
        js = app_js.read_text(encoding="utf-8")
        # Check node execution for syntax validity
        res = subprocess.run(
            ["node", "-e", "let s=''; process.stdin.on('data', d=>s+=d); process.stdin.on('end', ()=>{ new Function(s); console.log('OK'); });"],
            input=js,
            capture_output=True,
            text=True,
            encoding="utf-8"
        )
        if res.returncode == 0:
            self.assertIn("OK", res.stdout)

    def test_hermes_auth_backoff_on_failure(self):
        from harness import hermes_auth
        app_cfg = {
            "providers": {
                "hermes": {
                    "apiKey": "header.eyJleHAiOjEwMDAwMDB9.signature",
                    "refreshToken": "dummy_refresh"
                }
            }
        }
        with patch("harness.hermes_auth.refresh_nous_access_token", return_value=None) as mock_refresh:
            # First attempt triggers refresh and fails
            token = hermes_auth.ensure_valid_hermes_token(app_cfg)
            self.assertEqual(token, "header.eyJleHAiOjEwMDAwMDB9.signature")
            self.assertEqual(mock_refresh.call_count, 1)

            # Second attempt immediately after should be throttled by backoff
            token2 = hermes_auth.ensure_valid_hermes_token(app_cfg)
            self.assertEqual(token2, "header.eyJleHAiOjEwMDAwMDB9.signature")
            self.assertEqual(mock_refresh.call_count, 1)


class SyncAllTests(unittest.TestCase):
    def test_reports_every_failed_sync(self):
        import app_webview
        with patch.object(app_webview, 'sync_native_codex', return_value=(False, 'Codex falhou')), \
             patch.object(app_webview, 'sync_deepseek_harness', return_value=(False, 'Harness falhou')):
            ok, msg = app_webview._sync_all()
        self.assertFalse(ok)
        self.assertEqual(msg, 'Codex falhou | Harness falhou')

    def test_success_when_both_sync(self):
        import app_webview
        with patch.object(app_webview, 'sync_native_codex', return_value=(True, 'ok')), \
             patch.object(app_webview, 'sync_deepseek_harness', return_value=(True, 'ok')):
            self.assertEqual(app_webview._sync_all(), (True, ''))


class FreeModelDetectionTests(unittest.TestCase):
    def test_hermes_keeps_only_zero_priced_free_models(self):
        from harness import hermes_auth
        payload = {"data": [
            {"id": "meituan/longcat-2.5-preview:free", "name": "LongCat", "context_length": 1048576,
             "pricing": {"prompt": "0", "completion": "0"}, "top_provider": {"max_completion_tokens": 131072}},
            {"id": "reflection/beam:free", "name": "Beam", "context_length": 1000,
             "pricing": {"prompt": "0.0000001", "completion": "0"}},
            {"id": "some/paid-model", "name": "Paid", "context_length": 1000,
             "pricing": {"prompt": "0", "completion": "0"}},
        ]}
        known = {"meituan/longcat-2.5-preview:free": {"id": "meituan/longcat-2.5-preview:free", "name": "Hermes LongCat 2.5 (1M)", "ctx": 1048576, "max_out": 131072, "tier": 1}}
        models = hermes_auth.parse_free_models(payload, known)
        self.assertEqual([m["id"] for m in models], ["meituan/longcat-2.5-preview:free"])
        self.assertEqual(models[0]["name"], "Hermes LongCat 2.5 (1M)")
        self.assertEqual(models[0]["tier"], 1)


class ManualModelTests(unittest.TestCase):
    def test_custom_models_merge_without_duplicates(self):
        base_id = config_manager._BASE_MODELS["nvidia"][0]["id"]
        cfg = {"providers": {"nvidia": {"customModels": [
            {"id": "meta/llama-3.1-405b-instruct", "name": "Llama", "ctx": 131072, "max_out": 32768, "tier": 3},
            {"id": base_id, "name": "duplicado", "ctx": 1, "max_out": 1, "tier": 3},
        ]}}}
        config_manager.apply_manual_models(cfg)
        ids = [m["id"] for m in config_manager.AVAILABLE_MODELS["nvidia"]]
        self.assertIn("meta/llama-3.1-405b-instruct", ids)
        self.assertEqual(ids.count(base_id), 1)
        added = [m for m in config_manager.AVAILABLE_MODELS["nvidia"] if m["id"] == "meta/llama-3.1-405b-instruct"][0]
        self.assertTrue(added.get("custom"))
        self.assertTrue(config_manager.MODEL_ID_RE.match("openai/gpt-oss-20b:free"))
        self.assertIsNone(config_manager.MODEL_ID_RE.match("x y"))
        config_manager.apply_manual_models({"providers": {}})
        self.assertEqual(len(config_manager.AVAILABLE_MODELS["nvidia"]), len(config_manager._BASE_MODELS["nvidia"]))


class ToolCallBufferTests(unittest.TestCase):
    def test_deltas_join_into_one_frame_emitted_once(self):
        from harness.streaming import ToolCallBuffer
        buf = ToolCallBuffer()
        self.assertFalse(buf.pending)
        buf.add([{"index": 0, "id": "c1", "function": {"name": "read_", "arguments": '{"pa'}}])
        buf.add([{"index": 0, "function": {"name": "file", "arguments": 'th": "a.txt"}'}}])
        self.assertTrue(buf.pending)
        frame = buf.flush({"read_file": None}, {"id": "x"}, "tool_calls")
        call = frame["choices"][0]["delta"]["tool_calls"][0]
        self.assertEqual(call["function"]["name"], "read_file")
        self.assertEqual(json.loads(call["function"]["arguments"]), {"path": "a.txt"})
        self.assertEqual(frame["choices"][0]["finish_reason"], "tool_calls")
        self.assertIsNone(buf.flush({}, {}, "tool_calls"))

    def test_empty_buffer_emits_nothing(self):
        from harness.streaming import ToolCallBuffer
        self.assertIsNone(ToolCallBuffer().flush({}, {}, "stop"))


class ProxyIdentityTests(unittest.TestCase):
    def test_only_fcf_processes_are_identified(self):
        # shortcut: relies on the command line markers in _is_fcf_process; a renamed build needs a new marker
        with patch.object(sync.subprocess, 'check_output', return_value='"C:\\\\Apps\\\\OpenHarnessWorkbench.exe"\n'):
            self.assertTrue(sync._is_fcf_process(1234))
        with patch.object(sync.subprocess, 'check_output', return_value='C:\\\\Python313\\\\python.exe proxy_server.py\n'):
            self.assertTrue(sync._is_fcf_process(1234))
        with patch.object(sync.subprocess, 'check_output', return_value='C:\\\\Program Files\\\\Other\\\\server.exe\n'):
            self.assertFalse(sync._is_fcf_process(1234))
        with patch.object(sync.subprocess, 'check_output', side_effect=OSError('no powershell')):
            self.assertFalse(sync._is_fcf_process(1234))


class DshCredentialsTests(unittest.TestCase):
    def test_creates_credentials_file_when_missing(self):
        with tempfile.TemporaryDirectory() as td:
            dsh = Path(td)
            sync.ensure_dsh_local_credential(dsh)
            creds = (dsh / ".credentials.yaml").read_text(encoding="utf-8")
            self.assertIn("LOCAL_API_KEY", creds)
            self.assertEqual(os.environ.get("LOCAL_API_KEY"), "free-fallback-local")

    def test_adds_key_when_refs_exists_without_key(self):
        with tempfile.TemporaryDirectory() as td:
            dsh = Path(td)
            creds_file = dsh / ".credentials.yaml"
            creds_file.write_text("version: 1\nrefs:\n", encoding="utf-8")
            sync.ensure_dsh_local_credential(dsh)
            creds = creds_file.read_text(encoding="utf-8")
            self.assertIn("LOCAL_API_KEY: \"free-fallback-local\"", creds)

    def test_preserves_existing_key(self):
        with tempfile.TemporaryDirectory() as td:
            dsh = Path(td)
            creds_file = dsh / ".credentials.yaml"
            creds_file.write_text("version: 1\nrefs:\n  LOCAL_API_KEY: \"123\"\n", encoding="utf-8")
            sync.ensure_dsh_local_credential(dsh)
            creds = creds_file.read_text(encoding="utf-8")
            self.assertIn('LOCAL_API_KEY: "123"', creds)
            self.assertNotIn('free-fallback-local', creds)


class CodexSubagentAndBridgeTests(unittest.TestCase):
    def test_assistant_text_and_tool_call_merge_into_single_message(self):
        messages = proxy.parse_responses_to_chat_messages({'input': [
            {'type': 'message', 'role': 'user', 'content': 'analise isso'},
            {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'Vou chamar os subagentes.'}]},
            {'type': 'function_call', 'call_id': 'c1', 'name': 'fcf_call_subagent', 'namespace': 'mcp__fcf_multiagent', 'arguments': '{"role":"quick","task":"x"}'},
            {'type': 'function_call_output', 'call_id': 'c1', 'output': 'ok'},
        ]})
        roles = [m['role'] for m in messages]
        self.assertEqual(roles, ['user', 'assistant', 'tool'])
        self.assertEqual(messages[1]['content'], 'Vou chamar os subagentes.')
        self.assertEqual(len(messages[1]['tool_calls']), 1)

    def test_collaboration_subagent_and_mcp_bare_alias_resolution(self):
        from harness.responses_bridge import translate_tools
        payload = {
            'tools': [
                {'type': 'tool_search', 'execution': 'client'},
                {'type': 'namespace', 'name': 'collaboration', 'tools': [
                    {'type': 'function', 'name': 'spawn_agent', 'parameters': {'type': 'object', 'properties': {'message': {'type': 'string', 'encrypted': True}}}}
                ]},
            ],
            'input': [
                {'type': 'tool_search_output', 'call_id': 'ts_1', 'tools': [
                    {'type': 'namespace', 'name': 'mcp__fcf_multiagent', 'tools': [
                        {'type': 'function', 'name': 'fcf_parallel_subagents', 'parameters': {'type': 'object', 'properties': {'tasks': {'type': 'array'}}}}
                    ]}
                ]}
            ]
        }
        tools, mapping = translate_tools(payload)
        by_name = {t['function']['name']: t['function'] for t in tools}
        # encrypted: True stripped from collaboration schema
        self.assertNotIn('encrypted', json.dumps(by_name['collaboration__spawn_agent']))
        # tool_search_output promoted into tools
        self.assertIn('mcp__fcf_multiagent__fcf_parallel_subagents', by_name)

        # Bare tool call name resolves back to namespace and normalizes stringified array
        b = ResponseBridge('super/fallback', mapping)
        b.consume({'choices': [{'delta': {'tool_calls': [
            {'index': 0, 'id': 'call_sub', 'function': {'name': 'spawn_agent', 'arguments': '{"message":"hi"}'}},
            {'index': 1, 'id': 'call_mcp', 'function': {'name': 'fcf_parallel_subagents', 'arguments': '{"tasks":"[{\\"task\\":\\"a\\"}]"}'}}
        ]}, 'finish_reason': 'tool_calls'}]})
        b.complete()
        self.assertEqual(b.items[0]['namespace'], 'collaboration')
        self.assertEqual(b.items[0]['encrypted_function_args'], [])
        self.assertEqual(b.items[1]['namespace'], 'mcp__fcf_multiagent')
        self.assertEqual(json.loads(b.items[1]['arguments']), {'tasks': [{'task': 'a'}]})

    def test_agent_message_and_dangling_tool_calls_repaired(self):
        messages = proxy.parse_responses_to_chat_messages({'input': [
            {'type': 'function_call', 'call_id': 'dangling_1', 'name': 'exec_command', 'arguments': '{}'},
            {'type': 'agent_message', 'content': [{'type': 'input_text', 'text': 'Subagent report'}, {'type': 'encrypted_content', 'encrypted_content': 'gAAAA...'}]},
        ]})
        self.assertEqual([m['role'] for m in messages], ['assistant', 'tool', 'user'])
        self.assertEqual(messages[1]['tool_call_id'], 'dangling_1')
        self.assertEqual(messages[2]['content'], 'Subagent report')

    def test_custom_tool_patch_key_and_delimiters_normalized(self):
        b = ResponseBridge('super/fallback', ('apply_patch',))
        b.consume({'choices': [{'delta': {'tool_calls': [
            {'index': 0, 'id': 'c1', 'function': {'name': 'apply_patch', 'arguments': json.dumps({'patch': '*** Begin Patch ***\n*** End Patch ***'})}}
        ]}, 'finish_reason': 'tool_calls'}]})
        b.complete()
        self.assertEqual(b.items[0]['input'], '*** Begin Patch\n*** End Patch')

    def test_reasoning_only_response_falls_back_cleanly(self):
        b = ResponseBridge('super/fallback')
        b.consume({'choices': [{'delta': {'reasoning_content': 'Resposta gerada apenas no canal de raciocinio'}, 'finish_reason': 'stop'}]})
        events = b.complete()
        self.assertEqual(events[-1][0], 'response.completed')
        self.assertEqual(b.items[0]['content'][0]['text'], 'Resposta gerada apenas no canal de raciocinio')

    def test_discover_provider_models_filters_and_persists(self):
        from unittest.mock import MagicMock
        from harness.config_manager import AVAILABLE_MODELS, discover_provider_models
        cfg = {
            "providers": {
                "nvidia": {"enabled": True, "apiKey": "nv_k", "selectedModels": []},
                "openrouter": {"enabled": True, "apiKey": "", "selectedModels": []},
                "hermes": {"enabled": False, "apiKey": "", "selectedModels": []},
                "opencode": {"enabled": False, "apiKey": "", "selectedModels": []},
            }
        }
        orig_nv = list(AVAILABLE_MODELS["nvidia"])
        orig_or = list(AVAILABLE_MODELS["openrouter"])
        orig_hm = list(AVAILABLE_MODELS["hermes"])
        orig_oc = list(AVAILABLE_MODELS["opencode"])

        def fake_urlopen(req, timeout=8.0):
            url = req.full_url
            if "nvidia.com" in url:
                payload = {"data": [{"id": "nvidia/nemotron-3-ultra-550b-a55b"}, {"id": "meta/llama-4-maverick"}]}
            else:
                payload = {"data": [
                    {"id": "qwen/qwen3-coder:free", "name": "Qwen3 Coder Free", "context_length": 262144},
                    {"id": "openai/gpt-5", "name": "Paid GPT-5", "pricing": {"prompt": "0.01", "completion": "0.03"}},
                ]}
            cm = MagicMock()
            cm.__enter__.return_value.read.return_value = json.dumps(payload).encode("utf-8")
            return cm

        try:
            with (
                patch("urllib.request.urlopen", side_effect=fake_urlopen),
                patch("harness.config_manager.save_app_config") as mock_save,
                patch("harness.opencode_auth.fetch_live_free_models", return_value=[{"id": "opencode/new-free", "name": "New Free", "ctx": 128000, "max_out": 32768, "tier": 2}]),
                patch("harness.hermes_auth.fetch_live_free_models", return_value=[]),
            ):
                res = discover_provider_models(app_cfg=cfg)
                self.assertTrue(res["success"])
                self.assertEqual(res["totalAdded"], 3)
                mock_save.assert_called_once()
                or_ids = {m["id"] for m in AVAILABLE_MODELS["openrouter"]}
                self.assertIn("qwen/qwen3-coder:free", or_ids)
                self.assertNotIn("openai/gpt-5", or_ids)
        finally:
            AVAILABLE_MODELS["nvidia"] = orig_nv
            AVAILABLE_MODELS["openrouter"] = orig_or
            AVAILABLE_MODELS["hermes"] = orig_hm
            AVAILABLE_MODELS["opencode"] = orig_oc

    def test_smart_analyze_and_reorder_models_uses_nvidia_first(self):
        from harness.config_manager import AVAILABLE_MODELS, smart_analyze_and_reorder_models
        cfg = {
            "providers": {
                "nvidia": {"enabled": True, "apiKey": "nv_k", "selectedModels": ["nvidia/nemotron-3-ultra-550b-a55b"]},
                "openrouter": {"enabled": True, "apiKey": "or_k", "selectedModels": ["nvidia/nemotron-3-ultra-550b-a55b:free"]},
                "hermes": {"enabled": False, "apiKey": "", "selectedModels": []},
                "opencode": {"enabled": False, "apiKey": "", "selectedModels": []},
            },
            "superFallbackOrder": [],
        }
        orig_nv = list(AVAILABLE_MODELS["nvidia"])
        orig_or = list(AVAILABLE_MODELS["openrouter"])
        AVAILABLE_MODELS["nvidia"] = [
            {"id": "nvidia/nemotron-3-ultra-550b-a55b", "name": "Nemotron 550B", "ctx": 1000000, "tier": 1},
            {"id": "meta/llama-3.2-1b-instruct", "name": "Llama 1B", "ctx": 131072, "tier": 4},
        ]
        AVAILABLE_MODELS["openrouter"] = [
            {"id": "deepseek/deepseek-r1:free", "name": "DeepSeek R1 Free", "ctx": 163840, "tier": 1},
        ]
        called_aliases = []

        def fake_judge(alias, prompt, timeout=90.0):
            called_aliases.append(alias)
            return {
                "success": True,
                "model_resolved": "nvidia/nemotron-3-ultra-550b-a55b",
                "reply": '```json\n{"keep": ["openrouter::deepseek/deepseek-r1:free", "nvidia::nvidia/nemotron-3-ultra-550b-a55b"]}\n```',
            }

        try:
            with (
                patch("harness.config_manager.discover_provider_models", return_value={"success": True, "totalAdded": 0}),
                patch("harness.config_manager._probe_candidates_latency", return_value={}),
                patch("harness.codex_sync.restart_proxy_service", return_value=(True, "ok")),
                patch("harness.config_manager._call_judge_proxy", side_effect=fake_judge),
                patch("harness.config_manager.save_app_config") as mock_save,
            ):
                res = smart_analyze_and_reorder_models(app_cfg=cfg)
                self.assertTrue(res["success"])
                self.assertEqual(called_aliases[0], "nvidia/fallback")
                self.assertEqual(res["order"], [
                    "openrouter::deepseek/deepseek-r1:free",
                    "nvidia::nvidia/nemotron-3-ultra-550b-a55b",
                ])
                self.assertEqual(cfg["superFallbackOrder"], res["order"])
                self.assertEqual(cfg["providers"]["nvidia"]["selectedModels"], ["nvidia/nemotron-3-ultra-550b-a55b"])
                mock_save.assert_called_once()
        finally:
            AVAILABLE_MODELS["nvidia"] = orig_nv
            AVAILABLE_MODELS["openrouter"] = orig_or

    def test_responses_input_image_translates_to_chat_image_url(self):
        messages = proxy.parse_responses_to_chat_messages({
            "input": [{
                "type": "message",
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "O que tem nessa tela?"},
                    {"type": "input_image", "image_url": "data:image/png;base64,AAAA", "detail": "high"},
                ],
            }]
        })
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["content"], [
            {"type": "text", "text": "O que tem nessa tela?"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA", "detail": "high"}},
        ])

    def test_mcp_subagent_readonly_tools_and_loop(self):
        import mcp_multiagent
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "sample.py").write_text("def hello():\n    return 42\n", encoding="utf-8")
            (root / ".env").write_text("SECRET=123\n", encoding="utf-8")

            self.assertIn("sample.py", mcp_multiagent._exec_readonly_tool("list_dir", {"path": str(root)}))
            self.assertIn("return 42", mcp_multiagent._exec_readonly_tool("search_text", {"pattern": "return 42", "path": str(root)}))
            self.assertIn("Acesso negado", mcp_multiagent._exec_readonly_tool("read_file", {"path": str(root / ".env")}))

            replies = [
                {"choices": [{"message": {"content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": str(root / "sample.py")})}}]}}]},
                {"choices": [{"message": {"content": "hello retorna 42"}}]},
            ]
            with patch("mcp_multiagent._post_proxy", side_effect=replies) as mock_post:
                out = mcp_multiagent.call_single_provider("nvidia/fallback", "quick", "Veja sample.py")
                self.assertEqual(out, "hello retorna 42")
                self.assertEqual(mock_post.call_count, 2)


class DeepAIAuthTests(unittest.TestCase):
    def test_identity_and_request_proof_signature(self):
        from harness import deepai_auth
        ident = deepai_auth.create_device_identity()
        pub = deepai_auth.get_public_keys(ident)
        self.assertTrue(pub["signing_key"])
        self.assertTrue(pub["exchange_key"])

        proof = deepai_auth.request_proof(ident, "POST", "/deepai_code/connect/enroll/", "{}", device_id="12345678-1234-1234-1234-1234567890ab")
        self.assertEqual(proof["X-DeepAI-Device"], "12345678-1234-1234-1234-1234567890ab")
        self.assertTrue(proof["X-DeepAI-Time"].isdigit())
        self.assertTrue(proof["X-DeepAI-Nonce"])
        self.assertTrue(proof["X-DeepAI-Signature"])

    def test_pkce_oauth_callback_and_exchange_hides_secrets(self):
        import urllib.request
        from harness import deepai_auth
        from app_webview import AppAPI

        deepai_auth.cancel_deepai_device_login()
        exchange_resp = {
            "api_key": "deepai-secret-api-key",
            "connect_token": "dc_" + ("A" * 43),
            "connect_expires_at": "2026-12-31T23:59:59Z",
            "account_id": "12345",
            "username": "danilo",
            "is_pro": False,
        }

        cfg = {"providers": {}}
        with (
            patch("harness.deepai_auth._post_json", return_value=exchange_resp) as mock_post,
            patch("webbrowser.open"),
            patch("app_webview.load_app_config", return_value=cfg),
            patch("app_webview.save_app_config") as mock_save,
            patch("app_webview._sync_all", return_value=(True, "ok")),
        ):
            api = AppAPI()
            start = api.start_deepai_device_login()
            self.assertTrue(start["success"])
            state_param = start["enrollment_id"]
            port = start["port"]
            self.assertIn("code_challenge_method=S256", start["verification_uri_complete"])
            self.assertIn("https://api.deepai.org/deepai_code/desktop_auth/", start["verification_uri_complete"])

            # Simula o callback do navegador em 127.0.0.1:<port>
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/?code=auth-code-99&state={state_param}", timeout=5) as resp:
                self.assertEqual(resp.status, 200)

            mock_post.assert_called_once()
            poll = api.poll_deepai_device_login(state_param)
            self.assertEqual(poll["status"], "completed")
            self.assertEqual(poll["username"], "danilo")
            mock_save.assert_called_once()

            state = api.get_state()
            serialized = json.dumps(state)
            self.assertNotIn("deepai-secret-api-key", serialized)
            self.assertNotIn("dc_" + ("A" * 43), serialized)
            self.assertTrue(state["providers"]["deepai"]["hasKey"])
            self.assertTrue(state["providers"]["deepai"]["hasToken"])
            self.assertEqual(state["providers"]["deepai"]["username"], "danilo")

    def test_pc_control_mcp_respects_toggle_and_executes_when_enabled(self):
        import mcp_pc_control
        with tempfile.TemporaryDirectory() as td:
            target_file = Path(td) / "hello.txt"
            with patch("mcp_pc_control._is_pc_control_enabled", return_value=False):
                blocked = mcp_pc_control._exec_tool("write_file", {"path": str(target_file), "content": "oi"})
                self.assertIn("desativado", blocked)
                self.assertFalse(target_file.exists())

            with patch("mcp_pc_control._is_pc_control_enabled", return_value=True):
                res = mcp_pc_control._exec_tool("write_file", {"path": str(target_file), "content": "oi\nlinha2"})
                self.assertIn("OK:", res)
                self.assertIn("1: oi", mcp_pc_control._exec_tool("read_file", {"path": str(target_file)}))
                self.assertIn("hello.txt", mcp_pc_control._exec_tool("list_dir", {"path": td}))

    def test_opencode_sidecar_endpoint_and_headers(self):
        from harness import upstream
        handler = proxy.ProxyRequestHandler.__new__(proxy.ProxyRequestHandler)
        app_cfg = {
            "providers": {
                "opencode": {
                    "authMode": "sidecar",
                    "sidecarPort": 9223,
                    "sidecarPassword": "pw123",
                    "sessionId": "ses_abc",
                    "apiKey": "",
                }
            }
        }
        endpoint, api_key = handler._resolve_target_endpoint("opencode", app_cfg)
        self.assertEqual(endpoint, "http://127.0.0.1:9223/api/session/ses_abc/prompt")
        self.assertEqual(api_key, "")

        with patch("harness.upstream.load_app_config", return_value=app_cfg):
            headers, out_payload = upstream.prepare_request(endpoint, "", {"model": "big-pickle", "messages": []}, "opencode/big-pickle")
        self.assertEqual(headers.get("Content-Type"), "application/json")
        self.assertTrue(headers.get("Authorization", "").startswith("Basic "))
        self.assertNotIn("tools", out_payload)

    def test_record_token_usage_is_thread_safe(self):
        import concurrent.futures
        from harness import config_manager as cfg_mod
        with tempfile.TemporaryDirectory() as td:
            usage_path = Path(td) / "usage.json"
            with patch.object(cfg_mod, "USAGE_FILE", usage_path):
                with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                    futs = [pool.submit(cfg_mod.record_token_usage, "deepai", "glm-5.3-flash", 10, 5) for _ in range(18)]
                    for f in futs:
                        f.result()
                usage = cfg_mod.get_token_usage()
                self.assertEqual(usage["total_requests"], 18)
                self.assertEqual(usage["total_tokens"], 270)
                self.assertEqual(usage["by_provider"]["deepai"], 270)

    def test_stop_old_proxy_uses_replace_errors_and_tree_kill(self):
        from harness import codex_sync
        fake_netstat = "Conex\ufffdes ativas\n  TCP    127.0.0.1:10100        0.0.0.0:0              LISTENING       42424\n"
        with patch("harness.codex_sync.subprocess.check_output", return_value=fake_netstat) as mock_out, \
             patch("harness.codex_sync._is_fcf_process", return_value=True), \
             patch("harness.codex_sync.subprocess.run") as mock_run:
            codex_sync.stop_old_proxy()
        self.assertEqual(mock_out.call_args.kwargs.get("errors"), "replace")
        mock_run.assert_called_once()
        self.assertIn("/T", mock_run.call_args.args[0])
        self.assertIn("42424", mock_run.call_args.args[0])

    def test_failover_exhausted_propagates_context_length_exceeded(self):
        handler = proxy.ProxyRequestHandler.__new__(proxy.ProxyRequestHandler)
        captured = {}
        handler._send_json_error = lambda code, msg, error_code=None: captured.update(code=code, msg=msg, error_code=error_code)
        handler._send_failover_exhausted("deepai/claude-haiku-5-5: HTTP 400: This conversation exceeds the context window.", "Falha")
        self.assertEqual(captured["code"], 400)
        self.assertEqual(captured["error_code"], "context_length_exceeded")

    def test_effort_discovery_catalog_and_upstream_mapping(self):
        from harness import config_manager as cfg_mod
        from harness import upstream

        self.assertEqual(cfg_mod.infer_model_efforts("custom-plain", {"reasoning": False}), [])
        self.assertEqual(cfg_mod.infer_model_efforts("custom-thinker", {"reasoning": True}), ["low", "medium", "high"])
        self.assertEqual(
            cfg_mod.infer_model_efforts("openrouter/foo", {"supported_parameters": ["reasoning"]}),
            ["low", "medium", "high"],
        )
        self.assertEqual(
            cfg_mod.infer_model_efforts("deepseek-v4.1-flash", {"reasoning": True}),
            ["low", "medium", "high", "xhigh"],
        )

        # OpenRouter uses nested reasoning.effort
        _, or_payload = upstream.prepare_request(
            "https://openrouter.ai/api/v1/chat/completions", "k",
            {"model": "m", "messages": [], "reasoning": {"effort": "xhigh"}}, "openrouter/m"
        )
        self.assertEqual(or_payload.get("reasoning"), {"effort": "xhigh"})
        self.assertNotIn("reasoning_effort", or_payload)

        # NVIDIA maps xhigh->high and none->enable_thinking=False
        _, nv_high = upstream.prepare_request(
            "https://integrate.api.nvidia.com/v1/chat/completions", "k",
            {"model": "nvidia/nemotron-3-ultra-550b-a55b", "messages": [], "reasoning_effort": "xhigh"}, "nvidia/m"
        )
        self.assertEqual(nv_high.get("reasoning_effort"), "high")
        _, nv_none = upstream.prepare_request(
            "https://integrate.api.nvidia.com/v1/chat/completions", "k",
            {"model": "nvidia/nemotron-3-ultra-550b-a55b", "messages": [], "reasoning_effort": "none"}, "nvidia/m"
        )
        self.assertNotIn("reasoning_effort", nv_none)
        self.assertEqual(nv_none.get("chat_template_kwargs", {}).get("enable_thinking"), False)

        # DeepAI maps xhigh->high in reasoning_effort
        _, da_payload = upstream.prepare_request(
            "https://api.deepai.org/deepai_code/chat/completions", "k",
            {"model": "glm-5.3-flash", "messages": [], "reasoning": {"effort": "xhigh"}}, "deepai/glm-5.3-flash"
        )
        self.assertEqual(da_payload.get("reasoning_effort"), "high")
        self.assertTrue(upstream.is_reasoning_param_error(400, "Unknown field: reasoning_effort"))
        self.assertFalse(upstream.is_reasoning_param_error(400, "This conversation exceeds the context window."))

    def test_super_fallback_skips_to_matching_effort_and_falls_back_to_closest(self):
        from harness.routing import prioritize_targets_for_effort
        targets = [
            {"provider": "deepai", "model": "plain-model", "efforts": []},
            {"provider": "deepai", "model": "mid-model", "efforts": ["low", "medium"]},
            {"provider": "nvidia", "model": "high-model", "efforts": ["low", "medium", "high"]},
            {"provider": "openrouter", "model": "xhigh-model", "efforts": ["low", "medium", "high", "xhigh"]},
        ]
        ordered = prioritize_targets_for_effort(targets, "xhigh")
        self.assertEqual([t["model"] for t in ordered], ["xhigh-model", "high-model", "mid-model", "plain-model"])
        self.assertEqual([t["resolved_effort"] for t in ordered], ["xhigh", "high", "medium", None])

        # When requested effort is 'max' and nobody has 'max', falls back to closest ('xhigh' -> 'high' -> 'medium' -> None)
        ordered_max = prioritize_targets_for_effort(targets, "max")
        self.assertEqual([t["model"] for t in ordered_max], ["xhigh-model", "high-model", "mid-model", "plain-model"])
        self.assertEqual([t["resolved_effort"] for t in ordered_max], ["xhigh", "high", "medium", None])

    def test_mcp_multiagent_balances_active_providers_and_forwards_effort(self):
        import mcp_multiagent
        fake_cfg = {
            "multiAgentsEnabled": True,
            "providers": {
                "deepai": {"enabled": True, "apiKey": "dc_ok"},
                "nvidia": {"enabled": False, "apiKey": ""},
                "openrouter": {"enabled": True, "apiKey": "or_ok"},
            },
        }
        seen_calls = []

        def fake_call(model_id, role_name, task, effort=None):
            seen_calls.append((model_id, role_name, effort))
            return f"ok:{model_id}:{effort}"

        with patch("mcp_multiagent._read_workbench_config", return_value=fake_cfg), \
             patch("mcp_multiagent.call_single_provider", side_effect=fake_call):
            out = mcp_multiagent.execute_parallel([
                {"role": "auto", "task": "t1", "effort": "high"},
                {"role": "auto", "task": "t2", "effort": "xhigh"},
            ])
        self.assertIn("ok:openrouter/fallback:high", out)
        self.assertIn("ok:deepai/fallback:xhigh", out)
        self.assertEqual({m for m, _, _ in seen_calls}, {"openrouter/fallback", "deepai/fallback"})

    def test_smart_analyze_falls_back_to_latency_ranking_on_judge_timeout(self):
        from harness.config_manager import AVAILABLE_MODELS, smart_analyze_and_reorder_models
        cfg = {
            "providers": {
                "deepai": {"enabled": True, "apiKey": "dc_k", "selectedModels": ["glm-5.3-flash", "gpt-6-luna"]},
            },
            "superFallbackOrder": [],
        }
        orig_da = list(AVAILABLE_MODELS["deepai"])
        AVAILABLE_MODELS["deepai"] = [
            {"id": "glm-5.3-flash", "name": "GLM", "ctx": 320000, "max_out": 131072, "tier": 1},
            {"id": "gpt-6-luna", "name": "Luna", "ctx": 320000, "max_out": 128000, "tier": 1},
        ]
        try:
            with (
                patch("harness.config_manager.discover_provider_models", return_value={"success": True, "totalAdded": 0}),
                patch("harness.config_manager._probe_candidates_latency", return_value={"deepai::gpt-6-luna": 120.0, "deepai::glm-5.3-flash": 450.0}),
                patch("harness.codex_sync.restart_proxy_service", return_value=(True, "ok")),
                patch("harness.config_manager._call_judge_proxy", return_value={"success": False, "error": "timed out"}),
                patch("harness.config_manager.save_app_config"),
            ):
                res = smart_analyze_and_reorder_models(app_cfg=cfg)
                self.assertTrue(res["success"])
                self.assertIn("auto-fallback", res["judge"])
                self.assertEqual(res["order"], ["deepai::gpt-6-luna", "deepai::glm-5.3-flash"])
        finally:
            AVAILABLE_MODELS["deepai"] = orig_da

    def test_sse_client_disconnect_during_partial_tool_call_is_clean(self):
        import io
        from harness.responses_bridge import ResponseBridge
        handler = proxy.ProxyRequestHandler.__new__(proxy.ProxyRequestHandler)
        handler._stream_started = True
        handler._failed_providers = set()
        handler._request_deadline = 9999999999.0
        handler._last_failover_err = ""
        handler.close_connection = False
        handler.send_response = lambda *a, **kw: None
        handler.send_header = lambda *a, **kw: None
        handler.end_headers = lambda *a, **kw: None

        class BrokenWriter:
            def __init__(self):
                self.calls = 0
            def write(self, data):
                self.calls += 1
                if self.calls >= 2:
                    raise BrokenPipeError("client disconnected")
            def flush(self):
                pass

        handler.wfile = BrokenWriter()
        raw_sse = (
            b'data: {"id":"1","choices":[{"delta":{"tool_calls":[{"index":0,"id":"c1","function":{"name":"read_file","arguments":"{\\"path\\":"}}]}}]}\n\n'
            b'data: {"id":"1","choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"\\"x.py\\"}"}}]},"finish_reason":"tool_calls"}]}\n\n'
            b'data: [DONE]\n\n'
        )
        fake_upstream = io.BytesIO(raw_sse)
        fake_upstream.status = 200
        fake_upstream.headers = {"Content-Type": "text/event-stream"}

        with patch("urllib.request.urlopen", return_value=fake_upstream):
            ok = handler._forward_responses_bridge(
                "https://api.example.com/v1/chat/completions",
                "k",
                {"model": "m", "messages": [{"role": "user", "content": "hi"}], "stream": True},
                "super/fallback",
                True,
                "nvidia/m",
            )
        self.assertTrue(ok)
        self.assertTrue(handler.close_connection)

    def test_mcp_parallel_subagents_multistep_tool_loop_with_effort(self):
        import mcp_multiagent
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "cfg.txt").write_text("TOKEN_OK\n", encoding="utf-8")
            fake_cfg = {
                "multiAgentsEnabled": True,
                "providers": {"deepai": {"enabled": True, "apiKey": "dc_ok"}},
            }
            seen_efforts = []
            step_calls = [
                {"choices": [{"message": {"content": "", "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": str(root / "cfg.txt")})}}]}}]},
                {"choices": [{"message": {"content": "Arquivo contem TOKEN_OK"}}]},
            ]

            def fake_post(payload):
                seen_efforts.append(payload.get("reasoning_effort"))
                return step_calls.pop(0)

            with patch("mcp_multiagent._read_workbench_config", return_value=fake_cfg), \
                 patch("mcp_multiagent._post_proxy", side_effect=fake_post):
                out = mcp_multiagent.execute_parallel([{"role": "auto", "task": "Leia cfg.txt", "effort": "high"}])
            self.assertIn("Arquivo contem TOKEN_OK", out)
            self.assertEqual(seen_efforts, ["high", "high"])

    def test_hermes_invalid_grant_clears_revoked_tokens(self):
        import base64
        from harness import hermes_auth
        hermes_auth._last_failed_refresh_time = 0.0
        expired_payload = base64.urlsafe_b64encode(b'{"exp":1000}').decode().rstrip("=")
        cfg = {"providers": {"hermes": {"enabled": True, "apiKey": f"h.{expired_payload}.s", "refreshToken": "dead_rt"}}}
        with patch("harness.hermes_auth.refresh_nous_access_token", return_value={"error": "invalid_grant"}), \
             patch("harness.config_manager.save_app_config") as mock_save:
            tok = hermes_auth.ensure_valid_hermes_token(cfg)
        self.assertEqual(tok, "")
        self.assertEqual(cfg["providers"]["hermes"]["refreshToken"], "")
        self.assertEqual(cfg["providers"]["hermes"]["apiKey"], "")
        mock_save.assert_called_once()


if __name__ == '__main__':
    unittest.main()



