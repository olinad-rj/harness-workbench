"""Atomic and reversible Codex integration. Never kills Codex."""
import copy
import json
import os
import re
import subprocess
import shutil
import sys
import tempfile
import threading
import time
import tomllib
import urllib.request
from pathlib import Path
from harness.config_manager import (
    APP_DIR,
    CODEX_CONFIG,
    load_app_config,
    build_super_fallback_chain,
    get_provider_targets,
    get_exposed_api_models,
    get_public_model_id,
    format_ctx_label,
    REASONING_EFFORT_ORDER,
    REASONING_EFFORT_DESCRIPTIONS,
    infer_model_efforts,
)
from harness.proxy_server import PROXY_VERSION

_lock = threading.RLock()
KEYS = ('model', 'model_provider', 'model_catalog_json', 'openai_base_url', 'web_search')
BEGIN = '# BEGIN Free Codex Fallback'
END = '# END Free Codex Fallback'

def atomic_write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='fcf.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

def safe_write_json(path, data):
    atomic_write(path, json.dumps(data, indent=2, ensure_ascii=False) + '\n')

def _resolve_mcp_command(script_name: str = "mcp_multiagent.py", frozen_flag: str = "--mcp") -> tuple[Path, str]:
    """Resolve executável e argumento do MCP (funciona com Python instalado ou 100% standalone via .exe)."""
    APP_DIR.mkdir(parents=True, exist_ok=True)
    persisted_mcp = APP_DIR / script_name
    
    # Extrai o script MCP para ~/.free-codex-fallback se existir no bundle
    base_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
    bundled_mcp = base_dir / script_name
    try:
        if bundled_mcp.exists():
            shutil.copyfile(bundled_mcp, persisted_mcp)
    except Exception:
        pass

    python_exe = Path(sys.executable).resolve()
    script_target = str(persisted_mcp if persisted_mcp.exists() else Path(__file__).resolve().parents[1] / script_name)
    if not getattr(sys, "frozen", False):
        if python_exe.name.lower() == "pythonw.exe":
            py_console = python_exe.with_name("python.exe")
            if py_console.exists():
                python_exe = py_console
        if python_exe.exists():
            return python_exe, script_target

    local_py = Path.home() / "AppData" / "Local" / "Programs" / "Python"
    if local_py.exists() and persisted_mcp.exists():
        for py_dir in sorted(local_py.glob("Python*"), reverse=True):
            cand = py_dir / "python.exe"
            if cand.exists():
                return cand.resolve(), str(persisted_mcp)

    py_cand = shutil.which("python")
    if py_cand and "WindowsApps" not in py_cand and persisted_mcp.exists():
        return Path(py_cand).resolve(), str(persisted_mcp)

    if getattr(sys, "frozen", False):
        return python_exe, frozen_flag
    return python_exe, script_target

def proxy_health():
    try:
        with urllib.request.urlopen('http://127.0.0.1:10100/healthz', timeout=1) as response:
            data = json.load(response)
        return data.get('proxy') == 'free-codex-fallback-native' and data.get('version') == PROXY_VERSION
    except Exception:
        return False

def _is_fcf_process(pid):
    """True only if the process on the port is our proxy (never kill unrelated listeners)."""
    try:
        cmd = subprocess.check_output(
            ['powershell', '-NoProfile', '-Command', f'(Get-CimInstance Win32_Process -Filter "ProcessId={pid}").CommandLine'],
            text=True, errors='replace', creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=5
        ).strip().lower()
    except Exception:
        return False
    return any(marker in cmd for marker in ('proxy_server.py', 'workbench', 'free-codex-fallback', 'free_codex_fallback'))

def stop_old_proxy():
    try:
        # netstat on pt-BR Windows outputs OEM CP850 ("Conexões ativas"), which fails UTF-8 decoding without errors='replace'.
        out = subprocess.check_output(
            ['netstat', '-ano'],
            text=True, errors='replace', creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        )
        for line in out.splitlines():
            if ':10100 ' in line and 'LISTENING' in line:
                pid = int(line.split()[-1])
                if pid and pid != os.getpid() and _is_fcf_process(pid):
                    subprocess.run(
                        ['taskkill', '/F', '/T', '/PID', str(pid)],
                        capture_output=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                    )
    except Exception:
        pass

