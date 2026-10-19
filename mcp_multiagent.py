"""
FCF Multi-Agent Orchestrator MCP Server with Multi-Provider Load Balancing
Dispatches subtasks in equilibrium across NVIDIA NIM, OpenRouter Free, and Nous Hermes.
"""
from __future__ import annotations

import sys
import json
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed

from pathlib import Path

PROXY_URL = "http://127.0.0.1:10100/v1/chat/completions"

def _is_multiagent_enabled() -> bool:
    """Verifica em tempo real se o usuário manteve o MCP Multi-Agentes ativado no Workbench."""
    try:
        cfg_file = Path.home() / ".free-codex-fallback" / "config.json"
        if cfg_file.exists():
            data = json.loads(cfg_file.read_text(encoding="utf-8"))
            return bool(data.get("multiAgentsEnabled", True))
    except Exception:
        pass
    return True

# Provedores base para balanceamento equilibrado de carga
BALANCED_PROVIDERS = [
    ("nvidia", "nvidia/fallback", "NVIDIA NIM"),
    ("openrouter", "openrouter/fallback", "OpenRouter Free"),
    ("hermes", "hermes/fallback", "Nous Hermes"),
    ("opencode", "opencode/fallback", "OpenCode Zen"),
]

ROLE_PREFERRED = {
    "coder": "openrouter/fallback",       # Cohere North Mini Code / Laguna
    "reasoner": "nvidia/fallback",        # Nemotron 3 Ultra 550B / Super 120B
    "planner": "hermes/fallback",         # Meituan LongCat 2.5 Preview (1M)
    "fast": "opencode/fallback",          # Big Pickle / Nemotron Ultra / MiMo Flash
    "opencode": "opencode/fallback",
    "nvidia": "nvidia/fallback",
    "openrouter": "openrouter/fallback",
    "hermes": "hermes/fallback"
}

# Specialists no estilo dsh-legion: o agente escolhe a intenção, não o modelo.
# routes = ordem de preferência; também é a ordem de failover.
SPECIALISTS = {
    "quick": (
        "Finish the focused task quickly. Return concise evidence and exact source paths.",
        ["hermes/fallback", "openrouter/fallback", "opencode/fallback", "nvidia/fallback"],
    ),
    "deep": (
        "Work autonomously. Identify invariants, implement carefully, and verify the result before reporting.",
        ["hermes/fallback", "nvidia/fallback", "openrouter/fallback", "opencode/fallback"],
    ),
    "review": (
        "Act as an adversarial reviewer. Report concrete findings with severity, evidence, and a practical fix. "
        "Do not praise or restate the task.",
        ["nvidia/fallback", "openrouter/fallback", "hermes/fallback", "opencode/fallback"],
    ),
}
ALL_ROLES = sorted(SPECIALISTS) + ["coder", "reasoner", "planner", "fast", "nvidia", "openrouter", "hermes", "opencode", "auto"]

import re


def _strip_thoughts(text: str) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"(?is)<think(?:ing)?>.*?</think(?:ing)?>|<thought>.*?</thought>", "", text).strip()
    return cleaned or text.strip()


def call_single_provider(model_id: str, role_name: str, task: str) -> str:
    persona = SPECIALISTS[role_name.lower()][0] if role_name.lower() in SPECIALISTS else (
        "Focus exclusively on completing the given subtask with high technical precision, "
        "directness, and functional code/analysis. Avoid boilerplate."
    )
    payload = {
        "model": model_id,
        "messages": [
            {
                "role": "system",
                "content": f"You are a specialized AI subagent with role: {role_name.upper()}.\n{persona}"
            },
            {"role": "user", "content": task}
        ],
        "temperature": 0.2
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        PROXY_URL,
        data=data,
        headers={"Content-Type": "application/json", "Authorization": "Bearer local"}
    )
    with urllib.request.urlopen(req, timeout=240) as resp:
        res_data = json.loads(resp.read().decode("utf-8"))
        msg = (res_data.get("choices") or [{}])[0].get("message") or {}
        raw_text = msg.get("content") or msg.get("reasoning_content") or ""
        return _strip_thoughts(str(raw_text))

