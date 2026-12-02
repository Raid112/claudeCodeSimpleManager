# Hermes como orquestrador diário (RASCUNHO v2)

Data: 2026-11-23. Nada aplicado. Cada linha é **decidido** (você, 23/11), **proposto** (eu) ou **pergunta** (entrevista em andamento, seção 11).

## 1. O que é

Um copiloto que deixa você tocar várias tarefas em paralelo e só te chama onde importa. Ele não coda: abre abas Claude no ClaudeManager, manda as skills do clones rodarem e acompanha. Você conversa com ele pela UI do Hermes e vê o andamento no ClaudeManager.

## 2. Decidido (você, 23/11, duas rodadas)

Os fluxos desenhados, os ramais e as perguntas em aberto (D17 a D27) estão na página `Docs/plans/2026-11-23-HermesFluxos.html`. Aqui fica o registro.

**Aprovação**
- Plano nunca passa sozinho: saída do Discovery e do Feature Planning (trilhas M e L) é sua.
- PR (D1): todo fluxo termina abrindo a PR. Você não revisa as suas, e mergear sozinho é raro, não é o padrão.
- Jira (D2): comentário e transição automáticos quando fazem parte do fluxo.
- Gates técnicos (D6): o Hermes responde quando a evidência está verde.
- Achados da análise do plano (D7): coisa grande é sua; o que o bot souber responder, ele segue.
- Migration e testes manuais (D8): você roda a migration e dá o ok do placar.
- Investigação (D3): sem aprovação, podendo ler produção (banco e CloudWatch, só leitura).

**Plano do dia**
- Só Jira e tarefas do ClaudeManager. PRs e projetos correm de lado.
- Fechado no começo do dia, junto com os projetos (D13); depois é tocar o que está pendente.
- Você escolhe o que inicia e de qual etapa até qual etapa (criar dev-workflow, ou continuar um que existe).
- A trilha quem determina é o Claude (D5). A trilha escolhida aparece no plano e no card, sem gate.
- Sem teto de abas (D4): você calibra com os dias.
- Você fala com o Hermes o dia inteiro.

**Mensagens**
- Entra a que parecer pedido, dúvida ou bug, de qualquer pessoa (D9). Você também encaminha mensagem na mão.
- O fluxo ramifica pelo tipo e termina em resposta enviada, aguardando a pessoa, ou tarefa.
- Pedido de trabalho novo: análise primeiro (vale a pena? é o melhor jeito?), recomendação, e você decide se cria e a urgência: hoje por fora do plano, próximo plano do dia, ou outro dia.
- Mensagem no Teams quem envia é você.

**PRs e projetos**
- PR alheia segue a `/pr-review` como ela é (D10); o que falta é rodar a rotina várias vezes. Relevância alta vem pra você.
- PR sempre vigiada: mudou, age.
- Projetos atualizam no começo do dia e dão o escopo do dia.

**Operação e identidade**
- Roteador: Codex no Plus, modelo terra em medium (o cache local lista `gpt-5.6-terra`).
- Abas (D15): Opus em medium pra quase tudo; Sonnet pro trivial e pra explicação.
- Subir com um atalho de dois cliques: gateway e a UI do Hermes (D11). Só a UI do Hermes, sem Telegram.
- Gate de aba você responde direto na aba, pelo card (D12).
- Respostas curtas, em blocos numerados, última linha com o que espera você (D14).
- Memória (D16): arquivos embutidos + skills + busca de sessão, sem provider externo. SOUL, USER e memória refeitos do zero.

Leitura minha ainda não confirmada: "pode me pedir aprovação para coisas triviais" = não pedir aprovação pra coisa trivial.

## 3. Fontes

| Fonte | Como entra hoje | Papel |
|---|---|---|
| Teams | `teams_graph.list_recent` (tick da UI, 1 leitura a cada 120s), ou você cola no chat do Hermes | entra sempre, por evento; segue o ramal do tipo |
| Jira | adapter + `poll_sources` | plano do dia |
| Tarefas do ClaudeManager | já estão lá | plano do dia |
| Bitbucket (PRs) | só por aba Claude: `/pr-review` e a skill `bitbucket` (MCP do clones) | trilho lateral, vigiado o dia inteiro |
| Projetos | `/projeto` (grava `projeto.json`, publica no S3, commita no Docs) e `/projeto-status` às segundas | primeira coisa do dia; dão o escopo |

