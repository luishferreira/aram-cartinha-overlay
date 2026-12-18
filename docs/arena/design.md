# Arena — desenho inicial (09/12/2026)

Status: **fases 1 (aquisição, `tools/arena/acquire.py`), 2 (pipeline de pesquisa, `adapters.py` + `pipeline.py`) e 3 (runtime, `runtime.py` + leitor `runtime_reader.py`) implementadas**; detecção de modo e overlay ainda não. Decisão do usuário (09/12/2026): fontes automáticas **Blitz, OP.GG e ArenaSweats**; METAsrc fora da coleta (403); Arena Assistant só com autorização escrita (termos proíbem coleta; pedido enviado pelo Discord). ARAM Mayhem intacto, com divisão clara entre os dois modos.

## O que as fontes publicam (inspeção no navegador, 09/12/2026, exemplo Jax)

| Fonte | Campeão | Cartas por campeão | Patch exibido |
|---|---|---|---|
| Blitz | tier, posição média, 1º lugar, Top 4, pick rate, aparições | pick rate por carta, agrupada por raridade; itens, prismáticos, ordem de skills | 26.24 |
| OP.GG | WR, pick, ban, posição média, 1º lugar | pick rate e jogos por carta (sem WR); itens com posição/1º/WR; duos e trios | 16.23 |
| METAsrc | tier, "top 3 %", posição, pick, ban, KDA, jogos, score | **tier própria por carta** + pick %; itens por rodada, botas | 26.24 |

Observações, não conclusões:
- Nenhuma fonte lida mostrou win rate por carta. A recomendação de Arena começa como "popularidade + tier publicada", sem afirmar força causal.
- As métricas de campeão divergem (Top 4, top 3, 1º lugar, posição média, WR): cada uma fica com o nome e a unidade originais; nada é somado nem promediado entre fontes.
- 16.xx e 26.xx não são equivalentes por inferência (mesma regra do Mayhem).
- Pesquisa anterior (30/10) mostrou que a tier METAsrc acompanha popularidade (Mayhem). Para Arena, isso precisa ser medido de novo antes de dar peso à tier dela.

## Divisão Mayhem × Arena

Princípio: **Arena é um modo novo ao lado do Mayhem, não uma variação dele.** Nenhum arquivo, run, pacote ou configuração do Mayhem muda de significado.

| Camada | Mayhem (como está) | Arena (novo, separado) |
|---|---|---|
| Configuração | `data/config/pipeline.json` (METAsrc segue excluída) | `data/config/arena/pipeline.json` com `enabled_sources: blitz, opgg, arenasweats` (na fase de aquisição as fontes ficam fixas em `SOURCES` do coletor) |
| Aquisição | `data/intake/`, `research/` atuais | `data/arena/intake/`, `research/arena/` |
| Pesquisa (runs imutáveis) | `data/pipeline/` + `current.json` | `data/arena/pipeline/` + `current.json` próprio |
| Runtime | `data/runtime/` | `data/runtime-arena/` |
| Pacote/atualização diária | release `data-latest` | canal próprio (`arena-data-latest`), job e recibos separados; falha de Arena não bloqueia o Mayhem |
| Código | `tools/data`, `tools/recommendation`, `tools/live` | `tools/arena/` (adaptadores, pipeline, evidência); reaproveita só utilitários neutros (HTTP, arquivamento, SQLite) sem `if mode == ...` dentro do código do Mayhem |
| IDs | `augment:game:<id>` (catálogo kiwi) | `arena-augment:game:<id>` (catálogo cherry); itens e campeões compartilham `item:game`/`champion:game`, porque são as mesmas entidades |
| Score | Keitinha Score | **sem score na v1**: evidência bruta por fonte. Um score de Arena, se vier, terá doc e nome próprios |
| Detecção no jogo | fila 2400 + `gameMode` KIWI | fila Arena (a confirmar no LCU; histórica: 1700) + `gameMode` CHERRY; layout de OCR próprio, calibrado com prints reais |
| Testes | suíte atual | `tests/test_arena_*`/`tests/test_spec_arena_*`, com um teste de isolamento: Mayhem não importa `tools/arena` e não lê `data/arena`/`data/runtime-arena` |

O launcher e o overlay continuam **um app só** (decisão do usuário, 09/12/2026). O modo ativo vem da fila (LCU) e do `gameMode` da API local da partida.

**Costura permitida (únicas exceções ao isolamento):**
- o casco do app importa só `tools.arena.mode` (detecção) e `tools.arena.overlay` (painel e canal de dados). O casco é `tools/live/debug_overlay.py`, o host do overlay, e `tools/launcher/state.py`, o estado do launcher;
- o build (`tools/release/build_windows.py`) importa só `tools.arena.channel`, para embutir o pacote de Arena (ampliação de 10/12).

Fora disso:
- nenhum outro módulo do Mayhem importa `tools.arena`;
- nenhum módulo do Mayhem importa `acquire`, `adapters`, `pipeline`, `runtime` ou `runtime_reader`;
- nenhum módulo do Mayhem, casco e build incluídos, cita `data/arena` ou `data/runtime-arena`: o caminho fica com o canal de Arena.

Na Arena, a leitura de cartas e o Keitinha Score do Mayhem não rodam: o coletor só lê ofertas em `gameMode` KIWI, e o painel do Mayhem fica oculto.

**Filas:** toda fila com `gameMode` CHERRY é Arena (decisão do usuário, 09/12/2026). O LCU listou em 09/12/2026:
- 1740 "Arena da Bravura" (disponível, campeões aleatórios);
- 1700/1710 "Arena", 1750 "Arena 3x6" e 1704 "Arena (PBE 2v2)", desativadas.

As fontes não dizem de qual variante são os dados; o painel avisa isso.

## Acesso às fontes (teste autorizado, 09/12/2026, só leitura, uma requisição por rota)

