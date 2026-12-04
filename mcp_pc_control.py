"""
FCF PC Control MCP Server (Opt-in)
Expõe ferramentas locais de controle do PC (shell, arquivos, processos, clipboard e abertura de apps/URLs)
para Codex / DeepSeek Harness somente quando pcControlEnabled estiver ativo no Harness Workbench.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Any


def _is_pc_control_enabled() -> bool:
    """Verifica em tempo real se o usuário ativou o MCP Controle do PC no Workbench."""
    try:
        cfg_file = Path.home() / ".free-codex-fallback" / "config.json"
        if cfg_file.exists():
            data = json.loads(cfg_file.read_text(encoding="utf-8"))
            return bool(data.get("pcControlEnabled", False))
    except Exception:
        pass
    return False


def _run_ps(script: str, timeout: int = 15) -> str:
    res = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return (res.stdout or res.stderr or "").strip()


def _exec_tool(name: str, args: dict[str, Any]) -> str:
    if not _is_pc_control_enabled():
        return "MCP Controle do PC está desativado nas configurações do Harness Workbench."

    if name == "run_command":
        cmd = str(args.get("command") or "").strip()
        if not cmd:
            return "Erro: command vazio."
        cwd = str(args.get("cwd") or ".")
        timeout = max(1, min(int(args.get("timeout") or 30), 120))
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", cmd],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        out = (res.stdout or "").strip()
        err = (res.stderr or "").strip()
        return f"exit_code={res.returncode}\nSTDOUT:\n{out[:8000]}\nSTDERR:\n{err[:4000]}".strip()

    if name == "read_file":
        p = Path(str(args.get("path") or ""))
        if not p.is_file():
            return f"Arquivo não encontrado: {p}"
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(1, int(args.get("start_line") or 1))
        end = min(len(lines), int(args.get("end_line") or (start + 199)))
        numbered = [f"{i}: {lines[i - 1]}" for i in range(start, end + 1)]
        return "\n".join(numbered) or "(arquivo vazio)"

    if name == "write_file":
        p = Path(str(args.get("path") or ""))
        content = str(args.get("content") or "")
        append = bool(args.get("append", False))
        p.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if append else "w"
        with p.open(mode, encoding="utf-8") as f:
            f.write(content)
        return f"OK: {len(content)} chars gravados em {p}"

    if name == "list_dir":
        p = Path(str(args.get("path") or "."))
        if not p.is_dir():
            return f"Diretório não encontrado: {p}"
        items = []
        for entry in sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))[:200]:
            items.append(f"{'[DIR] ' if entry.is_dir() else ''}{entry.name}")
        return "\n".join(items) or "(vazio)"

    if name == "list_processes":
        res = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=15)
        lines = [line for line in (res.stdout or "").splitlines() if line.strip()][:120]
        return "\n".join(lines) or "(nenhum processo)"

    if name == "kill_process":
        target = str(args.get("target") or "").strip()
        if not target:
            return "Erro: informe PID ou nome do processo (ex: notepad.exe)."
        flag = "/PID" if target.isdigit() else "/IM"
        res = subprocess.run(["taskkill", "/F", flag, target], capture_output=True, text=True, timeout=15)
        return f"exit_code={res.returncode}\n{(res.stdout or res.stderr).strip()}"

    if name == "open_app_or_url":
        target = str(args.get("target") or "").strip()
        if not target:
            return "Erro: target vazio."
        if target.startswith(("http://", "https://")):
            webbrowser.open(target)
        else:
            os.startfile(target)
        return f"Aberto: {target}"

    if name == "clipboard_get":
        return _run_ps("Get-Clipboard")

    if name == "clipboard_set":
        text = str(args.get("text") or "")
        subprocess.run(["clip"], input=text, text=True, check=True, timeout=10)
        return f"Copiado para a área de transferência ({len(text)} chars)."

    raise ValueError(f"Tool desconhecida: {name}")


TOOLS = [
    {
        "name": "run_command",
        "description": "Execute a PowerShell command on the user's Windows PC.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "PowerShell command to execute."},
                "cwd": {"type": "string", "description": "Working directory (default '.')."},
                "timeout": {"type": "integer", "description": "Timeout in seconds (default 30, max 120)."},
            },
            "required": ["command"],
        },
    },
    {
        "name": "read_file",
        "description": "Read lines from a file on the PC.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "start_line": {"type": "integer"},
                "end_line": {"type": "integer"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "Create, overwrite, or append to a file on the PC.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
                "append": {"type": "boolean"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "list_dir",
        "description": "List files and directories at a path.",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
        },
    },
    {
        "name": "list_processes",
        "description": "List running Windows processes.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "kill_process",
        "description": "Terminate a process by PID or executable name (e.g. notepad.exe).",
        "inputSchema": {
            "type": "object",
            "properties": {"target": {"type": "string"}},
            "required": ["target"],
        },
    },
    {
        "name": "open_app_or_url",
        "description": "Open a local file, application, or URL on the PC.",
        "inputSchema": {
            "type": "object",
            "properties": {"target": {"type": "string"}},
            "required": ["target"],
        },
    },
    {
        "name": "clipboard_get",
        "description": "Read current text from the Windows clipboard.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "clipboard_set",
        "description": "Write text to the Windows clipboard.",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
]


def _write_rpc(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> None:
    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        req_id = None
        try:
            req = json.loads(raw)
            req_id = req.get("id")
            method = req.get("method", "")
            params = req.get("params") or {}

            if method == "initialize":
                _write_rpc({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": params.get("protocolVersion") or "2024-11-05",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "fcf_pc_control", "version": "1.0.0"},
                    },
                })
            elif method in ("notifications/initialized", "initialized"):
                continue
            elif method == "tools/list":
                _write_rpc({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
            elif method == "tools/call":
                name = str(params.get("name") or "")
                args = params.get("arguments") or {}
                out = _exec_tool(name, args)
                _write_rpc({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": out}]},
                })
            elif req_id is not None:
                _write_rpc({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                })
        except Exception as exc:
            if req_id is not None:
                _write_rpc({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32000, "message": str(exc)},
                })


if __name__ == "__main__":
    main()