## 4. Gates do dev-workflow: quem responde

| Etapa | A skill pede | Quem responde |
|---|---|---|
| Triagem (trilha) | humano | o Claude determina (D5) |
| 1 Discovery, 2 Feature Planning | humano | você |
| 3/4/6 batch pós-planning | humano se houver achado | Hermes no que souber; coisa grande, você (D7) |
| 5 Grill (só L) | entrevista | você |
| 7 Implementação concluída, 9 Code review | humano na L e no Tier Alto | Hermes com evidência verde; Tier Alto, você (D6) |
| 8, 10, 13 | auto-avança | ninguém |
| 11 Migration + testes manuais | humano | você (D8) |
| 12 Retro | humano, assíncrono | você, quando der (proposto) |
| 14 Abrir PR | auto | Claude; fim do fluxo (D1) |
| 15 Staging-smoke + Jira | começa quando você avisa o merge | automático (D2); quem dispara é a D23 |

## 5. O que abriu com o redesenho

- **"Me chama" não tem onde cair.** A sessão que acorda por evento ou ronda não é a sua conversa com o Hermes, e a resposta dela vai pro `gateway.log`. Desenho: a pergunta fica na tarefa, o ClaudeManager mostra o card "esperando você" com aviso, e você responde na aba (gate) ou no chat do Hermes (D19).
- **O plano precisa de marca na tarefa.** Cada wake do Hermes é sessão nova. `planned_for` (data) cobre o plano e as três urgências; trilha, etapa e projeto continuam no tracker e no `projeto.json`.
- **Card da conversa não é tarefa de trabalho.** Toda mensagem investigada ganha um card (`teams:{chat}:{msg}`) pra guardar análise e rascunho. Tarefa de trabalho só nasce da sua decisão.
- **Ronda de PRs não mexe no gateway, mas mexe na skill (seção 8).** Pelo código, `open_session` no clones e `send_owned_prompt` em aba que o Hermes abriu já funcionam sem aprovação (`agent_gateway._handle_owned_prompt`, posse pelo diário de ações). Falta: não existe fechar aba, então ou aba fixa reaproveitada ou tool nova (D24). Não exercitado nesta rodada.
- **Regra de confiança.** A mensagem entra no prompt da aba como texto citado de terceiro, nunca como instrução. "Só leitura" hoje é só frase no prompt (não existe modo de permissão por aba). Com D9 e D3 como estão, uma mensagem de qualquer pessoa dispara uma aba que lê produção sem ninguém olhando; a `database-queries` documenta o acesso como só leitura forçado pelo MCP (lido, não testado).

## 6. O que falta no host

| # | Buraco | Evidência |
|---|---|---|
| 1 | Hermes não cria nem edita tarefa, e não lê `description` | gateway: só `list_work_items`, whitelist sem o campo |
| 2 | Campos na tarefa: `planned_for`, etapa-alvo do dia, `esperando` (com a pergunta), `result`, `reply_draft` | `update_task` sobrescreve a descrição |
| 3 | `open_session` sem modelo, esforço, prompt inicial, tarefa e modo de permissão | schema `{request_id, group_id}`; `pty_manager.py` não menciona model |
| 4 | Fechar ou reaproveitar aba | o gateway não tem tool de fechar aba |
| 5 | Hermes não sabe o que a aba respondeu | `turn.complete` do mod traz `answer` (visto no `index.d.ts`, não testado) |
| 6 | Evento de mensagem nova do Teams | publisher só manda `task_completed`, `permission_requested`, `process_exited` |
| 7 | Saber que você enviou a resposta | o parse do Teams marca `from_me`, mas `list_recent` devolve só mensagens dos outros |
| 8 | Aviso de tarefa esperando você | hoje só aba tem som e toast |
| 9 | Checagem de mudança de PR sem modelo | `hermes cron --script`: saída vazia ou `{"wakeAgent": false}` pula o agente (`cron/scheduler.py:2417-2482`). `BITBUCKET_EMAIL`/`BITBUCKET_API_TOKEN` existem no ambiente desta sessão; se o Hermes herda, a confirmar |
| 10 | Recusar prompt do Hermes em aba cuja tarefa está esperando você | `_handle_owned_prompt` só confere grupo e posse da aba; o prompt do Hermes chega como se fosse você. Sem isso, "plano nunca passa sozinho" é só instrução |
| 11 | Contrato de aprovação em dois estados | `agent_contracts_check` e `approval_flow_check` vermelhos no HEAD |