| Fonte | Rota | Resultado |
|---|---|---|
| Blitz | `data.v2.iesdev.com/api/v1/query_objects/prod/lol/arena_champion?champion_id={id}` (mesmo host e padrão do `aram_mayhem_champion` que já usamos) | **200.** `patch` "16.24", `dt` 2026-12-08. Campeão: tier, `avg_placement`, `top_1/2/4_percent`, pick/ban, `num_games`, `num_duos`. **Por carta (200 no Jax):** `tier`, `avg_placement`, `top_1/2/4_percent`, `pick_rate`, `num_games`, `num_duos`. Também itens, ordens de skill e parceiros (`teammates`) com as mesmas métricas. |
| OP.GG | `lol-api-champion.op.gg/api/{region}/champions/arena/{id}?tier=all&version={v}`; versões em `/api/{region}/champions/arena/versions` (`["16.23","16.22"]`); catálogo em `/api/meta/augments?hl=…` | **200.** Rotas tiradas do app desktop OP.GG instalado (inspeção estática, como em `research/opgg-local.md`). Campeão: `win`, `play`, `total_place`, `first_place`, pick/ban, tier. **Por carta, agrupada por raridade:** `win`, `play`, `total_place`, `first_place`, `pick_rate`, `win_rate`. Também itens (core/botas/prismáticos/último), skills e sinergias. O que `win` significa na Arena (Top 4? 1º–2º?) está **a confirmar**; preservar o nome publicado. |
| METAsrc | `www.metasrc.com/lol/arena/champions/jax/build` | **403** à requisição direta. Não contornado. No navegador a página abre (tier por carta + pick %). |

Leitura: com Blitz e OP.GG, a Arena tem **desempenho por carta e por campeão** (posição média, 1º lugar, Top 4/WR), não só popularidade. A METAsrc, sem acesso automático, fica como referência manual.

## Fontes específicas de Arena (navegador, 09/12/2026, exemplo Jax)

| Fonte | Cartas por campeão | Métricas | Amostra/patch | Acesso observado |
|---|---|---|---|---|
| ArenaSweats (`arenasweats.lol/pages/champions/<slug>/`) | Sim, 174 cartas no Jax | Carta: tier, pick %, jogos. Campeão e itens: top 3 %, 1º lugar, posição média, pick, ban | 15.440 jogos Master+ (filtro de rank/região/temporada), 26.24 | Páginas estáticas em HTML; sem API vista |
| Arena Assistant (`arena-assistant.com/champion/<slug>`) | Sim, por raridade | Carta: tier e posição média. Campeão: WR, PR, Top 2 | 85.308 jogos, 26.23 (26.24 ainda coletando); "atualizado a cada 15 min" | A própria página usa JSON em `/api/champion/{id}/build-snapshot/v1`; termos de uso a ler antes de coletar |
| ↳ Acesso ArenaSweats (09/12) | | | | robots.txt permite `/pages/` (bloqueia só perfis e `/api/profile`, `/api/player`); só há "Terms of Sale", sem proibição de coleta. Uma requisição simples à página do Jax: **200**, 600 KB, com tabela de cartas em `<tr data-kind="<raridade>" data-pick="augment-<id>">` e valores brutos em `data-v` (tier 0–6, pick 0.3415, jogos 5272). Contato: contact@arenasweats.lol. Parte do rating do campeão é "ArenaSweats MAX" (pago): não usar. |
| ↳ Acesso Arena Assistant (09/12) | | | | robots.txt permite tudo exceto `/auth/`, mas os **Termos de Serviço (15/10/2026) proíbem "scrape data from our servers"**. Não coletar. Combos/comps e textos explicativos são conteúdo deles: só com autorização escrita (projects@wildeax.com ou Discord). Comps têm amostras pequenas (~20 jogos). |
| LoLProfile (`lolprofile.net/augments`) | Não vi (só global) | Carta: top 4 % e picks | 15,1 mi picks, 30 dias, 16.24.1 | Página abre no navegador; 403 a cliente HTTP |

## Aquisição (fase 1)

`python -m tools.arena.acquire --round <AAAA-MM-DD> [--sources opgg,blitz,arenasweats] [--limit N]`

- Pasta: `data/arena/intake/<rodada>/raw/<fonte>/<arquivo>.gz` + `.meta.json` (URL, status, data, cabeçalhos `Date`/`Content-Type`/`Last-Modified`/`ETag`, SHA-256 e tamanho dos bytes originais) e `manifest.json` (contagens por fonte, erros, patches vistos, histórico de tentativas anteriores da mesma rodada). O nome da rodada é validado e precisa ficar dentro de `data/arena/intake/`.
- Rotas efetivas:
  - OP.GG: `/api/meta/champions?hl=en_US|pt_BR` (catálogo de campeões), `/api/meta/augments?hl=en_US|pt_BR` (catálogo de cartas, misturado: tem cartas de Arena e do Mayhem; cartas de Arena também usam IDs 1xxx e 2xxx, então o modo não se separa por faixa), `/api/global/champions/arena/versions`, `/api/global/champions/arena?tier=all&version=<v>` (lista), `/api/global/champions/arena/<id>?tier=all&version=<v>` (campeão). Região fixa `global`.
  - Blitz: `arena_champion?champion_id=<id>` para **todo o catálogo** da OP.GG, não só quem tem jogos na OP.GG; resposta sem dados conta como `no_data`.
  - ArenaSweats: `/pages/champions/` (índice com 173 slugs), `/pages/augments/`, `/pages/champions/<slug>/`. Sem `Crawl-delay` no robots.txt.
- Ritmo: uma requisição por vez, 1,2 s entre elas. Redirecionamentos só são seguidos se o destino estiver na allowlist.
- Falhas: 401/403/429 param a fonte (`blocked`), sem nova tentativa; 5xx/rede seguem a política de retry do projeto; um campeão com erro é registrado e os outros seguem; 5 erros seguidos param a fonte (`failed`); a falha de uma fonte não impede as outras.
- Observado no teste de 09/12: 173 campeões com jogos na OP.GG 16.23 (a lista traz 261 entradas); a Blitz mistura `patch` 16.23 e 16.24 entre campeões; ArenaSweats 26.24.

## Pipeline de pesquisa (fase 2)

```
python -m tools.arena.pipeline build --round <rodada>    # cria run nova, nunca ativa
python -m tools.arena.pipeline verify [--run <id>]       # padrão: run ativa
python -m tools.arena.pipeline activate <id>             # grava data/arena/pipeline/current.json
python -m tools.arena.pipeline status
```

