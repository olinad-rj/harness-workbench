"""Stateless Responses -> Chat bridge, including function and custom tools."""
import json
import time
import uuid


def normalize_tool_arguments(raw_args: str, tool_schema: dict | None = None) -> str:
    """Coerce stringified JSON objects/arrays in tool arguments when schema expects non-string."""
    if not raw_args or not isinstance(raw_args, str):
        return raw_args
    try:
        parsed = json.loads(raw_args)
    except Exception:
        return raw_args
    if not isinstance(parsed, dict):
        return raw_args
    props = (tool_schema or {}).get('properties', {}) if isinstance(tool_schema, dict) else {}
    changed = False
    for k, v in list(parsed.items()):
        if isinstance(v, str):
            s = v.strip()
            if (s.startswith('{') and s.endswith('}')) or (s.startswith('[') and s.endswith(']')):
                prop_schema = props.get(k, {}) if isinstance(props, dict) else {}
                if prop_schema.get('type') != 'string':
                    try:
                        coerced = json.loads(s)
                        if isinstance(coerced, (dict, list)):
                            parsed[k] = coerced
                            changed = True
                    except Exception:
                        pass
    return json.dumps(parsed, ensure_ascii=False) if changed else raw_args


def translate_tools(payload):
    tools, mapping = [], {}
    def flatten(items, namespace=None):
        for tool in items:
            if tool.get('type') == 'namespace':
                yield from flatten(tool.get('tools', []), tool['name'])
            else:
                yield tool, namespace
    for tool, namespace in flatten(payload.get('tools', [])):
        kind = tool.get('type')
        # Codex advertises hosted search even to text-only catalog entries.
        # An offered optional tool must not prevent ordinary Chat inference.
        if kind in ('web_search', 'web_search_preview'):
            choice = payload.get('tool_choice', 'auto')
            if isinstance(choice, dict) and choice.get('type') == kind:
                raise ValueError('Busca web hospedada nao esta disponivel neste fallback')
            continue
        name = tool.get('name', '')
        wire_name = namespace + '__' + name if namespace else name
        mapping[wire_name] = {'name': name, 'namespace': namespace, 'custom': kind == 'custom', 'parameters': tool.get('parameters')}
        if kind == 'function':
            function = {k: v for k, v in tool.items() if k in ('name', 'description', 'parameters', 'strict')}
            function['name'] = wire_name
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
        self.open_tags = ("<think>", "<thought>")
        self.close_tags = ("</think>", "</thought>")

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
                    self.buffer = self.buffer[earliest_idx + len(matched_tag):]
                    self.in_think = False
                else:
                    partial_close = False
                    for tag in self.close_tags:
                        for i in range(len(tag) - 1, 0, -1):
                            if self.buffer.lower().endswith(tag[:i]):
                                self.buffer = self.buffer[-i:]
                                partial_close = True
                                break
                        if partial_close:
                            break
                    if not partial_close:
                        self.buffer = ""
                    break

        return "".join(output)

    def flush(self) -> str:
        if not self.in_think and self.buffer:
            res = self.buffer
            self.buffer = ""
            return res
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

    def initial(self):
        return [('response.created', {'response': dict(self.response)}),
                ('response.in_progress', {'response': dict(self.response)})]

    def consume(self, chunk):
        events = []
        if chunk.get('usage'):
            u = chunk['usage']
            self.usage = {'input_tokens': u.get('prompt_tokens', 0), 'output_tokens': u.get('completion_tokens', 0), 'total_tokens': u.get('total_tokens', 0)}
        choices = chunk.get('choices', [])
        if not choices:
            return events
        choice = choices[0]
        if choice.get('finish_reason'):
            self.finish = choice['finish_reason']
        delta = choice.get('delta', choice.get('message', {}))
        raw_text = delta.get('content')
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
            key = call.get('index', 0)
            fn = call.get('function', {})
            if key not in self.calls:
                name = fn.get('name', '')
                if self.mapping and name not in self.mapping:
                    raise ValueError('Provedor chamou ferramenta nao declarada')
                mapped = self.mapping.get(name, {'name': name, 'namespace': None, 'custom': False})
                is_custom = mapped['custom']
                item = {'id': 'fc_' + uuid.uuid4().hex, 'type': 'custom_tool_call' if is_custom else 'function_call',
                        'call_id': call.get('id') or 'call_' + uuid.uuid4().hex, 'name': mapped['name'], 'status': 'in_progress'}
                if mapped.get('namespace'):
                    item['namespace'] = mapped['namespace']
                item['input' if is_custom else 'arguments'] = ''
                self.calls[key] = {'item': item, 'raw': ''}
                self.items.append(item)
                events.append(('response.output_item.added', {'output_index': self.items.index(item), 'item': dict(item)}))
            entry = self.calls[key]
            item = entry['item']
            fragment = fn.get('arguments', '')
            entry['raw'] += fragment
            if item['type'] == 'function_call' and fragment:
                item['arguments'] += fragment
                events.append(('response.function_call_arguments.delta', {'item_id': item['id'], 'output_index': self.items.index(item), 'delta': fragment}))
        return events

    def complete(self):
        flushed = self.think_filter.flush()
        if flushed:
            if self.message is None:
                self.message = {'id': 'msg_' + uuid.uuid4().hex, 'type': 'message', 'role': 'assistant', 'status': 'in_progress', 'content': [{'type': 'output_text', 'text': '', 'annotations': []}]}
                self.items.append(self.message)
            self.message['content'][0]['text'] += flushed
        if self.finish is None:
            raise ValueError('Stream do provedor interrompido antes de finish_reason')
        if self.finish == 'content_filter':
            raise ValueError('Resposta bloqueada pelo provedor')
        if not self.items:
            raise ValueError('Provedor retornou uma resposta vazia')
        events = []
        for entry in self.calls.values():
            item = entry['item']
            if item['type'] == 'custom_tool_call':
                item['input'] = json.loads(entry['raw'])['input']
            elif item['type'] == 'function_call':
                schema = (self.mapping.get(item['name']) or {}).get('parameters')
                item['arguments'] = normalize_tool_arguments(item['arguments'], schema)
        for idx, item in enumerate(self.items):
            item['status'] = 'completed'
            common = {'item_id': item['id'], 'output_index': idx}
            if item['type'] == 'message':
                part = item['content'][0]
                events.append(('response.output_text.done', {**common, 'content_index': 0, 'text': part['text']}))
                events.append(('response.content_part.done', {**common, 'content_index': 0, 'part': part}))
            elif item['type'] == 'function_call':
                events.append(('response.function_call_arguments.done', {**common, 'name': item['name'], 'arguments': item['arguments']}))
            else:
                events.append(('response.custom_tool_call_input.delta', {**common, 'delta': item['input']}))
                events.append(('response.custom_tool_call_input.done', {**common, 'input': item['input']}))
            events.append(('response.output_item.done', {'output_index': idx, 'item': item}))
        has_tool_calls = any(item.get('type') in ('function_call', 'custom_tool_call') for item in self.items)
        is_incomplete = (self.finish == 'length' and not has_tool_calls)
        self.response.update(status='incomplete' if is_incomplete else 'completed', output=self.items, usage=self.usage)
        if is_incomplete:
            self.response['incomplete_details'] = {'reason': 'max_output_tokens'}
        events.append(('response.incomplete' if is_incomplete else 'response.completed', {'response': self.response}))
        return events

