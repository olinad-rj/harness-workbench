"""
FCF Multi-Agent Orchestrator MCP Server with Multi-Provider Load Balancing
Dispatches subtasks in equilibrium across NVIDIA NIM, OpenRouter Free, and Nous Hermes.
"""
from __future__ import annotations

import sys
import json
import threading
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed

from pathlib import Path

PROXY_URL = "http://127.0.0.1:10100/v1/chat/completions"
_STDOUT_LOCK = threading.Lock()
_MAX_PARALLEL_SUBAGENTS = 16


def _read_workbench_config() -> dict:
    try:
        cfg_file = Path.home() / ".free-codex-fallback" / "config.json"
        if cfg_file.exists():
            data = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _is_multiagent_enabled() -> bool:
    """Verifica em tempo real se o usuário manteve o MCP Multi-Agentes ativado no Workbench."""
    return bool(_read_workbench_config().get("multiAgentsEnabled", True))


def _get_active_balanced_providers() -> list[tuple[str, str, str]]:
    """Retorna apenas provedores habilitados e autenticados no Workbench para round-robin sem desperdício."""
    provs = _read_workbench_config().get("providers") or {}
    active = []
    for item in BALANCED_PROVIDERS:
        p_key = item[0]
        p_cfg = provs.get(p_key) or {}
        if p_cfg.get("enabled") and (p_cfg.get("apiKey") or (p_key == "deepai" and p_cfg.get("deviceId"))):
            active.append(item)
    return active or list(BALANCED_PROVIDERS)

# Provedores base para balanceamento equilibrado de carga
BALANCED_PROVIDERS = [
    ("nvidia", "nvidia/fallback", "NVIDIA NIM"),
    ("openrouter", "openrouter/fallback", "OpenRouter Free"),
    ("hermes", "hermes/fallback", "Nous Hermes"),
    ("opencode", "opencode/fallback", "OpenCode Zen"),
    ("deepai", "deepai/fallback", "DeepAI Code"),
]

ROLE_PREFERRED = {
    "coder": "openrouter/fallback",       # Cohere North Mini Code / Laguna
    "reasoner": "nvidia/fallback",        # Nemotron 3 Ultra 550B / Super 120B
    "planner": "hermes/fallback",         # Meituan LongCat 2.5 Preview (1M)
    "fast": "deepai/fallback",            # DeepAI Code / Flash models
    "opencode": "opencode/fallback",
    "nvidia": "nvidia/fallback",
    "openrouter": "openrouter/fallback",
    "hermes": "hermes/fallback",
    "deepai": "deepai/fallback",
}

# Specialists no estilo dsh-legion: o agente escolhe a intenção, não o modelo.
# routes = ordem de preferência; também é a ordem de failover.
SPECIALISTS = {
    "quick": (
        "Finish the focused task quickly. Return concise evidence and exact source paths.",
        ["deepai/fallback", "hermes/fallback", "openrouter/fallback", "opencode/fallback", "nvidia/fallback"],
    ),
    "deep": (
        "Work autonomously. Identify invariants, implement carefully, and verify the result before reporting.",
        ["hermes/fallback", "nvidia/fallback", "deepai/fallback", "openrouter/fallback", "opencode/fallback"],
    ),
    "review": (
        "Act as an adversarial reviewer. Report concrete findings with severity, evidence, and a practical fix. "
        "Do not praise or restate the task.",
        ["nvidia/fallback", "openrouter/fallback", "deepai/fallback", "hermes/fallback", "opencode/fallback"],
    ),
}
ALL_ROLES = sorted(SPECIALISTS) + ["coder", "reasoner", "planner", "fast", "nvidia", "openrouter", "hermes", "opencode", "deepai", "auto"]

import re

MAX_READ_STEPS = 5
_IGNORED_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "build", "dist"}
_BLOCKED_NAMES = {".env", "auth.json", "opencode.db", ".credentials.yaml", "secrets.json"}

READONLY_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_dir",
            "description": "List files and subdirectories in a directory (read-only).",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Directory path (default '.')."}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_text",
            "description": "Search for a text or regex pattern in files (read-only).",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Text or regex to search for."},
                    "path": {"type": "string", "description": "File or directory path (default '.')."},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a line range from a text file (max 200 lines per call).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path to read."},
                    "start_line": {"type": "integer", "description": "1-based start line (default 1)."},
                    "end_line": {"type": "integer", "description": "1-based end line (default 120)."},
                },
                "required": ["path"],
            },
        },
    },
]


