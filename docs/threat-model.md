# MAT — Threat Model

## O que é não confiável

| Ativo | Nível de confiança | Justificativa |
|---|---|---|
| **Repositório-alvo** (código-fonte, deps, config) | ❌ Não confiável | Pode conter prompt injection indireta via README, issues, docstrings, conftest.py, hooks, scripts |
| **Saída das ferramentas** (stdout, stderr, arquivos gerados) | ❌ Não confiável | Gerada a partir de código não confiável executado no sandbox |
| **Saída do modelo** (código gerado, edições, testes) | ⚠️ Semi-confiável | Pode ser influenciada por prompt injection do repo-alvo |
| **Config e prompts do MAT** | ✅ Confiável | Controlados pelo operador |
| **Banco SQLite** | ✅ Confiável | Escrito apenas pelo MAT, no filesystem do host |

## Controles de segurança

### 0. Agentes do MAT (D47)
- Os agentes usam o loop próprio com o SDK Anthropic; não há CLI externa nem hooks/MCP do repositório
- Ferramentas: `text_editor` no host (caminho validado contra escape do worktree) e `bash` somente no container
- A chave da API fica no processo do MAT no host e não é repassada ao container

### 1. Isolamento de execução (container Docker)
- `--network none`: sem acesso à internet durante execução
- Rootfs somente leitura (`--read-only`) com `/tmp` gravável
- Limites de CPU, memória e pids (`--cpus`, `--memory`, `--pids-limit`)
- `--user` com uid/gid do host para não criar arquivos como root
- `--cap-drop ALL` e `--security-opt no-new-privileges`: nenhuma capability e nenhuma escalada por setuid/setgid (D69)
- Timeout por comando; ao expirar, o runner envia `docker kill` ao container nomeado
- Verificação somente leitura (D69): baseline, gate e Tester montam o worktree `ro`; a imagem leva os caches e os dados de cobertura para `/tmp` (tmpfs), e o código sob teste não altera testes nem fontes durante a própria verificação
- O `bash` do Programador continua com o worktree gravável; portanto, esses comandos podem alterar qualquer arquivo dele. O `bash` do Corretor monta o worktree `ro` (D70); pytest e Ruff seguem funcionando porque gravam só em `/tmp`
- O `.git` do worktree é mascarado no container, e um `.git` que seja symlink é recusado antes de chamar o Docker
- Saída limitada (D69): stdout e stderr são lidos em streaming, com teto de 2 MiB por stream (cabeça + cauda, marca e `truncated=True`); o excedente é lido e descartado. A saída de ferramenta enviada ao LLM tem teto próprio de 16.000 caracteres, também para erros
- `--log-driver none`: o Docker não grava a saída do container em log no disco do host (D69)
- Testes de integração (`tests/integration/`, Docker real na CI) cobrem: rede bloqueada, rootfs somente leitura, limites de memória e pids, uid não-root, capabilities, no-new-privileges, timeout com remoção do container, máscara do `.git` com o worktree `rw` e com o `ro` (com o `ro`, só o `.git` como arquivo), mount `ro`, escrita recusada no baseline e teto de 2 MiB do stdout
- Só teste unitário, sem Docker: repasse de `ro` no gate e no Tester, recusa do `.git` symlink (simulado), teto de 2 MiB do stderr, teto de 16.000 caracteres ao LLM e a flag `--log-driver none`
- Sem teste: limite de CPU, gid do `--user` e opções do tmpfs (`noexec`, `nosuid`, tamanho); a escrita em `/tmp` só é exercitada indiretamente, pelos dados de cobertura

### 2. Separação host vs container
- **No host**: edição de arquivos (view/str_replace/create/insert) com resolução de path que bloqueia escape do worktree por traversal ou symlink, e match único no str_replace
- O editor recusa ler ou alterar qualquer caminho com componente `.git`, sem diferenciar maiúsculas e com as formas do Windows normalizadas (`.git.`, `.git `, `.git:stream`), porque o Git do host confia nesse arquivo para achar o gitdir (D70). Isso vale também para `.git` de submódulos e repositórios aninhados no alvo
- O editor preserva o fim de linha dos arquivos (CRLF ou LF) e, no Corretor, só tem `view` (D70)
- **No container**: toda execução (bash, pytest, ruff, coverage)
- **Git no host**: hooks desabilitados (`core.hooksPath=/dev/null`), configuração global/sistema ignorada, diff externo/textconv desabilitados, arquivo de atributos global neutralizado e filtros `clean`/`smudge`/`process` sobrescritos como vazios. Os filtros são lidos de toda a config do repositório: local, incluída por `include.path` e `config.worktree` (`git config --includes`, D70)
- Um `.git` arquivo só é aceito quando o gitdir fica fora do worktree, sob um diretório `worktrees/`, e o ponteiro `gitdir` dele aponta de volta para o `.git` deste worktree; senão o gate, o diff e o `mat report` param com erro, em vez de seguir um gitdir trocado pelo agente. Por isso um submódulo ou um repositório com `--separate-git-dir` não é aceito como projeto-alvo (D70)

