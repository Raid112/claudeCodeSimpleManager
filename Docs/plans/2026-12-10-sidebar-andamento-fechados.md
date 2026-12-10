# Sidebar: em andamento / na fila, colapsar, fechados recentemente

Data: 2026-12-10. Branch: feat/claude-mod. Status: aplicado (ver CLAUDE.md, seção Sidebar). Desvios: sem atalho Ctrl+B (é do Claude Code); CM-n sem zero à esquerda.

## 0. CM-n persistido: já está feito

Commit 77aea56. O número é gravado no item quando nasce (`number`, contador `next_number` no store) e não muda ao reordenar, estacionar, concluir ou reabrir. Store do Caio hoje: `next_number = 15`, abertas com 1..14 gravados.
Se a sidebar ainda mostra número mudando, o app rodando é anterior ao commit: reiniciar resolve.
Opcional: exibir com zero à esquerda (`CM-007`). Só visual (`_numChip`), o MCP continua aceitando `CM-7`/`7`/`CM-007`.

## 1. Trabalho dividido em dois

| Seção | Regra | Ordem |
|---|---|---|
| **Em andamento** (topo) | task ativa com >= 1 aba viva ligada (qualquer tipo de terminal) | `sort_order` |
| **Na fila** | task ativa sem aba viva | `sort_order` |
| Aguardando | igual hoje | igual hoje |

- Só frontend: `wiPartitionWorkItems` ganha o mapa `sessionsByItem` e devolve `doing`/`queued`/`waiting`. `_renderWorkSection` vira dois blocos com o mesmo card.
- Movimento é automático: abrir aba numa task da fila sobe ela; fechar a última aba desce.
- Prioridade: `sort_order` continua global (é o que Hermes/MCP leem como `position`). O número `.pri` mostrado é a posição dentro da seção. Arrastar só reordena dentro da mesma seção (soltar na outra seção é ignorado: mover pra "em andamento" é abrir aba, não arrastar).
- O ＋ (novo work item) fica no cabeçalho "Na fila", porque item novo nasce sem aba.
- Aba suspensa conta como viva (task ativa nunca suspende, então na prática não aparece aqui).
- Card da fila: some a lista de sessões, fica só "＋ nova aba".
- Teste: `tests/sidebar-partition.test.js` (partição + ordem + item cuja aba fechou).

## 2. Colapsar a lateral

- Botão ⟨ no topo da sidebar e atalho `Ctrl+B`. Colapsada = trilho de ~28px com o botão ⟩ e um ponto por task em andamento (cor do status agregado); clique no ponto vai pra aba.
- Persistido em `layout.sidebar_collapsed` via `set_layout` (já existe, aceita chave nova sem método novo).
- Ao colapsar/expandir: um `_fitActiveTerminal()` (mesmo cuidado do resize: um fit, não um por frame).
- Bônus barato: os `▼` dos cabeçalhos passam a colapsar a seção (estado em `layout.collapsed_sections`). Hoje são decorativos.

## 3. Fechados recentemente (abaixo de Nova aba)

**O que entra:**
- Aba fechada (X na barra, fechamento por concluir task, `closeTerminal` em geral), exceto: fechamento pelo próprio restore, e aba powershell (não tem o que retomar).
- Task concluída (`closed_at` nas últimas 24h, já gravado pelo `complete_item`).

**Armazenamento:** `%LOCALAPPDATA%\ClaudeManager\recent_closed.json`, módulo novo `terminal/recent_closed.py`:
`{tabs: [{closed_at, group_name, path, terminal_type, claude_session_id, agent_session_id, session_key, custom_name, wi_id}]}`.
Poda de > 24h em toda leitura e escrita. Tasks não são copiadas: lidas do `work_items` por `closed_at`.

**Bridge (método novo = restart completo):** `record_closed_tab(tab)`, `list_recently_closed()` (tabs + tasks concluídas < 24h), `forget_closed_tab(id)`.
O `closeTerminal` do front monta o registro (já tem tudo em `this.terminals[id]` + `linkOf`) antes de matar o PTY.

**UI:** seção colapsável, fechada por padrão, com contador. Linhas:
- Task: `CM-n título · há 2h` + botão ↺. Ressuscitar = `reopen_work_item` + reabre as abas dela que estão no registro (resume pelo session id) e religa cada uma à task.
- Aba: `nome · grupo · há 15m` + ↺. Ressuscitar = `openTerminal(..., claude_session_id/agent_session_id)` com resume, restaura `custom_name`, religa à task se ela ainda estiver aberta (se a task foi concluída, a aba volta Avulso). Sai da lista ao ressuscitar.
- Aba claude sem session id (nunca teve transcript) ou codex/opencode sem id: abre fresca no mesmo path, com aviso no tooltip.

**Riscos:**
- Resume de sessão cujo transcript sumiu: o `claude --resume` falha na aba. Mesmo risco do restore de boot, mesma tratativa (aba mostra o erro, usuário fecha).
- Mesma sessão aberta duas vezes: ressuscitar checa se já existe aba viva com o mesmo `claude_session_id` e só foca nela.
- Muda a regra documentada "reabrir task: abas fechadas não voltam" só no botão da UI. O `reopen_task` do MCP fica como está.

**Testes:** `tests/recent_closed_check.py` (poda 24h, dedupe, sem powershell), `tests/recent-closed.test.js` (render + escape do título, que pode vir de modelo).

## 4. Fonte: OpenMono Nerd

- Hoje: UI em `Segoe UI`, monoespaçado em `Cascadia Code` espalhado em ~12 regras de `web/css/theme.css` e no `fontFamily` do xterm (`web/js/terminal.js:158`).
- A fonte não está instalada na máquina. Vai empacotada no repo (`web/fonts/*.woff2` + LICENSE, via `@font-face`), assim não depende de instalar e o app roda igual em qualquer máquina.
- Uma variável `--font-mono` (OpenMono Nerd, Cascadia Code de fallback) substitui as 12 ocorrências; `--font-ui` também passa pra OpenMono Nerd se for a fonte do app inteiro.
- xterm mede a largura da célula quando abre: esperar `document.fonts.load('13px "OpenMono Nerd"')` antes do primeiro `term.open`/fit, senão a grade fica com a métrica do fallback até o próximo resize.
- Os glifos Nerd (ícones do prompt) passam a renderizar no terminal, que hoje viram quadrado.

## Checklist depois do restart (não testado no app: só testes unitários)

1. Barra de título: « recolhe a lateral num trilho com pontos; » expande; reiniciar mantém o estado.
2. Task com aba aparece em "Em andamento"; fechar a última aba manda pra "Na fila".
3. Arrastar card dentro da seção reordena; soltar na outra seção não faz nada.
4. ▼ de cada seção colapsa e sobrevive ao restart.
5. Fechar uma aba com conversa: aparece em "Fechados recentemente"; ↺ volta com a conversa e ligada à task.
6. Concluir uma task: aparece com "N abas"; ↺ reabre a task e as abas.
7. Fonte: terminal e lateral em OpenMono Nerd. Se parecer Cascadia, procure `font.ready` no `logs/ui-*.jsonl` (ok=false = não carregou).

## Ordem de execução

1. Partição em andamento/fila (só web, F5 não serve: reabrir o app).
2. Colapsar lateral + seções.
3. Fechados recentemente (Python novo: precisa restart completo, pedir pro Caio).
4. Fonte (só web, reabrir o app).
5. CLAUDE.md: seção de sidebar + regra nova de reabrir.