- Run imutável em `data/arena/pipeline/runs/<rodada>-<hash>/` (`arena.sqlite` + `manifest.json`). O id vem do hash das entradas (recibos), do código de `tools/arena/` + `common.py` e da versão do esquema. Repetir a build é recusado. Montagem em pasta temporária com rename no fim. Build e ativação são passos separados, e `activate` exige `verify` ok.
- Tabelas: `champions`, `augments` (nomes EN/PT da OP.GG, raridade OP.GG 1/4/8, tipo do ArenaSweats, fontes que trazem a carta), `scopes` (fonte, patch, recorte, URL, hash, data), `champion_stats` e `augment_stats` em formato longo (fonte, métrica como publicada, valor, unidade, recorte) e `identities` (o que não casou).
- Recortes: OP.GG = versão da rodada, região global, tier all, **lista truncada em 15 cartas por raridade** (ausência = não listada, não "sem uso"). Blitz = patch e data por campeão; região e rank não informados (`unknown`). ArenaSweats = filtro padrão lido da página (hoje Master+, global, temporada atual). Os rótulos publicados ficam no recorte.
- Unidades: `ratio_0_1`, `count`, `placement`, `rank_position`, `source_tier` (escala própria de cada fonte, não comparável), `label`.
- Identidade: campeões `champion:game:<id>`. Slug do ArenaSweats só casa por nome exato normalizado, restrito aos campeões com dados de Arena e a nomes únicos: o catálogo OP.GG tem variantes "Jade_" (IDs 60xxx) com o mesmo nome. Cartas `arena-augment:game:<id>`, e o conjunto de Arena são os IDs vistos nas respostas de Arena. Nome divergente ou ID fora do catálogo fica `arena-augment:<fonte>:<id>` e entra em `identities`.
- Checagens. São **erro** e bloqueiam a ativação:
  - coleta da fonte diferente de `complete`;
  - campeão sem dados ou sem cartas em alguma fonte;
  - métricas de campeão do ArenaSweats ausentes;
  - valor fora de faixa;
  - bytes brutos diferentes do SHA-256 do recibo.

  São **aviso**: identidade não resolvida, listas de campeões divergentes, arquivos da OP.GG de outra versão ignorados e recorte sem patch.
- Aliases de identidade: só por decisão explícita do usuário em `data/config/arena/identity-aliases.json`, o único arquivo versionado de `data/config/arena/`.
  - Cada entrada exige fonte, ID, nome publicado, ID canônico, nome do catálogo, evidência, quem decidiu e quando.
  - Só se aplica se todos esses campos baterem exatamente; não há regra genérica (ex.: ignorar o prefixo "Quest:").
  - O alias aplicado fica em `identities` com status `alias` e o registro da decisão. Alias declarado e não aplicado gera aviso, e entrada duplicada é erro.
  - O hash do arquivo entra no id da run.
- **Run ativa `2026-12-09-6d146f0e58c9`** (09/12, esquema 2):
  - 173 campeões nas três fontes, 246 cartas e 393.826 números de carta;
  - 0 erros, 0 avisos;
  - a carta 393 junta as três fontes pelo alias.
  - O data-auditor conferiu amostras contra os brutos e confirmou que, entre a run sem alias e a com alias, só a carta 393 do ArenaSweats mudou de ID, com os mesmos valores.
  - Runs anteriores (`…108985533d78`, `…2db8280fe8f8`, `…d3bd4eee75ee`, `…0ed6e0c9156f`) preservadas.
- A confirmar:
  - critério do corte da OP.GG;
  - significado de `win` (OP.GG) e de `num_duos` (Blitz);
  - sentido das escalas de tier da Blitz e da OP.GG;
  - se os IDs ≥ 1000 das cartas de Arena batem com o catálogo `cherry` do jogo.

## Runtime (fase 3)

```
python -m tools.arena.runtime build [--run <run de pesquisa>]   # geração nova, nunca ativa
python -m tools.arena.runtime verify [--generation <id>]        # padrão: a ativa, conferida contra o ponteiro
python -m tools.arena.runtime activate <geração>                # grava data/runtime-arena/current.json
python -m tools.arena.runtime status
```

- Geração imutável em `data/runtime-arena/runs/<24 hex>/` (`arena-runtime.sqlite` + `manifest.json`). O id vem da run de pesquisa, do hash do banco, do código do gerador e do esquema.
- A build recusa: run de pesquisa com erro, adulterada ou de outro esquema.
- O pacote leva **todos** os valores da pesquisa sem alteração (fonte, métrica como publicada, unidade, recorte com patch e detalhes, tipo do valor); só troca chaves de texto por inteiros. A build compara valores, recortes, campeões e cartas com a pesquisa e falha se algo divergir. O manifesto guarda esses digests, e `verify` os recalcula.
- O app lê só por `tools/arena/runtime_reader.py`, que não importa coleta nem pipeline e usa só biblioteca padrão. `ArenaRuntime.open(raiz)` devolve `None` (sem dados de Arena) se o ponteiro, o manifesto, a identidade ou o banco não baterem. A conexão é só leitura e aceita `#`/`%` no caminho.
- Leitor:
  - `champion(id)` devolve fonte → métrica → valor, unidade, patch e recorte com detalhes (incluindo a nota de corte da OP.GG);
  - `sources_for(id)` lista as fontes que cobrem o campeão;
  - `augments(id, cartas)` devolve só as cartas conhecidas. Carta que uma fonte não lista para o campeão fica **sem entrada** nessa fonte, nunca zero nem veto.
- Geração ativa `c2f6c3980fa33bce836e267e` (09/12), da run `2026-12-09-6d146f0e58c9`: 14 MB (a pesquisa tem 62 MB), 173 campeões, 246 cartas e 397.978 valores. O data-auditor conferiu a geração anterior, de mesmo conteúdo, valor a valor. A geração `cd6b813e…` foi superada e está preservada.
- A distribuição está na seção "Canal de dados (fase 5)".

## Canal de dados (fase 5)

- **Separado do Mayhem:**
  - release fixa `arena-data-latest`, com `arena-data-index.json` e `arena-data-<geração>.zip`;
  - loja `<pasta do usuário>/arena-data-packs`;
  - código em `tools/arena/channel.py` (app), `publish.py` (servidor) e `daily.py` (job);
  - workflow `.github/workflows/arena-data-daily.yml`, às 11:00 UTC.

  Uma falha nesse canal não toca os dados nem a publicação do Mayhem.