### 3. Preparação de dependências
- Ainda não implementada no fluxo da CLI
- Os comandos de execução usam `--network none`; a imagem de sandbox e suas dependências precisam ser preparadas externamente pelo operador

### 4. Gate final
- O gate determinístico possui checagens para alterações em testes existentes, `conftest.py`, configurações comuns de teste/cobertura e marcadores/chamadas de skip
- A proteção depende do diff fornecido e ainda não está conectada ao fluxo da CLI
- O runner não restaura um snapshot original de testes/configuração; ele executa sobre o worktree atual. Não considerar esta checagem um gate de release até a integração e o snapshot imutável serem implementados

### 5. Saída controlada
- A política desejada não permite commit, push ou PR pelo MAT; a pessoa responsável executa essas ações manualmente após revisar o worktree
- A CLI atual usa stubs e não cria PR nem publica/deploya mudanças
- A aprovação do pipeline atual é simulada; não representa validação do código

### 6. Interface web local (planejada, D57)
- A API escuta apenas em `127.0.0.1` no host Linux; o acesso da estação é por túnel SSH, nunca por porta exposta
- Toda requisição exige um token local gerado no host; WebSocket usa o mesmo token
- Conteúdo vindo do repositório-alvo (nomes de branch, mensagens, diffs) é exibido como texto, nunca como HTML
- A interface não ganha ações além das da CLI: sem commit, push ou PR

### 7. Workspace por solicitação (D58)
- O MAT cria no repositório-alvo apenas a branch `mat/<run_id>` e um worktree fora dele (`paths.worktrees`); o checkout original não é alterado
- `paths.*` relativos valem a partir da raiz do MAT, não do diretório atual, e um `paths.worktrees` igual ao repo-alvo ou dentro dele é recusado antes de criar a branch (D70)
- Checkout original sujo pausa a run antes de criar qualquer coisa; nada é copiado, movido ou apagado
- `git status` roda com `--no-optional-locks` e com o Git endurecido (sem hooks, fsmonitor, filtros nem config global)

### 8. Modo planning (D59)
- Só o Analista roda com LLM; os demais papéis são `NotWiredAgent` e recusam qualquer chamada, então nenhum agente edita o worktree
- O baseline executa os testes do repositório-alvo, mas só no container do sandbox (D16/D17), nunca no host
- O Analista recebe apenas a lista de arquivos e as métricas do baseline, não o conteúdo dos arquivos
- O plano vem do LLM e é exibido como texto literal (sem markup); aprovar não dispara execução

