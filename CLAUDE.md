# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What is this project?

ClaudeManager is a Windows desktop application that provides a multi-terminal GUI for running Claude Code CLI sessions. Built with Python (pywebview) backend and vanilla HTML/CSS/JS frontend, using xterm.js for terminal emulation.

## Commands

```bash
# Install dependencies
pip install -r requirements.txt

# Run the application
python main.py

# Build executable with PyInstaller
pyinstaller ClaudeCodeLauncher.spec
```

**Soft reload (botão ⚡ soft na barra de título, `terminal/hot_reload.py`):** recarrega o Python do gateway do Hermes, publisher, task tools, `work_items`, contratos e `api/bridge.py` (métodos já existentes) e sobe os serviços de novo (`terminal/services.py`), sem derrubar as abas. `pty_manager`, `ws_server`, `mod_bridge`, `main.py`, método novo no Bridge e `web/` continuam pedindo restart completo: o botão lista os que mudaram. F5 na página não serve pro `web/`: o restore abre PTYs novos. Coberto por `tests/hot_reload_check.py`.

**Desktop shortcut:** `Claude Code Launcher.lnk` (área de trabalho) → `wscript.exe ClaudeCodeLauncher.vbs` → `python main.py` (workdir = repo root). O `.vbs` roda o código-fonte direto, **não** um `.exe` buildado — então mudanças em `web/` e `terminal/` aparecem só reiniciando o app pelo atalho (não precisa rebuild). Frontend (`web/`) é servido do disco: basta reabrir. Backend (`.py`): fechar e reabrir o app.

There is a small test suite (no linter configured):

```bash
# Run the unit tests (plain Node / plain python, no test framework)
node tests/terminal-input.test.js
node tests/teams-search.test.js
node tests/uilog.test.js
python tests/work_items_check.py
python tests/ui_log_check.py
# ...and the rest: every tests/*_check.py (python) and tests/*.test.js (node) is standalone
```

`tests/terminal-input.test.js` covers `TerminalInput.prepareTerminalPaste()` and `prepareComposerMessage()` from `web/js/terminal-input.js`.

`tests/teams-search.test.js` covers the message-picker helpers in `web/js/workitems.js` (search normalization, time labels, person aggregation, snippet) plus a stubbed-DOM smoke test of `_rows()` on the Mensagens segment.

`tests/uilog.test.js` covers the `UiLog` buffer in `web/js/uilog.js` (nothing is lost before the bridge exists, a failed flush is re-queued in order).

## Architecture

**Multi-process design with WebSocket bridge:**

1. **main.py** — Entry point. Creates a pywebview window loading `web/index.html`, starts the WebSocket server on a background thread, and exposes the Python API bridge.

2. **api/bridge.py** — `Bridge` class exposed to JavaScript via pywebview's JS API. Handles: adding/removing project groups, opening/closing terminals, listing sessions, and persisting config to `config.json`.

3. **terminal/pty_manager.py** — `PtyManager` creates and tracks `PtySession` instances. Each session spawns a PowerShell process (with `claude` CLI) through `terminal/conpty.py`. Sessions are keyed by `session_id`. Builds the `claude` command line, including `--resume`/`--session-id`/`--continue` and the `--settings` hooks path.

4. **terminal/ws_server.py** — Async WebSocket server (default port 8765). Each terminal tab connects via WebSocket. Handles bidirectional I/O: browser keystrokes → PTY stdin, PTY stdout → browser display. Also handles terminal resize messages (JSON with `type: "resize"`).

5. **terminal/hook_state.py** — Authoritative per-session state store. Claude Code hooks call back into this app (`main.py --hook-notify`), which writes `{event, status, ts, session_id}` JSON to `%LOCALAPPDATA%\ClaudeManager\state\{tab_id}.json`. State is keyed by **tab_id** (the managed pty tab, passed to the hook via the `CLAUDEMANAGER_TAB` env var injected at spawn), NOT by session_id — because the user can swap the claude session_id under the same tab via `/clear` or `/resume`. The current session_id rides along as a field; `PtyManager.get_all_sessions()` follows the switch (reconciles `session.claude_session_id` + migrates the work-item link). `_derive_status()` maps hook events to states: `running`, `ready`, `tooluse`, `waiting`. `get_terminals()` reads these files for the push socket.

6. **terminal/hooks_settings.py** — Generates the per-session `--settings` file that wires Claude Code hooks (UserPromptSubmit/Stop/PreToolUse/PostToolUse/Notification) back to `main.py --hook-notify`.

7. **terminal/input_debug.py** — Optional input-logging helper for debugging terminal keystroke handling.

