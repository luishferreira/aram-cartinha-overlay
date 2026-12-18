# Processo de manutenção por patch

Implementado em 24/11/2026. É um fluxo executado sob demanda, fora do overlay, sem IA e sem Overwolf. Não foi habilitado agendamento, coleta completa nem publicação automática.

Já existiam snapshots imutáveis, arquivos brutos arquivados, comparação de catálogos e fila de revisão de regras/relações no [pipeline](pipeline.md). Faltavam a entrada pelas notas oficiais e um acompanhamento de manutenção por patch. `tools/data/patches.py` e `data/config/patch-workflow.json` acrescentam esse controle.

## Fluxo operacional

| Etapa | O que conferir | Evidência da conclusão |
| --- | --- | --- |
| Notas oficiais | Todos os patches desde a base anterior, incluindo revisões no mesmo patch | HTML original, URL, hash, data e seção de Mayhem extraída |
| `impact_review` | Cartas novas/alteradas, campeões, itens, sistemas e bugs que afetam o app | Relação entre mudanças oficiais e componentes afetados; escopo adiado explícito |
| `catalog_and_languages` | Nomes, IDs, descrições, ícones/raridade disponíveis e aliases PT-BR/inglês | Diferenças do catálogo e cobertura de traduções |
| `source_freshness` | Patch das estatísticas, data, população, modo e cobertura de cada fonte | Matriz por fonte e decisão sobre dados atualizados, atrasados ou desconhecidos |
| `identities_and_availability` | Correspondências de cartas novas, retiradas ou reativadas | Revisão dos IDs e da disponibilidade; ausência isolada não prova retirada |
| `combos_and_builds` | Cartas alteradas em pares/trios/notas, perfis de itens, classificação e arsenais | Fila de revisão, gerações dos artefatos e diferenças aprovadas |
| `offline_validation` | Integridade, isolamento do modo, métricas, score, comparações e regressões | Relatórios dos testes e da base/pacote candidato |
| `ingame_smoke` | Campeão, leitura das cartas, escolha adquirida, dados exibidos e Arsenal | Registro da verificação real, no escopo daquela manutenção |
| Empacotamento/release | EXE/instalador, diagnóstico isolado, hashes e atualizador | Manifesto do build, diagnóstico e release publicada |

As sete etapas com identificadores são revisões manuais registradas com motivo e arquivo de evidência. O script verifica os hashes, não interpreta se o conteúdo de uma revisão está correto. `ready_for_packaging_review` é um sinal de que esses registros estão completos e íntegros; não publica nem certifica sozinho uma release.

## Descobrir e arquivar as notas

Na raiz do projeto, usando o ambiente Python de desenvolvimento:

```powershell
python -m tools.data.patches check
python -m tools.data.patches start 26.23 --previous 26.21
python -m tools.data.patches notes 26.23 --url https://www.leagueoflegends.com/pt-br/news/game-updates/league-of-legends-patch-26-22-notes/
python -m tools.data.patches notes 26.23 --url https://www.leagueoflegends.com/pt-br/news/game-updates/league-of-legends-patch-26-23-notes/
python -m tools.data.patches status 26.23
```

`check` consulta links publicados no índice oficial da Riot. Isso não consulta o patch instalado nem garante que uma nota publicada já tenha chegado a todos os servidores. A captura recusa um artigo cujo título não corresponde ao patch da URL e preserva a última evidência se a seção não puder ser lida.

O estado fica em `data/patches/26.23/workflow.json`. O histórico referencia cada HTML e seção por hash. Esses arquivos locais persistem em disco e são ignorados pelo Git; código, política, documentação e testes são versionados no repositório.

Repetir `notes` na mesma URL permite detectar alteração no texto de Mayhem durante o mesmo patch. Mudança em navegação ou outras seções não é considerada mudança de Mayhem. A primeira captura é uma baseline, não um hotfix. Mesmo uma diferença na seção pode ser apenas correção editorial: exige revisão antes de afirmar mudança mecânica.

## Atualizar as cinco fontes

