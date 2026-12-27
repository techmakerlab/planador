# Guia completo do Planador

Os detalhes de cada recurso. Para instalar e começar, veja o [README](../README.md).

Os comandos usam o Python 3.14 (`py -3.14`). Se você instalou o Planador com outra versão, troque o número.

- [Testar no seu PC](#testar-no-seu-pc)
- [A sessão interativa](#a-sessão-interativa)
- [Conversar durante a tarefa](#conversar-durante-a-tarefa)
- [Voz](#voz)
- [Um comando só, sem sessão](#um-comando-só-sem-sessão)
- [O brilho em volta do cursor](#o-brilho-em-volta-do-cursor)
- [Como o texto é escrito](#como-o-texto-é-escrito)
- [Tarefas longas: o que o agente lembra](#tarefas-longas-o-que-o-agente-lembra)
- [Memória entre tarefas](#memória-entre-tarefas)
- [Como parar](#como-parar)
- [O que o safety gate faz](#o-que-o-safety-gate-faz)
- [Privacidade](#privacidade)
- [Usar uma API key](#usar-uma-api-key)
- [Desinstalar sem remover o Python](#desinstalar-sem-remover-o-python)
- [O que foi testado e o que não foi](#o-que-foi-testado-e-o-que-não-foi)
- [O que ainda não tem](#o-que-ainda-não-tem)
- [Desenvolvimento](#desenvolvimento)

## Testar no seu PC

```powershell
planador doctor      # só confere o ambiente, não mexe em nada
planador selftest    # teste completo, de 1 a 2 minutos
```

Não toque no mouse nem no teclado durante o `selftest`. Ele:

1. captura a tela;
2. move o ponteiro para 4 pontos e confere se chegou no pixel certo;
3. confere que não confunde o próprio input com o seu;
4. abre uma página de teste local (`127.0.0.1`) e roda uma tarefa inteira **sem o Claude**;
5. chama o Claude Code três vezes: um texto, uma figura gerada e uma tarefa pequena na página de teste. Essa última
   envia screenshots da sua tela, como no uso normal.

No fim ele grava `planador-selftest.txt` (só texto, sem screenshots). Se algo falhar, abra uma issue com esse conteúdo.
**Leia antes de publicar:** ele mostra caminhos do seu PC, que costumam ter o seu nome de usuário, e pode mostrar títulos
de janelas do navegador e nomes de itens da tela.

Variações: `--no-claude` não gasta nada do plano; `--no-browser` pula a página de teste;
`--page app|default|tk|manual` força um jeito de abrir a página.

## A sessão interativa

```powershell
planador --live
```

Abre uma sessão no terminal, mostra a lista de comandos e fica esperando tarefas. Sem `--live` ela
começa em dry-run (só mostra o que faria, mas já envia a imagem da tela ao Claude e usa o seu plano); dentro dela, `/live` e `/dry` trocam o modo.

Há três jeitos de dar uma tarefa, e elas rodam uma de cada vez (o que você disser durante uma tarefa vai para ela;
veja "Conversar durante a tarefa"):

- **digitar no terminal** e dar Enter. No modo live ele espera 3 s para você deixar a janela certa na frente;
- **segurar o Ctrl direito e falar** (push-to-talk), em qualquer app. Ao soltar, ele transcreve, mostra
  o que entendeu e começa 1,5 s depois; Esc nesse intervalo cancela;
- **Ctrl+Alt+P**, que abre uma caixinha pedindo a tarefa, em qualquer app.

Comandos da sessão: `/live`, `/dry`, `/confirm risky|always|never`, `/model sonnet|opus|haiku|padrao`,
`/voz on|off`, `/mouse on|off`, `/teclado on|off`, `/memoria on|off`, `/novo`, `/delay 3`, `/parar`, `/continuar`,
`/status`, `/help`, `/sair`.

Se o PowerShell disser que não conhece `planador`, rode uma vez `py -3.14 -m planador addpath`, feche e
abra o terminal. Ele acrescenta a pasta `Scripts` do Python ao PATH do seu usuário e não muda mais nada.

## Conversar durante a tarefa

Na sessão em modo live, você não precisa esperar a tarefa acabar. Fale (segurando a tecla), digite no
terminal ou use o Ctrl+Alt+P: ele lê na hora e ajusta o que está fazendo. A resposta vem por escrito no terminal.

- Várias linhas coladas de uma vez no terminal viram várias mensagens da tarefa em andamento, não várias tarefas.
- Se ele estiver segurando uma tecla ou botão (`hold ctrl`) quando você começa a falar ou escrever, ele solta na hora.
- A espera pela transcrição depois de soltar a tecla é de no máximo 30 s (nenhuma, se o modelo de voz ainda está
  carregando); a mensagem entra quando ficar pronta.
- Dizer ou digitar "para" com uma caixa de confirmação aberta fecha a caixa respondendo Não.
- Uma pergunta é respondida com o trabalho em andamento; uma correção é seguida; uma tarefa diferente substitui a atual.
- Enquanto ele pensa, a resposta em curso é cancelada. Enquanto executa, termina o comando atual e não faz mais nenhum
  dos que tinha planejado.
- Enquanto você fala (tecla apertada até a transcrição ficar pronta) ou a caixinha está aberta, ele segura o próximo
  passo. Isso importa com o Ctrl direito: um clique dele com a tecla apertada viraria Ctrl+clique. Já a digitação no
  terminal só é percebida quando você dá Enter.
- Só a mensagem inteira pedindo para parar ("para", "pare", "para tudo", "pode parar", "cancela", "stop", `/parar`)
  interrompe a tarefa, na hora e sem passar pelo modelo. "Para o vídeo" é uma mensagem como outra qualquer.
- `/status` e `/help` respondem na hora; `/sair` para a tarefa e fecha; os outros comandos ficam para depois dela.
- Ele não digita nem aperta teclas com o terminal do próprio Planador na frente (incluindo outras abas da mesma janela),
  porque leria o que escreveu como se fosse você; `win` e `alt+tab` continuam valendo para sair dele, e ele também não
  dá clique direito ou do meio nem solta um arraste sobre essa janela. A proteção só existe quando o Planador é aberto
  num terminal interativo, e termina se a entrada do terminal for encerrada. No Git Bash (mintty) a proteção do terminal
  pode não funcionar; use o PowerShell ou o Windows Terminal. Depois de uma
  mensagem digitada no meio da tarefa, ele tenta devolver o foco à janela em que estava trabalhando.
- Em dry-run as mensagens esperam na fila como tarefas novas; pedir para parar funciona.

## Voz

A voz usa o Whisper rodando no seu PC (pacote `faster-whisper`); o áudio não sai da máquina. O
microfone só é aberto enquanto a tecla está apertada.

```powershell
py -3.14 -m pip install -e ".[voice]"     # na pasta do projeto, uma vez
planador voicetest                        # grava 4 s, mostra o nível do microfone e a transcrição
```

Na primeira vez que o Planador abre com a voz instalada, o modelo (`small`, uns 500 MB) é baixado do Hugging Face;
`--no-voice` evita. Opções: `--voice-model base|small|medium|large-v3-turbo`,
`--voice-lang pt`, `--voice-device cpu|cuda`, `--voice-key rctrl` (ou `f9`, `capslock`, `ralt`...),
`--no-voice`. Um toque rápido na tecla, ou a tecla usada num atalho como Ctrl+C, não grava nada.

## Um comando só, sem sessão

```powershell
# dry-run (padrão): mostra o que faria no primeiro passo e não executa nada (envia a imagem da tela ao Claude)
planador run "abre o Bloco de Notas e escreve uma lista de compras"

# de verdade: espera 3 s para você deixar a janela certa na frente
planador run --live "abre o Bloco de Notas e escreve uma lista de compras"

# o loop com tela e planner falsos, para ver o formato da saída
planador demo
```

Opções úteis:

| Opção | Para quê |
|---|---|
| `--model sonnet` / `haiku` / `opus` | escolhe o modelo; sem isso vale o padrão do seu Claude Code, que pode ser o mais lento e o que mais consome |
| `--effort low` / `medium` / `high` / `xhigh` / `max` | fixa o esforço de raciocínio em todos os turnos; sem isso é automático (veja "O esforço também é automático") |
| `--image-mode file` | plano B se o selftest disser que o modo `inline` não funcionou |
| `--debug-dir pasta` | salva o screenshot, o contexto e a resposta de cada turno, e os tempos por fase em `timing.jsonl` (fica só no seu PC) |
| `--max-edge 1280` | lado maior do screenshot enviado; maior = mais detalhe e mais consumo |
| `--elements` | usa UI Automation para nomear controles (experimental; `pip install comtypes`) |
| `--takeover-mouse` | o seu mouse (mexer, clicar, rodinha) para a tarefa; desligado por padrão |
| `--takeover-keys` | qualquer tecla sua para a tarefa; desligado por padrão |
| `--confirm risky` / `always` / `never` | quantas vezes ele pergunta antes de agir (veja abaixo) |
| `--type-pause-ms 30` | pausa entre caracteres, quando ele digita em vez de colar |
| `--type-word-pause-ms 120` | pausa depois de espaço ou pontuação, idem |
| `--monitor 2` | qual monitor ele enxerga e usa; 1 é o principal |
| `--api-key` | usa a sua API key em vez do login do Claude Code, com cobrança por uso; desligado por padrão (veja "Usar uma API key") |
| `--no-glow` | sem o brilho em volta do cursor enquanto ele trabalha (veja "O brilho em volta do cursor") |
| `--type-mode paste` / `unicode` / `vk` | `paste` (padrão) cola pela área de transferência; `unicode` digita caractere por caractere; `vk` usa teclas de verdade para letras sem acento, números e espaço |

## O brilho em volta do cursor

No modo live, um brilho laranja acompanha o cursor enquanto uma tarefa está em andamento, inclusive quando
ela espera a sua resposta a uma confirmação ou ouve o que você diz. Ele some quando a tarefa termina e, se você a parar,
na hora. Os cliques passam por ele, e ele não tira o foco de nenhuma janela.

- O Claude não vê o brilho: ele fica fora de cada screenshot. Se o Windows não conseguir tirá-lo da captura, ele some da
  tela durante o screenshot; se nem isso der certo, ou se o Windows demorar a responder, ele é desligado até você reabrir o Planador, e o terminal avisa.
- Gravadores de tela veem o brilho, menos durante os screenshots: a gravação mostra uma falha curta por turno, de uns
  décimos de segundo quando a tela está parada e de até uns 2 segundos quando ela não para de mudar.
- Em dry-run ele não aparece, porque o mouse não é usado. `--no-glow` desliga.

## Como o texto é escrito

No Windows o Planador **cola** o texto: põe na área de transferência, aperta Ctrl+V e, 2 segundos
depois, devolve o texto que estava lá, sem a formatação. Detalhes:

- se o que você tinha copiado não era texto (uma imagem, um arquivo), ele não mexe na área de
  transferência e digita caractere por caractere;
- se você copiar outra coisa nesses 2 segundos, ele não devolve nada por cima;
- o texto colado é marcado para ficar fora do histórico da área de transferência (Win+V).
- o texto vai inteiro, num único Ctrl+V. Só quando não dá para colar ele é digitado, em pedaços de 16 caracteres.

Digitar caractere por caractere (`--type-mode unicode`, 30 ms de pausa e 120 ms depois de espaço ou
pontuação) continua disponível, mas alguns apps tratam mal uma sequência rápida de eventos Unicode;
o Bloco de Notas do Windows 11 perde ou repete letras de vez em quando.
Para ver o que funciona no seu PC, deixe o cursor numa aba **vazia** do app e rode:

```powershell
py -3.14 -m planador typetest
```

Com `--over-selection` ele escreve um texto antes de cada linha, seleciona e digita por cima, que é
o que o agente faz quando substitui um texto.

Ele digita a mesma linha 3 vezes de cada jeito, sem usar o Claude. Os jeitos cujas 3 linhas
saírem idênticas à linha esperada são os confiáveis; use o `--type-pause-ms` ou o `--type-mode`
correspondente.

## Tarefas longas: o que o agente lembra

O Claude não tem memória entre um turno e outro. A cada turno ele recebe o screenshot, as últimas 20 linhas do
histórico e as próprias anotações. Para não se perder numa tarefa longa:

- o que ele digitou e os atalhos que apertou nas linhas que já saíram do histórico voltam resumidos
  (`"Revolve"`, `"Shell"`, `ctrl+n`...), o que mostra por quais etapas ele já passou;
- o prompt manda anotar cada etapa concluída com `note`, numa frase curta, e as anotações aparecem no terminal como `nota: ...`;
- quando ele manda exatamente os mesmos comandos em três turnos, recebe um aviso para tentar outro caminho;
- o prompt diz para não usar `wait` depois de cliques comuns: a espera pela tela já é feita antes de cada screenshot.

No fim de cada tarefa o terminal mostra quantos turnos e quanto tempo levou, e a média por turno de cada fase (tela, modelo, comandos etc.).

**O número de turnos é controlado por ele.** Um turno não avança quando a tela fica igual depois de
agir, quando não faz nada (só anota), ou quando uma linha é recusada, negada pelo safety gate ou falha. "A tela" aqui
é o monitor que ele vê, sem a barra de tarefas e sem o que aparece do terminal do Planador (o relógio e o que o próprio
Planador escreve não contam); se o terminal cobre quase tudo, não dá para julgar e o turno não entra na conta. Com 4 turnos seguidos assim ele é avisado para
tentar outro caminho; com 8, a tarefa para como `stuck` e diz o motivo. Repetir um comando com a tela mudando (clicar
"Próximo" 20 vezes) é trabalho normal. Seu "não" numa confirmação, uma mensagem sua e um turno só de espera não contam,
e qualquer avanço ou mensagem nova zera a conta. A cada 30 turnos ele é lembrado de conferir se está mesmo avançando.
`--max-turns` (padrão 200) é só um teto de segurança; turnos consomem o seu plano.

**O esforço também é automático.** A maior parte do tempo de um turno é o modelo pensando, então ele
trabalha com esforço baixo (`low`) e volta ao padrão do seu Claude Code quando o turno anterior não avançou, quando mandou
os mesmos comandos pela terceira vez, na conferência a cada 30 turnos e ao continuar uma tarefa que parou como `stuck`. Assim que a tarefa anda, volta ao baixo. Com `--effort`
o nível que você escolher vale para todos os turnos. O esforço pedido em cada turno fica no `timing.jsonl` do `--debug-dir`; um modelo sem níveis de esforço pode ignorá-lo.

Se a tarefa parar antes de terminar (sem avançar, teto de turnos, Esc, erro do planner), o comando
`/continuar` retoma de onde parou, com o histórico e as anotações; `/continuar 20` limita a 20 turnos a mais.
Vale só para a última tarefa da sessão, e some se você fechar o Planador.

## Memória entre tarefas

Dentro de uma sessão, o Planador lembra das tarefas anteriores. A cada tarefa nova o modelo recebe um
resumo curto das últimas 8: o que você pediu, o que ele respondeu, como terminou e as anotações dele. Assim "mais uma
partida" ou "faz igual ao anterior" fazem sentido.

- A memória fica só na memória do programa: some quando você fecha o Planador, e nada é gravado em disco.
- `/novo` apaga e começa do zero. `/memoria` mostra o que ele recebe; `/memoria off` desliga.
- `--no-memory` abre a sessão com a memória desligada.
- Ele não guarda os screenshots nem os comandos das tarefas anteriores, só o resumo. O que vale é sempre a tela de agora.

## Como parar

- Na sessão, **dizer ou digitar "para"** (ou `/parar`), sozinho na mensagem.
- **Esc duas vezes em 1 segundo** para tudo e solta teclas e botões que ele estiver segurando. Com uma pergunta aberta, ela
  é respondida com Não. Na contagem antes de uma tarefa, um Esc só já cancela. Com uma janela de administrador em foco, o
  Windows pode esconder o Esc do Planador.
- **O seu mouse e o seu teclado não interrompem.** Se quiser que interrompam enquanto ele executa
  comandos: `--takeover-mouse` (mexer, clicar, rodinha) e `--takeover-keys` (qualquer tecla) ao abrir, ou
  `/mouse on` e `/teclado on` dentro da sessão.
- `Ctrl+C` no terminal.

## O que o safety gate faz

Toda linha do planner passa por ele antes de virar input:

- **Nega** formas conhecidas de texto de shell perigoso (`rm -rf`, `del /s`, `format c:`, `iex (irm ...)`, `curl | sh`...), mesmo
  digitado em pedaços e enviado com Enter. As regras são as do Freefall, copiadas sem alteração,
  e não cobrem tudo.
- **Nega** digitar em campo de senha (com `--elements`, que é quando ele sabe que é um campo de senha).
- **Pede confirmação** (caixa Sim/Não, "Não" é o padrão) para: `Alt+F4`, `Ctrl+W`, `Ctrl+Q`,
  `Shift+Delete`, `Ctrl+Enter`, `Alt+S`, `Win+R`, `Win+L`; texto com quebra de linha fora de um editor
  conhecido; Enter depois de uma frase digitada (25 caracteres ou mais, com espaço); clique em controle chamado "Enviar", "Excluir",
  "Pagar", "Send", "Delete"... (com `--elements`).
- O planner escreve `confirm "..."` antes de um passo que não tem volta, que chega a outras pessoas
  ou que custa dinheiro (enviar, publicar, comprar, pagar, fazer login, apagar arquivos); isso vira uma
  pergunta para você. Trabalho comum que dá para desfazer, como editar ou apagar texto num documento,
  não pergunta.

### Quantas perguntas: `--confirm`

| Nível | O que pergunta |
|---|---|
| `risky` (padrão) | o que está na lista acima |
| `always` | além disso, o planner avisa antes de qualquer passo que apaga ou envia algo, mesmo texto num editor |
| `never` | nada. Atalhos de fechar, enviar e apagar passam direto e só aparecem no terminal como `! sem perguntar`. As regras de **negar** (shell perigoso e, com `--elements`, campo de senha) continuam valendo |

Com `never`, a única proteção contra um clique errado em "Enviar" ou "Excluir" é o julgamento do
modelo. Use para tarefas em que um erro não custa nada.

**Limite importante:** sem `--elements` o gate não sabe o que há embaixo de um clique por coordenada.
Nesse caso a proteção contra "clicou em Enviar" depende do `confirm` do próprio planner. Use `--live`
com atenção, de preferência em tarefas que você pode desfazer.

Outros limites do Windows: ele não consegue agir em janelas que rodam como administrador (o Windows
bloqueia o input) nem na tela do UAC.

## Privacidade

- A cada turno, um screenshot do **monitor escolhido** (o principal, por padrão) vai para a Anthropic pelo seu Claude Code,
  junto com a tarefa, as suas mensagens, o histórico de comandos, as anotações dele e o resumo das últimas 8 tarefas. Vai
  também o título da janela em foco quando ela está em outro monitor e, com `--elements`, os nomes dos controles da tela.
- O Planador não envia esses dados a mais ninguém. Se o seu Claude Code estiver configurado para outro provedor (Bedrock,
  Vertex, um gateway), eles vão para lá.
- O Claude Code é chamado sem servidores MCP, numa pasta vazia e sem ferramentas (com `--image-mode file`, só a de ler o
  arquivo do screenshot); se ele iniciar com
  alguma ferramenta ligada, o Planador descarta a resposta.
- Por padrão, `ANTHROPIC_API_KEY` e `ANTHROPIC_AUTH_TOKEN` não são repassadas ao Claude Code, para a chamada usar
  a conta em que o Claude Code está logado e não uma API key que esteja no terminal. Para usar a chave, veja
  [Usar uma API key](#usar-uma-api-key).
- O uso conta nos limites do seu plano. Cada turno é uma chamada com uma imagem, então tarefas longas
  consomem rápido. No modo `inline`, ele desliga o cache de prompt do Claude Code, que era gravado a cada
  turno e nunca lido. A regra de como a Anthropic cobra o `claude -p` pode mudar; vale conferir o
  [artigo de suporte](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan).

## Usar uma API key

**Vem desligado, e a maioria das pessoas não precisa.** Normalmente o Planador usa a conta em que o seu Claude Code está
logado e ignora qualquer API key do terminal. Assim, uma chave esquecida no PC não gera uma cobrança surpresa.

Use `--api-key` se você prefere pagar por uso, na sua conta da API da Anthropic, em vez de usar os limites do plano.

> [!WARNING]
> **Com `--api-key`, cada passo é cobrado na sua conta da API**, e uma tarefa longa pode ter dezenas de passos ou mais.
> Antes, [defina um limite de gastos](https://platform.claude.com/docs/en/api/rate-limits#setting-your-own-spend-limit)
> no Claude Console e comece com uma tarefa curta.

1. Crie uma API key no [Claude Console](https://platform.claude.com/).
2. No PowerShell, rode os comandos abaixo. O primeiro pede a chave sem mostrá-la na tela: cole (se o Ctrl+V
   não funcionar, use o botão direito do mouse) e aperte Enter. Ela vale só nessa janela do terminal e some quando você a fecha.

```powershell
$chave = Read-Host "Cole a API key" -AsSecureString
$env:ANTHROPIC_API_KEY = [System.Net.NetworkCredential]::new("", $chave).Password
```

3. Na mesma janela, abra o Planador com a opção:

```powershell
planador --live --api-key
```

Detalhes:

- `--api-key` não recebe a chave: ela só liga o uso da variável. **Nunca escreva a chave no comando do Planador**, num
  arquivo do projeto ou numa issue.
- O Planador só confere se a variável está preenchida e a deixa chegar ao Claude Code. Ele não grava nem mostra a chave.
- Para voltar ao login do Claude Code, abra sem a opção. Não precisa apagar a variável.
- Funciona também com `planador run`, `planador hotkey` e `planador selftest`.
- Se `ANTHROPIC_AUTH_TOKEN` (usada com gateways) também estiver definida, ela é repassada, e o Claude Code
  [dá preferência a ela](https://code.claude.com/docs/en/authentication).
- Os valores do `timing.jsonl` (`--debug-dir`) são estimativas do Claude Code. O gasto real aparece no Claude Console.

## Desinstalar sem remover o Python

O passo a passo completo está no [README](../README.md#desinstalar). Se você usa o Python 3.14 para outras coisas, este
comando tira o Planador e os pacotes que ele e a voz instalaram:

```powershell
py -3.14 -m pip uninstall -y planador faster-whisper sounddevice numpy pillow anyio av cffi click colorama ctranslate2 filelock flatbuffers fsspec h11 hf-xet httpcore2 httpx2 huggingface-hub idna onnxruntime packaging protobuf pycparser pyyaml tokenizers tqdm truststore typing-extensions
```

**Antes, confira se nenhum outro programa seu nesse Python usa algum deles.** `numpy`, `pillow`, `packaging` e `pyyaml`,
por exemplo, são muito comuns. Na dúvida, tire da lista os que você reconhece. A lista pode mudar com versões novas dos
pacotes; `py -3.14 -m pip list` mostra o que sobrou.

## O que foi testado e o que não foi

| Parte | Situação |
|---|---|
| Parser, teclas, safety gate, executor, loop, voz, conversa, brilho | testes automáticos (pytest) |
| Regras de bloqueio do Freefall | testadas contra 2.745 casos do próprio Freefall |
| Captura, ponteiro, cliques e digitação | verificados no Windows 11 |
| Tarefas reais com o Claude | Bloco de Notas, desenho e Fusion, no Windows 11; a mais longa teve 102 turnos seguidos |
| Conversa, correção e parada no meio da tarefa | verificadas no Windows 11 |
| Brilho em volta do cursor | janela verificada no Windows 11 com escala de 100%; **falta** testar com gravadores de tela e em outras escalas |
| Parada automática por falta de avanço (`stuck`), memória entre tarefas, caixinha do atalho durante a tarefa, proteção do terminal do Planador e trazer janela de outro monitor | só em testes automáticos |
| `--elements` (UI Automation) e `--type-mode vk` | experimentais, sem uso real |
| `--api-key` | só em testes automáticos, sem uma chave real |
| Windows 10 | não testado |

## O que ainda não tem

- Resposta falada (hoje ele só escreve no terminal).
- Janela própria: por escolha, a interface é o terminal.
- Mais de um monitor: o agente enxerga um só, o principal por padrão (`--monitor 2` escolhe outro). Quando a janela em
  foco está num monitor que ele não vê, ele é avisado e orientado a trazê-la com Win+Shift+seta.
- Ações por UI Automation (hoje `click #N` vira um clique no centro do elemento).

## Desenvolvimento

```
pip install -e .[test]
pytest                 # tudo; os testes e2e precisam de Linux com Xvfb e do Chromium do Playwright
pytest -m "not e2e"    # só os que rodam em qualquer sistema
```

```
src/planador/
  commands.py  keys.py       gramática das linhas e parser incremental
  safety.py                  safety gate          vendor/freefall_deny.py  regras de deny do Freefall
  executor.py                comando -> eventos de input
  conversation.py            mensagens durante a tarefa e o terminal do Planador
  loop.py                    o loop do agente     prompt.py  instruções e contexto do planner
  planner/claude_code.py     roda o `claude -p` travado
  planner/scripted.py        planners sem modelo (roteiro fixo e "acha pela cor")
  backends/windows.py        Windows: captura, SendInput, hooks, hotkey   win_uia.py  UI Automation
  backends/win_glow.py       o brilho em volta do cursor
  backends/x11.py            Linux/X11 (para os testes)   fake.py  backend que não toca em nada
  fixture/                   a página de teste local
  session.py                 a sessão interativa      voice.py  push-to-talk e Whisper
  selftest.py  typetest.py  winpath.py  cli.py  ui.py
```
