# Performance: como o app funciona por dentro

Referência técnica do que entrou com o trabalho de performance de 2026-12-28 (TUI e SDK). Os números, os pisos e a prova de
que não dá 100x estão em [`plans/2026-12-22-performance-100x.md`](plans/2026-12-22-performance-100x.md); aqui está o desenho,
os contratos, as constantes, como desligar cada parte e como diagnosticar.

## 1. Ideia

Antes, o app perguntava: a página chamava a ponte ~4 vezes por segundo, o websocket olhava cada PTY a cada 10 a 50 ms, e servidores
HTTP acordavam duas vezes por segundo. Agora quem muda alguma coisa avisa, e em repouso as threads ficam bloqueadas no kernel.

```
hook (outro processo) grava state/<tab>.json ─► DirWatcher ─┐
PtyManager muda (abriu, morreu, suspendeu, hello do mod) ───┼─► PushHub.notify(tópico)
work_items / recent_closed / agent-decisions no disco ──────┘        │
                                                                     ▼
                            WebSocketServer._push_changes: junta 5 ms, compara a assinatura, lê e envia
                                                                     ▼
                                              PushClient ─► App ─► PieceList (só o pedaço que mudou)

programa ─► ConPTY ─► thread leitora da aba (bloqueada em ReadFile) ─► OutputLoop ─► websocket da aba ─► xterm.js
```

## 2. Socket de push

`terminal/push.py`, `terminal/ws_server.py` (`_push*`), `web/js/push.js`.

- **Conexão:** mesmo servidor websocket das abas, no caminho `/_push`. `Bridge.get_boot()` já devolve `{port, id, capability}`; nas
  reconexões a página pede `Bridge.get_push_channel()`. A capability é de uso único, vale 60 s e só abre esse caminho. Reconexão em 0,5 / 1 / 2 / 5 / 10 s.
- **Servidor → página:** `{"t": tópico, "data": ...}`. Ao conectar, manda todos uma vez; depois, só o que mudou de conteúdo.

| Tópico | Conteúdo | Quem dispara |
|---|---|---|
| `terminals` | `get_terminals()` | `state/*.json`, `PtyManager.on_change` |
| `work_items` | `list_work_items()` | `work_items.json` |
| `closed_tabs` | `list_closed_tabs()` | `recent_closed.json` |
| `decisions` | `{pending, control, publisher, version}` | `agent-decisions/events-*.jsonl`, estado do publisher |

- `events` é um quinto tópico, interno: acorda o publisher do Hermes quando `events/events-*.jsonl` cresce. Não vai para a página.
- **Página → servidor:** `{"type":"read","id","name"}` (resposta `{"id","ok","data"|"error"}`) e `{"type":"log","records"}` (diagnóstico do `UiLog`).
- **Segurança:** `read` só aceita `PUSH_READS` (`get_terminals`, `list_work_items`, `list_closed_tabs`, `get_groups`, `get_terminal_type`). O tópico
  `decisions` diz **quantas** aprovações existem, nunca quais: a lista carrega capability de operador e só sai pela ponte do pywebview. Escrita também.
- **Redes de segurança:** socket caído, a página volta a perguntar a cada 2 s (abas, aprovações) e 5 s (tarefas, fechados). A cada 10 s o servidor confere
  aba morta em silêncio, mod sem hello e estado do publisher; a cada 60 s compara todos os tópicos (a cada 10 s se o observador do disco cair).
- **Leitura no meio de uma gravação:** se `work_items.json` não puder ser lido, a lista vazia não é enviada; tenta de novo em 0,5 s.

## 3. Saída do terminal

`terminal/conpty.py`, `terminal/pty_manager.py`, `terminal/ws_server.py`.

- **`conpty.PTY`** tem a interface do `winpty.PTY` e chama a `conpty.dll` que o pywinpty já traz (mesmo OpenConsole). O pywinpty lê cada console com duas
  threads e entrega a uma terceira; aqui há uma só. Se não iniciar, cai sozinho no `winpty.PTY` e grava `pty.conpty.failed`.
- **Leitura por evento:** `add_output_listener` liga a thread leitora; `read()` só esvazia o que ela juntou. Acima de 8 MB sem ninguém ler, ela para, e o programa espera.
- **`OutputLoop`:** acorda o asyncio com `PostQueuedCompletionStatus` em vez do par de sockets padrão. Usa atributo privado do asyncio e volta ao padrão se ele sumir.
- **Ritmo:** a página manda `{"type":"view","visible","every"}` no websocket da aba (limitado de 0 a 10 s).

| Aba | `every` |
|---|---|
| visível, janela com foco | 0 (na hora) |
| visível, janela sem foco | 0,2 s |
| oculta | 5 s |
| oculta, com status deduzido da saída (sem mod nem hooks) | 1 s |

  Entre duas leituras a saída espera no pipe de 1 MB. O descanso começa em 0,25 s e dobra até o ritmo; se passou mais de 256 KB, cai para 0,02 s, senão
  o programa travaria esperando. Nos 20 s depois de abrir, a aba é sempre lida na hora (o programa pergunta coisas ao terminal). Voltar para a aba traz tudo imediatamente.
- **Trocar ou soltar o processo exige `_retire_reader()`.** A thread segura a referência do PTY; sem isso, um filho solto (servidor aberto em segundo plano) sobrevive ao
  restart e escreve na aba nova.

## 4. Prioridade de CPU

`terminal/priority.py`. O app, os processos do WebView2, os consoles e o CLI da aba **na tela** sobem para ABOVE_NORMAL. Ao sair da tela o CLI volta. Filhos do CLI
(MCP, build, teste) ficam em NORMAL. Só mexe em quem está em NORMAL: classe escolhida no Gerenciador de Tarefas é respeitada.