- **ARAMKit:** coletar o catálogo e os dados de todos os campeões, caminhos gerais e condicionados; manter separados percentuais do caminho, do núcleo e da rota.
- **OP.GG:** renovar os catálogos PT-BR/inglês e as estatísticas de Mayhem. Patch do catálogo não preenche patch desconhecido das estatísticas.
- **Blitz:** renovar os dados de cartas por campeão. Builds de ARAM normal continuam excluídas dos itens.
- **arammayhem.com:** renovar downloads e o complemento MCP quando disponível. São canais da mesma família, não duas fontes independentes.
- **ARAMGG:** renovar pela API de desenvolvedor e preservar as respostas. Manter escopos WORLD, histórico e popularidade CN separados.

O coletor unificado existente cobre as primeiras quatro fontes; ARAMGG ainda usa o coletor específico `research/collect_aramgg_api.py`. O novo controle não finge que esse trabalho foi executado. Também não altera os coletores para que uma resposta HTTP 200 seja considerada automaticamente atual.

Exemplo de aquisição isolada, a executar somente na fase de atualização:

```powershell
python tools/data/pipeline.py fetch --sources aramkit opgg blitz arammayhem --workspace data/intake/26.23 --resume
```

Verificar a versão realmente devolvida por cada fonte, seu modo, as datas e a completude. Incluir a coleta ARAMGG revisada no mesmo intake. Não republicar uma fonte antiga como se fosse do patch alvo, presumir equivalência entre `16.xx` e `26.xx`, ou preencher lacunas com zero. Se uma fonte atrasar, registrar a decisão: aguardar, manter explicitamente identificada como antiga, ou excluí-la da candidata com o ajuste correspondente de exibição/cálculo. Este controle não implementa sozinho essas alterações no runtime.

Notas de patch não atualizam tiers, popularidade, WR, builds ou Keitinha Score. Esses indicadores exigem novas observações das fontes. Popularidade antiga continua antiga mesmo após corrigir a descrição de uma carta.

## Construir e revisar uma candidata

O pipeline ganhou `--baseline-output`: a primeira construção em uma pasta separada compara com a publicação existente, em vez de tratar todos os catálogos como uma baseline nova. Não altera a publicação usada como referência.

```powershell
python tools/data/pipeline.py --output data/patches/26.23/candidate build --input-root data/intake/26.23 --baseline-output data/pipeline
python tools/data/pipeline.py --output data/patches/26.23/candidate changes
python tools/data/pipeline.py --output data/patches/26.23/candidate verify
```

O manifesto candidato aponta para a base anterior por `parent_run`. Suas diferenças e `review-queue.json` devem ser revisadas, incluindo regras que foram invalidadas. Depois de aprovar uma regra mecânica afetada, atualizar a revisão e os patches validados no registro de regras; não promover texto editorial automaticamente a regra.

Anexar o caminho real do manifesto criado (substituir `<run>` pelo identificador retornado):

```powershell
python -m tools.data.patches candidate 26.23 --manifest data/patches/26.23/candidate/runs/<run>/manifest.json
python -m tools.data.patches review 26.23 impact_review --evidence data/patches/26.23/reviews/impact.json --reason "Mudanças e impacto revisados neste escopo."
```

Os arquivos de evidência são produzidos pela análise/testes; o comando `review` não os fabrica. Repetir o registro para as sete etapas, com evidências apropriadas. Revisões dependem da política, base de origem, notas, candidata e escopo adiado atuais. Trocar esses insumos ou editar um arquivo de evidência invalida a conclusão anterior. Corrupção dos outputs da candidata ou das notas bloqueia a conclusão.

Após revisar as fontes e os IDs, atualizar os registros derivados de caminhos/classificação e gerar os arsenais e o pacote compacto para a candidata, preservando as gerações anteriores. Conferir equivalência entre pesquisa e runtime, cobertura dos campeões, score, UIDs e itens. Não executar os comandos padrão de publicação sobre a base ativa durante essa preparação. As ferramentas de geração/distribuição existentes continuam exigindo a preparação de seus inputs e a promoção explícita; este diário não é um orquestrador completo de todos os coletores e geradores.

Para as coletas públicas/MCP, instalar `requirements-data.txt` no ambiente de desenvolvimento. A chave ARAMGG entra por `--key-prompt` e nunca deve entrar em comandos, arquivos ou logs. `research/collect_aramgg_api.py --output <intake>/research/aramgg-api --key-prompt --sync-champions` mantém a coleta isolada.

