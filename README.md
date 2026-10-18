# Harness Workbench

Proxy local de failover entre provedores gratuitos (NVIDIA NIM, OpenRouter, Nous Hermes, OpenCode Zen), com interface desktop em pywebview.

O proxy escuta em `127.0.0.1:10100` e expõe `/v1/responses`, `/v1/chat/completions`, `/v1/models` e `/healthz`. O Codex e o DeepSeek Harness apontam para ele.

## Executar a partir do código

```powershell
pip install -r requirements.txt
python app_webview.py
```

## Testes

```powershell
python -m unittest test_regressions.py -v
```

## Teste da interface

Valida os cliques, o despacho de ações e os modais num DOM simulado (requer Node.js):

```powershell
npm install jsdom
node tests/ui_smoke.js .
```

## Gerar o executável

```powershell
pyinstaller HarnessWorkbench.spec --noconfirm
```

## Estrutura

| Arquivo | Responsabilidade |
|---|---|
| `app_webview.py` | Janela pywebview e API exposta à interface |
| `config_manager.py` | Configuração, catálogo de modelos e cadeia de fallback |
| `proxy_server.py` | Servidor HTTP/SSE do proxy |
| `responses_bridge.py`, `compaction_bridge.py`, `websocket_bridge.py` | Tradução da Responses API, compactação e WebSocket |
| `routing.py`, `translate.py`, `streaming.py`, `upstream.py` | Rota de modelos, tradução da Responses API, acúmulo de tool calls em streaming e chamadas aos provedores |
| `codex_sync.py` | Sincronização com Codex e DeepSeek Harness |
| `hermes_auth.py`, `opencode_auth.py` | Autenticação e listas de modelos gratuitos |
| `mcp_multiagent.py` | Servidor MCP de subagentes |
| `tester.py` | Teste de modelos individuais |
| `ui/` | Interface (HTML, CSS e ícones de provedores) |

Chaves de API são criptografadas com DPAPI no Windows e ficam fora do repositório.

## Licença

MIT. Veja `LICENSE`.
