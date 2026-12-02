# Benchmark: t3code (e similares) vs ClaudeManager

Data: 2026-11-06. Levantamento, nada implementado. Fonte principal: código do `pingdotgg/t3code` (clone raso, `apps/server/src`), não só README.

## 1. Premissa: "eles usam SDK, então não serve pro CM"

Meio certa.

- O t3code usa `@anthropic-ai/claude-agent-sdk` (`^0.3.316`), `query()` em `orchestration-v2/Adapters/ClaudeAdapterV2.ts` (12.4k linhas).
- O SDK **roda o mesmo binário `claude`** instalado (`pathToClaudeCodeExecutable: input.settings.binaryPath`, ~linha 1878), só que headless (stream-json). Não é outra coisa: é o CLI sem o TUI.
- O que se perde: o TUI inteiro. Eles reconstruíram a UI de chat, diálogo de permissão (`canUseTool`), fork (`forkSession`), rewind (`resumeSessionAt`), parse de `rate_limit_event`. Por isso o adapter tem 12k linhas.
- Custo reportado: o FAQ do t3code diz que uso via Agent SDK drena o limite de 5h mais rápido que o Claude Code direto (eles chamam de bug da Anthropic, reportado; não afeta o semanal). Não verificado de forma independente.
- Conclusão: migrar o CM pra SDK não compensa. O CM já tem, pelo mod, o que o SDK daria de estado (eventos nativos, uso por aba). O ganho está em copiar **ideias que não dependem do SDK**.

## 2. Os outros nomes

- **whale** (`usewhale/whale`): agente CLI não-oficial sobre DeepSeek, não é GUI. Única coisa aproveitável: a política de cleanup de worktree (ver item A).
- **tect**: não encontrado. Precisa do link.

## 3. Oportunidades, separadas por dependência do SDK

### Transferível (git puro ou lifecycle, não precisa de SDK)

| # | Ideia | Como o t3code faz | Como caberia no CM | Custo | Valor |
|---|---|---|---|---|---|
| A | **Worktree por work item** | Worktree por thread, `worktreesDirectory.ts`, toggle de cleanup em Settings > Storage | Botão "isolar em worktree" no work item: `git worktree add` numa pasta do CM, aba abre com cwd lá. Cleanup estilo whale: remove sozinho se limpo, pergunta se tem commit/arquivo sujo. Hoje o CM não tem nada de worktree (grep zero em `terminal/`, `api/`) | Médio | Alto se você roda 2+ abas no mesmo repo (conflito de arquivo entre abas) |
| B | **Review/diff por task** | `review/ReviewService.ts`: commits da branch + diff preview + conteúdo por arquivo | Painel no work item com `git log base..HEAD` + `git diff` da pasta/worktree da task. Combina com A (worktree = escopo limpo do diff) | Médio | Alto: hoje revisar o que a aba fez exige sair do CM |
| C | **Checkpoint por turno** | Hidden refs `refs/t3/...`: índice temporário (`GIT_INDEX_FILE`) + `write-tree` + `commit-tree` + `update-ref`, sem commit na branch do usuário (`vcs/GitVcsDriver.ts` ~1245-1288). Baseline por turno | O gatilho já existe: `UserPromptSubmit` / `Stop` vindos do mod. Snapshot em `refs/claudemanager/<tab>/<n>` em cada um; diff entre os dois = "o que esse turno mudou" | Baixo-médio | **Só vale junto com B.** Sozinho duplica o `/rewind` nativo do Claude Code |
| D | **Servidor de PTY separado da janela** | `t3 service install`: servidor roda em background, clientes (web, desktop, mobile) reconectam com replay de eventos | Hoje `on_closing` → `pty_manager.close_all()` (`main.py`). O restore reabre as abas com `--resume` (`app.js` `_restoreSessions`), então a conversa volta, mas **turno em andamento morre** e toda mudança em `.py` exige isso (inclusive matando a sessão que está editando o CM). Separar `pty_manager` + `ws_server` + `mod_bridge` num processo host, com ring buffer de saída por aba pro replay no reconnect | Alto (refactor de processo, IPC entre bridge e host) | Médio-alto: some a dor do "reinicia o app e perde o turno" |

### Já coberto ou planejado no CM (não repropor)

| t3code | CM |
|---|---|
| Rate limits / uso por thread (`claudeUsageLimits.ts`) | `get_terminals().usage` via mod |
| Aprovação pela UI (`canUseTool`, 4 modos) | Plano do mod, item 3 / fase 5, S4 decidiu variante C + toggle R |
| `t3 thread send --wait` | Prompt inbox, item 2 do plano do mod |
| Acesso remoto (T3 Connect, Tailscale) | Hermes (Telegram) |
| MCP server expondo o ambiente pra outro agente | `agent_gateway` |
| Scheduled tasks / webhooks abrindo thread | Work items + wake do Teams + Hermes |

### Só faz sentido no SDK (descartar)

- `forkSession` / `resumeSessionAt` programático (no TUI: `/rewind`, `--fork-session` na linha de comando).
- Event sourcing com `EventSink` + outbox + projeções em uma transação: overkill pro tamanho do CM.
- UI de chat própria renderizando mensagens (é exatamente o que o PTY evita).

## 4. Ordem sugerida, se for fazer algo

1. **A + B juntos** (worktree por task + painel de diff). Maior ganho visível, zero risco no caminho de status.
2. **C** só se B existir e você sentir falta de "diff deste turno".
3. **D** só se o "reinicia e perde o turno" morder com frequência. É o único item arquitetural.

## Fontes

- https://github.com/pingdotgg/t3code (código: `apps/server/src/orchestration-v2/Adapters/ClaudeAdapterV2.ts`, `vcs/GitVcsDriver.ts`, `review/ReviewService.ts`, `checkpointing/`, `docs/internals/overview.md`, `docs/internals/providers.md`)
- https://www.developersdigest.tech/blog/t3-code-open-source-gui-claude-code-codex-opencode-2026 (FAQ do limite de 5h, modos de permissão, remoto)
- https://pkg.go.dev/github.com/usewhale/whale@v0.1.29 (whale)
