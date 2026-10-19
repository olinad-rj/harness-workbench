"""Stateless Responses -> Chat bridge, including function and custom tools."""
import hashlib
import json
import re
import time
import uuid


def _clean_schema(schema):
    """Remove markers exclusivos da Responses API (ex: encrypted: true) rejeitados por provedores Chat."""
    if isinstance(schema, dict):
        return {
            k: _clean_schema(v)
            for k, v in schema.items()
            if k not in ('encrypted', 'defer_loading', 'external_web_access')
        }
    if isinstance(schema, list):
        return [_clean_schema(x) for x in schema]
    return schema


def _extract_custom_input(raw: str) -> str:
    """Extrai o texto de entrada de uma custom tool (ex: apply_patch) mesmo com chaves alternativas ou texto puro."""
    if not raw or not isinstance(raw, str):
        return ''
    text = raw
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            for key in ('input', 'patch', 'cmd', 'command', 'code', 'diff', 'text', 'content'):
                if isinstance(parsed.get(key), str):
                    text = parsed[key]
                    break
            else:
                str_vals = [v for v in parsed.values() if isinstance(v, str)]
                text = str_vals[0] if len(str_vals) == 1 else raw
        elif isinstance(parsed, str):
            text = parsed
    except Exception:
        text = raw
    text = re.sub(r'^\*\*\* Begin Patch \*\*\*[ \t]*$', '*** Begin Patch', text, flags=re.M)
    text = re.sub(r'^\*\*\* End Patch \*\*\*[ \t]*$', '*** End Patch', text, flags=re.M)
    return text


def normalize_tool_arguments(raw_args: str, tool_schema: dict | None = None) -> str:
    """Coerce stringified JSON objects/arrays and float-integers in tool arguments."""
    if not raw_args or not isinstance(raw_args, str):
        return raw_args
    if not raw_args.strip():
        return '{}'
    try:
        parsed = json.loads(raw_args)
    except Exception:
        return raw_args
    if not isinstance(parsed, dict):
        return raw_args
    props = (tool_schema or {}).get('properties', {}) if isinstance(tool_schema, dict) else {}
    changed = False
    if 'cmd' in props and 'cmd' not in parsed and isinstance(parsed.get('input'), str):
        parsed['cmd'] = parsed.pop('input')
        changed = True
    for k, v in list(parsed.items()):
        prop_schema = props.get(k, {}) if isinstance(props, dict) else {}
        if isinstance(v, str):
            s = v.strip()
            if (s.startswith('{') and s.endswith('}')) or (s.startswith('[') and s.endswith(']')):
                if prop_schema.get('type') != 'string':
                    try:
                        coerced = json.loads(s)
                        if isinstance(coerced, (dict, list)):
                            parsed[k] = coerced
                            changed = True
                    except Exception:
                        pass
        elif isinstance(v, float) and v.is_integer() and prop_schema.get('type') == 'integer':
            parsed[k] = int(v)
            changed = True
    return json.dumps(parsed, ensure_ascii=False) if changed else raw_args