Renovar também `tools/data/collect_aramkit_conditionals.py --input-root <intake>` e executar `tools/data/refresh_item_references.py --input-root <intake> --source <arammayhem|opgg|lemonnation>` para cada fonte. Uma página da OP.GG do campeão sem nenhuma tabela de itens (Yorick desde 12/12/2026) conta como sem dado da OP.GG para ele e fica em `without_tables` na cobertura; mais de 5% dos campeões assim falha a etapa. As páginas do arammayhem atualizam itens e recomendações por raridade para todos os campeões. Aliases usam os vínculos revisados e os slugs publicados; não usar aproximação de nomes.

Construir o SQLite em `<intake>/data/pipeline`, usando `--baseline-output data/pipeline`, e executar `tools/data/derive_patch_candidate.py --input-root <intake>`. Esse passo verifica a pesquisa, gera registro de caminhos, classificador, arsenais e pacote compacto no intake. Não ativa o projeto nem o aplicativo instalado; a promoção e o teste em partida continuam explícitos.

Após registrar as seis revisões offline, `tools/data/activate_patch_candidate.py 26.23 --input-root <intake>` aplica a candidata **no projeto para teste local**, preserva gerações anteriores e salva os ponteiros anteriores em `data/patches/26.23/local-activation`. O pacote de runtime é trocado por último. Esse comando exige que a base ativa ainda seja a base revisada, não atualiza o aplicativo instalado e não publica no GitHub. O teste em partida continua pendente; ele deve ser registrado antes de considerar a release pronta.

## Publicar e recuperar

**Publicação diária dos dados** (`tools/release/publish_data.py`, release `data-latest`): uma checagem que falha nunca publica, e o pacote anterior fica. Barra pacote não mais novo, campeão perdido, campeão sem arsenal, queda de mais de 5% dos arsenais, de mais de 10% das cartas ou das linhas de uma fonte, e fonte com data mais antiga que a publicada.
- **Patch novo de uma fonte** (desde 18/12/2026): quando o rótulo de patch da própria fonte avança na mesma numeração (16.23 → 16.24, ou virada de temporada 16 → 17), a queda de linhas dessa fonte é esperada e o check registra `relaxed`. Foi o caso do ARAMKit (35.744 → 27.122 linhas em 16/12). Ainda barra se a fonte ficar com menos de 25% das linhas publicadas.
- Rótulo desconhecido não relaxa; 16.xx e 26.xx nunca são comparados como sequência. A OP.GG não tem rótulo de patch das estatísticas no manifesto, então nunca relaxa.

Depois das revisões, teste em partida e diagnóstico do pacote: promover explicitamente as gerações aprovadas, commitar o código/configuração, gerar EXE e instalador a partir de uma árvore limpa e publicar a release com os hashes. Conferir que o atualizador detecta a versão. Registrar na release quais fontes, patches e limitações foram usados, sem afirmar que uma estatística desconhecida é atual.

Conservar os ponteiros e manifests da versão anterior para recuperação. Uma falha antes da promoção deixa a base ativa intacta. Se a candidata não passar, corrigir ou descartar a candidata, preservando os arquivos de diagnóstico; não substituir a última versão válida. Se já houve distribuição, a recuperação pode exigir uma nova release com a versão anterior dos dados e uma versão de app maior, porque o atualizador não faz downgrade automático.

## Estado inicial desta manutenção

Criada a manutenção `26.23`, com origem na base `26.21`. As notas oficiais de **26.22 e 26.23 foram arquivadas** e a recaptura sem mudanças foi conferida. Não há candidata nova nem etapas de dados concluídas; a base ativa continua a anterior.

O suporte ao layout de quatro cartas foi adiado explicitamente pelo usuário nesta manutenção:

```powershell
python -m tools.data.patches defer 26.23 four_card_layout --reason "Adiado pelo usuário; fora desta manutenção de dados."
```

Esse adiamento registra escopo e não pula as etapas obrigatórias. Não é copiado automaticamente para manutenções de patches futuros.

Testes: descoberta por links reais, isolamento da seção, captura inicial versus revisão, notas intermediárias, hashes, invalidação de evidências e candidata, preservação da base ativa e distinção entre patch de catálogo e de estatísticas.