def query_subagent_with_failover(role: str, task: str, preferred_provider: str | None = None, explicit_model: str | None = None) -> tuple[str, str]:
    """
    Executa a tarefa no provedor ou modelo puro indicado. Se falhar por rate-limit ou sobrecarga,
    faz failover automático para os outros provedores (NVIDIA <-> OpenRouter <-> Nous <-> OpenCode).
    """
    all_models = ["nvidia/fallback", "openrouter/fallback", "hermes/fallback", "opencode/fallback"]
    if explicit_model and "/" in explicit_model:
        targets = [explicit_model] + [m for m in all_models if m != explicit_model]
    elif "/" in role and role.split("/", 1)[0] in ("nvidia", "openrouter", "hermes", "opencode", "super"):
        targets = [role] + [m for m in all_models if m != role]
    elif role.lower() in SPECIALISTS:
        targets = SPECIALISTS[role.lower()][1]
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
            content = call_single_provider(model_id, role, task)
            return prov_tag, content
        except urllib.error.HTTPError as e:
            last_error = f"HTTP {e.code}"
            continue
        except Exception as e:
            last_error = str(e)
            continue

    return "FAIL", f"[Todos os provedores falharam para o subagente {role}. Ultimo erro: {last_error}]"

def execute_parallel(tasks: list[dict[str, str]] | str) -> str:
    if isinstance(tasks, str):
        try:
            tasks = json.loads(tasks)
        except Exception:
            tasks = [{"role": "auto", "task": tasks}]
    if not tasks or not isinstance(tasks, list):
        return "Nenhuma tarefa informada para os subagentes."

    results = {}
    assigned_tasks = []

    # Equilibra as tarefas distribuindo-as em round-robin entre NVIDIA, OpenRouter, Nous Hermes e OpenCode
    for idx, t in enumerate(tasks):
        if isinstance(t, str):
            t = {"role": "auto", "task": t}
        if not isinstance(t, dict):
            continue
        explicit_role = str(t.get("role") or t.get("provider") or "auto")
        explicit_model = t.get("model")
        task_text = str(t.get("task") or t.get("prompt") or t.get("query") or t.get("input") or "")
        if explicit_role in ("auto", "balanced", ""):
            prov_key, prov_model, _ = BALANCED_PROVIDERS[idx % len(BALANCED_PROVIDERS)]
            preferred = prov_key
            effective_role = f"subagent-{prov_key}"
        elif explicit_role in ROLE_PREFERRED or explicit_role in SPECIALISTS or "/" in explicit_role:
            preferred = explicit_role
            effective_role = explicit_role
        else:
            prov_key = BALANCED_PROVIDERS[idx % len(BALANCED_PROVIDERS)][0]
            preferred = prov_key
            effective_role = explicit_role

        assigned_tasks.append((idx, effective_role, task_text, preferred, explicit_model))

    if not assigned_tasks:
        return "Nenhuma tarefa valida informada para os subagentes."

    with ThreadPoolExecutor(max_workers=min(len(assigned_tasks), 9)) as executor:
        future_map = {
            executor.submit(query_subagent_with_failover, role, task, preferred, explicit_model): (idx, role, preferred)
            for idx, role, task, preferred, explicit_model in assigned_tasks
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
                    "version": "1.0.1"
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
                                    "description": "Optional pure model ID (e.g. 'openrouter/cohere/north-mini-code:free', 'nvidia/nemotron-3-ultra-550b-a55b', 'opencode/big-pickle')."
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
                                                "description": "Optional pure model ID (e.g. 'openrouter/cohere/north-mini-code:free', 'opencode/big-pickle')."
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
            task = str(args.get("task") or args.get("prompt") or args.get("query") or args.get("input") or "")
            if not task.strip():
                raise ValueError("'task' vazio")
            prov_tag, ans = query_subagent_with_failover(role, task, explicit_model=model)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": f"[{prov_tag}]\n{ans}"}]}
            }
        elif tool_name == "fcf_parallel_subagents":
            tasks = args.get("tasks") or args.get("subtasks") or []
            ans = execute_parallel(tasks)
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

def main():
    # stdio do Windows usa cp1252 por padrão e quebra acentos do português
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        req = None
        try:
            req = json.loads(line)
            res = handle_request(req)
            if res is not None:
                sys.stdout.write(json.dumps(res, ensure_ascii=False) + "\n")
                sys.stdout.flush()
        except Exception as e:
            sys.stderr.write(f"Erro no MCP: {e}\n")
            sys.stderr.flush()
            # sem resposta o cliente MCP fica pendurado até o timeout
            rid = req.get("id") if isinstance(req, dict) else None
            if rid is not None:
                sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": str(e)}}) + "\n")
                sys.stdout.flush()

if __name__ == "__main__":
    main()