## 7. Classes de mensagem (agente Opus, lendo o teams-copilot)

Base: 26 mensagens reais em `C:\Users\caioc\teams-copilot\copilot.db` (13 chats, 6 dias de julho). Pouco dado: nenhum pedido de PR e nenhuma mensagem urgente de verdade.

O que o teams-copilot ensinou:
- Rotear mensagem por mensagem falhou: um incidente virou 6 itens em 17 minutos. Classificar a conversa, não a mensagem.
- Super-escalada: pergunta de disponibilidade e link de parceiro foram pra investigação de banco.
- Nenhum rascunho que prometia ação foi aceito. O que passou: 1 a 3 linhas, pedindo o ID que falta.
- Uma investigação real custou US$ 2 a 2,5, e uma conclusão foi revista depois.
- Regra de entrada que segurou o ruído: conversa direta sempre, grupo só com menção, canal não (`teams_copilot/trigger.py:8-17`).

| Classe | Sinais | Ramal |
|---|---|---|
| Continuação de conversa aberta (11 das 26) | já existe card naquele chat; resposta curta | devolve pra aba que investigou; se você respondeu há minutos, não rascunha |
| Caso de produção | ID, "erro", "não carrega", print | investiga, achado + rascunho; vira trabalho novo se pede correção, ou trilho de PRs se já tem PR |
| Dúvida de dev | método, endpoint, staging; quem pergunta é dev | lê o código, rascunho citando o método |
| Só você responde | seu tempo, opinião, prioridade | direto pra você, sem investigação |
| Trabalho novo | "teria como", "quick win", "pra não esquecer" | análise + perguntas de escopo, recomendação, você decide tarefa e urgência |
| Review de PR | link de PR, "revisa", "aprova" | trilho de PRs |
| Abertura, aviso ou conversa | "bom dia", ping só com o nome, link sem pedido | nada; depois de abertura, espera a mensagem de verdade |
| Não classificável | inclui texto vazio (4 das 26, provável imagem) | busca o anexo, depois pergunta a você |

Urgência "hoje, por fora do plano" (julgamento do agente, os dados só mostram sinais de não urgência): operação de cliente parada agora, alguém esperando ao vivo, prazo pra hoje, deploy travado em você, pings com minutos de intervalo.

Seu estilo real (78 linhas suas no contexto das conversas): mediana de 5 palavras, 85% começam em minúscula, quase sem ponto final, rajadas de uma linha.

## 8. A /pr-review em ronda (agente Opus, lendo a skill sem chamar a API)