8. **web/js/app.js** — Main frontend controller. Orchestrates sidebar, tabs, and terminal instances. Gets status, tasks and decisions over the push socket (`web/js/push.js`; the old 2 s/5 s poll only runs while that socket is down), and edge-triggers per-transition sounds/notifications via `_maybePlayStateSound`.

9. **web/js/terminal.js** — `TerminalInstance` wraps xterm.js, manages WebSocket connection per terminal, handles attach/detach lifecycle, and computes the `status` getter (reads the authoritative `backendState`).

10. **web/js/sidebar.js** — Renders project groups from `config.json`. Each group lists directories as launchable terminal entries.

11. **web/js/tabs.js** — Tab bar management for switching between active terminal sessions. `render()` applies per-state CSS classes (`status-${state}`) driven by each instance's status.

12. **web/js/composer.js** — Multi-line message composer panel that sends input to the active terminal.

13. **web/js/terminal-input.js** — Pure input-preparation helpers (`prepareTerminalPaste`, `prepareComposerMessage`); covered by `tests/terminal-input.test.js`.

14. **terminal/ui_log.py + web/js/uilog.js** — Diagnostics log at `%LOCALAPPDATA%\ClaudeManager\logs\ui-YYYY-MM-DD.jsonl` (7 days). The frontend batches events (2s/50) through `Bridge.ui_log`; `PtySession.resize` writes from the Python side into the same file. Logged: `fit`/`fit.suspect` (geometry, container box, active/hidden), `resize.sent`/`resize.dropped`, `pty.resize`/`pty.resize.failed`, `ws.*`, `js.error`, `js.rejection`, window focus/visibility. This is the trail for the "terminal layout breaks until I switch tabs" bug. DevTools no longer opens on launch (set `CLAUDEMANAGER_DEBUG=1` for that); the 🩺 logs button in the title bar opens the folder.

