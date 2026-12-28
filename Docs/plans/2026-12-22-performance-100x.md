# ClaudeManager 100x: o que chegou lá, o que não chega e por quê

Pedido (Caio, 2026-12-22): melhorar a performance em SDK e TUI em 100x, ou provar que não dá mais.
Medido de 2026-12-22 a 2026-12-28 nesta máquina, sempre `before` = d0fea14 contra `after`, nos mesmos
segundos, com cópia isolada dos dados, 14 abas restauradas e CLIs falsos (sem cota).

**Resposta:** nenhum total de ponta a ponta chega a 100x. Em repouso, o Python do app chega (133x a 396x), e o
total para em 56x a 76x porque o que sobra é o próprio WebView2. Nos outros caminhos o teto físico fica abaixo de 100x, exceto
no eco sob carga (teto 120x, alcançado 48x), onde o que resta é menos de 1 ms.

## 1. Resultado

CPU em ms por segundo (10 = 1% de um núcleo). "Teto" = antes ÷ piso medido sem código nosso.

| Caminho | Antes | Depois | Ganho | Piso | Teto | Prova |
|---|---|---|---|---|---|---|
| TUI ocioso, Python do app | 58,2 | 0,147 | **396x** (133x em 22/12) | 0 | - | §2.1 |
| TUI ocioso, total com navegador | 84,1 (147 em 22/12) | 1,50 (1,94) | **56x** (76x) | 2,0 a 4,5 | ~40x a 70x | §2.1 |
| SDK ocioso, total | 98,8 (106 em 22/12) | 8,3 (4,2) | **12x a 25x** | 4,3 | ~25x | §2.1 |
| 13 abas TUI ocultas trabalhando | 232 | 6,9 | **34x** | ~3 a 4,5 | ~50x a 75x | §2.2 |
| 13 abas SDK ocultas com streaming | 686 | 48 | **14x** | o parse do SDK | - | §2.3 |
| Aba SDK ativa com streaming | 492 | 69,8 | **7x** | 67,6 | 7,3x | §2.4 |
| Spinner do TUI visível | - | 91 a 112 | - | 46,8 a 77,5 | mais 1,5x a 2,4x | §2.4 |
| Tecla até o eco, p50, máquina a 99% | 69,5 ms | 1,44 ms | **48x** | 0,58 ms | 120x | §2.5 |
| Tecla até o eco, p50, máquina livre | 31,1 ms | 1,46 ms | **21x** | 0,66 ms | 47x | §2.5 |
| Tecla até o eco, pior caso (rajada) | 868 ms | 7,2 ms | **121x** | - | - | §2.5 |
| Trocar de aba, p50 pintado | 23,2 ms | 10,0 ms | 2,3x | 1 quadro do monitor | - | §2.6 |
| Boot até todas as abas, máquina livre (TUI / SDK) | 3,18 / 3,61 s | 2,19 / 2,70 s | 1,3x a 1,5x | 1,63 s | 1,95x | §2.7 |
| Boot até todas as abas, máquina a 100% (TUI / SDK, mínimo de 4) | 27,5 / 17,4 s | 5,9 / 6,2 s | 4,7x / 2,8x | - | - | §2.7 |
| Primeiro prompt SDK, espera pelo CLI | 2,4 a 2,7 s (21 s a frio) | ~0 se já deu tempo digitando | - | - | - | §2.8 |
| Histórico ao restaurar, transcript de 100 MB | 2946 ms | 28,6 ms | **103x** | - | - | - |
| Despejo de 8 MB no terminal | igual | igual | 1x | ConPTY | 1x | §2.9 |

Por chamada (ms de CPU): `get_terminals` 14,3 → 1,9; aprovações pendentes 25,6 → 3,3; estado de controle 13,7 → 1,4;
`list_work_items` 10,0 → 1,8; tick do Hermes 39 → 10. O ganho grande não está aí: eram ~4 chamadas por segundo
para ouvir "nada mudou", e agora só rodam quando algo muda.

