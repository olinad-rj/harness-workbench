# Harness Workbench

Versão 1.0.0.

Proxy local de failover entre provedores gratuitos (NVIDIA NIM, OpenRouter, Nous Hermes, OpenCode Zen), com interface desktop em pywebview.

O proxy escuta em `127.0.0.1:10100` e expõe `/v1/responses`, `/v1/chat/completions`, `/v1/models` e `/healthz`. O Codex e o DeepSeek Harness apontam para ele.

## Executar a partir do código

```powershell
pip install -r requirements.txt
python app_webview.py
```

## Testes

```powershell
python -m unittest discover -s tests -v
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

```
app_webview.py          Janela (pywebview), API da interface e modo --proxy
mcp_multiagent.py       Servidor MCP de subagentes (também distribuído como dado)
model_template.json     Catálogo base usado ao gerar o catálogo do Codex
HarnessWorkbench.spec   Receita do PyInstaller
harness/                Núcleo do aplicativo
  config_manager.py       Configuração, catálogo e cadeia de fallback
  codex_sync.py           Sincronização com Codex e DeepSeek Harness
  proxy_server.py         Servidor HTTP/SSE do proxy
  routing.py              Escolha da cadeia de modelos
  translate.py            Responses API para chat completions
  streaming.py            Acúmulo de tool calls e quadros SSE
  upstream.py             Endpoints, cabeçalhos e erros dos provedores
  responses_bridge.py     Tradução de eventos e ferramentas
  compaction_bridge.py    Compactação de histórico
  websocket_bridge.py     Transporte WebSocket
  hermes_auth.py          Autenticação e modelos gratuitos da Nous
  opencode_auth.py        Autenticação e modelos gratuitos da OpenCode
  tester.py               Teste individual de modelos
ui/                     Interface (HTML, CSS, app.js e ícones de provedores)
assets/                 Ícone do executável
tests/                  Testes unitários e smoke test da interface
```

Chaves de API são criptografadas com DPAPI no Windows e ficam fora do repositório.

## Licença

MIT. Veja `LICENSE`.
