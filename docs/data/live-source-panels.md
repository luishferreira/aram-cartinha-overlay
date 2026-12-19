# Dados das fontes nas cartas — interface compacta de 02/11/2026

Os três painéis acima das cartas exibem os tiers por campeão (AK/BL/OP/AM), a posição de pick calculada do OP.GG e o **Keitinha Score**. Resumos de combos ficam abaixo das cartas. WR, cobertura do score e comparação por fonte aparecem ao clicar em `Comparar fontes`, abaixo do histórico lateral. O reconhecimento continua independente, e uma leitura parcial não autoriza aquisição. Não é necessário executar Blitz, OP.GG ou outro overlay.

O painel lateral com o campeão e as cartas adquiridas aparece apenas enquanto `TAB` estiver pressionado, com o jogo em primeiro plano e o overlay habilitado. Soltar `TAB` oculta esse painel; os indicadores das cartas oferecidas e o botão de comparação mantêm sua visibilidade independente. A prévia continua exibindo o painel para revisão visual. A leitura usa somente o estado atual da tecla, sem bloquear o TAB do jogo.

O botão `Observações`, ao lado de `Comparar fontes`, abre um painel com três colunas e rolagem independente. Cada coluna mostra todas as notas editoriais elegíveis e todos os pares/trios observados daquela opção, sem cortar o texto. Notas Mayhem mantêm o original inglês, a fonte e a distinção entre cartas já escolhidas e outras apenas citadas; a lista citada não vira requisito mecânico. Combos incompletos mostram as cartas que faltam, sem WR de previsão; os completos podem mostrar o WR observado. Os filtros de campeão, patch da fonte, identidades e cartas retiradas continuam aplicados antes da apresentação.

Observações e comparação são modos exclusivos. O painel de observações ocupa os corpos das cartas enquanto aberto (é necessário fechá-lo para selecionar a carta), deixando os indicadores superiores e os botões nativos de reroll expostos no layout 1080p calibrado. As colunas atualizam com a oferta e as cartas adquiridas; uma atualização de outra coluna não reinicia sua rolagem. Ocultar o overlay, sair do jogo em primeiro plano ou encerrar a oferta fecha a expansão. O botão permanece disponível durante a oferta sem precisar segurar `TAB`.

## Conteúdo

| Fonte | Exibição | Escopo |
| --- | --- | --- |
| ARAMKit | Tier no compacto; WR e popularidade na comparação | Geral do campeão, sem inferir etapa/build |
| ARAMGG | WR de uploads na comparação | Desempenho WORLD; popularidade CN permanece na base, sem exibição no overlay |
| Blitz | Tier publicado | Campeão, sem ajuste por build |
| OP.GG | Tier e posição calculada de popularidade | Campeão; índice bruto preservado apenas nos registros |
| arammayhem.com | Tier do campeão por raridade e trecho editorial quando disponível | Coleta parcial: até seis cartas por raridade por campeão; sem fallback global; editorial é hipótese, não interação confirmada |

WR e popularidade em proporção são formatados como porcentagem; amostras não são somadas. Zero é preservado. `—` significa falta de dado, sem inferir fraqueza ou veto. A posição OP.GG é calculada entre entradas publicadas não vazias, com empates preservados; não é probabilidade de selecionar uma carta oferecida.

As recomendações contextuais aparecem abaixo das cartas: verde para conjunto observado, dourado para caminho incompleto e azul para nota editorial. Pares ARAMKit e trios ARAMGG são consultados somente para o campeão atual. Quando a opção oferecida completa um conjunto observado com as cartas adquiridas, aparece `Forma par/trio observado`, com fonte e cartas envolvidas; o WR da combinação fica na comparação detalhada. Um conjunto incompleto aparece como `Caminho de par/trio`, com `Com` e `Falta`, sem exibir seu WR como se descrevesse a situação atual. A ordenação prioriza conjuntos completos, número de cartas já adquiridas e tamanho da amostra, nunca a maior WR como vencedor.