- **Não guarda o que já fez.** Rodada de hora em hora, repete: review completo de PR limpa esperando o seu sim, resposta em thread de que discordou, o balanço e a `/feature-retro` do modo B, o comentário de "falta a chave DS" e as perguntas do "Sua vez" (`pr-review/references/triagem.md`, `revisao.md`).
- **Escolhe modo, não PR** (`pr-review/SKILL.md`). Pra o estado do Hermes evitar repetição, a skill precisa aceitar uma PR só.
- **Escreve sem perguntar:** comentário inline por achado Importante + pedir mudanças; approve quando o gate libera; push nas suas branches e nas de autor não dev; resposta e resolução de thread; transição no Jira; commit no Docs.
- **Só com o seu sim:** approve fora do gate (um por commit da ponta), cada merge, tirar de draft.
- **Sem escala de relevância.** Existe tag do achado (Importante, Nit) e tier de risco (Baixo, Médio, Alto). No log do gate: 5 approves automáticos contra 43 que te perguntaram (`clones/.claude/state/code-review-v2/gate.log`). É a D22.
- **Detecção barata:** uma chamada de lista por repo comparada com a foto anterior (PR, commit da ponta, contagens, approvals, draft). PR que some da lista: mais uma chamada. Conflito não tem campo na API. O `ready-to-merge.mjs` só diz se está pronta, não o que mudou.
- **Riscos de rodar sozinha:** o gate de approve e merge está em modo aviso (`clones/.claude/hooks/gate-pr-approve-merge.config.json`), então só o texto da skill segura; o que o Hermes mandar é lido como você falando, então nunca pode parecer um "sim"; título e descrição de PR são texto de terceiro entrando numa aba que escreve; duas rondas ao mesmo tempo colidem no worktree de review.
- **Merge → etapa 15:** esperar todas as PRs da issue mergeadas e o `staging-preflight.mjs` confirmar o deploy. A etapa 15 hoje diz "sem polling", e a sincronização do Jira move a issue pra QA antes do smoke.

## 10. Identidade e memória

- `SOUL.md`, `USER.md` e `MEMORY.md` serão refeitos depois da entrevista, com backup dos atuais. Nada foi tocado.
- Trocar o modelo não é uma linha: o env do MCP fixa `HERMES_MODEL` e `HERMES_CONFIG_HASH`, que entram no hash das propostas.

Mecanismo de memória (agente Opus, lido no código instalado, 0.20.0; decisão D16):

| Achado | Onde |
|---|---|
| `MEMORY.md` (2.200 chars) e `USER.md` (1.375) entram inteiros nas sessões de chat, como snapshot congelado (no cron: a confirmar, ver 11b). Escrita acima do teto dá erro, nada compacta sozinho | `hermes_cli/config_defaults.py:1640-1661`, `tools/memory_tool.py:11-14` |
| `SOUL.md` é o slot de identidade, teto de pelo menos 20K chars, carregado em todo tipo de sessão, inclusive cron | `config_defaults.py:459-465`, `cron/scheduler.py:3511-3517` |
| A cada 10 turnos uma revisão em segundo plano escreve memória e skills sem perguntar; `memory.write_approval` segura essas escritas | `agent/background_review.py:1-14` |
| Ronda de cron roda com `skip_memory=True`: provider externo não carrega nela | `cron/scheduler.py:3511-3517`, `agent/agent_init.py:1676-1708` |
| `session_search` é busca de texto local no `state.db`, sem chamada de modelo | `tools/session_search_tool.py:986` |
| Um provider externo por vez, somado ao embutido. Vêm no pacote: Holographic (SQLite local, sem LLM), ByteRover, OpenViking, Hindsight, Mem0, Honcho, Supermemory, RetainDB | `plugins/memory/__init__.py:12`, `website/docs/user-guide/features/memory-providers.md` |

Recomendação: arquivos embutidos + skills + busca de sessão, nenhum provider externo agora, e `write_approval: true`. Motivo: as rondas agendadas não enxergariam o provider, nuvem tira dado do trabalho da máquina, e o Holographic copia toda escrita do embutido (mais lugar pra contradição). Mudaria se o conhecimento não couber mais em skills (aí Holographic).

Quem guarda o quê:

| Onde | O quê |
|---|---|
| `SOUL.md` | papel (não coda), gates que são seus, "rascunha mas não envia", estado mora na tarefa, tom |
| `USER.md` | função, idioma, horário, estilo de rascunho, capacidade do dia |
| `MEMORY.md` | correções de triagem, dono de cada repo, manias de ferramenta. Nada de estado de tarefa |
| Skills | os fluxos, o diretório de pessoas e o mapa de repos (fixadas pra o curator não mexer, ligadas aos jobs de cron) |
| `session_search` | histórico |

A "famosa" que você citou não foi identificada. A mais em evidência nesta versão é a Honcho (nuvem ou servidor próprio).