def restart_proxy_service():
    if proxy_health():
        return True, 'Proxy FCF ativo na porta 10100.'
    stop_old_proxy()
    time.sleep(0.3)
    if getattr(sys, 'frozen', False):
        command = [sys.executable, '--proxy']
    else:
        executable = Path(sys.executable).with_name('pythonw.exe')
        command = [str(executable if executable.exists() else Path(sys.executable)), str(Path(__file__).resolve().parents[1] / 'app_webview.py'), '--proxy']
    logs = Path.home() / '.free-codex-fallback'
    logs.mkdir(parents=True, exist_ok=True)
    with (logs / 'proxy.log').open('ab') as log:
        child_env = dict(os.environ)
        if getattr(sys, 'frozen', False):
            # An independent onefile process must own its extraction directory.
            child_env['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) | getattr(subprocess, 'DETACHED_PROCESS', 0)
        child = subprocess.Popen(command, cwd=logs, env=child_env, stdout=log, stderr=log, creationflags=flags)
    for _ in range(60):
        if proxy_health():
            return True, 'Proxy FCF iniciado na porta 10100.'
        if child.poll() is not None:
            break
        time.sleep(0.2)
    return False, 'Proxy indisponivel: porta 10100 ocupada, versao antiga ou falha de inicializacao. Consulte proxy.log.'

def build_codex_catalog():
    codex_dir = CODEX_CONFIG.parent
    bundled = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parents[1])) / 'model_template.json'
    original_models = []
    template = None

    for source in [codex_dir / 'models_cache.json', bundled]:
        try:
            data = json.loads(source.read_text(encoding='utf-8'))
            cached_models = data.get('models', [])
            for m in cached_models:
                slug = m.get('slug', '')
                if not slug.startswith(('fcf-', 'super/', 'nvidia/', 'hermes/', 'openrouter/', 'opencode/', 'deepai/')):
                    # This HTTP proxy has no WebSocket transport.
                    original_models.append({**m, 'supports_websockets': False})
                    if template is None:
                        template = m
            if template:
                break
        except (OSError, ValueError):
            continue

    if not template and original_models:
        template = original_models[0]
    if not template:
        raise ValueError('Catalogo base ausente; abra o Codex oficial antes de sincronizar.')

    cfg = load_app_config()
    enabled = [p for p, d in cfg.get('providers', {}).items() if d.get('enabled') and d.get('apiKey') and get_provider_targets(p, d.get('selectedModels'))]
    aliases = [('super/fallback', 'Super Fallback • Multi-Provider')] if build_super_fallback_chain(enabled, cfg) else []
    names = {
        'nvidia': 'NVIDIA NIM • Fallback',
        'openrouter': 'OpenRouter Free • Fallback',
        'hermes': 'Nous Hermes • Fallback',
        'opencode': 'OpenCode Zen • Fallback',
        'deepai': 'DeepAI Code • Fallback',
    }
    aliases += [(p + '/fallback', names[p]) for p in enabled]

    fcf_models = []
    seen_slugs = set()

    def _supports_vision(model_id: str, explicit: object = None) -> bool:
        if isinstance(explicit, bool):
            return explicit
        low = model_id.lower()
        return any(tag in low for tag in ("-vl", "omni", "vision", "gemma-3", "gemma-4", "llama-4", "pixtral", "mistral-large-4"))

    def _merge_efforts(targets_list: list[dict]) -> list[str]:
        found = set()
        for t in targets_list:
            effs = t.get('efforts') if isinstance(t.get('efforts'), list) else infer_model_efforts(t.get('model', ''), t)
            found.update(effs)
        return [e for e in REASONING_EFFORT_ORDER if e in found]

    def _make_codex_entry(slug: str, display: str, desc: str, context: int, vision: bool = False, efforts: list[str] | None = None):
        item = copy.deepcopy(template)
        eff_list = [e for e in REASONING_EFFORT_ORDER if e in (efforts or [])]
        levels = [{'effort': e, 'description': REASONING_EFFORT_DESCRIPTIONS[e]} for e in eff_list]
        default_eff = 'medium' if 'medium' in eff_list else (eff_list[0] if eff_list else None)
        item.update(
            slug=slug,
            display_name=display,
            description=desc,
            priority=0,
            visibility='list',
            supported_in_api=True,
            context_window=context,
            max_context_window=context,
            input_modalities=['text', 'image'] if vision else ['text'],
            supports_image_detail_original=vision,
            supports_search_tool=False,
            supports_experimental_context=False,
            use_responses_lite=False,
            supported_reasoning_levels=levels,
            default_reasoning_level=default_eff,
            supports_reasoning_effort_updates=bool(levels),
            tool_mode=None,
            node_repl_disabled=True,
            apply_patch_tool_type='freeform',
            supports_websockets=False
        )
        return item

    # 1. Fallbacks ativos (sem duplicatas fcf-*)
    for slug, display in aliases:
        provider = slug.split('/')[0]
        targets = build_super_fallback_chain(enabled, cfg) if provider == 'super' else get_provider_targets(provider, cfg['providers'][provider].get('selectedModels'))
        context = max([int(t.get('ctx', 32768)) for t in targets]) if targets else 131072
        has_vision = any(_supports_vision(t.get('model', ''), t.get('vision')) for t in targets)
        alias_efforts = _merge_efforts(targets)
        seen_slugs.add(slug)
        fcf_models.append(_make_codex_entry(
            slug,
            f"{display} ({format_ctx_label(context)})" if 'ctx' in (targets[0] if targets else {}) else display,
            'FCF — Fallback gratuito inteligente',
            context,
            vision=has_vision,
            efforts=alias_efforts,
        ))

    # 2. Modelos Puros (individuais) com prefixo '<provedor>/<modelo>' e janela de contexto real
    for p in enabled:
        targets = get_provider_targets(p, cfg['providers'][p].get('selectedModels'))
        for t in targets:
            if 'prov_key' not in t and 'public_id' not in t:
                continue
            pub_id = t.get('public_id') or get_public_model_id(p, t['model'])
            if pub_id in seen_slugs:
                continue
            seen_slugs.add(pub_id)
            ctx = int(t.get('ctx', 131072))
            model_efforts = t.get('efforts') if isinstance(t.get('efforts'), list) else infer_model_efforts(t['model'], t)
            fcf_models.append(_make_codex_entry(
                pub_id,
                f"{pub_id} ({format_ctx_label(ctx)})",
                f"FCF — Modelo Puro ({t.get('name', pub_id)})",
                ctx,
                vision=_supports_vision(t['model'], t.get('vision')),
                efforts=model_efforts,
            ))

    # Retorna os modelos FCF na frente + TODOS os modelos originais da OpenAI preservados
    return {'models': fcf_models + original_models}