def _is_blocked_path(p: Path) -> bool:
    name = p.name.lower()
    if name in _BLOCKED_NAMES or name.startswith(".env.") or p.suffix.lower() in (".pem", ".key"):
        return True
    return ".free-codex-fallback" in str(p).lower() and name == "config.json"


def _exec_readonly_tool(name: str, raw_args: str | dict) -> str:
    try:
        args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
        if not isinstance(args, dict):
            args = {}
    except Exception:
        return "Erro: argumentos JSON invalidos."

    try:
        if name == "list_dir":
            target = Path(str(args.get("path") or ".")).expanduser().resolve()
            if not target.is_dir():
                return f"Diretorio nao encontrado: {target}"
            entries = []
            for item in sorted(target.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
                if item.name in _IGNORED_DIRS:
                    continue
                entries.append(f"{item.name}/" if item.is_dir() else item.name)
                if len(entries) >= 60:
                    entries.append("... (truncado em 60 itens)")
                    break
            return "\n".join(entries) or "(diretorio vazio)"

        if name == "read_file":
            target = Path(str(args.get("path") or "")).expanduser().resolve()
            if _is_blocked_path(target):
                return "Acesso negado: arquivo sensivel protegido."
            if not target.is_file():
                return f"Arquivo nao encontrado: {target}"
            start = max(1, int(args.get("start_line") or 1))
            end = min(start + 199, max(start, int(args.get("end_line") or (start + 119))))
            lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
            slice_lines = [f"{i}: {lines[i - 1]}" for i in range(start, min(end, len(lines)) + 1)]
            out = "\n".join(slice_lines)
            return out[:16000] if out else "(arquivo vazio ou intervalo fora do fim)"

        if name == "search_text":
            pattern = str(args.get("pattern") or "").strip()
            if not pattern:
                return "Erro: pattern vazio."
            rx = re.compile(pattern, re.IGNORECASE)
            root = Path(str(args.get("path") or ".")).expanduser().resolve()
            files = [root] if root.is_file() else [
                f for f in root.rglob("*")
                if f.is_file() and not any(part in _IGNORED_DIRS for part in f.parts)
            ]
            hits = []
            for f in files:
                if _is_blocked_path(f) or f.stat().st_size > 262144:
                    continue
                try:
                    for lineno, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                        if rx.search(line):
                            hits.append(f"{f}:{lineno}: {line.strip()[:160]}")
                            if len(hits) >= 30:
                                return "\n".join(hits) + "\n... (truncado em 30 ocorrencias)"
                except Exception:
                    continue
            return "\n".join(hits) or "Nenhuma ocorrencia encontrada."

        return f"Ferramenta desconhecida: {name}"
    except Exception as exc:
        return f"Erro ao executar {name}: {exc}"


def _strip_thoughts(text: str) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"(?is)<think(?:ing)?>.*?</think(?:ing)?>|<thought>.*?</thought>", "", text).strip()
    return cleaned or text.strip()


def _post_proxy(payload: dict) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        PROXY_URL,
        data=data,
        headers={"Content-Type": "application/json", "Authorization": "Bearer local"},
    )
    with urllib.request.urlopen(req, timeout=240) as resp:
        return json.loads(resp.read().decode("utf-8"))