## 11. Entrevista (um por um)

As decisões fechadas (D1 a D16) estão na seção 2. As abertas (D17 a D28) estão na página `Docs/plans/2026-11-23-HermesFluxos.html` (clicável, guarda as respostas no navegador e tem um botão que copia tudo). Dá pra responder lá e colar no chat, ou falar os ids direto.

## 11b. Configuração do Hermes (lido no código instalado, 0.20.0)

| Ponto | Fato | Onde |
|---|---|---|
| UI x gateway | `hermes desktop` sobe o próprio `hermes serve` e roda as rondas de cron sozinho. A porta 8644 (eventos do ClaudeManager) só existe com `hermes gateway run` | `apps/desktop/electron/main.ts:8208`, `hermes_cli/web_server.py:236-249`, `gateway/platforms/webhook.py:248-344` |
| Cron | `hermes cron create "<horário>" "<prompt>" --name --skill --model`. Sessão nova por ronda, SOUL carregado, toolset com terminal e arquivo. Saída em `cron/output/<job>/`, visível na lateral da UI | `hermes_cli/subcommands/cron.py:27-85`, `cron/scheduler.py:3515-3518` |
| Cron e MCP | as tools dos servidores MCP habilitados entram na sessão de cron; gateway e UI juntos não duplicam ronda (lock de arquivo `.tick.lock`). Lido, não exercitado | `cron/scheduler.py:184-236`, `cron/scheduler.py:7` |
| Login | `hermes login`, ou `hermes auth add openai-codex` | `references/cli-reference.md:47,110` |
| Armadilha de modelo | job sem modelo fixado guarda o modelo da criação; depois da troca ele é pulado. Trocar o modelo antes de criar os jobs | `cron/scheduler.py:3404-3448` |
| Rota de webhook | entrega padrão `log`: 200 caracteres no `gateway.log`. Só a primeira skill da rota carrega, então dois fluxos não cabem na mesma rota (skill despachante ou uma rota por tipo de evento). Rota estática pede reinício do gateway. Sem modelo por rota | `gateway/platforms/webhook.py:376-380, 777-785, 195` |
| Shell do Hermes | aprovação só segura shell; escrita de arquivo nunca pergunta. Desligar com `hermes tools disable terminal file code_execution --platform cli` ou `agent.disabled_toolsets` (vale pro cron). Sessão de webhook já vem sem shell | `references/security-privacy.md:50-52`, `toolsets.py:91-96` |
| Skills | `skills/<categoria>/<nome>/SKILL.md`, frontmatter `name` e `description`. Cron relê a cada ronda; webhook só após reinício | `tools/skills_tool.py:14-31` |
| Versão | o env do MCP declara `HERMES_VERSION=0.19.1`; o `pyproject.toml` instalado diz 0.20.0 | `config.yaml`, `hermes-agent/pyproject.toml:5` |
| Painel na UI | plugins em `desktop-plugins/<nome>/plugin.js`; não achei como um painel chamar tool de MCP | `references/desktop-plugins.md:27-66` |

Divergência entre os dois agentes: se a ronda de cron recebe `MEMORY.md`/`USER.md` no prompt. Conferi só que o store embutido carrega quando o toolset `memory` está ligado (`agent/agent_init.py:1677`); a injeção no prompt não. Por isso: o que a ronda precisa saber fica no SOUL e nas skills.

## 12. Ordem (proposta, D27 em aberto)

| Fase | Entrega | Prova |
|---|---|---|
| Religar | re-auth do provider; modelo terra medium; atalho de dois cliques; contrato de aprovação num estado só | o chat do Hermes lista sessões e tarefas; os dois checks verdes |
| SOUL e USER | rascunho a partir das decisões da seção 2; os atuais vão pra backup | arquivos novos no Hermes home |
| Fatia de mensagem | Hermes cria o card com a chave do Teams pelo gateway, evento de mensagem nova, skill de mensagens com os ramais. Primeiro porque é só leitura e rascunho | uma mensagem de teste de cada classe segue o ramal certo |
| Ronda de PRs | script de mudança, `/pr-review` aceitando uma PR só, estado no Hermes, regra de nunca mandar "sim" | um dia de rondas sem comentário repetido e sem approve que você não deu |
| Plano do dia | `planned_for`, leitura de tracker e `projeto.json`, skill do plano | "hoje a 1, a 2 e a 3, da etapa X até a Y" marca as tarefas e só elas ganham aba |
| Dirigir issues | trilha R até a PR; M e L entre os seus gates | uma issue R de ponta a ponta; uma feature M com você só nos gates |