- **Pacote no instalador (decisão do usuário, 10/12):** o build embute o pacote de Arena ativo do projeto, se ele for válido (`channel.bundle`; costura ampliada em `docs/architecture-decisions.md`). Sem pacote válido, o build segue só com o Mayhem e registra `arena_skipped`.
  - A cópia é feita e verificada numa pasta temporária antes de entrar no app. Se uma cópia falha e não pode ser removida, o build para.
  - O instalador apaga `{app}\data\runtime-arena` antes de cada atualização.
  - O app usa o mais novo entre o pacote embutido e o baixado. Num build sem Arena, o primeiro download é aplicado na hora.
  - O `--self-test` não verifica o pacote de Arena.
- **Pacote:** zip só com `manifest.json` e `arena-runtime.sqlite`, em torno de 5,6 MB.
  - **Verificação no app:** tamanho e sha256 do zip, lista exata de arquivos, URL fixa da release, geração e data da pesquisa conferidas contra o índice, hash do manifesto, identidade da geração e hash do banco.
  - **Escolha do pacote:** vence o mais novo válido entre o do checkout e o baixado, pela data da run de pesquisa.
- **Troca:** só com o processo da partida fechado. O cliente pode estar aberto, porque a Arena só lê dados dentro da partida; ler dados de Arena na seleção exigiria rever isso. Estado desconhecido conta como partida rodando. Sem pacote válido nenhum, o primeiro é aplicado na hora.
  - **Validação:** depois de aplicado, o pacote é aberto com o banco verificado. Se não abrir, o app volta ao anterior e rejeita a geração na sessão.
  - **Reabertura:** o painel e o índice de nomes reabrem no tick seguinte.
- **Publicação** (`python -m tools.arena.publish`, simulação por padrão; envio só com `--publish`): o zip é verificado como o app faria e comparado com o último pacote publicado.
  - **Bloqueia quando:**
    - falta alguma das três fontes;
    - não há nada publicado e não foi passado `--first`;
    - o pacote não é mais novo que o publicado;
    - uma fonte perde mais de 10% das linhas ou perde campeões;
    - mais de 10% das cartas somem;
    - o patch de uma fonte volta no tempo.
  - **Patch novo:** quando o patch de uma fonte avança, perda de linhas ou campeões dessa fonte é esperada (a OP.GG só lista campeões com jogos na versão). O gate passa e registra `relaxed`, só se o patch avançou na mesma numeração (mesmo major, ou o seguinte). Patch desconhecido não bloqueia.
  - **Amostra recomeçada no mesmo patch** (Blitz em 12/12/2026: mesmo 16.24, um terço dos jogos): o gate bloqueia até um dispatch manual com `accept_drop`. Só quedas de linhas e de campeões daquela fonte passam, registradas como `relaxed` quando o check teria falhado.
  - **Conteúdo igual** ao publicado: não publica.
  - **Ordem:** zip, depois índice, depois remoção dos pacotes com mais de 14 dias.
- **Job diário** (`python -m tools.arena.daily`): coleta, pesquisa, runtime e publicação, sem ativar nada no checkout.
  - Para sem publicar se alguma fonte não ficou `complete` ou se a pesquisa tem check de erro.
  - No CI, coleta e build rodam sem token (`--build-only`); o token do repositório só entra no passo que publica (`--resume`).
- **Operação manual:**
  - **Primeira publicação:** dispatch com `first`.
  - **Mudança de `SCHEMA_VERSION` do runtime:** o publicado deixa de ser comparável, então também exige dispatch com `first`.
  - **Fonte que recomeçou a amostra:** dispatch com `accept_drop: <fonte>` (CLI: `--accept-drop`). Vale para os pacotes daquela execução (schema 1 e 2) e não persiste; o agendado nunca usa.
- **A confirmar:** se as três fontes respondem a partir dos runners do GitHub; nada foi publicado ainda.

## Painel de Arena (fase 4, sem OCR)

- **Na seleção:** em fila CHERRY, o launcher mostra "Arena · painel na partida (TAB)". Não importa arsenais nem aplica atualização de dados.
- **Na partida:** com `gameMode` CHERRY e o campeão identificado pela API local, segurar TAB mostra o painel de Arena no lugar do painel do Mayhem.
- **Conteúdo:** as melhores cartas do campeão, **uma fonte por vez** (clique no nome da fonte troca: ArenaSweats → Blitz → OP.GG), 4 por raridade (prismáticas, ouro, prata). Cada fonte é ordenada pela própria escala:
  - ArenaSweats: tier S+ a D, depois pick;
  - Blitz: tier 1 a 5, depois colocação média. Ler o tier 1 como o melhor é plausível, mas não está confirmado. Na run de 09/12:
    - do tier 2 ao 5, a colocação média piora (3,27 → 3,88) e o top 4 cai (74,0% → 56,6%);
    - o tier 1 (3,35; 72,7%) coloca um pouco pior que o tier 2 e concentra as cartas mais escolhidas, então o critério pode incluir popularidade (a confirmar).
  - OP.GG: "win rate" como publicada, depois jogos. O significado na Arena está a confirmar, e a OP.GG lista só as 15 mais jogadas por raridade.

  Cada linha mostra as métricas da própria fonte (pick, jogos, colocação, top 4). Não há média entre fontes nem score. Carta que a fonte não lista fica fora da lista dessa fonte.
- **Sem pacote de runtime:** o painel mostra "Sem dados de Arena neste computador." No app instalado, isso vale até o primeiro download pelo canal de dados (fase 5).
- **Campeão não identificado** numa partida CHERRY: o painel mostra "Campeão não identificado." e o painel do Mayhem continua oculto.
- **Falha no painel:** é registrada uma vez (`arena_panel_error`) e o painel fica desligado até a próxima partida, sem afetar o overlay.
- **Tracker e histórico do Mayhem:** ignoram partidas CHERRY (campeão, nível, ofertas e escolhas).
- **Leitura das ofertas:** o usuário confirmou que a tela de cartas da Arena é idêntica à de 3 cartas do Mayhem, com as mesmas posições e a mesma moldura.
  - **Quando lê:** em partida CHERRY, com a moldura presente e sem TAB, o coletor lê os títulos com o mesmo layout.
  - **Nomes:** o índice vem dos nomes PT-BR e EN do pacote de Arena, só do namespace `arena-augment:game:`, então variantes do Mayhem e identidades incertas nunca são lidas. Hoje são 246 cartas e 489 nomes, sem ambiguidade.
  - **Etiqueta:** acima de cada carta (mesma altura das do Mayhem), uma linha por fonte com as métricas dela. Se a fonte cobre o campeão mas não lista a carta, aparece "— não listada"; se não cobre o campeão, "— sem dados do campeão".
  - **Duração:** as etiquetas somem cerca de 1,5 s depois da última leitura; uma leitura parcial que concorda com a oferta atual a mantém. Com TAB aparece o painel de melhores cartas, e as etiquetas ficam ocultas.
  - **Isolamento:** nada da Arena entra no Mayhem (etiquetas, escolhas, ledger, tracker, histórico, referências de ofertas, Keitinha Score), nem quando a API local falha por um momento numa partida já marcada como Arena.
  - **Calibração:** leituras que falham são registradas uma vez (`arena_offer_unread`, com os fragmentos de título).
