# Harness Workbench

Versão 1.0.7.

Proxy local de failover entre provedores gratuitos (NVIDIA NIM, OpenRouter, Nous Hermes, OpenCode Zen, DeepAI Code), com interface desktop em pywebview.

### Novidades e Correções da Versão 1.0.7

- **OAuth Nous/Hermes (`hermes_auth.py`, `ui/app.js`)**:
  - Tratamento de `invalid_grant` (HTTP 400/401) ao renovar token revogado, limpando `refreshToken`/`apiKey` para interromper loops e liberar a re-autenticação na UI.
  - Polling de 6s (`refreshState`) preserva a caixa de login OAuth aberta durante o fluxo ativo no Hermes e DeepAI.
- **Consistência DeepAI & Cobertura (`app_webview.py`, `mcp_multiagent.py`, `tests/test_regressions.py`)**:
  - Regra unificada exigindo `apiKey` para considerar o DeepAI ativo em todos os módulos.
  - Testes adicionados para desconexão de cliente durante `tool_calls` fragmentado em SSE e execução multi-step do MCP multi-agente com `effort`.

### Novidades e Correções da Versão 1.0.6

- **Bump de release `1.0.6`**: alinhamento de versão entre proxy (`PROXY_VERSION`), servidor MCP (`fcf-multiagent`), interface (`ui/index.html`) e executável distribuído (`dist/Harness Workbench.exe`).

### Novidades e Correções da Versão 1.0.5

- **Descoberta de endpoints e MCP no `/healthz` (`proxy_server.py`)**:
  - `/healthz` e `/health` agora expõem `endpoints` e `mcp` (`transport: "stdio"`, `served_by_proxy: false`, `configured_in_clients`, `enabled_servers`), orientando clientes e IAs sobre onde os servidores MCP são registrados.

### Novidades e Correções da Versão 1.0.4

- **Julgador sem timeout (`config_manager.py`)**:
  - `_call_judge_proxy` passa `reasoning_effort: "low"` e `max_tokens: 4096` com timeouts maiores (`60s` para `super/fallback`, `40s` para provedores individuais), além de fallback determinístico por latência/contexto caso todos os juízes falhem.
- **Conexão Codex + DeepSeek Harness (`app_webview.py`, `codex_sync.py`)**:
  - Sincronização automática de Codex e DeepSeek Harness em background no boot e relato completo de falhas em `sync_and_restart_codex()`.

### Novidades e Correções da Versão 1.0.3

- **Reasoning Efforts + Descoberta Automática**:
  - `config_manager.py`, `deepai_auth.py`, `hermes_auth.py`, `opencode_auth.py`: descoberta automática dos níveis de `reasoning effort` (e visão) via metadados `/models` + heurística de família.
  - `codex_sync.py`: exposição automática de `supported_reasoning_levels`, `default_reasoning_level` e `supports_reasoning_effort_updates` no `fcf-catalog.json` para fallbacks e modelos puros.
  - `routing.py`, `proxy_server.py`, `upstream.py`: priorização estável na cadeia de fallback pelo effort desejado (pulando para modelos compatíveis e caindo para o effort mais próximo disponível), tradução por provedor e retry gracioso sem parâmetros de reasoning em caso de HTTP 400/422.
- **Integração Codex e Estabilidade**:
  - `codex_sync.py`: correção de `UnicodeDecodeError` no `netstat -ano` em Windows pt-BR, encerramento em árvore (`/T`) de instâncias antigas do proxy e inclusão de `deepai/` no catálogo/restauração.
  - `app_webview.py`: fechar a janela do Workbench mantém o proxy ativo para Codex e DeepSeek Harness.
  - `proxy_server.py`: propagação de `context_length_exceeded` (HTTP 400) ao estourar a janela de contexto, `zstandard` opcional no import e correção do roteamento OpenCode sidecar/cloud.
  - `config_manager.py`: locks e escrita atômica em `config.json` e `usage.json`.
- **MCP Multi-Agentes (`mcp_multiagent.py`)**:
  - Inclusão do provedor `deepai`, balanceamento apenas entre provedores ativos, suporte a `effort`, até 16 subagentes simultâneos e despacho concorrente de `tools/call`.
- **Interface (`ui/app.js`)**:
  - Fechamento de modais com `Esc`, preservação de scroll/arrasto durante refresh periódico e pausa do polling com a janela oculta.

### Novidades e Correções da Versão 1.0.1

- **`harness/`**:
  - `codex_sync.py`: Adicionada função `ensure_dsh_local_credential()` para injetar automaticamente a credencial `LOCAL_API_KEY: "free-fallback-local"` em `~/.dsh/.credentials.yaml` e variável de ambiente de processo, sanando a falha `llm-pi-ai: no credential for provider route "local"` no DeepSeek Harness. Priorização do interpretador Python ativo no ambiente e aumento dos timeouts de inicialização e execução do MCP para 120s e 300s.
  - `proxy_server.py`: Suporte a heartbeat periódico SSE (`response.heartbeat`) para evitar encerramento prematuro da conexão por inatividade no Codex (`WinError 10054`). Implementação de cache de estado para `previous_response_id` no endpoint `/v1/responses`, deadline ampliado para 300s e timeout de provedores para 120s. Atualização de `PROXY_VERSION` para `1.0.1`.
  - `responses_bridge.py`: Suporte nativo a subagentes e ferramentas do Codex (`tool_search`, `additional_tools`, `collaboration`). Resolução de aliases de ferramentas MCP (chamadas diretas ou prefixadas por `fcf-multiagent__`). Coerção e normalização de parâmetros em ferramentas customizadas (como chaves de patch e delimitadores) e fallback de texto caso a resposta contenha apenas raciocínio (`reasoning`).
  - `translate.py`: Fusão de comentários prévios do assistente com blocos de ferramentas em uma única mensagem, evitando rejeição HTTP 400 por mensagens consecutivas de assistente no Codex. Tratamento de mensagens do tipo `agent_message` (subagentes) e saneamento de chamadas órfãs.
  - `upstream.py`: Sanitização de campos internos da OpenAI e injeção de `reasoning_content` em chamadas com ferramentas para provedores com validação estrita.
  - `config_manager.py`: Preservação e integridade das opções de multi-agentes e prioridade de fallbacks.

- **`mcp_multiagent.py`**:
  - Limpeza automática de tags `<think>` e blocos de pensamento de subagentes.
  - Fallback gracioso para respostas puramente de raciocínio.
  - Coerção e tolerância a argumentos serializados como string JSON e aliases de parâmetros.
  - Timeout por subagente aumentado para 240s e versão do servidor MCP atualizada para `1.0.1`.

- **`ui/`**:
  - `index.html`: Indicador de versão atualizado para `v1.0.1`.

- **`tests/`**:
  - Inclusão dos conjuntos de testes `DshCredentialsTests` e `CodexSubagentAndBridgeTests` validando credenciais do DeepSeek Harness, subagentes do Codex, fusão de mensagens e tolerância a esquemas de ferramentas (67 testes automatizados).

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