### 9. Modo implementation (D61)
- Nenhuma edição antes da aprovação humana do plano; a aprovação é um comando explícito (`mat resume`). Toda retomada que liga os agentes reais (aprovar o plano, retomar com orientação, aprovar ou recusar um comando ou uma alteração de teste) exige `--allow-real-execution` (D68/D70)
- O Programador edita só arquivos do worktree (handlers com validação de path, D16) e executa comandos só no container; o MAT não faz commit, push nem PR
- O Corretor só inspeciona (D12/D51): recebe o editor só com `view` (o schema não tem os comandos de escrita e o handler os recusa) e o `bash` com o worktree montado somente leitura (D70)
- O gate determinístico (anti-cheat, Ruff, pytest, cobertura vs baseline) roda no sandbox sobre o próprio worktree, montado somente leitura (D69), não ainda em container novo com testes originais (D19)
- Gate aprovado não conclui a run: Tester e Verificador rodam em seguida (D62), e mesmo com o Verificador aprovando a run pausa em `final_review` para revisão humana do diff; o veredito do Verificador é evidência, não autorização
- Testes existentes alterados só passam com aprovação humana do conteúdo exato (hash da seção do diff, D63); o diff é recalculado do worktree pelo gate, não aceito do Programador. `conftest.py`, configuração de testes e skips continuam bloqueados sem aprovação possível
- Política de comandos (D64): sem aprovação, os agentes só rodam validação conhecida e leitura; outros programas, `python -c`/scripts, variáveis de ambiente, redirecionamento para arquivo, substituição de comando, here-doc e comandos ininterpretáveis pausam a run antes de rodar. Também pausam (D70): programa chamado com caminho, operador que a política não reconhece (`|&`, `;>`, `;;`), `>&` para arquivo, opções que gravam ou executam em programas de leitura (`sort -o`/`--compress-program`, `uniq` com arquivo de saída, `tree -o`/`-R`, `file -C`, `find -fprint0`), inclusive por abreviação de opção longa, e, para qualquer programa, expansão ou agrupamento do shell (`$`, `( )`, `{ }` fora de aspas, expansão dentro de aspas duplas), caractere de controle e operador entre aspas ou escapado. É uma camada de visibilidade e controle, não o isolamento: o container sem rede continua sendo a fronteira. Limitação conhecida: comandos liberados ainda podem ler qualquer arquivo do worktree e `pytest` executa código do repositório (como já ocorria)
- Revisão final (D65): aceitar ou recusar não chama agentes; o diff da revisão é gerado pelo Git endurecido do host sobre o worktree (sem hooks, filtros nem textconv), sem executar código do repositório, e exibido como texto literal
- Remediação (D67): a proposta é texto gerado pelo MAT, sem LLM; a run nova só é criada com `mat remediate`, a partir da branch e do commit observados (conferidos de novo), em worktree próprio, e segue o fluxo completo com aprovação do plano e revisão final. O prompt do Analista inclui o final das saídas de pytest e Ruff da base, que vêm do código do repositório (conteúdo não confiável, como os arquivos que o Analista já lista)
- O diff mostrado para aprovação vem do agente: a CLI remove caracteres de controle (`\r`, ANSI, bidirecionais e de largura zero) e mostra o texto sem markup do Rich, para que nada esconda parte do conteúdo no terminal. Vale para plano, motivos de pausa, arquivos, testes alterados, saída da base e motivo de falha no relatório (D70)
- A tela de testes alterados mostra o diff inteiro de cada arquivo, o mesmo conteúdo do hash aprovado (D63/D70); runs pausadas antes da D70 continuam com o diff antigo, cortado em 4.000 caracteres
- O Verificador lê o diff, que pode conter texto escrito para manipulá-lo (prompt injection); por isso sua aprovação nunca conclui a run sozinha
- Na rodada de correção, a falha de validação (incluindo o final da saída do pytest, que vem do código do repositório) volta ao Programador como feedback, limitada a 4000 caracteres; isso é conteúdo não confiável dentro do prompt, com o mesmo poder que o Programador já tem ao ler os arquivos do worktree

## Riscos residuais
- Container compartilha kernel com o host (defesa em camadas, não fronteira para código não confiável)
- O worktree gravável expõe todos os arquivos dele à escrita só no `bash` do Programador; no Corretor e na verificação (`ro`), eles continuam legíveis pelo processo no container
- O `ro` não desfaz alterações que o Programador já fez em `conftest.py` ou na configuração: a D19 continua pendente, e isso segue coberto pelas checagens do gate (seção 4, D63)
- Uso de disco: o worktree gravável do `bash` não tem cota, e o `/tmp` é um tmpfs de até 512 MiB por container (memória, podendo ir para o swap do host)
- A marca de truncado é texto e pode ser imitada pela saída do código-alvo; o indício confiável é `CommandResult.truncated`
- Testes do projeto-alvo que escrevem no próprio repositório falham já no baseline (`baseline_failing`). O `ro` também atinge relatórios do pytest configurados para gravar no repositório, como `addopts` com `--cov-report=xml` (verificado fora do Docker, com `coverage.xml` em destino não gravável: os testes passam, mas o pytest sai com INTERNALERROR e código 3, o que viraria `baseline_failing`; `--cov-report=html` e `--junitxml` também gravam arquivos, mas não foram executados)
- A CLI usa o conjunto simulado (`GateStub`) sem projeto e, com `--repo`, os conjuntos `implementation` (todos os agentes reais, pausa em `final_review`) ou `planning` (`--plan-only`); o conjunto real completo (`build_real_agents`) ainda não é exposto pela CLI
- A política de comandos (D64/D70) continua sendo um filtro de texto: não interpreta o shell como o bash, e a fronteira é o container sem rede (D16/D17). Globs não são avaliados: um arquivo chamado como opção (ex.: `-oout`) casado por `sort *` passa sem aprovação. Comandos com expansão legítima (`echo $HOME`, `pytest "$DIR"`, `ls *.{py,js}`) e operadores entre aspas (`grep '|&' f`) passam a pedir aprovação
- O agente não pode editar `.git` de submódulos e repositórios aninhados no alvo (D70)
- O diff inclui arquivos novos regulares, mas symlinks novos são omitidos da evidência e devem ser rejeitados antes de uma revisão final
- Evolução futura: gVisor ou microVM para isolamento mais forte
- Se `docker_runner.py` mudar, todo o modelo de ameaça precisa ser reavaliado