- **A confirmar com prints e partida real:** a moldura e as alturas na Arena, a largura da etiqueta (340 px) e se a escolha da carta deve ser registrada num histórico próprio de Arena.

## Builds de Arena (fase 6, desenho de 10/12/2026, não implementado)

Objetivo: mostrar os itens que cada fonte publica para o campeão, com as métricas dela, do mesmo jeito que as cartas. Sem score e sem média entre fontes.

### O que já temos coletado (rodada 2026-12-09, sem coleta nova)

| Fonte | Onde | Grupos | Métricas por entrada | Cobertura |
|---|---|---|---|---|
| OP.GG (16.23) | `champion-<id>-16.23.json`, mesma resposta das cartas | `core_items` (15 combinações de 3 itens, em ordem), `boots` (7), `prism_items` (6–10), `last_items` (30); `starter_items` vem vazio | `play`, `win`, `first_place`, `total_place`, `pick_rate` | 173/173 |
| Blitz (16.24) | `champion-<id>.json`, mesma resposta das cartas | sem grupos: um mapa item → métricas (mediana 86 itens) | `tier`, `tier_filtered`, `avg_placement`, `top_1/2/4_percent`, `pick_rate`, `num_games`, `num_duos` | 173/173 |
| ArenaSweats (26.24) | `champion-<slug>.html`, mesma página das cartas | `#items`: prismáticos e lendários em faixas ("Early · Round 2 pick", "Late · usually third or later", "Any time"…); `#boots`; `#build` (build recomendada: itens principais, melhores prismáticos, botas) | tier (S+…D), `Pick`, `Top 3`, `Win` (1º lugar), como publicados | 173/173 (75–105 itens) |

Observações, não conclusões:
- A maioria dos IDs é de itens próprios da Arena: `22xxxx` e `44xxxx`. São itens diferentes dos de Summoner's Rift (`223089` ≠ `3089`, preço 2500 × 3500).
- Também aparecem IDs de 4 dígitos, iguais aos de Summoner's Rift (813 ocorrências na Blitz e 259 na OP.GG; por exemplo `3330`, `3400`, `4010`). Eles ficam com o mesmo ID, no grupo que o catálogo der, e só existem nos dados de Arena: o Mayhem não passa a vê-los por compartilhar o namespace `item:game`.
- A Blitz traz o item `0` em todos os 173 campeões (no Jax, pick 0,45 e 15.614 jogos). Provavelmente é um espaço vazio. A exclusão é uma decisão explícita da pesquisa, com a contagem registrada numa observação de qualidade, não um filtro silencioso.
- `win` e `total_place` da OP.GG seguem a regra das cartas: nome publicado, significado a confirmar. Nada é derivado deles (por exemplo `total_place / play`) até o significado ser confirmado; o painel mostra os valores publicados.
- As listas da OP.GG têm tamanho fixo (`core_items` 15, `last_items` 30, `boots` 7, `prism_items` até 10). O recorte guarda o tamanho, e a ausência vale "não listado", não "sem uso", igual às cartas.
- A Blitz publica `tier` e `tier_filtered` por item. Os dois ficam guardados como publicados; o painel ordena por `tier`, e o sentido da escala segue a confirmar, como nas cartas.
- O agrupamento da build recomendada do ArenaSweats é editorial da fonte: mostrar como "recomendada pelo ArenaSweats", sem tratar como prova.

### Arsenal (implementado em 10/12/2026)

Teste no cliente (10/12/2026, fila 1750 "Arena 3x6", `CHERRY`, mapa 30): a loja da Arena só mostra conjuntos de itens para **todos os mapas** (`associatedMaps: []`). Conjuntos presos ao mapa 30 não aparecem, nem com itens normais. Os itens de Arena (`22xxxx`, que vêm com `displayInItemSets: false`) aparecem no conjunto e dá para comprar. O teste usou `data/local/arena-qa/itemset_probe.py`; os conjuntos de teste já foram removidos, com backup.

Por isso a importação é um módulo próprio, `tools/arena/item_sets.py`. Ele não usa o `Importer` do Mayhem e só reaproveita o cliente HTTP local (`tools.items.lcu`):
- **Quando:** grava na seleção de campeão da Arena (com o campeão estável por 0,8 s). Mantém em `GameStart`, `InProgress` e `Reconnect` da Arena. Remove assim que o cliente está em qualquer outra fase ou fila. Como os conjuntos valem para todos os mapas, isso evita que apareçam no Mayhem. Se o app fechar no meio da partida, a remoção acontece na próxima abertura, fora da Arena.
- **O quê:** três conjuntos fixos para o campeão (UIDs próprios), um por fonte e na ordem OP.GG, ArenaSweats e Blitz. Só entram itens de loja: botas e lendários, como as fontes atestam. Os prismáticos ficam fora, porque vêm de ofertas. Cada fonte usa a própria ordem e métrica, sem misturar:
  - OP.GG: os 3 núcleos mais jogados (com o número de jogos), as botas, e "Mais comprados" (`last_items`, até 8, sem repetir);
  - ArenaSweats: a build recomendada, as botas recomendadas e os lendários na ordem da lista dele (com os tiers);
  - Blitz: as 3 botas e os 8 lendários de maior `pick_rate`.