def set_root(content, updates):
    match = re.search(r'^\s*\[', content, re.M)
    root, tables = (content[:match.start()], content[match.start():]) if match else (content, '')
    for key, value in updates.items():
        root = re.sub(r'^\s*' + re.escape(key) + r'\s*=.*(?:\n|$)', '', root, flags=re.M)
        if value is not None:
            root = f'{key} = {json.dumps(value, ensure_ascii=False)}\n' + root
    cleaned_root = re.sub(r'\n{3,}', '\n\n', root.rstrip())
    return cleaned_root + '\n\n' + tables

def remove_block(content):
    return re.sub(re.escape(BEGIN) + r'\n.*?' + re.escape(END) + r'\n?', '', content, flags=re.S)

def sync_native_codex():
    with _lock:
        try:
            catalog = build_codex_catalog()
            fcf_list = [m for m in catalog['models'] if m.get('slug', '').startswith(('fcf-', 'super/', 'nvidia/', 'hermes/', 'openrouter/', 'opencode/', 'deepai/'))]
            if not fcf_list:
                return restore_native_codex()

            ok, msg = restart_proxy_service()
            if not ok:
                return False, msg

            content = CODEX_CONFIG.read_text(encoding='utf-8') if CODEX_CONFIG.exists() else ''
            parsed = tomllib.loads(content)
            backup = CODEX_CONFIG.parent / 'fcf-config-backup.json'

            # Mantém model_provider intacto (OpenAI nativo) para NUNCA perder o perfil do usuário!
            values = {
                'openai_base_url': 'http://127.0.0.1:10100/v1',
                'model_catalog_json': str(CODEX_CONFIG.parent / 'fcf-catalog.json')
            }
            if parsed.get('model_provider', 'openai') != 'openai':
                return False, 'Provedor personalizado ativo; restaure o Codex original antes de integrar.'
            if parsed.get('openai_base_url') not in (None, values['openai_base_url']):
                return False, 'Destino OpenAI personalizado ativo; configuracao preservada.'
            cleaned_content = remove_block(content)
            
            cfg = load_app_config()
            multi_enabled = cfg.get("multiAgentsEnabled", True)
            pc_enabled = cfg.get("pcControlEnabled", False)
            python_exe, mcp_script = _resolve_mcp_command("mcp_multiagent.py", "--mcp")
            pc_exe, pc_script = _resolve_mcp_command("mcp_pc_control.py", "--mcp-pc")

            mcp_sections = []
            if multi_enabled:
                py_cmd = json.dumps(str(python_exe))
                py_arg = json.dumps(str(mcp_script))
                mcp_sections.append(f"[mcp_servers.fcf_multiagent]\ncommand = {py_cmd}\nargs = [{py_arg}]\ntype = \"stdio\"\nstartup_timeout_sec = 120\ntool_timeout_sec = 300")
            if pc_enabled:
                pc_cmd = json.dumps(str(pc_exe))
                pc_arg = json.dumps(str(pc_script))
                mcp_sections.append(f"[mcp_servers.fcf_pc_control]\ncommand = {pc_cmd}\nargs = [{pc_arg}]\ntype = \"stdio\"\nstartup_timeout_sec = 60\ntool_timeout_sec = 120")
            if mcp_sections:
                cleaned_content = cleaned_content.rstrip() + f"\n\n{BEGIN}\n" + "\n\n".join(mcp_sections) + f"\n{END}\n"

            updated = set_root(cleaned_content, values)
            tomllib.loads(updated)

            if not backup.exists():
                saved = {'original': {k: parsed.get(k) for k in KEYS}, 'applied': values}
                atomic_write(CODEX_CONFIG.parent / 'fcf-config-before.toml', content)
            else:
                saved = json.loads(backup.read_text(encoding='utf-8'))
                saved['applied'] = values

            safe_write_json(backup, saved)
            safe_write_json(CODEX_CONFIG.parent / 'fcf-catalog.json', catalog)
            atomic_write(CODEX_CONFIG, updated)
            return True, 'Catalogo OpenAI + FCF sincronizado. Modelo padrao e login preservados. Abra uma nova conversa para selecionar o fallback.'
        except Exception as exc:
            return False, f'Falha na sincronizacao: {exc}'