## 2. Por que não dá mais

Regra usada: mede-se o mesmo trabalho sem nenhum código nosso. O que sobra acima desse piso é o máximo que falta ganhar.

### 2.1 Ocioso
Uma janela WebView2 **vazia** (página em branco, sem servidor, sem abas) gasta de 2,0 a 4,5 ms/s. O app TUI inteiro gasta 1,5 a 3,1:
está dentro do ruído do piso (as janelas de 15 s sem ação ficam em 0,2 a 0,3). Para dar 100x sobre 84 seria preciso 0,84, abaixo
do que a janela vazia custa em média. No SDK sobra 1,4 de Python (tick do Hermes que espaça até 300 s, thread da GUI) e a GPU, que
varia com a janela sendo recomposta pelo Windows: em trace de 90 s, o único que pinta por conta nossa é o contador de cache, um quadro a cada 15 s.
A GPU explica a diferença entre 4,2 (dia 22) e 8,3 (dia 28); não achei causa nossa para as rajadas dela.

### 2.2 Abas ocultas trabalhando
Cada aba oculta é lida no máximo a cada 5 s (1 s se a saída decide o status). Python 112 → 2,1. O resto é o navegador ocioso (§2.1).
Ler menos vezes só atrasaria o status da aba.

### 2.3 SDK oculto
Por delta, nosso código caiu de 6,76 para 1,17 µs. O próprio SDK gasta 208 a 250 µs para ler o pipe e decodificar o JSON do CLI:
**99,4% do custo que resta não é nosso**. Zerar a nossa parte daria mais 0,6%.

### 2.4 Tela com texto mudando
O piso é o navegador trocar um texto na tela a 12,5 quadros/s: 67,6 ms/s em DOM. A aba SDK está em 69,8. No TUI, o xterm em DOM custa
91 a 112; trocar por canvas (46,8) ou WebGL (58,3) daria no máximo 2,4x, não 100x. Só desenhar menos quadros passaria disso, e isso é o spinner travar.

### 2.5 Eco da tecla
O pseudoconsole do Windows sozinho (escreve, o programa ecoa, lê) leva 0,58 a 0,66 ms. Com a máquina livre, 100x sobre 31 ms pediria 0,31 ms: abaixo
do piso. Sob carga o teto é 120x, e faltam 0,86 ms (websocket e duas trocas de thread). Um quadro a 60 Hz dura 16,7 ms: esse resto não aparece na tela.

### 2.6 Trocar de aba
Uma troca nunca aparece antes do próximo quadro do monitor. 100x sobre 23 ms seria 0,23 ms, e um quadro dura 16,7 ms a 60 Hz (6,9 ms a 144 Hz).

### 2.7 Boot
1,63 s é a janela vazia do WebView2 carregar. Mesmo com o nosso código em zero, 3,18 ÷ 1,63 = 1,95x.

### 2.8 Primeiro prompt
O `claude` instalado leva 2,4 a 2,7 s para conectar e o import do SDK ~2 s. Não ficou mais rápido: passou a acontecer enquanto você digita. Quem cola
e dá Enter na hora ainda espera.

### 2.9 Despejo
Nosso leitor empata com o ConPTY cru dentro do ruído (64 MB: 0,67 contra 0,68 s). O gargalo é o ConPTY.
Na repetição de 28/12, com a máquina a 100%, o teste não distinguiu nada: as rodadas do mesmo código foram de 0,50 a 18,84 s.

## 3. O que mudou

- **Polling virou evento** (`terminal/push.py`, `web/js/push.js`): um websocket a mais avisa quando algo mudou (abas, tarefas, fechados, decisões), e um
  observador de diretório cobre o que os hooks escrevem. Só leitura, por lista fechada; aprovação e botão de emergência continuam só na ponte do pywebview.
  Sem o socket, a página volta sozinha ao polling de antes.