- Itens que o cliente instalado não conhece ficam fora. Uma fonte sem itens de loja não ganha conjunto.
- **Segurança:** a mesma do Mayhem. Há backup antes de cada escrita (`<usuário>/arena-item-sets/backups/`, os 30 mais novos) e checagem de escrita concorrente. Depois de gravar, o módulo confere que os conjuntos de outros apps e os do Mayhem ficaram iguais. O importador do Mayhem preserva os conjuntos de Arena, porque não são dele.
- **Dados:** precisa de um pacote de Arena de esquema 2 (com itens). Com um pacote de esquema 1, não grava nada e registra `no_item_data`.
- **Concorrência:** os dois escritores, Mayhem e Arena, seguram `tools.items.lcu.COLLECTION_LOCK` da primeira leitura à verificação. Com a sessão ilegível numa fase de jogo, nada é removido, para não perder os conjuntos no meio da partida por uma falha momentânea da API.
- **Riscos aceitos:**
  - Com o app fechado ou travado durante a Arena, os conjuntos "Arena · …" ficam no cliente e aparecem para aquele campeão em outras filas, até o app abrir de novo fora da Arena. O desinstalador não limpa nada.
  - Uma troca de campeão nos últimos ~2 s da seleção fica sem arsenal, porque o novo só é lido na seleção.
  - Se outro app regravar a coleção depois da nossa verificação, os conjuntos somem até a próxima seleção.
  - Não há restauração automática: os backups servem para reverter à mão.

### Pipeline e pacote

- **Catálogo de itens (autoridade de nome e ícone):** `lol-api-champion.op.gg/api/meta/items?hl=en_US|pt_BR`, coletado na pesquisa, nunca o catálogo do cliente local (ele não existe no CI). Confirmado em 10/12/2026, uma requisição por idioma: 200, 905 itens, `meta.version` 16.24. Campos: `id`, `name`, `image_url`, `gold`, `stats`, `description`, `depth`, `from_items`/`into_items`, `is_mythic` e, em parte dos itens, `availability.map_ids`.
  - Cobertura sobre a rodada 2026-12-09: todos os IDs da OP.GG (176) e do ArenaSweats (177) têm nome nos dois idiomas. Da Blitz, 184 de 185; o que falta é o `0`.
  - Sem nome publicado, o item aparece pelo ID.
  - O catálogo entra numa rodada de coleta nova; a `2026-12-09` fica como está.
- **Grupo do item (prismático, botas, outros):** nenhum catálogo publica a raridade. Nem o da OP.GG, nem o do cliente: os prismáticos `447113` e `226693` não têm marca; só `categories: Boots` existe, e só no cliente local. Por isso o grupo vem do que as fontes publicam:
  - OP.GG: as listas `prism_items` e `boots`;
  - ArenaSweats: o `data-kind` de cada linha da tabela de itens (`prismatic`, `legendary`, `boots`). A rodada 2026-12-09 foi conferida com o ícone prismático e a seção `#boots`, e os dois batem com o `data-kind`.
  - Na rodada 2026-12-09 as duas não se contradizem. Prismáticos: OP.GG 46, ArenaSweats 48 (os dois a mais, `226630` e `226693`, são "não listados" na OP.GG, que corta em até 10). Botas: OP.GG 7, ArenaSweats 8 (`223005` a mais). Nenhum item aparece como bota numa fonte e prismático na outra.
  - A Blitz não publica grupo. Os itens dela usam o grupo atestado pelas outras duas. Se as fontes se contradisserem, o grupo é `conflict`; se nenhuma atestar, `unattested`.
  - "Lendário" só aparece quando o ArenaSweats publica a palavra (só ele atesta `legendary`). As colunas `opgg_group` e `arenasweats_group` guardam quem atestou o quê.
  - Nunca por faixa de ID nem por preço.
  - A OP.GG também publica itens genéricos, como `220001`–`220006` "Item Lendário de Lutador/Atirador/…" e `220007` "Item Prismático". Eles ficam como publicados, sem grupo.
- **Identidade:** `item:game:<id>` com o ID exato que a fonte publica. Sem correspondência por nome nem por prefixo. Um ID que não está no catálogo vira `item:<fonte>:<id>` e entra em `identities`, contado na verificação. O nome em inglês do ArenaSweats só confere o ID; se divergir do catálogo, o item também fica namespaced pela fonte.
- **Pesquisa (esquema 3, implementado em 10/12/2026):** run nova, nada reescrito; as tabelas de cartas não mudam. Tabelas novas:
  - `items`: ID, nomes en/pt, grupo atestado por fonte e grupo final;
  - `item_entries`: uma entrada por fonte, campeão, lista publicada e posição. Listas: OP.GG `core_items`/`boots`/`prism_items`/`last_items`/`starter_items`; Blitz `items`; ArenaSweats `item-list:<kind>` e `recommended:core|prismatic|boots`;
  - `item_entry_items`: os itens de cada entrada, na ordem da fonte (três no núcleo da OP.GG);
  - `item_stats`: métrica e valor de cada entrada, como publicados;
  - `item_scopes`: tamanho das listas e rótulos originais do ArenaSweats, por recorte. Fica fora de `scopes`, para não mudar o pacote de cartas.
- **Falha nos itens:** se a leitura dos itens falhar (mudança no HTML ou no JSON), a run sai sem itens, com o aviso `items_read`, e as cartas seguem. Rodadas sem o catálogo de itens, ou com ele em um idioma só, também saem sem itens.
  - Na coleta, erro no catálogo de itens (404/5xx, rede) fica em `item_catalog_errors` e não para a OP.GG. Bloqueio (401/403/429) para a fonte inteira, como sempre.
- **Primeira run com itens:** `2026-12-10-e12284910569` (rodada 2026-12-10, não ativada). 173 campeões com itens nas três fontes, 191 itens (48 prismáticos, 8 botas, 119 lendários, 16 sem grupo, 0 conflitos), 48.273 entradas e 345.385 valores.
- **Runtime na fase 2:** aceita pesquisa de esquema 2 ou 3; o pacote de cartas fica igual.
- **Runtime (fase 3, implementado em 10/12/2026):** `runtime build --schema 1|2` (padrão 2). O esquema 2 tem as tabelas de cartas iguais às do esquema 1 e mais `items`, `item_scopes`, `item_entries`, `item_entry_items` e `item_values`, com chaves inteiras.
  - Os digests do manifesto cobrem as cartas e os itens (valores, entradas com seus itens, catálogo e recortes), e o `verify` compara tudo com a pesquisa.
  - O esquema 2 exige uma pesquisa de esquema 3. A mesma pesquisa gera duas gerações, uma por esquema, com o mesmo conteúdo de cartas. As chaves internas podem mudar: as métricas de itens entram em `metrics`, e um campeão que só tem itens entra em `champions`. O leitor busca sempre por ID e nome de métrica.
  - O banco vai de 14 para 28 MB; o zip, de 5,8 para cerca de 11 MB.