def restore_native_codex():
    with _lock:
        try:
            if not CODEX_CONFIG.exists():
                return True, 'Codex sem configuracao FCF.'
            content = CODEX_CONFIG.read_text(encoding='utf-8')
            current = tomllib.loads(content)
            backup = CODEX_CONFIG.parent / 'fcf-config-backup.json'
            if backup.exists():
                saved = json.loads(backup.read_text(encoding='utf-8'))
                updates = {k: saved['original'].get(k) for k in saved['applied'] if k in KEYS and current.get(k) == saved['applied'][k]}
            else:
                updates = {}
                if current.get('model', '').startswith(('fcf-', 'super/', 'nvidia/', 'openrouter/', 'hermes/', 'opencode/', 'deepai/')):
                    updates['model'] = None
                if current.get('model_provider') == 'free_codex_fallback':
                    updates['model_provider'] = None
                if current.get('openai_base_url', '').startswith('http://127.0.0.1:10100'):
                    updates['openai_base_url'] = None
                if str(current.get('model_catalog_json', '')).endswith('fcf-catalog.json'):
                    updates['model_catalog_json'] = None
            updated = set_root(remove_block(content), updates)
            tomllib.loads(updated)
            atomic_write(CODEX_CONFIG, updated)
            if backup.exists():
                backup.replace(backup.with_name('fcf-config-restored.json'))
            return True, 'Configuracao anterior restaurada; alteracoes externas preservadas. Abra uma nova conversa.'
        except Exception as exc:
            return False, f'Falha na restauracao: {exc}'