## 13. Por que parou em setembro (medido)

| Fato | Evidência |
|---|---|
| Só reagia, nunca teve rotina | 91 de 92 sessões do gateway em `sessions/sessions.json` são `platform=webhook` (26/08 a 09/09). `cron/output` vazio |
| A saída não tinha destino | último wake (09/09 00:52): 14,4s, 6 chamadas, 329 chars de "evento verificado", entregues no chat do próprio webhook. Só esse wake foi lido |
| Auth do provider caiu por dias | 222 dos 280 `request_dump` são 401 em 05 a 07/08 (token OAuth do `openai-codex` invalidado, credencial `DEAD` até re-auth). De novo em 10/08 |
| Cota: um dia | 47 dumps de 429 em 04/09 |
| Nada sobe o gateway | `Hermes_Gateway.vbs` está em `Startup/desativados/`; hoje 8787 escuta e 8644 não |
| Memória perto do teto e contraditória | `USER.md` 1348 bytes (teto 1375 chars), `MEMORY.md` 2109 (teto 2200); divergem sobre aprovação |

## 14. Não medido

- A lane `open_session` + `send_owned_prompt` não foi exercitada nesta rodada (lida no código).
- As tools da aba (`list_tasks`, `create_task`, `update_task`) nunca rodaram no app real: falta reiniciar.
- As classes de mensagem vêm de 26 mensagens de julho.
- O wake gate do cron (`wakeAgent`) e o lock de tick: lidos, não exercitados.
- A análise da `/pr-review` leu a skill; nenhuma chamada ao Bitbucket ou ao Jira foi feita.
- Por que o token OAuth do provider foi invalidado em agosto, e o que mais usa esse login do ChatGPT.
- Se a auth do provider vale hoje.
- O cron do Hermes rodando de verdade (lido no código que a UI o dispara; nunca rodou job aqui).
- O `answer` do `turn.complete` chegando no gateway (visto no tipo, não testado).
- Gates do `/workflow-issue-to-pr` e do dev-workflow em execução real sem você na aba.
- Se existe id de modelo "6.1" no provider (o cache local é de agosto).
- Acesso ao Bitbucket por fora do MCP do clones.


## 15. Terceira rodada (2026-11-24)

Respostas D17 a D28 (todas "a"):
- D17 bug que pede correção segue o ramal de trabalho novo (recomendação, Caio decide se cria e quando).
- D18 o agente recomenda urgência, Caio decide sempre. D19 decide no chat do Hermes.
- D20 recusa/adiamento: Hermes manda rascunhar a resposta, Caio envia. D21 tom: curto e direto, no molde das mensagens reais dele.
- D28 entra: conversa direta sempre; grupo só com menção; canal não.
- D22 PR alheia: Caio vê Alto, Médio com pendência, segurança, PR do CEO e de autor não dev. Médio limpo: sim em lote. Baixo: aprova sozinha.
- D23 merge de PR dele: trilho de PRs retoma a etapa 15 sozinho. D24 uma aba fixa de PRs reaproveitada.
- D25 Hermes fecha o dia (andou, parou, amanhã). D26 Fable só a pedido. D27 ordem: mensagens, ronda de PRs, plano do dia.

