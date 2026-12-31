# berth

Filas de build, testes e simuladores no macOS, para várias sessões do Claude Code
dividirem a mesma máquina sem se atrapalhar.

## Instalação

Requer Xcode 16 ou superior. A fórmula compila a partir da `main`, e só funciona depois
que este repositório estiver publicado em `github.com/o-nnerb/berth`.

```bash
brew tap o-nnerb/berth https://github.com/o-nnerb/berth
```

```bash
brew install --HEAD o-nnerb/berth/berth
```

Sem Homebrew:

```bash
swift build -c release
```

## Uso

```bash
berth run -- swift build
```

```bash
berth run --sim "iPhone 17" -- xcodebuild test -scheme App -destination 'id={udid}'
```

| Comando | O que faz |
| --- | --- |
| `berth run [opções] -- <cmd>` | Espera a vez, roda o comando e devolve o código de saída dele |
| `berth status [--json]` | Jobs rodando e esperando |
| `berth sims` | Simuladores e qual job está com cada um |
| `berth limit [<fila> <n>]` | Mostra ou muda o limite de cada fila |
| `berth cancel <id>` | Encerra um job |
| `berth init [--project <dir>]` | Integra um projeto ao Claude Code |

Opções do `run`: `--lane build|test|sim`, `--sim <nome|udid>`, `--label <texto>`,
`--wait-timeout <s>` (sai com código 75) e `--shutdown` (desliga o simulador no fim).

### Filas

| Fila | Limite padrão |
| --- | --- |
| `build` | 1 |
| `test` | 1 |
| `sim` | 2 simuladores alocados ao mesmo tempo, somando todas as filas |

A fila é escolhida pelo comando (`test` se ele contém `test`; senão `build`). A ordem é
de chegada, mas um job parado esperando um simulador não trava os que não precisam dele.

`--sim` reserva o aparelho com exclusividade, dá boot nele, troca `{udid}` nos
argumentos e exporta `BERTH_SIM_UDID`. Um nome só casa com o runtime mais novo.

## Claude Code

Dentro do projeto:

```bash
berth init
```

Isso acrescenta, sem apagar o que já existe:

- um hook `PreToolUse` em `.claude/settings.json`, que recusa `xcodebuild`,
  `swift build`, `swift test` e `simctl boot` fora da fila e explica como enfileirar;
- um bloco em `CLAUDE.md` com as instruções de uso.

O hook é um guia, não uma barreira de segurança: scripts, `make` ou `fastlane` passam
por ele. `BERTH_SKIP=1 <comando>` pula a fila de propósito.

Cuidado ao liberar `Bash(berth run:*)` nas permissões: isso libera **qualquer** comando
colocado depois de `--`.

## Como funciona

Não há daemon. Cada `berth run` cria um ticket em
`~/Library/Application Support/berth` (ou `$BERTH_HOME`) e mantém um `flock` sobre ele.
Se o processo morrer, o kernel solta a trava e a vaga é liberada.

## Desenvolvimento

```bash
swift test
```
