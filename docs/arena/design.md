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
  - **Patch novo:** quando o patch de uma fonte avança, perda de linhas ou campeões dessa fonte é esperada (a OP.GG só lista campeões com jogos na versão). O gate passa e registra `relaxed`. Patch desconhecido não bloqueia.
  - **Conteúdo igual** ao publicado: não publica.
  - **Ordem:** zip, depois índice, depois remoção dos pacotes com mais de 14 dias.
- **Job diário** (`python -m tools.arena.daily`): coleta, pesquisa, runtime e publicação, sem ativar nada no checkout.
  - Para sem publicar se alguma fonte não ficou `complete` ou se a pesquisa tem check de erro.
  - No CI, coleta e build rodam sem token (`--build-only`); o token do repositório só entra no passo que publica (`--resume`).
- **Operação manual:**
  - **Primeira publicação:** dispatch com `first`.
  - **Mudança de `SCHEMA_VERSION` do runtime:** o publicado deixa de ser comparável, então também exige dispatch com `first`.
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