def call_single_provider(model_id: str, role_name: str, task: str, effort: str | None = None) -> str:
    persona = SPECIALISTS[role_name.lower()][0] if role_name.lower() in SPECIALISTS else (
        "Focus exclusively on completing the given subtask with high technical precision, "
        "directness, and functional code/analysis. Avoid boilerplate."
    )
    messages: list[dict] = [
        {
            "role": "system",
            "content": (
                f"You are a specialized AI subagent with role: {role_name.upper()}.\n{persona}\n"
                "You have read-only tools (list_dir, search_text, read_file) to inspect files before answering."
            ),
        },
        {"role": "user", "content": task},
    ]

    use_tools = True
    eff = effort.strip().lower() if isinstance(effort, str) and effort.strip() else None
    for step in range(MAX_READ_STEPS + 1):
        payload: dict = {"model": model_id, "messages": messages, "temperature": 0.2}
        if eff:
            payload["reasoning_effort"] = eff
        if use_tools and step < MAX_READ_STEPS:
            payload["tools"] = READONLY_TOOLS
        try:
            res_data = _post_proxy(payload)
        except urllib.error.HTTPError as exc:
            if use_tools and exc.code in (400, 422) and step == 0:
                use_tools = False
                fallback_payload: dict = {"model": model_id, "messages": messages, "temperature": 0.2}
                if eff:
                    fallback_payload["reasoning_effort"] = eff
                res_data = _post_proxy(fallback_payload)
            else:
                raise

        msg = (res_data.get("choices") or [{}])[0].get("message") or {}
        tool_calls = msg.get("tool_calls") or []
        if tool_calls and use_tools and step < MAX_READ_STEPS:
            messages.append({
                "role": "assistant",
                "content": msg.get("content") or "",
                "tool_calls": tool_calls,
            })
            for tc in tool_calls:
                fn = tc.get("function") or {}
                result_text = _exec_readonly_tool(fn.get("name", ""), fn.get("arguments", "{}"))
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.get("id") or "call_0",
                    "content": result_text,
                })
            continue

        raw_text = msg.get("content") or msg.get("reasoning_content") or ""
        return _strip_thoughts(str(raw_text))

    return ""

def query_subagent_with_failover(
    role: str,
    task: str,
    preferred_provider: str | None = None,
    explicit_model: str | None = None,
    effort: str | None = None,
) -> tuple[str, str]:
    """
    Executa a tarefa no provedor ou modelo puro indicado. Se falhar por rate-limit ou sobrecarga,
    faz failover automático para os outros provedores ativos.
    """
    active_fallbacks = [m for _, m, _ in _get_active_balanced_providers()]
    all_models = active_fallbacks + [
        m for m in ("deepai/fallback", "nvidia/fallback", "openrouter/fallback", "hermes/fallback", "opencode/fallback")
        if m not in active_fallbacks
    ]
    if explicit_model and "/" in explicit_model:
        targets = [explicit_model] + [m for m in all_models if m != explicit_model]
    elif "/" in role and role.split("/", 1)[0] in ("nvidia", "openrouter", "hermes", "opencode", "deepai", "super"):
        targets = [role] + [m for m in all_models if m != role]
    elif role.lower() in SPECIALISTS:
        spec_routes = SPECIALISTS[role.lower()][1]
        active_set = set(active_fallbacks)
        targets = [m for m in spec_routes if m in active_set] + [m for m in spec_routes if m not in active_set]
    else:
        if preferred_provider and preferred_provider in ROLE_PREFERRED:
            primary_model = ROLE_PREFERRED[preferred_provider]
        elif role.lower() in ROLE_PREFERRED:
            primary_model = ROLE_PREFERRED[role.lower()]
        else:
            primary_model = "super/fallback"

        targets = [primary_model] + [m for m in all_models if m != primary_model]

    last_error = ""
    for model_id in targets:
        prov_tag = model_id if not model_id.endswith("/fallback") else model_id.split("/")[0].upper()
        try:
            content = call_single_provider(model_id, role, task, effort=effort) if effort else call_single_provider(model_id, role, task)
            return prov_tag, content
        except urllib.error.HTTPError as e:
            last_error = f"HTTP {e.code}"
            continue
        except Exception as e:
            last_error = str(e)
            continue

    return "FAIL", f"[Todos os provedores falharam para o subagente {role}. Ultimo erro: {last_error}]"