def translate_tools(payload):
    tools, mapping = [], {}
    seen_wires = set()

    def flatten(items, namespace=None):
        for tool in items:
            if not isinstance(tool, dict):
                continue
            if tool.get('type') == 'namespace':
                yield from flatten(tool.get('tools', []), tool.get('name'))
            else:
                yield tool, namespace

    raw_tools = list(payload.get('tools') or [])
    raw_input = payload.get('input')
    if isinstance(raw_input, list):
        for item in raw_input:
            if isinstance(item, dict) and item.get('type') in ('additional_tools', 'tool_search_output'):
                extra = item.get('tools')
                if isinstance(extra, list):
                    raw_tools.extend(extra)

    for tool, namespace in flatten(raw_tools):
        kind = tool.get('type')
        # Codex advertises hosted tools (web_search, file_search, etc.) even to text-only catalog entries.
        if kind in ('web_search', 'web_search_preview', 'file_search', 'code_interpreter', 'image_generation', 'computer_use_preview', 'mcp'):
            choice = payload.get('tool_choice', 'auto')
            if isinstance(choice, dict) and choice.get('type') == kind:
                raise ValueError('Busca web hospedada nao esta disponivel neste fallback')
            continue
        if kind == 'tool_search':
            wire_name = 'tool_search'
            if wire_name in seen_wires:
                continue
            seen_wires.add(wire_name)
            params = {
                'type': 'object',
                'properties': {'query': {'type': 'string'}, 'limit': {'type': 'number'}},
                'required': ['query'],
            }
            meta = {'name': 'tool_search', 'namespace': None, 'wire_name': wire_name, 'custom': False, 'tool_search': True, 'parameters': params}
            mapping[wire_name] = meta
            tools.append({'type': 'function', 'function': {
                'name': wire_name,
                'description': tool.get('description') or 'Search and load available MCP or collaboration tools.',
                'parameters': params,
            }})
            continue
        name = tool.get('name', '')
        wire_name = namespace + '__' + name if namespace else name
        if len(wire_name) > 64:
            wire_name = wire_name[:56] + '_' + hashlib.sha256(wire_name.encode('utf-8')).hexdigest()[:7]
        if wire_name in seen_wires:
            continue
        seen_wires.add(wire_name)
        clean_params = _clean_schema(tool.get('parameters'))
        meta = {'name': name, 'namespace': namespace, 'wire_name': wire_name, 'custom': kind == 'custom', 'tool_search': False, 'parameters': clean_params}
        mapping[wire_name] = meta
        if name and name not in mapping:
            mapping[name] = meta
        if namespace:
            for alias in (f"{namespace}.{name}", f"default.{name}", f"default__{name}"):
                if alias not in mapping:
                    mapping[alias] = meta
            if namespace.startswith('mcp__'):
                short_alias = namespace[5:] + '__' + name
                if short_alias not in mapping:
                    mapping[short_alias] = meta
        if kind == 'function':
            function = {k: v for k, v in tool.items() if k in ('name', 'description', 'parameters', 'strict')}
            function['name'] = wire_name
            if clean_params is not None:
                function['parameters'] = clean_params
            tools.append({'type': 'function', 'function': function})
        elif kind == 'custom':
            tools.append({'type': 'function', 'function': {
                'name': wire_name, 'description': tool.get('description', '') + '\nSend the exact tool input as the input string.',
                'parameters': {'type': 'object', 'properties': {'input': {'type': 'string'}}, 'required': ['input'], 'additionalProperties': False}}})
        else:
            raise ValueError(f'Ferramenta nao suportada pelo provedor Chat: {kind}')
    if payload.get('tool_choice') == 'required' and not tools:
        raise ValueError('Nenhuma ferramenta requerida e compativel com este fallback')
    return tools, mapping


def stream_chunks(response):
    """Consume SSE frames; comments/usage-only chunks are legal."""
    frame = []
    for raw in response:
        line = raw.decode('utf-8').rstrip('\r\n')
        if not line:
            if frame:
                data = '\n'.join(frame)
                frame = []
                if data == '[DONE]':
                    return
                chunk = json.loads(data)
                if 'error' in chunk:
                    raise ValueError('Provedor retornou erro durante o streaming')
                yield chunk
        elif line.startswith('data:'):
            frame.append(line[5:].lstrip())
    if frame:
        data = '\n'.join(frame)
        if data != '[DONE]':
            yield json.loads(data)


class ThinkingFilter:
    """
    Filters out reasoning blocks like <think>...</think> and <thought>...</thought>
    from streamed content chunks in real time, preventing thoughts from leaking into chat.
    """
    def __init__(self):
        self.in_think = False
        self.buffer = ""
        self.thought_accum = ""
        self.open_tags = ("<think>", "<thought>", "<thinking>")
        self.close_tags = ("</think>", "</thought>", "</thinking>")

    def process(self, chunk: str) -> str:
        if not chunk:
            return ""
        self.buffer += chunk
        output = []

        while self.buffer:
            if not self.in_think:
                earliest_idx = -1
                matched_tag = None
                for tag in self.open_tags:
                    idx = self.buffer.lower().find(tag)
                    if idx != -1 and (earliest_idx == -1 or idx < earliest_idx):
                        earliest_idx = idx
                        matched_tag = tag

                if earliest_idx != -1:
                    output.append(self.buffer[:earliest_idx])
                    self.buffer = self.buffer[earliest_idx + len(matched_tag):]
                    self.in_think = True
                else:
                    partial = False
                    for tag in self.open_tags:
                        for i in range(len(tag) - 1, 0, -1):
                            if self.buffer.lower().endswith(tag[:i]):
                                safe_len = len(self.buffer) - i
                                output.append(self.buffer[:safe_len])
                                self.buffer = self.buffer[safe_len:]
                                partial = True
                                break
                        if partial:
                            break
                    if not partial:
                        output.append(self.buffer)
                        self.buffer = ""
            else:
                earliest_idx = -1
                matched_tag = None
                for tag in self.close_tags:
                    idx = self.buffer.lower().find(tag)
                    if idx != -1 and (earliest_idx == -1 or idx < earliest_idx):
                        earliest_idx = idx
                        matched_tag = tag

                if earliest_idx != -1:
                    self.thought_accum += self.buffer[:earliest_idx]
                    self.buffer = self.buffer[earliest_idx + len(matched_tag):]
                    self.in_think = False
                else:
                    partial_close = False
                    for tag in self.close_tags:
                        for i in range(len(tag) - 1, 0, -1):
                            if self.buffer.lower().endswith(tag[:i]):
                                self.thought_accum += self.buffer[:-i]
                                self.buffer = self.buffer[-i:]
                                partial_close = True
                                break
                        if partial_close:
                            break
                    if not partial_close:
                        self.thought_accum += self.buffer
                        self.buffer = ""
                    break

        return "".join(output)

    def flush(self) -> str:
        if not self.in_think and self.buffer:
            res = self.buffer
            self.buffer = ""
            return res
        if self.in_think and self.buffer:
            self.thought_accum += self.buffer
        self.buffer = ""
        return ""