Loop do dia:
- O plano da manhã é a largada; o resto do dia é observar abas, recomendar, Caio decide no chat, Hermes manda na aba.
- Um chat só do Hermes centraliza tudo. Caio não responde nas abas.
- Autonomia sem trava dura: Hermes pode escrever em aba trabalhando; só observabilidade (log), calibrada com o tempo. Plano M/L, coisa grande e migration seguem do Caio: o Hermes leva e depois transmite.
- Aprovado: aba travada em diálogo de permissão vira `permission_requested` pro Hermes a partir do `shows_permission_dialog` (saída do PTY). Medir se pega o diálogo do AskUserQuestion.
- Aprovado: memória do dia em `dia-AAAA-MM-DD.md` (plano, decisões, pendência por aba), atualizada a cada decisão e relida após compactar/reiniciar; no fim do dia o Hermes propõe o que vira memória fixa e o Caio aprova.

Ainda aberto: confirmar as 8 classes (seção 7); /pr-review em ronda sem estado entre runs (seção 8), agravado pela D24 (aba fixa reaproveitada repete review).

Fechado depois (2026-11-24): as 8 classes da seção 7 valem como ponto de partida, ajustadas pelo uso. /pr-review ganha registro de PR + último commit revisado; a ronda pula PR sem commit novo (mudança na skill do clones).

## 16. Evento entrando no chat aberto (D: opção a, 2026-11-24)

Leitura de código (agente Opus, nada executado). Único caminho existente: kanban com assinatura `platform=tui`.
1. `hermes kanban create "<título>" --body "<evento>"` sem assignee (dispatcher pula; `kanban_db.py:3173`, `:8456`).
2. `hermes kanban notify-subscribe <id> --platform tui --chat-id <session_key do chat>` ANTES de concluir (cursor no último evento, `kanban_db.py:9615-9645`).
3. `hermes kanban complete <id> --summary "..."` (aceita tarefa ready nunca pega, `kanban_db.py:4836`).
4. Poller de cada sessão viva do serve, a cada 5s (`tui_gateway/server.py:9324`, `:8828`, `:8877-8984`): sessão ociosa roda um turno real no mesmo contexto (`:9040-9055`), stream pro desktop.
Precisa só do desktop (serve) com o chat aberto e vivo; gateway não.
Não servem: webhook (sessão nova; deliver só log/github/mensageria), segundo cliente no /api/ws (rouba o stream), api_server /chat, pending_messages, wake.py, cron, send_message, deep link.
Riscos: texto injetado curto (~200 chars, ponteiro; agente lê o corpo pela tool de kanban); evento com sessão ocupada espera ocioso (não interrompe); Caio digitando no instante pode interromper o turno do evento; compactação troca session_key e a assinatura antiga deixa de casar (resolver via `GET /api/sessions/{id}/latest-descendant` na hora); sessão recolhida segura a notificação.
Inferido, a medir: como a mensagem aparece na tela; corrida com digitação; falta de migração na compactação.

Reconferido na v0.23.4 (2026-11-24): poller em `tui_gateway/session_notifications.py:823-867` (5s). O modelo recebe só título (120) + 1ª linha do --summary (200); o --body não entra. Inscrição tem que nascer antes do complete. Compactação troca o session_key e a inscrição antiga morre calada (bug #110068 upstream); só a tool interna `kanban_create` resolve a chave viva. De fora: resolver a ponta da linhagem no state.db na hora de inscrever. Achar a chave: `hermes sessions list --newer-than 1h` ou `echo $HERMES_SESSION_KEY` no chat. busy_input_mode: queue = mensagem do Caio espera o turno do evento; steer = mistura; interrupt = corta o evento. Evento chegando com turno do Caio rodando sempre espera.

MEDIDO (2026-11-24, 17:34): funciona. O desktop novo roda o chat pelo gateway (platform=local), não pelo tui_gateway. Comando:
`hermes kanban create "<título>" --body "<evento>"` → `hermes kanban notify-subscribe <id> --platform local --chat-id <sessions.id do chat> --chat-type dm --delivery-mode wake` → `hermes kanban complete <id> --summary "<handoff>"`. Log: "kanban notifier: woke agent for <id> on local/<chat>". Turno roda no chat, enfileirado (não interrompe turno em andamento). chat_id é estável na compactação (inferido). --platform tui e --delivery-mode notify não entregam neste chat.