def ensure_dsh_local_credential(dsh_dir: Path) -> None:
    """Garante que a chave LOCAL_API_KEY esteja presente no cofre do DSH e ambiente para o llm-pi-ai."""
    os.environ["LOCAL_API_KEY"] = "free-fallback-local"
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment", 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as env_key:
                try:
                    winreg.QueryValueEx(env_key, "LOCAL_API_KEY")
                except FileNotFoundError:
                    winreg.SetValueEx(env_key, "LOCAL_API_KEY", 0, winreg.REG_SZ, "free-fallback-local")
        except Exception:
            pass

    try:
        creds_file = dsh_dir / ".credentials.yaml"
        if not creds_file.exists():
            atomic_write(creds_file, "version: 1\nrefs:\n  LOCAL_API_KEY: \"free-fallback-local\"\n")
            return

        c_text = creds_file.read_text(encoding="utf-8")
        if "LOCAL_API_KEY" in c_text:
            return

        if re.search(r'^refs:\s*\{\}\s*$', c_text, flags=re.M):
            c_text = re.sub(r'^refs:\s*\{\}\s*$', 'refs:\n  LOCAL_API_KEY: "free-fallback-local"', c_text, count=1, flags=re.M)
        elif re.search(r'^refs:\s*$', c_text, flags=re.M):
            c_text = re.sub(r'^(refs:\s*)$', r'\1\n  LOCAL_API_KEY: "free-fallback-local"', c_text, count=1, flags=re.M)
        else:
            c_text = c_text.rstrip() + "\nrefs:\n  LOCAL_API_KEY: \"free-fallback-local\"\n"

        atomic_write(creds_file, c_text)
    except Exception:
        pass


