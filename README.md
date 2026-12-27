# Planador

**Um agente que usa o seu PC com Windows como uma pessoa: olha a tela, mexe o mouse e digita.**
Você pede por voz ou por texto, e pode mudar de ideia no meio do caminho.

> *"Abre o Paint e desenha uma casa no campo."*
> *"Põe um sol."*
> *"Agora faz a porta vermelha."*

Quem pensa é o [Claude Code](https://code.claude.com/docs) instalado no seu PC, com a sua própria conta. Como o Planador
trabalha pela tela, ele não precisa de integração com cada programa.

- **Conversa em tempo real:** segure o Ctrl direito e fale, mesmo com uma tarefa em andamento. Ele se ajusta na hora.
- **Vai até o fim:** ele decide sozinho de quantos passos precisa. Se travar, ele percebe e para.
- **Orientado a perguntar antes do que não tem volta:** como enviar, comprar ou apagar.
- **Fácil de parar:** diga *"para"* ou aperte Esc duas vezes.
- **Você vê quando ele está no controle:** um brilho laranja acompanha o cursor.

> [!WARNING]
> **Projeto experimental, que controla o seu mouse e o seu teclado de verdade.** Ele pode errar. Comece com tarefas que
> dá para desfazer e fique por perto. A cada passo, uma imagem da sua tela é enviada à Anthropic: feche antes senhas,
> conversas e documentos privados.

## Instalar

Você precisa de:

- **Windows 11** (deve funcionar no 10, mas não foi testado);
- **Python 3.14**: [baixe o instalador](https://www.python.org/ftp/python/3.14.11/python-3.14.11-amd64.exe) e abra-o.
  **A 3.15 não serve:** a parte de voz ainda não instala nela. Se você já tem a 3.15, instale a 3.14 também; as duas
  funcionam lado a lado;
- **[Claude Code](https://code.claude.com/docs/en/setup)** instalado e com login feito (abra o `claude` e use
  `/login`). O plano grátis do Claude não inclui o Claude Code: é preciso um plano pago ou uma conta do Claude Console.

Depois:

1. Nesta página, clique em **Code → Download ZIP** e extraia o arquivo.
2. Entre na pasta extraída até ver o arquivo `pyproject.toml`. Clique com o botão direito num espaço vazio e escolha
   **Abrir no Terminal**.
3. Rode:

```powershell
py -3.14 -m pip install ".[voice]"
py -3.14 -m planador addpath
```

   O `-3.14` garante a versão certa quando há mais de um Python no PC. Se você já tem a 3.11, a 3.12 ou a 3.13, pode usar o
   número dela no lugar.

4. Feche e abra o PowerShell e confira se está tudo certo:

```powershell
planador doctor
```

O `doctor` confere a tela e se o Claude Code está instalado, mas não testa o login nem a voz.

Não quer usar voz? Troque a primeira linha por `py -3.14 -m pip install .`.

## Usar

**Para só conhecer**, veja a demonstração. A tela é de mentira e o Claude não é chamado:

```powershell
planador demo
```

**Para ver o que ele faria**, sem mexer em nada. A imagem da sua tela já é enviada à Anthropic e conta no seu plano:

```powershell
planador
```

**Para valer:**

```powershell
planador --live
```

Peça uma tarefa de um destes jeitos:

| Como | O que fazer |
|---|---|
| **Voz** | segure o **Ctrl direito**, fale e solte |
| **Terminal** | escreva e aperte Enter |
| **Em qualquer programa** | aperte **Ctrl+Alt+P** e escreva na caixinha |

Com a voz instalada, ele baixa o modelo de transcrição (uns 500 MB) na primeira vez que abre. Quando terminar, aparece
**"voz pronta"**; antes disso, você já pode digitar tarefas. Para testar o microfone, rode
`planador voicetest`. Seu teclado não tem Ctrl direito? Abra com `planador --live --voice-key f9`.

**Para começar, tente:**

- *"Abre o Bloco de Notas e escreve uma lista de 10 frutas."*
- *"Abre o Paint e desenha uma casa."* No meio, diga *"põe um sol"*.
- *"Faz uma tabela com 10 países e as capitais."* No meio, diga *"só países da América do Sul"*.

## Parar

- Diga ou digite **"para"**.
- Aperte **Esc duas vezes** seguidas. Ele para, solta o mouse e o teclado e, se houver uma pergunta aberta, responde Não.
- Na contagem antes de começar, um **Esc** cancela.

Com um programa aberto como administrador na frente, o Windows pode esconder o Esc do Planador. Nesse caso, clique em outra
janela antes ou feche o terminal dele.

## Segurança e privacidade

- **O que sai do seu PC:** a imagem do monitor em uso, o que você pede, os comandos e anotações dele e um resumo das últimas
  tarefas vão para a Anthropic, pelo seu Claude Code. O título da janela em foco também pode ir, mesmo em outro monitor. O
  áudio é transcrito no seu computador e não é enviado.
- **A sua conta:** o Planador nunca lê nem guarda o seu login. Ele só executa o `claude` que você instalou.
- **O que ele bloqueia:** alguns comandos de terminal perigosos conhecidos, como `rm -rf` ou `format c:`. A lista não cobre
  tudo.
- **O que ele pergunta:** o programa pergunta antes de alguns atalhos, como Alt+F4 e Ctrl+Enter. Já nos cliques em Enviar,
  Comprar ou Excluir, quem decide perguntar é o próprio Claude, e ele pode errar. **Não é uma garantia.**
- **Senhas:** não peça para ele digitar senhas.
- **Textos na tela podem enganá-lo:** uma página ou mensagem maliciosa pode conter instruções para o agente. Evite deixá-lo
  em sites em que você não confia.

## Quanto consome

Cada passo é uma chamada ao Claude com uma imagem, e uma tarefa longa pode ter dezenas de passos. Com o login do seu
plano, isso [conta nos limites do plano](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan).
Para gastar menos, use `planador --live --model sonnet`.

Prefere pagar por uso, com uma API key? Existe uma opção, desligada por padrão: veja
[Usar uma API key](docs/guia.md#usar-uma-api-key).

## Problemas comuns

| Problema | Solução |
|---|---|
| O PowerShell não conhece `planador` | rode `py -3.14 -m planador addpath` e abra um terminal novo, ou use `py -3.14 -m planador` no lugar |
| A instalação falhou e o erro cita `onnxruntime` | o Python usado foi o 3.15. Instale o 3.14 pelo link acima e use os comandos com `py -3.14` |
| O `py -3.14` diz que não achou essa versão | rode `py install 3.14`; se não funcionar, use o instalador do link acima e abra um terminal novo |
| O `doctor` não acha o Claude Code | abra um terminal novo e rode `claude --version`; se não funcionar, reinstale o Claude Code |
| O Claude Code não está logado | abra o `claude` e use `/login` |
| Ele não age numa janela | programas abertos como administrador bloqueiam o controle; abra-os normalmente |
| Ele não vê a janela | ele enxerga um monitor só; abra com `planador --live --monitor 2` para escolher outro |

Para um teste completo no seu PC, rode `planador selftest`. Ele mexe no mouse, envia imagens da tela e usa o seu plano; com
`--no-claude`, só mexe no mouse e no teclado. Todas as opções estão no **[guia completo](docs/guia.md)**.

## Desinstalar

`pip uninstall planador` tira só o Planador e deixa os outros pacotes que vieram junto. Para tirar tudo:

1. **Apague os downloads do pip:** `py -3.14 -m pip cache purge`
2. **Remova o Python 3.14**, se você o instalou só para o Planador. Quer manter o Python? Pule para o passo 3 e veja
   [como tirar só os pacotes](docs/guia.md#desinstalar-sem-remover-o-python).
   - Se instalou com `py install`, rode `py uninstall 3.14`. Os pacotes saem junto.
   - Se usou o instalador baixado do site, remova em **Configurações → Aplicativos**. Os pacotes ficam para trás; depois
     de remover o Python, apague a pasta deles:

```powershell
Remove-Item -Recurse -Force "$env:LOCALAPPDATA\Programs\Python\Python314"
```

3. **Apague o modelo de voz**, de uns 500 MB:

```powershell
Remove-Item -Recurse -Force "$env:USERPROFILE\.cache\huggingface\hub\models--Systran--faster-whisper-small"
```

4. **Apague a pasta do Planador** e o ZIP que você baixou.

O `addpath` deixa uma linha no PATH, que é inofensiva. Para tirá-la, busque no Windows por "variáveis de ambiente da sua
conta", abra **Path** e apague a linha do Python 3.14 que termina em `Scripts`.

O Claude Code é um programa separado e continua instalado.

## Contribuir

Encontrou um erro ou teve uma ideia? Abra uma issue. Antes de anexar capturas ou a pasta do `--debug-dir`, veja se não
mostram nada privado. Para mexer no código, veja [Desenvolvimento](docs/guia.md#desenvolvimento).

## Licença e créditos

[MIT](LICENSE): pode usar, modificar e distribuir, mantendo o aviso de copyright.

Inspirado no [Freefall](https://github.com/walidboulanouar/freefall), também MIT, com partes do código dele. Os detalhes
estão em [NOTICE](NOTICE).

Projeto independente, sem vínculo com a Anthropic. Claude e Claude Code são marcas da Anthropic. Use a sua própria conta e
confira as [regras de uso do Claude Code](https://code.claude.com/docs/en/legal-and-compliance).