- **Leitura do PTY sem espera ativa** (`terminal/conpty.py`): usa a `conpty.dll` do próprio pywinpty por ctypes. `config.json` → `"pty_backend": "winpty"` volta ao leitor antigo.
- **Ritmo por aba**: visível e focada, na hora; visível sem foco, 0,2 s; oculta, 5 s.
- **Prioridade** (`terminal/priority.py`): app, console e CLI da aba na tela sobem uma classe. É o que segura o eco com a máquina a 100%. `"priority_boost": false` desliga.
- **SDK**: deltas juntados a 80 ms, processo sobe ao começar a digitar, histórico lido do fim do arquivo (`terminal/transcript.py`).
- **Página**: redesenha só o que mudou (`web/js/pieces.js`), xterm criado quando a aba aparece, um timer só.
- **Caches por assinatura de arquivo** para estado, tarefas, decisões e config.

Desenho completo, contratos, constantes, como desligar e diagnóstico: [`../performance.md`](../performance.md).

### Tentado e descartado
- **Ritmo de leitura por estimativa de vazão:** um programa despejando texto numa aba oculta chegou a levar 17 s. Trocado por descansos que dobram e encurtam quando o pipe enche (8 MB em 0,3 s).
- **Isolamento por CSS** (variantes de `contain` e camadas) no spinner do TUI: tudo dentro do ruído.
- **Canvas ou WebGL no xterm:** no máximo 2,4x no melhor caso; não foi adotado.
- **Ficar nas threads do pywinpty:** três trocas de thread por quadro, ~0,45 ms de CPU; por isso o `conpty.py`.

## 4. Revisão e testes

Duas revisões independentes do diff acharam 10 problemas, todos corrigidos antes do merge:

| # | Problema | Conserto | Verificado com |
|---|---|---|---|
| 1 | Aba SDK presa para sempre se o processo adiantado fosse solto sem prompt (`--resume` sem transcript) | `_resume` só depois do primeiro prompt | teste e CLI real |
| 2 | Restart/suspensão deixava o console antigo vivo se um filho solto sobrevivesse, escrevendo na aba nova | `_retire_reader()` | teste e console real, nos dois backends |
| 3 | Fechar aba durante o restore quebrava o app e parava de salvar | filtra as que já saíram | teste |
| 4 | Ordem das abas embaralhada ao fechar a janela | ordena pelo arquivo | teste |
| 5 | Leitura de `work_items.json` no meio da gravação deixava a sidebar vazia | não envia e tenta em 0,5 s | teste |
| 6 | Duas threads leitoras no mesmo PTY, em corrida | `start()` dentro do lock | leitura do código |
| 7 | Estado do publisher do Hermes até 60 s atrasado | comparado a cada 10 s | leitura do código |
| 8 | Observador do disco caído sem aviso, UI até 60 s atrasada | log e comparação a cada 10 s | leitura do código |
| 9 | Aba fechada continuava referenciada pelo controle de prioridade | varredura solta | teste |
| 10 | Aba acordada podia ficar com o tamanho antigo (já existia em parte) | reenvia o tamanho | leitura do código |

Suíte: 57 arquivos, 0 falhas. Novos: `conpty_check`, `pty_output_check`, `priority_check`, `quiet_server_check`, `transcript_check`, `ws_push_check` (py),
`app-sync`, `pieces`, `push-client`, `sdk-live-text` (js).

**Não testado:** uso real no dia a dia. Todas as medições de app usaram CLIs falsos em janela fora da tela.

## 5. Refazer as medições

Scripts em `Docs/plans/2026-12-22-performance-100x/`. Eles exigem `perf-100x` no caminho do código e do `LOCALAPPDATA`, para nunca rodar sobre os dados reais:
worktree em `...perf-100x...`, cópia dos dados em `lad/ClaudeManager` (sem `secrets*`), `sessions.seed.json` e `config.seed.json` ao lado.
`idle3.py <s> nome=<codigo>[^sdk][@modos]`, `lat.py`, `flood.py`, `boot.py`, `floor_webview.py`, `floor_spin.py`.