- **Leitor do app:** abre os esquemas 1 e 2. `has_items` diz se o pacote tem itens, e `champion_items(campeão, fonte)` devolve as listas da fonte na ordem dela, com o tamanho das listas e os rótulos originais (`lists`). Com pacote de esquema 1, o painel mostra "sem builds".
- **Apps já instalados (beta.6 e anteriores):** o canal deles só aceita `runtime_schema` 1. Por isso o publicador manda as duas versões da mesma pesquisa (1 só com cartas, 2 com cartas e itens) numa única atualização do índice.
  - Uma atualização só evita que um índice em cache apague o pacote publicado logo antes.
  - Cada app pega a sua versão. O app novo ordena por data da pesquisa e, na mesma pesquisa, prefere o esquema 2 (`channel.rank`). Isso vale para o índice e para a escolha entre o pacote embutido e o baixado.
  - O esquema 1 deixa de ser publicado quando o usuário decidir, e isso fica registrado na nota da release.
- **Canal e publicação:** cada pacote é comparado com o último publicado do mesmo esquema. Um esquema 2 sem antecessor é comparado nas cartas com o esquema 1, e "mais novo" aceita a mesma pesquisa em esquema mais rico.
  - Portões de itens: `item_sources_present`; `items_in_catalog:<fonte>`, que bloqueia com mais de 10% dos itens fora do catálogo; `item_rows:<fonte>`, que bloqueia com perda de mais de 10%; e `no_champion_lost_items:<fonte>`.
  - A troca de patch da fonte afrouxa os portões de comparação.
  - Sem esquema 2 publicado para comparar (a primeira vez, ou o último saiu do índice pela retenção), o portão `first_items` só passa com `--first` explícito. A primeira publicação com itens precisa de um disparo manual com `first`.
  - Um pacote que passa é publicado mesmo se o outro falhar; o relatório só fica ok com os dois passando.
  - **Decisão do usuário (10/12/2026): manter os itens.** Um app com pacote de esquema 2 nunca troca para um de esquema 1, nem de pesquisa mais nova (`channel.replaces`). Se os itens quebrarem, ele fica com as builds e as cartas antigas até um esquema 2 voltar. Vale também para a escolha entre embutido e baixado. Apps antigos seguem recebendo o esquema 1.
- **Job diário:** com pesquisa de esquema 3, monta os pacotes 1 e 2 e publica os dois (`generations` no registro). `--resume` publica os dois.
- **Verificação:** o `verify` da pesquisa confere as contagens, as referências entre as tabelas de itens e que todo item namespaced pela fonte esteja em `identities`. A cobertura por fonte é um aviso do build (`item_coverage:<fonte>`); os portões de publicação entram na fase 3. O data-auditor confere na ativação local e na primeira publicação.

### Painel (TAB)

- O painel de Arena ganha uma segunda aba, **Itens**, ao lado de **Cartas**. Clicar no nome da fonte continua trocando a fonte.
- Por fonte, na ordem e nos grupos dela:
  - OP.GG: 3 núcleos mais jogados, botas e prismáticos;
  - Blitz: por `tier` e colocação média, nos grupos atestados (prismáticos, botas, outros e "sem grupo");
  - ArenaSweats: build recomendada, depois prismáticos "early/late" e botas.
- Cada linha mostra nome e as métricas da própria fonte. Cabe na mesma largura do painel atual. Os ícones ficam para depois, como na aba Cartas.
- As etiquetas das cartas não mudam; a leitura das ofertas passou a incluir itens (abaixo, "Ofertas de itens").
- **Implementado em 10/12/2026** (`panel.best_items`; abas "Cartas | Itens" no `ArenaPanel`; clicar no nome da aba troca). Até 4 linhas por grupo:
  - OP.GG: os 3 núcleos de maior `play`, as botas e os prismáticos, na ordem da lista. O selo é o 1º lugar (`first_place/play`), a mesma derivação do launcher. O detalhe mostra o `pick_rate` e os jogos.
  - ArenaSweats: a build recomendada (só a célula `recommended:core`) e os prismáticos e as botas na ordem da página. O selo é o tier. O detalhe mostra a média, o top 3, os jogos e a fase ("cedo"/"tarde", de `early`/`late`).
  - Blitz: por `tier` e depois colocação média, em prismáticos, botas e lendários, como as outras fontes atestam. Itens sem grupo ou em conflito ficam à parte, em "Sem grupo" (até 2). Em 10/12 eram a Espátula Dourada e o Analisador Arcano.
  - Os itens genéricos da Bigorna (por exemplo "Item Lendário de Mago") aparecem como publicados; dá para comprá-los na loja da Arena.
  - Com pacote de esquema 1: "Este pacote de dados ainda não tem builds."

### Isolamento

Tudo fica em `tools/arena/` (acquire, adapters, pipeline, runtime, runtime_reader, panel) e em `data/arena`/`data/runtime-arena`. A costura atual não muda: o casco continua importando só `mode` e `overlay`, e o build continua importando só `channel`. O teste de isolamento ganha o caso "o Mayhem não lê itens de Arena", inclusive os de ID igual aos de Summoner's Rift.

### Fases

1. ~~Confirmar a rota e os campos do catálogo de itens da OP.GG.~~ Feito em 10/12/2026 (acima). A cópia de conferência ficou fora do projeto; a coleta oficial vai numa rodada nova.
2. ~~Coletor do catálogo, adaptadores e esquema da pesquisa; run nova a partir de uma rodada nova.~~ Feito em 10/12/2026 (não commitado).
3. ~~Runtime, leitor e portões do canal, com publicação em paralelo dos esquemas 1 e 2.~~ Feito em 10/12/2026 (não commitado). Falta o data-auditor na primeira publicação com itens.
4. Aba Itens no painel; preview com `--demo`.
5. Partida real: conferir o painel e se a loja da Arena mostra conjuntos de itens.

## Decisões pendentes