def execute_parallel(tasks: list[dict[str, str]] | str, default_effort: str | None = None) -> str:
    if isinstance(tasks, str):
        try:
            tasks = json.loads(tasks)
        except Exception:
            tasks = [{"role": "auto", "task": tasks}]
    if not tasks or not isinstance(tasks, list):
        return "Nenhuma tarefa informada para os subagentes."

    results = {}
    assigned_tasks = []
    pool_providers = _get_active_balanced_providers()

    # Equilibra as tarefas distribuindo-as em round-robin apenas entre os provedores ativos
    for idx, t in enumerate(tasks):
        if isinstance(t, str):
            t = {"role": "auto", "task": t}
        if not isinstance(t, dict):
            continue
        explicit_role = str(t.get("role") or t.get("provider") or "auto")
        explicit_model = t.get("model")
        task_effort = t.get("effort") or t.get("reasoning_effort") or default_effort
        task_text = str(t.get("task") or t.get("prompt") or t.get("query") or t.get("input") or "")
        if explicit_role in ("auto", "balanced", ""):
            prov_key, prov_model, _ = pool_providers[idx % len(pool_providers)]
            preferred = prov_key
            effective_role = f"subagent-{prov_key}"
        elif explicit_role in ROLE_PREFERRED or explicit_role in SPECIALISTS or "/" in explicit_role:
            preferred = explicit_role
            effective_role = explicit_role
        else:
            prov_key = pool_providers[idx % len(pool_providers)][0]
            preferred = prov_key
            effective_role = explicit_role

        assigned_tasks.append((idx, effective_role, task_text, preferred, explicit_model, task_effort))

    if not assigned_tasks:
        return "Nenhuma tarefa valida informada para os subagentes."

    with ThreadPoolExecutor(max_workers=min(len(assigned_tasks), _MAX_PARALLEL_SUBAGENTS)) as executor:
        future_map = {
            executor.submit(query_subagent_with_failover, role, task, preferred, explicit_model, task_effort): (idx, role, preferred)
            for idx, role, task, preferred, explicit_model, task_effort in assigned_tasks
        }
        for future in as_completed(future_map):
            idx, role, preferred = future_map[future]
            try:
                prov_tag, out = future.result()
            except Exception as e:
                prov_tag, out = "FAIL", f"[Exceção na execução: {e}]"
            results[idx] = (role, prov_tag, out)

    formatted = []
    for idx in sorted(results.keys()):
        role, prov_tag, out = results[idx]
        formatted.append(f"### [SUBAGENT: {role.upper()} // Executado em: {prov_tag}]\n{out}")
    return "\n\n---\n\n".join(formatted)