## 5. Instância SDK

- **Processo adiantado:** o primeiro caractere no composer manda `sdk.warm`, e o CLI conecta enquanto se digita. Não gasta token. Sem prompt, é solto após 10 min.
  `_resume` só vira True depois do primeiro prompt enviado: antes disso não existe transcript, e `--resume` falharia.
- **`preload_sdk`** importa o Agent SDK em segundo plano no boot (~2 s).
- **Streaming:** deltas juntados na fila e entregues a cada 80 ms; texto e rolagem saem no mesmo quadro.
- **Histórico:** `terminal/transcript.py` lê o JSONL de trás para frente (blocos a partir de 512 KB) e devolve o mesmo que `get_session_messages(...)[-limite:]`.

## 6. Página

- **`web/js/pieces.js` (`PieceList`):** barra de abas e sidebar continuam montadas como string, mas só o pedaço diferente vai para o DOM. Texto que muda só com o relógio leva
  `data-live` e é trocado no lugar.
- **Um timer só (`App._tick`, 15 s):** rótulos de tempo, renovar aprovações (45 s, só com card na tela), suspensão (30 s), `poll_wake` (121 s), salvar sessões.
- **xterm criado na primeira vez que a aba aparece**, não no restore.
- **Cursores:** o piscar do xterm é por `CursorBlink`, sem animação CSS infinita; o do composer para após 10 s sem uso.

## 7. Boot e encerramento

- `get_boot()` traz tudo que a primeira tela precisa em uma chamada; `open_terminals()` abre a aba da tela primeiro e o resto em até 6 threads.
- Gateway, publisher e task tools sobem ao lado da janela; a primeira aba espera por eles até 10 s (`Bridge.services_ready`).
- Limpezas e o aquecimento do Teams rodam 15 s depois. O .NET do pywebview carrega em paralelo; `httpx` só na primeira chamada ao Jira.
- WebView2 sobe com `--disable-component-update --disable-background-networking`.
- `terminal/quiet_server.py`: servidores HTTP sem o despertar de 0,5 s; o `shutdown()` abre uma conexão para acordá-los.
- **Nada é salvo durante o restore**, e `sessions.json` só é regravado se mudou. Ao fechar, a ordem das abas é a do arquivo, não a de abertura.

## 8. Caches

Valem pela assinatura `(inode, mtime_ns, tamanho)` de `terminal/files.py`. Quem grava troca o arquivo inteiro, então versão nova é arquivo novo.
**Regra: ler a assinatura antes do conteúdo.** Se gravarem no meio, a próxima leitura percebe.

| Dado | Observação |
|---|---|
| estado das abas (`hook_state`) | |
| `work_items.json` | cada leitor recebe cópia própria; leitura que falhou não entra no cache |
| diário de decisões | só para leitura; toda escrita e `verify_audit_chain()` releem e verificam a cadeia |
| `config.json` | guarda o texto, cada chamada tem seu dict |
| eventos do Hermes | sem evento novo, não varre; confere a cada 300 s |

O `terminal-io.log` agora grava em lote a cada 2 s: numa queda brusca, os últimos 2 s podem faltar.

## 9. Desligar

`config.json`, com restart completo:

| Chave | Efeito |
|---|---|
| `"pty_backend": "winpty"` | volta ao leitor do pywinpty |
| `"priority_boost": false` | não mexe em prioridade |

Desfazer tudo: `git revert` do commit de squash e restart. Nenhum formato de arquivo em disco mudou.

## 10. Diagnóstico

| Sintoma | Onde olhar |
|---|---|
| Status ou tarefa atrasa até 60 s | `push.watch.failed` no `ui-*.jsonl`: o observador do disco não subiu |
| Página voltou a consultar a cada 2 s | socket `_push` caiu; ver `[push]` e `[ws]` no console |
| Terminal não abre ou sai lixo | `pty.conpty.failed`; testar com `"pty_backend": "winpty"` |
| Aba oculta parece atrasada | esperado: até 5 s; deve vir inteira ao clicar |
| Aba SDK não conecta | `sdk.warm.failed`, `sdk.turn.failed`, `sdk.stderr` |
| Eco lento com a máquina cheia | conferir se o app está em "Acima do normal" no Gerenciador de Tarefas |

## 11. Testes

| Arquivo | O que prende |
|---|---|
| `conpty_check.py` | console real: texto, tamanho, ambiente, código de saída, cancelar, fechar |
| `pty_output_check.py` | saída por evento, ritmo, despejo sem travar, limite de 8 MB, processo trocado |
| `ws_push_check.py` | quem entra, só o que mudou, lista fechada, gravação em disco chega, leitura pela metade |
| `priority_check.py` | sobe, desce, respeita a escolha do usuário, aba fechada |
| `quiet_server_check.py` | atende, não acorda parado, encerra na hora |
| `transcript_check.py` | igual ao SDK |
| `app-sync.test.js` | restore, salvar, polling de reserva, sons, adoção e fechamento de abas |
| `pieces.test.js`, `push-client.test.js`, `sdk-live-text.test.js` | redesenho parcial, socket da página, texto ao vivo |

## 12. Regras para mexer aqui

1. Nada de timer novo para descobrir mudança: avise por `hub.notify` ou grave no data dir e registre o arquivo em `push._BY_PATH`.
2. Nada que aprove, escreva ou carregue capability entra em `PUSH_READS`.
3. Substituiu ou soltou o PTY: `_retire_reader()`.
4. Animação CSS infinita custa ~60 quadros por segundo com a janela parada.
5. Medir antes e depois nos mesmos segundos (`plans/2026-12-22-performance-100x/idle3.py`): a carga da máquina muda mais que o código.