15. **terminal/mod_bridge.py + mods/claudemanager-bridge/** — Claude Code mod path (opt-in: `config.json` → `"claude_mod": {"enabled": true, "hello_timeout_s": 30}`, app restart). A claude tab then spawns with `--plugin-dir mods/claudemanager-bridge` and **without** the `--settings` hooks; the mod translates native engine events (`turn.start` → UserPromptSubmit, `turn.complete` → Stop/StopFailure, `session.end` → SessionEnd) and POSTs them to `ModBridgeServer` (loopback, `127.0.0.1:0`, one token per tab in `X-CM-Tab-Token`, injected as `CLAUDEMANAGER_BRIDGE_URL/TOKEN`). `PtyManager.on_event` feeds the same `hook_state.write_event`, so `_derive_status`, the event log and the Hermes publisher are unchanged. `get_terminals()` adds `mod_state` (`pending`/`alive`/`missing`), `state_flags` and `usage` (context, rate limits, cost); a barra de título mostra os limites de 5h e semana a partir dele (`web/js/usage-limits.js`, leitura da aba mais recente). A tab whose mod never says hello shows a "mod off" badge that restarts it in hooks mode (`restart_terminal(..., mode="hooks")`). Details, status rules and debugging: section **Claude Code mod** below.

16. **terminal/task_tools.py + mods/claudemanager-bridge/.mcp.json** — Tools que a própria sessão Claude de uma aba mod chama pra mexer nos Work Items do launcher: `list_tasks` (todas, com estado `active`/`waiting`/`done`, posição na prioridade e status das abas ligadas), `create_task` (TODO manual com `description`; título repetido entre os abertos devolve o item que já existe; `link_this_tab` opcional) e `update_task` (título/descrição), `complete_task` (= botão concluir: o `refreshWorkItems` fecha as abas da tarefa em seguida, inclusive a que chamou) e `reopen_task` (só por `wi_` id; abas fechadas não voltam). Toda tool com `id` aceita o `wi_` id ou o número curto `CM-4`/`4`. **Numeração:** o número é gravado no item (`number`) quando ele nasce, a partir do contador `next_number` do store, e nunca muda nem é reusado: reordenar, estacionar, concluir e reabrir mantêm o número, e CM-12 citado num plano ou doc continua sendo a mesma tarefa. Prioridade é `sort_order`/`position`, não o número. A migração (`_migrate_numbers` no `load_store`) congelou a numeração posicional antiga das abertas; concluída de antes dela ganha o próximo número ao reabrir. O mesmo vale no server `claudemanager` (`set_work_item_state` com `state=done`, só pra cliente Claude Code; `active` numa concluída reabre; `list_work_items` devolve `number`/`ref`) e no chip `CM-n` da sidebar (`wiTaskNumbers` só lê o gravado). **`jira_key`:** a issue de que uma tarefa manual é o trabalho ou um passo (`create_task`/`update_task` com `jira`, `set_jira_key`); o `key` do `list_tasks` mostra ela, e a `/plano-do-dia` junta tarefa, issue e feature por ela. É um servidor MCP (Streamable HTTP só com resposta JSON, sem SSE nem sessão) no mesmo listener do `ModBridgeServer`, em `POST /mcp`, atrás do mesmo token por aba; o `.mcp.json` do mod aponta pra `${CLAUDEMANAGER_BRIDGE_URL}/mcp`. Na sessão as tools se chamam `mcp__plugin_claudemanager-bridge_launcher__*` e ficam atrás do ToolSearch. O item criado aparece na sidebar na hora (push). Coberto por `tests/task_tools_check.py`.

17. **terminal/sdk_session.py + web/js/sdk-view.js (instância SDK)** — Segundo atalho `Claude Code Launcher SDK.lnk` → `ClaudeCodeLauncherSDK.vbs` → `python main.py --sdk`. Nessa instância a aba claude é um `SdkSession` (Claude Agent SDK Python, sem TUI) com a mesma interface do `PtySession`; o websocket leva eventos JSON (`user`/`text`/`tool`/`tool_result`/`perm`/`result`/`snapshot`...) e o frontend usa `SdkTerminalInstance` (subclasse do `TerminalInstance`, xterm escondido). Uma instância por vez (`main._ensure_single_instance`: lock `instance.lock` + busca da janela pelo título; a segunda mostra aviso e não sobe), com o mesmo `sessions.json`: fecha uma, abre a outra, e as abas voltam com `--resume` (transcript compatível nos dois sentidos, medido). O mod não é carregado; o listener do `ModBridgeServer` sobe mesmo assim e as task tools chegam às abas SDK como `mcp_servers` (`mcp__launcher__*`, token por aba). Slash commands pelo composer funcionam (medido com `/cost`). Hermes funciona (o prompt cru vira prompt). `work_items._serialized` pega também um lock de arquivo entre processos. Aprovação de tool pela UI (`can_use_tool` → `PermissionAsk` = amarelo de verdade), `cli_path` sempre o `claude` instalado (o CLI embutido no SDK é velho e recusa o modelo), leitura contínua das mensagens (`_read_loop`, do connect ao release: com agent em background o CLI fecha o turno logo depois do disparo e abre um turno **sozinho**, `init` → assistant → result, quando o agent acaba; a aba fica `running` enquanto `background_tasks_changed` listar agent, o Stop sai no fim do turno automático ou `BG_SETTLE_S` depois do último agent se o CLI não abrir turno, medido), processo solto após 10 min ocioso (nunca com agent vivo) e `resume` no próximo prompt, histórico repintado do transcript ao restaurar. Texto chega em streaming (`include_partial_messages`; o delta não entra no snapshot), Edit/Write mostram diff, tools seguidas viram grupo, `AskUserQuestion` vira card de pergunta (resposta volta em `updated_input.answers`, aba roxa enquanto isso), imagem colada/arrastada no composer vai como bloco base64 (por isso o `max_size` de 16 MiB no `ws_server`). Barra da aba: modelo e modo de permissão trocam ao vivo (`sdk.config` → `set_model`/`set_permission_mode`; `bypassPermissions` o CLI recusa ao vivo, então solta o processo e o próximo prompt reconecta já nele, medido), effort só entra no connect (mesmo caminho), e `ctx N%` vem do `get_context_usage` no fim de cada turno. CM-41 (`Docs/plans/2026-12-16-cm41-sdk-ui.md`): os Task* do CLI viram evento `agent` (só ao vivo; `_agents` vai no snapshot), e o card da tool `Agent` vira card de agent (nome, tipo, tempo, tools, tokens, passo atual, summary) com as mensagens do subagent (`parent`) dentro; chip "N agents" na barra. A barra mostra `trabalhando 23s · pensando ~1.2k tok` (`thinking_tokens`; o texto do thinking vem vazio). `/` no começo de qualquer palavra do composer abre o menu de comandos só pra alvo com `slashCommands` (`web/js/slash-menu.js`, `tests/slash-menu.test.js`): lista do `get_server_info()` no connect, sem os `terminal_slash_commands`, com cache em `%LOCALAPPDATA%\ClaudeManager\sdk_commands.json` por cwd pra aba que ainda não conectou. `ultrathink` sai em arco-íris na bolha e no composer (backdrop atrás do textarea); o `ultrathink_available` do init vem false até com opus, então não é usado como gate. `!cmd` no composer é o modo bash do TUI feito no app (pelo SDK o CLI não tem: o modelo lê o `!` e chama o Bash, gastando turno, medido): `_bang` roda no Git Bash (o do `CLAUDE_CODE_GIT_BASH_PATH` ou do Git; o `bash.exe` do System32 é WSL) sem modelo nem turno, `cd` persiste na aba (`_bang_cwd`), e as saídas vão como `<bash-input>`/`<bash-stdout>` na frente do próximo prompt (a bolha mostra só o texto). O `cd` não move o Bash tool do Claude, que segue no cwd da aba. Prompt do composer com o turno rodando segue o seletor da barra (`sdk.config` → `steer`, padrão `steer`): `steer` manda na hora sem `priority` (o CLI encaixa no próximo fim de tool, no mesmo turno), `now` manda com `priority:"now"` (fecha o turno nesse ponto e abre outro: result → init), `later` é a fila de antes. Prompt cru (Hermes) sempre vai pra fila. Mensagem injetada pode virar turno próprio, então o Stop espera `INJECT_SETTLE_S` antes de sair (sem isso a aba piscaria pronta e o Hermes receberia o Stop). A escolha é da aba e some ao reiniciar o app. Config: nenhuma por padrão. A aba SDK é o mesmo Claude Code do TUI: sem `--permission-mode`, `--setting-sources` nem `--system-prompt` (o SDK mandava `--system-prompt ""` com `system_prompt=None`, por isso o preset `claude_code`), e modo, modelo, effort e subagents vêm do `~/.claude/settings.json`. Exceção medida: no SDK o Code Mode só liga pela flag `--settings` (`CLAUDE_CODE_EXPERIMENTAL_CODE_MODE` no env do `settings.json` ou do processo não liga), então a aba lê esse valor do `settings.json` e repete na flag (`_user_settings_env`); sem ele no settings, nenhuma flag. `config.json` → `"sdk": {"permission_mode", "code_mode", "model", "effort", "steer"}` só pra contrariar o settings; o modo efetivo volta no `init` e aparece na barra. Plano e medições: `Docs/plans/2026-12-14-cm-sdk.md`. Coberto por `tests/sdk_session_check.py` (client falso, sem cota).

**Status `error` (vermelho):** `StopFailure` vira `error` no `_derive_status`, nas duas instâncias (aba, sidebar, trilho, som e toast). Estado novo tem que entrar em `sidebar._dotClass`/`_itemDot`, no CSS e no `_maybePlayStateSound`.

**Ditado (🎤 / Ctrl+Shift+Espaço no composer, `terminal/dictation.py`):** grava no Python (`sounddevice`, sem a permissão de microfone do WebView2) e transcreve local com faster-whisper na GPU (o cuBLAS vem do `torch/lib`; se a GPU falhar refaz na CPU). Vale pras duas instâncias. `config.json` → `"dictation": {"model": "small", "language": "pt"}`; `large-v3-turbo` acerta mais termo técnico e baixa ~1.6 GB no primeiro uso.

**TUI continua suportado (decisão do Caio, 2026-12-14):** a instância SDK é o caminho principal daqui pra frente, mas a instância normal (TUI no PTY, mod, hooks) **não** é descontinuada. É o plano B se o SDK quebrar (mudança de API, política da org, bug): mudança no caminho comum (`sessions.json`, work items, sidebar, `hook_state`) tem que continuar funcionando nas duas, e nada do PTY/mod sai do código.

**Abas suspensas (task aguardando):** aba de task estacionada fica sem processo e volta com `--resume` quando precisa. Aba de task ativa nunca é mexida. O motivo: cada aba claude sobe ~15-20 MCPs, ~2 GB de commit por aba.
- O `PtySession` continua registrado (mesmo tab id, `session_key` e WebSocket) com `suspended=True` e `pty=None`.
  - `is_alive` fica True: o reader do WS não fecha e não sai `process_exited`.
  - `read`/`write`/`resize`/`kill` não fazem nada.
- **Suspender:** o tick do frontend (a cada 30 s) (`App._reconcileSuspension`, regra em `web/js/suspend-policy.js`) pede `suspend_terminal` pra aba escondida (`isTabHidden`) que não está na tela.
  - Quem decide é o `PtyManager.suspend_session`. Responde `busy` se o hook state for `running`/`tooluse`, ou se a árvore de processos (psutil, todos os descendentes) usou 15% ou mais de um núcleo em pelo menos 60 s. Exemplo: testes rodando em background.
  - Enquanto a segunda amostra não fecha os 60 s, responde `measuring`. CPU que não dá pra medir conta como `busy`.
- **Acordar:**
  - A task volta a ficar ativa, pela mão ou por resposta no Teams: o reconciliador chama `wake_terminal`.
  - Clicar na aba: `switchToTerminal` acorda.
  - Prompt do Hermes (`send_owned_prompt`/`send_prompt`): o `_ensure_awake` acorda, espera o hello do mod (ou `HOOKS_WAKE_GRACE_S` em modo hooks) e só então escreve.
- **No boot:** a aba de task aguardando volta como suspensa (`SuspendPolicy.savedTabWaiting`).
- **Exceções:** powershell e codex/opencode sem session id nunca suspendem (`PtySession.resumable`).
- **Config:** `config.json` → `"suspend_waiting": false` desliga.
- Coberto por `tests/suspend_check.py` e `tests/suspend-policy.test.js`.

**Hermes wake (terminal/hermes_kanban.py):** `KanbanEventsPublisher` reaproveita o tail/normalizador de `hermes_events` e troca só a entrega: junta 45s de eventos de abas ligadas a uma tarefa num card `[abas]` e acorda o chat local aberto do Hermes via `hermes kanban create / notify-subscribe --platform local --delivery-mode wake / complete`. `config.json` → `hermes_wake`: `kanban` (padrão), `webhook` (rota antiga) ou `off`. O Hermes lê o que a aba disse por `GET /v1/sessions/<key>/last-answer` (último texto do transcript). Coberto por `tests/hermes_kanban_check.py`.

**Performance (2026-12-28).** Desenho, contratos, constantes e diagnóstico: `Docs/performance.md` (leia antes de mexer em saída, status ou desenho). Números, pisos e como medir: `Docs/plans/2026-12-22-performance-100x.md`.
- **Nada de polling novo.** Quem muda algo avisa: `hub.notify(tópico)` ou gravar no data dir (o `DirWatcher` traduz o arquivo em tópico, `push._BY_PATH`). O socket `_push` só lê, pela lista `PUSH_READS`; capability de aprovação e emergência nunca passa por ele, fica na ponte do pywebview.
- **`terminal/conpty.py`** fala com a `conpty.dll` do pywinpty por ctypes: uma thread bloqueada por aba. A thread segura a referência do PTY, então trocar ou soltar o processo exige `_retire_reader()` (senão um filho solto segue escrevendo na aba nova). `config.json` → `"pty_backend": "winpty"` volta ao leitor do pywinpty.
- **Ritmo por aba:** a página manda `{"type":"view","visible","every"}`; aba oculta é lida a cada 5 s (1 s se a saída decide o status). Quem precisa da saída já (`permission_dialog_shown`) acorda o leitor com `_hurry`.
- **`terminal/priority.py`:** ABOVE_NORMAL no app, consoles e CLI da aba na tela. `"priority_boost": false` desliga.
- **SDK:** começar a digitar manda `sdk.warm` e sobe o processo antes do Enter; `_resume` só vira True depois do primeiro prompt (sem prompt não há transcript, e `--resume` falha).
- **Caches** de `hook_state`, `work_items`, `agent_decisions` e config valem pela assinatura do arquivo (`terminal/files.py`): a assinatura é lida antes do conteúdo.
- **`web/js/pieces.js`** redesenha só o pedaço que mudou: lista nova de abas ou cards passa por ele, não por `innerHTML`.
- Módulos novos e `main.py` pedem restart completo (o ⚡ soft não serve).

**Data flow:** User input → xterm.js → WebSocket → ConPTY → Claude CLI → ConPTY → WebSocket → xterm.js

**State flow:** Claude hook event → `main.py --hook-notify` (or, in mod mode, mod event → `ModBridgeServer` → `PtyManager.on_event`) → `hook_state.write_event` → state JSON in `%LOCALAPPDATA%\ClaudeManager\state` → `DirWatcher` (`terminal/push.py`) → `get_terminals()` → push socket → `app.js` → tab status + sounds/toasts.

**Sidebar (web/js/sidebar.js):** de cima pra baixo: **Em andamento** (task ativa com aba viva ligada), **Na fila** (ativa sem aba; o ＋ de work item novo mora aqui), Aguardando, Avulso, Nova aba, **Fechados recentemente**. Abrir a primeira aba sobe a task, fechar a última desce (`wiPartitionWorkItems(items, sessionsByItem)`). `sort_order` continua global; o número `.pri` é a posição dentro da seção e arrastar só reordena dentro dela. Os ▼ colapsam a seção (`layout.collapsed_sections`, "Fechados" começa colapsado) e o « da barra de título recolhe a lateral num trilho com um ponto por task em andamento (`layout.sidebar_collapsed`; sem atalho: Ctrl+B é do Claude Code). **Fechados recentemente:** `closeTerminal` grava a aba em `%LOCALAPPDATA%\ClaudeManager\recent_closed.json` (`terminal/recent_closed.py`, 24h, powershell fica fora) e as tasks concluídas vêm do próprio snapshot (`closed_at`). O ↺ da aba reabre com `--resume` (o link em `session_links` sobrevive ao fechar, então ela volta ligada); o ↺ da task reabre a task e depois as abas dela. O `reopen_task` do MCP continua sem trazer aba. Coberto por `tests/sidebar-sections.test.js` e `tests/recent_closed_check.py`.

**Fonte:** OpenMono Nerd (OFL, `anomalyco/openmono` v1.001) empacotada em `web/fonts/openmono-nerd/`, `--font-mono`/`--font-ui` no `theme.css` e no `fontFamily` do xterm. `App._fontsReady` espera a fonte (teto 3s) antes do restore, porque o xterm mede a célula no open.

**Work-item description:** `description` opcional no item (texto livre, até `work_items.DESCRIPTION_MAX`; `new_item(description=)`, `set_description`, `Bridge.set_work_item_description`). A sidebar mostra duas linhas sob o título (`Sidebar._descLine`, texto inteiro cortado no tooltip), duplo-clique edita e "＋ descrição" aparece no card que não tem. Pode ter sido escrita por um modelo: tudo passa pelo `_esc` (`tests/sidebar-description.test.js`). O gateway do Hermes expõe o campo cortado em 300 chars, só nas tarefas abertas (`?all=1` traz as concluídas).

**Work-item project:** `project` opcional no item (texto ou null): nome livre, em geral a pasta de um projeto em `Docs/Projetos`. `"-"` = decidido, fora de projeto; null = ainda não vinculado (são estados diferentes). `work_items.clean_project`/`set_project`, `new_item(project=)`, `Bridge.set_work_item_project`. `create_task`/`update_task` aceitam `project` (`""` limpa), e `list_tasks` e o gateway `/v1/work-items` sempre devolvem o campo (null incluso). A sidebar mostra um chip à direita do rodapé do card (`"-"` aparece como "sem projeto", apagado; sem vínculo, o mesmo lugar mostra "＋ projeto"; na linha de cima ele apertaria a chave da tarefa); o clique abre o editor sob o título com texto livre e sugestões = pastas com `projeto.json` em `config.json` → `"projects_dir"` (padrão `C:\Users\caioc\clones\Docs\Projetos`, `terminal/projects.py`). Importação única do `Docs/Projetos/tarefas.json` (só tarefas abertas, null vira `"-"`, nunca sobrescreve, grava a marca no store e a segunda rodada não faz nada): `python -m terminal.projects import [--dry-run] [--force]` na raiz do repo. Vale depois de restart completo (método novo no Bridge e `web/`). Coberto por `tests/projects_check.py`, `tests/sidebar-project.test.js` e as seções de projeto de `work_items_check`, `task_tools_check` e `agent_gateway_check`.

**Work-item lifecycle:** one field, `workflow_state ∈ {active, waiting}` plus `done`. There is NO item-level "archived" — it was a second name for `waiting`, and `load_store()` migrates it (`_migrate_item_archived`). `waiting` = "I answered, nothing is expected from me until they come back": the item's tabs stay alive but leave the tab bar, and `set_waiting` writes nothing onto `session_links`. Tabs have NO state of their own: every tab of a task follows the task (active → top tab bar, waiting → listed under the task in the sidebar, where clicking one resumes the whole task; done → all its tabs are closed by `app.completeWorkItem`). The old per-tab `link.archived` ("Abas escondidas") is gone and `load_store()` drops it. Unlinked tabs (Avulso) are just open or closed. A parked Teams item unparks itself: `Bridge.poll_wake` (called from `app.js`'s tick, throttled to one Graph read per 120s) feeds `teams_graph.list_recent()` into `work_items.wake_on_reply()`, which unparks any item whose chat got a message from the other side after `waiting_since` and tags it `woke_by` (sidebar badge, cleared by `ack_work_item_wake`). It rides the frontend tick instead of a background thread on purpose: `save_store` rewrites the whole file, so an unattended timer could bury a change the user just made. Every mutator in `work_items.py` is `@_serialized` on one process-wide RLock for the same reason. Jira/manual parked items have no reply signal — they stay manual-unpark.

## Git

- **Trabalho é direto no `master`.** Nada de branch de feature: o `feat/claude-mod` virou um fork sem propósito e precisou de merge com 30 commits. Commit e push vão pro `master`.
- **Ao começar uma tarefa, confira a branch** (`git branch --show-current`). Se não for `master`: avise o Caio, leve o que estiver na branch pro `master` (fast-forward/merge + push, com o ok dele) e siga no `master`.
- Isto vale por cima da regra padrão do harness de criar branch antes de commitar no default.

## Key constraints

- **Windows-only**: Uses pywinpty, PowerShell, VBS scripts. Not cross-platform.
- **config.json**: Stores project groups and paths. Mutated at runtime by the Bridge API.
- **web/vendor/**: Contains vendored xterm.js libraries (minified). Do not modify.
- **No framework**: Frontend is vanilla JS with no build step, no bundler, no npm.

## Claude Code mod

**Caminho principal das abas claude** (ligado no `config.json` do Caio: `claude_mod.enabled = true`). É o que decide a cor da aba, o som, o toast e o que o Hermes recebe, então mudança aqui é de alto impacto: rode os gates e confira contra uma sessão real antes de dar por pronto. Plano: `Docs/plans/2026-10-19-ClaudeManagerMod.md`. O mod fala com o manager de dentro da sessão (estado exato, uso por aba; prompt sem PTY e aprovação pela UI ainda são plano), no lugar dos hooks `--settings` + heurística de output.

### Como o status sai

| Evento nativo (mod) | Evento enviado | Status |
|---|---|---|
| `turn.start` (loop principal) | `UserPromptSubmit` | `running` |
| `turn.complete` (loop principal) | `Stop` / `StopFailure` | `ready` |
| `session.end` | `SessionEnd` | inalterado |

- **O mod nunca registra `tool.call`/`tool.check`/`tool.run`/`tool.judge`** (mod 0.2.0). O engine recusa o Code Mode (`CLAUDE_CODE_EXPERIMENTAL_CODE_MODE=1` no `~/.claude/settings.json`) enquanto algum plugin tiver hook que pode checar tool call, mesmo um que só chama `next(e)`. Consequência: o mod não manda `PreToolUse`/`PostToolUse`/`PermissionAsk`, então não há amarelo (`tooluse`) nem `permission_requested` pro Hermes vindos do mod. Ficam `running`/`ready` por turno, SessionEnd e `usage`. O `PtyManager.on_event` ainda trata esses eventos (e `shows_permission_dialog` / `permission_dialog_shown` existem): é a base se o manager tiver que detectar o diálogo pela saída do PTY.
- **Sem `waiting` (roxo) no modo mod:** não há `Notification(idle_prompt)` nativo. Com `mod_state === "alive"`, o `terminal.js` usa só o `backendState`, sem as correções por output.
- **A API não expõe o modo de permissão efetivo** nem um evento de "diálogo aberto" (o diálogo de permissão não é `RenderComponent`; `decider` só diz `host`/`person`; `ui.notify` é só de plugin). Por isso a confirmação é pela saída do PTY. Não gaste tempo procurando de novo sem um build novo.
- **O TUI separa palavras com `ESC[nG` (pula pra coluna), não com espaço.** Regex sobre a saída crua tem que trocar `ESC[nG`/`ESC[nC` por espaço antes (feito em `shows_permission_dialog`). O `_classifyIdleStatus` do frontend (abas sem mod) ainda não faz isso, e por isso não reconhece o diálogo.

### Diagnosticar status errado

1. Estado atual por aba: `%LOCALAPPDATA%\ClaudeManager\state\<tab_id>.json` (`event`, `status`, `ts`, `session_id`).
2. Sequência de eventos: `%LOCALAPPDATA%\ClaudeManager\events\events-YYYY-MM-DD-<session_key>.jsonl` (o `session_key` está no state). Imprimir `ts`, delta, `event`, `tool` das últimas linhas mostra o padrão na hora (foi assim que o bug do amarelo apareceu: `PermissionAsk` 4-12s depois de cada `PreToolUse` de Bash).
3. `%LOCALAPPDATA%\ClaudeManager\logs\ui-*.jsonl`: `mod.ask.unconfirmed`, `pty.*`, `ws.*`.
4. Pra ver o que o TUI desenha de verdade, capture um `claude` num PTY descartável: `winpty.PtyProcess.spawn("claude --permission-mode <modo>", cwd=<dir já confiado>, env=<env sem CLAUDE_CODE_*/CLAUDECODE/CLAUDEMANAGER*>)`. Detalhes que custaram tentativas: `pty.read()` bloqueia (leia numa thread); espere ~25s pelo boot; submeta com `prepare_composer_message(texto, bracketed_paste_mode=True, provider="claude")` e, se não entrar, mande `\r` depois; um dir novo trava no diálogo de trust. Um `mkdir "$TEMP/x"` força diálogo no modo `default` e passa pelo classificador no `auto`.

### Regras

- **O mod mora neste repo:** `mods/claudemanager-bridge/` (decidido; não criar em `~/.claude/dev-mods` nem em `clones/.claude/mods`). O `pty_manager` carrega ele com `--plugin-dir` no comando da aba. Append em `CLAUDE_CODE_PLUGIN_DIRS` no env **não funciona**: o `env` do `~/.claude/settings.json` sobrescreve (spike S1).
- **Lado manager:** `terminal/mod_bridge.py` (HTTP loopback com token por aba). Separado do `agent_gateway`: Hermes nunca aprova tool.
- **Tool pro modelo é servidor MCP, nunca `$.tool.register`.** A tool registrada pelo mod é respondida por um hook `tool.run` no próprio nome, e o `claude plugin validate` (2.1.331) lista esse hook como `gating hook`, o que o gate do mod proíbe. Medido: só o validate (`isGate: true`); se o engine recusaria o Code Mode por esse hook específico não foi testado. O MCP não usa hook nenhum. Tool nova entra em `terminal/task_tools.py` (`TOOLS` + método) e vale depois de reiniciar o app. O cliente manda `server/discover` antes do `initialize`: responder `-32601` é o esperado. Pra testar sem o app: subir um `ModBridgeServer(mcp=TaskTools(fake))` com `LOCALAPPDATA` temporário e rodar `claude -p ... --plugin-dir mods/claudemanager-bridge` com `CLAUDEMANAGER_BRIDGE_URL/TOKEN` apontando pra ele (e sem `CLAUDE_CODE_*`/`CLAUDEMANAGER_TAB` no env, senão o filho reporta como a aba de quem rodou).
- **Exclusivo:** aba em modo mod sobe sem o `--settings` do manager (os dois juntos duplicam eventos). Flag `config.json` → `claude_mod.enabled`; desligada = caminho atual.
- **API de mods muda por build:** escrito contra 2.1.303; em 2026-10-20 a instalação já roda 2.1.304. O engine reescreve `mods/claudemanager-bridge/.claude-plugin/types/` a cada load (gitignored: inclui a lista de MCPs do usuário), então a referência da API é sempre o `index.d.ts` de lá; o `hello` do mod manda `engine_version`. Gates do mod: `claude plugin validate mods/claudemanager-bridge` (a saída não pode listar `gating hook`: é o que derruba o Code Mode; a prova real é abrir um `claude --plugin-dir` interativo e ver o diálogo "Code Mode (experimental)" em vez do aviso de recusa), `claude plugin test mods/claudemanager-bridge`, `npx -p typescript tsc -p mods/claudemanager-bridge` (num clone novo o `tsc` só funciona depois que o engine carregou o mod uma vez). Lado manager: `python tests/mod_bridge_check.py`.
- **Teste de dentro de uma aba mod:** a sessão herda `CLAUDEMANAGER_BRIDGE_URL/TOKEN`, e dois checks do `mod_bridge_check.py` falham por isso. Rode com `env -u CLAUDEMANAGER_BRIDGE_TOKEN -u CLAUDEMANAGER_BRIDGE_URL`.
- **Mudança no lado Python só vale depois de reiniciar o app.** Se `CLAUDEMANAGER_TAB` está no env, reiniciar mata a própria sessão: peça pro Caio reiniciar. Mudança no mod vale pra abas abertas depois (ou reiniciadas).
- **Teste de ponta a ponta rodado de dentro de uma sessão Claude Code:** limpar `CLAUDE_CODE_*`/`CLAUDECODE` do env antes de spawnar, senão a aba filha herda `CLAUDE_CODE_CHILD_SESSION=1`, não grava transcript e o `--resume` falha.
- **Só eventos nativos** (`turn.*`, `session.*`; nunca `tool.*`, ver acima): hooks `classic.*` não disparam nesta instalação (Claude Code gerenciado pela organização). Tradução pro vocabulário do `hook_state` na seção 4 do plano.
- Codex/opencode/powershell não mudam (seguem PTY + heurística).