def handle_request(req: dict) -> dict | None:
    method = req.get("method")
    req_id = req.get("id")

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": "fcf-multiagent",
                    "version": "1.0.3"
                }
            }
        }
    elif method == "notifications/initialized":
        return None
    elif method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    elif method == "tools/list":
        if not _is_multiagent_enabled():
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": []}}
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "tools": [
                    {
                        "name": "fcf_call_subagent",
                        "description": (
                            "DELEGATION TOOL: Dispatches a subtask to a specialized AI subagent running on a distinct provider or pure model.\n"
                            "Use this when a focused task benefits from a dedicated persona:\n"
                            "- 'quick': Fast extraction, summarization, or quick lookup.\n"
                            "- 'deep': Complex architecture, root cause analysis, sustained technical reasoning.\n"
                            "- 'review': Adversarial code/security inspection (auditing without bias).\n"
                            "- 'coder': High-intensity code implementation (OpenRouter Free).\n"
                            "- 'reasoner': Difficult logic & planning (NVIDIA NIM 550B 1M).\n"
                            "- 'planner': Context-heavy planning with 1M tokens (Nous Hermes LongCat 2.5).\n"
                            "- 'fast': Agentic coding specialist (OpenCode Zen Big Pickle / 1M models)."
                        ),
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "role": {
                                    "type": "string",
                                    "enum": ALL_ROLES,
                                    "description": "The specialist role or provider best suited for this subtask."
                                },
                                "model": {
                                    "type": "string",
                                    "description": "Optional pure model ID (e.g. 'deepai/glm-5.3-flash', 'openrouter/cohere/north-mini-code:free', 'nvidia/nemotron-3-ultra-550b-a55b')."
                                },
                                "effort": {
                                    "type": "string",
                                    "enum": ["none", "low", "medium", "high", "xhigh"],
                                    "description": "Optional reasoning effort level for this subagent."
                                },
                                "task": {
                                    "type": "string",
                                    "description": "Complete, standalone instruction for the subagent, including any necessary context or code snippet."
                                }
                            },
                            "required": ["role", "task"]
                        }
                    },
                    {
                        "name": "fcf_parallel_subagents",
                        "description": (
                            "PARALLEL MULTI-AGENT ORCHESTRATION: Executes multiple subagent tasks SIMULTANEOUSLY in parallel.\n"
                            "As the lead orchestrator, use this tool to divide a large problem into multiple independent subtasks.\n"
                            "Each subtask is assigned to a different specialized provider/persona (NVIDIA NIM, OpenRouter, Nous Hermes, OpenCode Zen)\n"
                            "and executed concurrently to maximize speed and bypass individual rate limits.\n"
                            "Returns all subagents' findings bundled together for your synthesis."
                        ),
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "tasks": {
                                    "type": "array",
                                    "description": "List of subtasks to be dispatched and executed concurrently in parallel.",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "role": {
                                                "type": "string",
                                                "enum": ALL_ROLES,
                                                "description": "Specialist persona: 'quick', 'deep', 'review', 'coder', 'reasoner', 'planner', 'fast', or 'auto' (balanced distribution)."
                                            },
                                            "model": {
                                                "type": "string",
                                                "description": "Optional pure model ID (e.g. 'deepai/glm-5.3-flash', 'openrouter/cohere/north-mini-code:free')."
                                            },
                                            "effort": {
                                                "type": "string",
                                                "enum": ["none", "low", "medium", "high", "xhigh"],
                                                "description": "Optional reasoning effort level for this specific subagent."
                                            },
                                            "task": {
                                                "type": "string",
                                                "description": "Detailed, self-contained instruction for this specific subagent."
                                            }
                                        },
                                        "required": ["task"]
                                    }
                                }
                            },
                            "required": ["tasks"]
                        }
                    }
                ]
            }
        }
    elif method == "tools/call":
        if not _is_multiagent_enabled():
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": "[MCP Multi-Agentes está desativado no Codex Free Workbench.]"}]}
            }
        params = req.get("params", {})
        tool_name = params.get("name")
        args = params.get("arguments", {})
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except Exception:
                args = {"task": args}
        if not isinstance(args, dict):
            args = {}
        if tool_name == "fcf_call_subagent":
            role = str(args.get("role") or args.get("provider") or "auto")
            model = args.get("model")
            effort = args.get("effort") or args.get("reasoning_effort")
            task = str(args.get("task") or args.get("prompt") or args.get("query") or args.get("input") or "")
            if not task.strip():
                raise ValueError("'task' vazio")
            prov_tag, ans = query_subagent_with_failover(role, task, explicit_model=model, effort=effort)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": f"[{prov_tag}]\n{ans}"}]}
            }
        elif tool_name == "fcf_parallel_subagents":
            tasks = args.get("tasks") or args.get("subtasks") or []
            effort = args.get("effort") or args.get("reasoning_effort")
            ans = execute_parallel(tasks, default_effort=effort)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": ans}]}
            }
        else:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Ferramenta desconhecida: {tool_name}"}
            }
    else:
        if req_id is not None:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": "Metodo nao suportado"}}
        return None

def _write_jsonrpc(payload: dict) -> None:
    line = json.dumps(payload, ensure_ascii=False) + "\n"
    with _STDOUT_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()


def _dispatch_line(raw_line: str) -> None:
    req = None
    try:
        req = json.loads(raw_line)
        res = handle_request(req)
        if res is not None:
            _write_jsonrpc(res)
    except Exception as e:
        sys.stderr.write(f"Erro no MCP: {e}\n")
        sys.stderr.flush()
        rid = req.get("id") if isinstance(req, dict) else None
        if rid is not None:
            _write_jsonrpc({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": str(e)}})


def main():
    # stdio do Windows usa cp1252 por padrão e quebra acentos do português
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    with ThreadPoolExecutor(max_workers=_MAX_PARALLEL_SUBAGENTS) as rpc_pool:
        while True:
            line = sys.stdin.readline()
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            try:
                peek = json.loads(line)
            except Exception:
                _dispatch_line(line)
                continue
            # tools/call roda em paralelo para permitir múltiplos fcf_call_subagent simultâneos
            if isinstance(peek, dict) and peek.get("method") == "tools/call":
                rpc_pool.submit(_dispatch_line, line)
            else:
                _dispatch_line(line)

if __name__ == "__main__":
    main()