Notas editoriais arammayhem que também listam cartas adquiridas são priorizadas, sem afirmar que a sinergia está ativa. Outros membros aparecem como `Outras citadas`: listas editoriais podem conter alternativas e não são convertidas em requisitos obrigatórios. Não há extração automática de requisitos de itens. O texto original aparece como `Nota Mayhem (EN)`, sem tradução automática. Explicações vazias ou `Nothing.`, identidades sem correspondência/nome e conjuntos com membros declarados retirados são descartados. Pares/trios históricos ou sem patch compatível com o snapshot da própria fonte também são excluídos. Isso não atualiza os snapshots para o patch instalado no jogo.

As consultas e o cache rodam no worker existente, fora do OCR e da interface, com atualização ao mudar as cartas adquiridas. O compacto prioriza um conjunto observado contextual ou uma nota editorial, sem inventar um resumo mecânico. A comparação mostra os tiers, WR individual por fonte, popularidade ARAMKit, posição OP.GG e WR do conjunto completo. Um conjunto incompleto não recebe WR de previsão. Todos os conjuntos e notas permanecem em `combo_evidence` no JSON local, com amostras, membros, fonte e proveniência. Quando necessário, o texto termina em reticências para respeitar o espaço disponível acima da carta; o conteúdo completo permanece no JSON. A descrição mecânica principal continua visível na carta nativa do jogo. Nenhuma relação observada é tratada como efeito causal ou previsão de vitória, e ausência de combo não significa incompatibilidade.

Desde 09/11/2026, o [Keitinha Score](keitinha-score.md) acrescenta uma média explícita com pesos iguais. Desde o modelo 1.1.0 (19/12/2026) são três entradas: tiers ARAMKit/Blitz e popularidade normalizada OP.GG. Os tiers OP.GG e Mayhem são preservados para consulta e excluídos dessa média. Não há tier próprio nem estimativa condicionada ao caminho de itens. O overlay destaca em dourado o score mais alto da oferta, por decisão do usuário (ver [Keitinha Score](keitinha-score.md)). As informações são gerais do campeão. Dados por etapa e perfis de build permanecem na base para evoluções futuras.

## Build do jogador: AD · AP · Tanque — 30/11/2026

Os arquétipos do ARAMKit foram agrupados pela semelhança do efeito das cartas entre eles (correlação da diferença de WR da carta, por campeão e carta com pelo menos 1.000 partidas, patch 26.23): crit, letalidade, bruiser e AD ficam entre 0,82 e 0,89; on-hit fica entre 0,66 e 0,86 com eles e 0,62 com AP; AP × crit é 0,25; tank fica entre 0,43 e 0,65 com os demais. Grupos: **AD** (ad, crit, letalidade, bruiser, on-hit), **AP** (ap, híbrido, utilidade, esta última com pouco dado) e **Tanque**.

Um grupo é oferecido quando pelo menos 10% das partidas do campeão o usam (`unfiltered`). Em 26.23, 37 dos 173 campeões têm mais de um grupo. Só nesses aparece o seletor, abaixo de `Comparar fontes` / `Observações`. A escolha inicial é o grupo dos itens já comprados (participação dos itens nos perfis gerais de cada grupo do campeão) e, sem itens com dado, o grupo mais comum; ela aparece como `· auto`. Um clique fixa a escolha até trocar de campeão.

O cabeçalho de cada carta mostra, entre o pick OP.GG e o Keitinha Score, a diferença entre o WR das partidas com a carta naquele grupo e o WR do grupo, por exemplo `AP +11,8 pp` (verde acima, rosa abaixo). Abaixo de 1.000 partidas com a carta no grupo, aparece `AP —`. Campeões com um só grupo também mostram o indicador, sem seletor. `Observações` lista todos os grupos com WR da carta, WR da build, diferença e partidas. A fonte são os totais por arquétipo que o ARAMKit publica (`archetype_metrics`), com e sem a carta. É uma associação observada: não considera a etapa em que a carta foi escolhida, as demais cartas, nem prova causa. O Keitinha Score não muda.