class ResponseBridge:
    def __init__(self, model, custom=()):
        self.response = {'id': 'resp_' + uuid.uuid4().hex, 'object': 'response',
                         'created_at': int(time.time()), 'status': 'in_progress',
                         'model': model, 'output': [], 'usage': None, 'error': None}
        self.mapping = custom if isinstance(custom, dict) else {name: {'name': name, 'namespace': None, 'custom': True} for name in custom}
        self.items = []
        self.calls = {}
        self.message = None
        self.finish = None
        self.usage = None
        self.think_filter = ThinkingFilter()
        self.reasoning_buffer = ""
        self.has_activity = False

    def _resolve_tool(self, name: str):
        if not self.mapping:
            return {'name': name, 'namespace': None, 'custom': False, 'tool_search': False, 'parameters': None}
        if name in self.mapping:
            return self.mapping[name]
        stripped = re.sub(r'^(?:default|functions)(?:__|\.)', '', name)
        if stripped in self.mapping:
            return self.mapping[stripped]
        for meta in self.mapping.values():
            m_name = meta.get('name', '')
            if m_name and (name == m_name or name.endswith('__' + m_name) or name.endswith('.' + m_name)):
                return meta
        raise ValueError('Provedor chamou ferramenta nao declarada')

    def initial(self):
        return [('response.created', {'response': dict(self.response)}),
                ('response.in_progress', {'response': dict(self.response)})]

    def consume(self, chunk):
        events = []
        if chunk.get('usage'):
            u = chunk['usage']
            self.usage = {
                'input_tokens': u.get('prompt_tokens', 0),
                'output_tokens': u.get('completion_tokens', 0),
                'total_tokens': u.get('total_tokens', 0),
                'input_tokens_details': {'cached_tokens': (u.get('prompt_tokens_details') or {}).get('cached_tokens', 0)},
                'output_tokens_details': {'reasoning_tokens': (u.get('completion_tokens_details') or {}).get('reasoning_tokens', 0)},
            }
        choices = chunk.get('choices', [])
        if not choices:
            return events
        choice = choices[0]
        if choice.get('finish_reason'):
            self.finish = choice['finish_reason']
        delta = choice.get('delta', choice.get('message', {}))
        r_chunk = delta.get('reasoning_content') or delta.get('reasoning')
        if isinstance(r_chunk, str) and r_chunk:
            self.reasoning_buffer += r_chunk
            self.has_activity = True
        raw_text = delta.get('content')
        if raw_text:
            self.has_activity = True
        text = self.think_filter.process(raw_text) if raw_text else None
        if text:
            if self.message is None:
                self.message = {'id': 'msg_' + uuid.uuid4().hex, 'type': 'message', 'role': 'assistant', 'status': 'in_progress', 'content': []}
                self.items.append(self.message)
                idx = self.items.index(self.message)
                events.append(('response.output_item.added', {'output_index': idx, 'item': dict(self.message)}))
                self.message['content'] = [{'type': 'output_text', 'text': '', 'annotations': []}]
                events.append(('response.content_part.added', {'item_id': self.message['id'], 'output_index': idx, 'content_index': 0, 'part': dict(self.message['content'][0])}))
            self.message['content'][0]['text'] += text
            events.append(('response.output_text.delta', {'item_id': self.message['id'], 'output_index': self.items.index(self.message), 'content_index': 0, 'delta': text}))
        for call in delta.get('tool_calls', []):
            self.has_activity = True
            key = call.get('index', 0)
            fn = call.get('function', {})
            if key not in self.calls:
                name = fn.get('name', '')
                mapped = self._resolve_tool(name)
                is_custom = mapped.get('custom', False)
                is_tsearch = mapped.get('tool_search', False)
                call_id = call.get('id') or 'call_' + uuid.uuid4().hex
                if is_tsearch:
                    item = {'id': 'tsc_' + uuid.uuid4().hex, 'type': 'tool_search_call',
                            'call_id': call_id, 'execution': 'client', 'arguments': {}, 'status': 'in_progress'}
                else:
                    item = {'id': 'fc_' + uuid.uuid4().hex, 'type': 'custom_tool_call' if is_custom else 'function_call',
                            'call_id': call_id, 'name': mapped['name'], 'status': 'in_progress'}
                    if mapped.get('namespace'):
                        item['namespace'] = mapped['namespace']
                        if mapped['namespace'] == 'collaboration' and not is_custom:
                            item['encrypted_function_args'] = []
                    item['input' if is_custom else 'arguments'] = ''
                self.calls[key] = {'item': item, 'raw': '', 'mapped': mapped}
                self.items.append(item)
                events.append(('response.output_item.added', {'output_index': self.items.index(item), 'item': dict(item)}))
            entry = self.calls[key]
            item = entry['item']
            fragment = fn.get('arguments', '')
            entry['raw'] += fragment
            if item['type'] in ('function_call', 'tool_search_call') and fragment:
                if item['type'] == 'function_call':
                    item['arguments'] += fragment
                events.append(('response.function_call_arguments.delta', {'item_id': item['id'], 'output_index': self.items.index(item), 'delta': fragment}))
        return events

    def complete(self):
        events = []
        flushed = self.think_filter.flush()
        if not self.items and not flushed:
            fallback_thought = (self.think_filter.thought_accum or self.reasoning_buffer).strip()
            if fallback_thought:
                flushed = fallback_thought
        if flushed:
            if self.message is None:
                self.message = {'id': 'msg_' + uuid.uuid4().hex, 'type': 'message', 'role': 'assistant', 'status': 'in_progress', 'content': []}
                self.items.append(self.message)
                idx = self.items.index(self.message)
                events.append(('response.output_item.added', {'output_index': idx, 'item': dict(self.message)}))
                self.message['content'] = [{'type': 'output_text', 'text': '', 'annotations': []}]
                events.append(('response.content_part.added', {'item_id': self.message['id'], 'output_index': idx, 'content_index': 0, 'part': dict(self.message['content'][0])}))
            self.message['content'][0]['text'] += flushed
            events.append(('response.output_text.delta', {'item_id': self.message['id'], 'output_index': self.items.index(self.message), 'content_index': 0, 'delta': flushed}))
        if self.finish is None:
            raise ValueError('Stream do provedor interrompido antes de finish_reason')
        if self.finish == 'content_filter':
            raise ValueError('Resposta bloqueada pelo provedor')
        if not self.items:
            raise ValueError('Provedor retornou uma resposta vazia')
        for entry in self.calls.values():
            item = entry['item']
            mapped = entry.get('mapped') or {}
            if item['type'] == 'custom_tool_call':
                item['input'] = _extract_custom_input(entry['raw'])
            elif item['type'] == 'tool_search_call':
                try:
                    item['arguments'] = json.loads(entry['raw'] or '{}')
                except Exception:
                    item['arguments'] = {'query': entry['raw']}
            elif item['type'] == 'function_call':
                schema = mapped.get('parameters') or (self.mapping.get(item['name']) or {}).get('parameters')
                item['arguments'] = normalize_tool_arguments(item['arguments'] or '{}', schema)
        for idx, item in enumerate(self.items):
            item['status'] = 'completed'
            common = {'item_id': item['id'], 'output_index': idx}
            if item['type'] == 'message':
                part = item['content'][0]
                events.append(('response.output_text.done', {**common, 'content_index': 0, 'text': part['text']}))
                events.append(('response.content_part.done', {**common, 'content_index': 0, 'part': part}))
            elif item['type'] == 'function_call':
                events.append(('response.function_call_arguments.done', {**common, 'name': item['name'], 'arguments': item['arguments']}))
            elif item['type'] == 'tool_search_call':
                events.append(('response.function_call_arguments.done', {**common, 'arguments': json.dumps(item['arguments'], ensure_ascii=False)}))
            else:
                events.append(('response.custom_tool_call_input.delta', {**common, 'delta': item['input']}))
                events.append(('response.custom_tool_call_input.done', {**common, 'input': item['input']}))
            events.append(('response.output_item.done', {'output_index': idx, 'item': item}))
        has_tool_calls = any(item.get('type') in ('function_call', 'custom_tool_call', 'tool_search_call') for item in self.items)
        is_incomplete = (self.finish == 'length' and not has_tool_calls)
        self.response.update(status='incomplete' if is_incomplete else 'completed', output=self.items, usage=self.usage)
        if is_incomplete:
            self.response['incomplete_details'] = {'reason': 'max_output_tokens'}
        events.append(('response.incomplete' if is_incomplete else 'response.completed', {'response': self.response}))
        return events