1. **METAsrc:** decidido em 09/12/2026, fica fora da coleta automática (403 a cliente HTTP, robots bloqueia `/api/`). Só entra se a METAsrc liberar acesso.
2. **Carta 393:** resolvido em 09/12/2026. O usuário decidiu juntar "Quest: Icathia's Fall" (ArenaSweats) com "Icathia's Fall" (OP.GG) por alias explícito: mesmo ID, raridade e ícone.
3. **Unidade de `win` na OP.GG** e equivalência de patch entre Blitz (`16.24`) e OP.GG (`16.23`): não somar nem comparar como se fossem o mesmo recorte.
4. **Tela de cartas da Arena.** O leitor atual é calibrado para Mayhem; é preciso coletar prints reais da escolha de cartas na Arena (1920×1080, PT-BR).
5. **Arena 3v3** (fila separada na Blitz): fora da v1 até decidir.

## Fases propostas

1. Fontes: acesso confirmado e coletor implementado (09/12/2026); primeira rodada completa em `data/arena/intake/2026-12-09/`.
2. Pipeline de pesquisa separado e auditado (09/12/2026). Runtime de Arena gerado, auditado e ativo (09/12/2026). Próximo: detecção de modo no LCU e painel do overlay.
3. Detecção de modo no LCU e painel de evidência no overlay (sem OCR: escolha pelo campeão).
4. OCR da tela de cartas da Arena, com prints reais.
5. Atualização diária separada e release.


## Aba Arena no launcher (10/12/2026)

`tools/arena/launcher.py`: lista dos 173 campeões, uma fonte por vez (OP.GG, ArenaSweats, Blitz), e um detalhe com as três fontes lado a lado, cada uma com a própria escala. Sem cartas nem build por enquanto.
- A OP.GG é a primeira fonte da aba, no seletor e no detalhe (pedido do usuário, 10/12/2026). O painel do TAB mantém a ordem dele.
- Ordem inicial "Ranking da fonte": ArenaSweats por Top 3 (não publica tier de campeão); Blitz por tier e depois colocação média; OP.GG por tier e depois `rank`.
- Os cabeçalhos ordenam: o primeiro clique põe o melhor em cima (menor para tier e colocação, maior para taxas e jogos) e o segundo inverte. Quem não tem o valor fica sempre no fim, nas duas direções; empates seguem o ranking da fonte.
- Tier 1 é o melhor, para campeões, nas duas fontes. Observado no pacote de 10/12: OP.GG tier 1 = ranks 1–38; Blitz, colocação média de 3,33 (T1) a 3,66 (T5), monotônica. Para cartas, a escala da Blitz segue a confirmar.
- 1º lugar da OP.GG = `first_place / play` (mesma fonte e escopo; média ≈16,7%, perto dos 16,5% do `top_1_percent` da Blitz). É a única métrica derivada; `win` e `total_place` seguem sem derivação.
- `pick_rate` da Blitz é outra escala (média ≈0,6%, fatia por jogador) que a escolha das outras duas (≈10%, provável presença por partida, a confirmar). Por isso a Blitz mostra o nome publicado `pick_rate`, e não "Escolha".

## Detecção da tela de cartas na Arena (10/12/2026)

Na primeira partida real, só uma oferta prismática foi lida. A tela de cartas da Arena tem a disposição da do Mayhem, mas as bordas esquerdas das cartas ficam em x 444–465, 799–820 e 1154–1174. Os pontos do Mayhem (440, 808, 1176) caem fora de duas delas, e só o brilho forte das prismáticas passava. Medido num quadro real 1080p e num replay 1080p, com cartas de prata, ouro e prismáticas.
- `tools/live/visual_evidence.py` tem `arena_card_state`, com os pontos 462, 817 e 1171. É usado só quando o coletor já sabe que a partida é de Arena (`panel_layout(..., arena=True)`). Se ele não acha nada, a regra do Mayhem ainda é tentada. Com `arena=False` nada muda.
- A primitiva fica em `tools/live` porque usa o mesmo quadro capturado. Ela não importa `tools.arena` nem lê dados de Arena.
- A confirmar: carta com o mouse em cima (no Mayhem, a caixa de descrição cobre as bordas de baixo). No replay, a oferta de itens foi detectada com o cursor na tela, mas ainda falta um quadro com hover explícito.

## Ofertas de itens na tela de cartas (11/12/2026)

Na Arena, os itens prismáticos e lendários também são oferecidos em cartas, na mesma tela. Os logs da beta.9 mostram que o OCR já lia os títulos ("Regicídio", "Glacieterno", "Dança da Morte"), mas eles ficavam sem leitura porque o índice só tinha cartas.
- **Índice:** com pacote de esquema 2, `offer_names` também inclui os itens do pacote (só `item:game:`, nomes PT-BR e inglês). O ID de oferta é `'item:<game id>'`, para nunca coincidir com o número de uma carta; os logs `arena_offer` passam a misturar IDs inteiros (cartas) e de texto (itens). Com pacote de esquema 1, nenhum item é lido.
- **Colisões:** no pacote publicado (c3f6206e) não há nome repetido entre itens nem nome de item igual ao de uma carta. Um nome de item que é o fim do nome de uma carta (por exemplo "Espada da Alvorada Florescente" em "Aprimorar Espada da Alvorada Florescente") fica fora do índice, para que um título de carta quebrado em duas linhas continue sendo lido como a carta.
- **Etiqueta:** uma linha por fonte, com o mesmo texto da aba Itens. A etiqueta não mostra a faixa cedo/tarde do ArenaSweats, porque não cabe; a aba Itens mostra.
  - OP.GG: primeira lista em que o item aparece sozinho, nesta ordem: `prism_items`, `boots`, `last_items`. O selo é o 1º lugar (`first_place/play`), e o detalhe diz de qual lista veio, porque cada lista tem o próprio denominador.
  - ArenaSweats: só as listas `item-list:*`, nunca as `recommended:*`. O selo é o tier.
  - Blitz: a lista `items`. O selo é o tier.
  - O "—" vem com o motivo: "não listado", "sem dados do campeão" ou "pacote sem builds".
- **Largura:** a etiqueta passou de 340 para 350 px, o máximo sem encostar na vizinha (os centros das cartas ficam a 355 px). A coluna do selo foi de 6 para 5 caracteres. Medido com todas as cartas e todos os itens de 7 campeões: no máximo 347 px. Antes, as cartas da Blitz com mais de 10 mil jogos já passavam de 340.
- **Medição:** das 16 ofertas sem leitura nos logs da beta.9, 10 agora são lidas. As 6 restantes são Bigornas de atributo ("Fragmento de…"), cartas com texto de efeito e quadros de transição.