Dados em `build-groups.json` do pacote `overlay-data-pack-5`, calculados por `tools/recommendation/build_groups.py` e conferidos contra a base de pesquisa no build do pacote.

## Itens vinculados à carta — 30/11/2026

A caixa abaixo de cada carta, a mesma dos combos e notas, mostra até três ícones de itens que o ARAMKit marca como vinculados àquela carta para o campeão atual (`augmentSpecific`, dados brutos). Cada ícone traz duas medidas: a parcela das partidas com a carta que fizeram o item e o WR das partidas com carta e item. É o WR do cenário em que o jogador pega a carta oferecida, por isso aparece aqui. A ordem é por número de partidas, nunca por WR. Itens que o jogador já tem (API local) ficam com borda verde. Sem vínculo, a linha não aparece.

Cada item usa a variante com mais partidas entre "qualquer slot" e "Nº item"; as demais ficam em `variants` no JSON. Vínculos com menos de 200 partidas (o limite padrão do próprio ARAMKit) são omitidos. `Observações` lista todos os itens com slot, parcela, WR, partidas e a diferença reportada pela fonte (`synergyDelta`, sem ajuste). A associação é observada: não prova que o item causa vitória nem que é obrigatório. A interpretação exata do denominador da parcela é a do ARAMKit e foi conferida só aproximadamente.

Ícones e nomes PT-BR vêm do Data Dragon da versão fixada em `research/launcher-assets` (`python -m tools.release.launcher_assets items --version <versão>`), empacotados em `champion-portraits.zip`. O pacote `overlay-data-pack-4` inclui as linhas `champion_augment_item` brutas por slot e de todos os slots.

## Base e execução

O módulo `tools/live/source_cards.py` abre o run apontado por `data/pipeline/current.json` com SQLite `mode=ro` e `query_only=ON`. A entrega foi validada na base `dc9801256aed94c6069941d5`, de 30/10. Não há coleta externa nem atualização automática por patch nesta etapa. Datas e patches são os publicados pelas fontes; diferenças como `16.21` e `26.21` são preservadas nos registros, sem presumir alinhamento. A interface não exibe datas, patches, cabeçalho de snapshot ou quantidade de jogos. Amostras continuam preservadas nos dados locais. WORLD aparece como `global`; a popularidade CN não é exibida.

Um worker separado consulta a base usando índices e mantém cache por campeão/carta/cartas adquiridas. A interface apenas solicita e lê o cache; o OCR não aguarda o SQLite. A troca de campeão não reutiliza estatísticas do anterior. Sem identificação do campeão, os indicadores específicos ficam sem dado e nenhuma recomendação contextual é produzida; não há fallback visual para tiers globais. Falha da base local é sinalizada no painel e nos registros.

Cada par exibido gera `source-card-<campeão>-<carta>.json` na sessão, com observações originais, artefatos, contexto e nota editorial completa. O arquivo guarda o último contexto mostrado para esse par. Os snapshots originais e os releases offline não foram alterados.

## Verificação

Os testes conferem dados reais de Tristana/O Boom e o Grave, separação de geral e etapa, escopos WORLD/CN, preservação de WR versus índice OP.GG, ranking de popularidade, ausências e zeros, texto editorial, isolamento do cache e consulta em background. Também conferem trio real de Teemo, combinações completas e parciais, rejeição de históricos/retirados/identidades desconhecidas, ausência de requisitos editoriais inventados, atualização do contexto e limites de texto. O preview nativo usa Master Yi com uma oferta simulada e dados reais, mostrando um par completo, um caminho incompleto e uma recomendação editorial; verifica que os painéis cabem acima do início das cartas, sem invadir a região de OCR dos títulos. A latência em uma partida com fontes ativas ainda precisa ser medida.