def sync_deepseek_harness():
    """
    Sincroniza automaticamente os fallbacks (sem duplicatas fcf-*), todos os modelos puros
    prefixados por provedor com janelas de contexto reais, o proxy local 10100 e o MCP Multi-Agente
    diretamente no DeepSeek Harness (~/.dsh/cordis.patch.yml e ~/.dsh/profiles/desktop/cordis.patch.yml).
    """
    # 1. Certifica que o proxy local está em execução
    ok, msg = restart_proxy_service()
    if not ok:
        return False, f"Falha ao iniciar o proxy: {msg}"

    dsh_dir = Path.home() / ".dsh"
    # Auto-cria a pasta .dsh e perfis caso seja primeira execução ou nova máquina
    dsh_dir.mkdir(parents=True, exist_ok=True)
    ensure_dsh_local_credential(dsh_dir)

    python_exe, mcp_script = _resolve_mcp_command("mcp_multiagent.py", "--mcp")
    pc_exe, pc_script = _resolve_mcp_command("mcp_pc_control.py", "--mcp-pc")
    cfg = load_app_config()
    multi_enabled = cfg.get("multiAgentsEnabled", True)
    pc_enabled = cfg.get("pcControlEnabled", False)

    # 2. Configura ou remove os MCPs em ~/.dsh/cordis.patch.yml
    errors = []
    global_patch = dsh_dir / "cordis.patch.yml"
    try:
        content = global_patch.read_text(encoding="utf-8") if global_patch.exists() else ""
        if "fcf-multiagent" in content:
            content = re.sub(r'(?ms)^\s*-\s*id:\s*fcf-multiagent\b.*?(?=(?:^\s*-\s*id:|\Z))', '', content)
        if "fcf-pc-control" in content:
            content = re.sub(r'(?ms)^\s*-\s*id:\s*fcf-pc-control\b.*?(?=(?:^\s*-\s*id:|\Z))', '', content)
        entries = []
        if multi_enabled:
            py_cmd = str(python_exe).replace("\\", "/")
            py_arg = str(mcp_script).replace("\\", "/")
            entries.append(
                "    - id: fcf-multiagent\n"
                "      name: \"@deepseek-ai/dsh-mcp-client\"\n"
                "      config:\n"
                "        serverName: fcf_multiagent\n"
                "        transport: stdio\n"
                f"        command: \"{py_cmd}\"\n"
                "        args:\n"
                f"          - \"{py_arg}\"\n"
            )
        if pc_enabled:
            pc_cmd = str(pc_exe).replace("\\", "/")
            pc_arg = str(pc_script).replace("\\", "/")
            entries.append(
                "    - id: fcf-pc-control\n"
                "      name: \"@deepseek-ai/dsh-mcp-client\"\n"
                "      config:\n"
                "        serverName: fcf_pc_control\n"
                "        transport: stdio\n"
                f"        command: \"{pc_cmd}\"\n"
                "        args:\n"
                f"          - \"{pc_arg}\"\n"
            )
        if entries:
            joined = "".join(entries)
            if "- insert:" in content:
                content = re.sub(r'^-\s*insert:\s*\r?\n', f"- insert:\n{joined}", content, count=1, flags=re.M)
            else:
                content = f"- insert:\n{joined}\n" + content.lstrip()
        global_patch.write_text(content, encoding="utf-8")
    except Exception as exc:
        errors.append(f"MCP global: {exc}")

    # 3. Sincroniza os modelos (Fallbacks + Modelos Puros com Context Window) nos perfis do DSH
    exposed = get_exposed_api_models(cfg)
    model_lines = []
    for m in exposed:
        m_id = m["id"]
        m_name = m["name"]
        ctx = int(m.get("context_window", 131072))
        max_tok = int(m.get("max_tokens", 32768))
        model_lines.append(f"          - id: {m_id}")
        model_lines.append(f"            name: {json.dumps(m_name, ensure_ascii=False)}")
        model_lines.append(f"            contextWindow: {ctx}")
        model_lines.append(f"            maxTokens: {max_tok}")
    models_yaml_block = "        models:\n" + "\n".join(model_lines) + "\n"

    profile_dirs = [dsh_dir / "profiles" / "desktop", dsh_dir / "profiles" / "default"]
    for p_dir in profile_dirs:
        try:
            p_dir.mkdir(parents=True, exist_ok=True)
            patch_file = p_dir / "cordis.patch.yml"
            d_content = patch_file.read_text(encoding="utf-8") if patch_file.exists() else ""

            # 3.1 Redireciona baseURL de llm-deepseek para o proxy local
            if "id: llm-deepseek" in d_content:
                d_content = re.sub(r'(id:\s*llm-deepseek[\s\S]*?baseURL:\s*)[^\r\n]+', r'\1http://127.0.0.1:10100/v1', d_content)
            else:
                llm_ds_block = (
                    "- id: llm-deepseek\n"
                    "  name: \"@deepseek-ai/dsh-llm-deepseek-api-key\"\n"
                    "  config:\n"
                    "    baseURL: http://127.0.0.1:10100/v1\n"
                    "    models:\n"
                    "      - id: super/fallback\n"
                    "        name: fallback\n"
                    "        contextWindow: 1048576\n"
                )
                d_content = (llm_ds_block + "\n" + d_content.lstrip()) if d_content.strip() else llm_ds_block

            # 3.2 Configura provedor local em llm-pi-ai
            pattern = re.compile(
                r'(      local:\s*\r?\n(?:        (?!models:).*\r?\n)*)        models:\s*\r?\n(?:          - .*\r?\n(?:            .*\r?\n)*)*',
                re.M
            )
            if pattern.search(d_content):
                d_content = pattern.sub(lambda match: match.group(1) + models_yaml_block, d_content, count=1)
                d_content = re.sub(r'(local:[\s\S]*?baseURL:\s*)[^\r\n]+', r'\1http://127.0.0.1:10100/v1', d_content)
            elif "id: llm-pi-ai" in d_content:
                pi_local_block = (
                    "    providers:\n"
                    "      local:\n"
                    "        apiKey: \"free-fallback-local\"\n"
                    "        apiKeyEnv: LOCAL_API_KEY\n"
                    "        api: openai-completions\n"
                    "        baseURL: http://127.0.0.1:10100/v1\n"
                    f"{models_yaml_block}"
                )
                d_content = re.sub(r'(id:\s*llm-pi-ai[\s\S]*?config:\s*\r?\n)', r'\1' + pi_local_block, d_content)
            else:
                pi_ai_block = (
                    "- id: llm-pi-ai\n"
                    "  name: \"@deepseek-ai/dsh-llm-pi-ai\"\n"
                    "  config:\n"
                    "    providers:\n"
                    "      local:\n"
                    "        apiKey: \"free-fallback-local\"\n"
                    "        apiKeyEnv: LOCAL_API_KEY\n"
                    "        api: openai-completions\n"
                    "        baseURL: http://127.0.0.1:10100/v1\n"
                    f"{models_yaml_block}"
                )
                d_content = (d_content.rstrip() + "\n" + pi_ai_block) if d_content.strip() else pi_ai_block

            # 3.3 Define super/fallback como modelo padrão selecionado
            if "id: agent-default-model" in d_content:
                d_content = re.sub(
                    r'(id:\s*agent-default-model[\s\S]*?config:\s*\r?\n)(?:[ ]+provider:\s*[^\r\n]+\r?\n)?(?:[ ]+model:\s*[^\r\n]+\r?\n)?',
                    r'\1    provider: local\n    model: super/fallback\n',
                    d_content
                )
            else:
                default_model_block = (
                    "- id: agent-default-model\n"
                    "  name: \"@deepseek-ai/dsh-agent-default-model\"\n"
                    "  config:\n"
                    "    provider: local\n"
                    "    model: super/fallback\n"
                )
                d_content = d_content.rstrip() + "\n" + default_model_block

            # 3.4 Libera tela de configuração e developerTools
            if "id: ui-settings-account" not in d_content:
                account_block = (
                    "- id: ui-settings-account\n"
                    "  name: \"@deepseek-ai/dsh-client-ui-settings-account\"\n"
                    "  config:\n"
                    "    version: 1\n"
                    "    step: done\n"
                    "    usage: detailed\n"
                    "    developerTools: true\n"
                    "    purpose: null\n"
                    "    process: standard\n"
                    "    completion: api-key\n"
                )
                d_content = d_content.rstrip() + "\n" + account_block

            # 3.5 Normaliza modelos legados fcf-*
            legacy_map = {
                "fcf-super-fallback": "super/fallback",
                "fcf-nvidia-nim": "nvidia/fallback",
                "fcf-openrouter-free": "openrouter/fallback",
                "fcf-hermes-nous": "hermes/fallback",
                "fcf-opencode-zen": "opencode/fallback"
            }
            for old_id, new_id in legacy_map.items():
                d_content = re.sub(rf'(\bmodel:\s*){re.escape(old_id)}\b', rf'\1{new_id}', d_content)

            patch_file.write_text(d_content, encoding="utf-8")
        except Exception as exc:
            errors.append(f"perfil {p_dir.name}: {exc}")

    if errors:
        return False, "DeepSeek Harness sincronizado com falhas: " + "; ".join(errors)
    status_agent = "Multi-Agentes ATIVO" if multi_enabled else "Multi-Agentes Inativo"
    return True, f"DeepSeek Harness sincronizado com sucesso ({len(exposed)} modelos + {status_agent})!"


def sync_and_restart_codex():
    ok_codex, msg_codex = sync_native_codex()
    ok_dsh, msg_dsh = sync_deepseek_harness()
    if ok_codex and ok_dsh:
        return True, "Codex e DeepSeek Harness sincronizados com sucesso (Fallbacks + Modelos Puros + Multi-Agentes)!"
    if not ok_codex and not ok_dsh:
        return False, f"Codex: {msg_codex} | DSH: {msg_dsh}"
    if not ok_codex:
        return False, f"Codex: {msg_codex} (DSH OK)"
    return False, f"DSH: {msg_dsh} (Codex OK)"



