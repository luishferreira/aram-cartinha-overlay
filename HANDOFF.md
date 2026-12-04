# HANDOFF — Aram Cartinha Overlay

Atualizado em 29/11/2026.

## 1. Visão geral

Aplicativo privado para o usuário e amigos que jogam League of Legends, focado em ARAM Mayhem. Combina launcher pré-jogo, overlay, leitura automática de cartas, comparação de evidências, recomendações contextuais e importação de caminhos de itens para o Arsenal do cliente.

Estado em 02/12/2026: release mais recente v0.1.0-alpha.19 (commit 0ad1f3d: popularidade nos títulos dos arsenais, sem prefixo Keitinha); patch 26.23 entrou na alpha.14. O usuário relatou o teste em partida; ingame_smoke registrado no workflow (recibo data/patches/26.23/reviews/ingame-smoke.json, sem logs anexados). Próximo foco: conferir a alpha.15 em partida (itens por carta, seletor de build, arsenais recuperados).

Uso fechado/pessoal. Configuração mais comum: LoL em PT-BR, borderless, 1920×1080. A cobertura de outras máquinas/resoluções/idiomas é limitada. **Não usar Overwolf em nenhuma hipótese.**

## 2. Stack e arquitetura

### Stack

- Python 3.12; diagnóstico local usou 3.12.10.
- Tkinter (tk 8.6.15), Pillow 13.0.0, NumPy 2.5.4; captura/OCR com APIs do Windows via PowerShell/Windows OCR.
- SQLite para pesquisa local e pacote de runtime.
- PyInstaller 6.22.3 e Inno Setup 7.1.1 x64 para Windows.
- requests 2.34.2 em requirements-data.txt, só para aquisições/MCP; não é dependência do app distribuído.
- Sem IA na versão atual. Linter configurado: a confirmar.

Versões estão fixadas em requirements-debug.txt, requirements-build-windows.txt e requirements-data.txt. tools/version.py e o diagnóstico identificam app 0.1.0-alpha.14.

### Pastas e integração

- tools/launcher/: launcher, janela, status, leitura da seleção local, retratos/feitiços e atualizações. Pontos de entrada: window.py, state.py e updates.py.
- tools/live/: overlay, captura, OCR, ofertas, tracking, evidências, histórico e atalhos. Núcleo: compact_overlay.py, debug_overlay.py, offer_reader.py, ocr_session.py, tracking.py, source_cards.py; PowerShell em capture_game.ps1/ocr_server.ps1.
- tools/items/: classificação, composição, exportação/importação de arsenais e integração LCU: static_sets.py, comparison_sets.py, classification.py, import_sets.py, watcher.py, lcu.py.
- tools/recommendation/: regras/evidências, Keitinha Score e avaliação offline: policy.py, card_evidence.py, keitinha_score.py, offline.py.
- tools/data/mayhem_data/: adaptadores, aquisição, normalização, esquema/consultas SQLite, builds e validação.
- tools/data/: pipeline e manutenção de patches: pipeline.py, patches.py, derive_patch_candidate.py, activate_patch_candidate.py, refresh_item_references.py.
- research/: coletores, snapshots originais e relatórios. ARAMGG autenticado usa collect_aramgg_api.py.
- data/config/: política de fontes, aliases, regras e workflow de patch.
- data/pipeline/: runs imutáveis da base de pesquisa e ponteiro current.json.
- data/runtime/: pacote compacto lido pelo app e ponteiro para sua geração.
- data/item-sets/, data/build-classification/, data/recommendation/: arsenais, classificações e artefatos.
- data/patches/: evidências/revisões e recibos por patch.
- packaging/windows/: configuração PyInstaller/Inno Setup e avisos de terceiros.
- tests/: suíte unittest, dados de referência e fixtures sintéticas.
- docs/: documentação de arquitetura, dados, decisões e releases.

Fluxo: coletores preservam respostas brutas; adaptadores mantêm fonte, patch, escopo e unidade; pipeline valida e cria SQLite em run imutável; exportadores criam classificações, arsenais e runtime; aplicativo lê o runtime. Pesquisa e runtime são distintos. Preparar candidata, ativar dados no projeto, atualizar instalação e publicar release são operações separadas.

Funções úteis no processo de patch: `Workflow.capture()`, `Workflow.status()` e `Workflow.candidate()` em `tools/data/patches.py`; `derive()` em `tools/data/derive_patch_candidate.py`; `activate()` em `tools/data/activate_patch_candidate.py`; `publish()` em `tools/items/classification_cli.py`; `export_all()` em `tools/items/static_sets.py`; `build()`/`verify()` em `tools/release/data_pack.py`.

## 3. Como rodar

### Desenvolvimento

Windows x64, Python 3.12/Tkinter e recursos locais do OCR do Windows:

~~~powershell
python -m pip install -r requirements-debug.txt
python tools/live/debug_overlay.py
~~~

Ou Iniciar Debug.cmd. Prévia: Preview Debug.cmd (demonstração simulada, não lê a partida). Ctrl+F8 oculta/mostra; Ctrl+F9 encerra; Parar Debug.cmd encerra. Abrir o app antes da seleção dá início ao watcher de arsenais. Usuário final não precisa de Python depois de instalar o pacote.

Variáveis usadas:
- ARAM_CARTINHA_USER_DIR: diretório absoluto opcional para isolar perfil/logs em QA; caminho relativo falha.
- LOCALAPPDATA e SystemRoot: variáveis padrão do Windows usadas para diretórios e ferramentas do sistema.
- A chave ARAMGG é lida por prompt oculto em --key-prompt. Não é necessária variável de ambiente; não colocar a chave em argumentos, código, logs ou handoff.

### Dados, testes e lint

~~~powershell
python tools/data/pipeline.py status
python tools/data/pipeline.py verify
python tools/data/pipeline.py changes
python -m unittest discover -s tests -v
~~~

python tools/data/pipeline.py build publica uma geração na pesquisa padrão: não rodar sobre dados ativos ao preparar candidata sem ler docs/data/pipeline.md e docs/data/patch-workflow.md. Suíte usa unittest. Nenhuma configuração/comando de lint foi encontrado: a confirmar.

Workflow de patch 26.23 (consultar docs/data/patch-workflow.md antes de repetir aquisições):

~~~powershell
python -m tools.data.patches status 26.23
python -m tools.data.patches check
~~~

Aquisição nova deve usar data/intake/<rodada>/. Ferramentas relevantes:
- research/collect_aramgg_api.py --output <intake>/research/aramgg-api --key-prompt --sync-champions
- tools/data/collect_aramkit_conditionals.py --input-root <intake>
- tools/data/refresh_item_references.py --input-root <intake> --source <arammayhem|opgg|lemonnation>
- tools/data/derive_patch_candidate.py --input-root <intake>
- Ativação local: tools/data/activate_patch_candidate.py <patch> --input-root <intake>

Ativação exige recibos offline, não atualiza o app instalado e não publica. Leia a documentação antes de repetir uma coleta onerosa/autenticada.

Diagnóstico do EXE: AramCartinhaOverlay.exe --self-test ou --self-test --report C:/caminho/diagnostico.json; --demo abre prévia, --stop encerra.

### Build e release

~~~powershell
python -m venv data/local/windows-build-env
data/local/windows-build-env/Scripts/python.exe -m pip install -r requirements-build-windows.txt
data/local/windows-build-env/Scripts/python.exe -m tools.release.build_windows --iscc C:/caminho/do/InnoSetup/ISCC.exe
~~~

Antes, gerar/verificar runtime conforme docs/runtime-data-pack.md:

~~~powershell
python -m tools.release.data_pack build
python -m tools.release.data_pack verify
~~~

Saída dist/<versão>/ inclui Setup, ZIP portátil, checksums e manifesto. Publicação significa build, revisão, tag/release e upload explícitos; não há deploy automático. Nenhuma ação de release 26.23 foi feita.

## 4. Decisões tomadas

- Overwolf foi descartado por decisão inegociável do usuário; overlay Windows independente.
- IA foi adiada: primeira versão local, offline e explicável; avaliar IA no futuro por ganho, latência e custo.
- Cobrir todos os campeões (173 nesta geração). Mayhem é aleatório; testes com poucos campeões não validam cobertura.
- Campeão vem da API local do LoL. Cartas vêm de captura passiva/OCR e sinais visuais/TAB. Não ler memória nem injetar/clique simulado. Tooltip no TAB é fallback manual, não fluxo desejado principal.
- Cinco fontes de cartas: Blitz, OP.GG, ARAMKit, arammayhem.com, ARAMGG. League of Graphs fora das cartas; METAsrc adiado. Conservar métricas e tiers por fonte, sem média cega. arammayhem é valioso por descrições/combos, mas conteúdo editorial não prova causalidade.
- Keitinha Score roda localmente: pesos iguais para tiers ARAMKit, Blitz e Mayhem, mais popularidade OP.GG normalizada; tier OP.GG excluído para não contar a mesma fonte duas vezes. Ausências redistribuem peso. Evidência bruta continua visível. Fórmula em docs/data/keitinha-score.md e código tools/recommendation/keitinha_score.py.
- Separar compatibilidade da força: rótulo AD/AP isolado não permite veto; desconhecido permanece desconhecido; regras locais têm proveniência e revisão.
- Builds são caminhos predefinidos que o jogador pode escolher/trocar. Builds Blitz de ARAM normal foram descartadas porque não são Mayhem. Usar fontes Mayhem relevantes; classificador flexível permite múltiplas afinidades. Não afirmar que sua concordância offline é taxa de acerto ingame.
- Reduzir duplicatas de Arsenal: núcleos idênticos numa linha com fontes identificadas; poções não distinguem inícios; uma linha/fonte de botas; itens iniciais primeiro. Métricas/origens permanecem separadas.
- Importar somente na seleção de Mayhem e para campeão selecionado. Conjuntos estáticos durante partida; não há atualização on-demand da loja. Fazer backup e preservar conjuntos de outros apps.
- Dados versionados/reprodutíveis: snapshots e runs imutáveis, hashes e proveniência. Versões 16.xx e 26.xx não são equivalentes por inferência; ausência de catálogo não prova remoção.
- Workflow de patch é manual/semi-automático e explícito. Hashes/recibos demonstram integridade, não correção semântica nem publicação automática.
- Tela Maestro de quatro cartas foi explicitamente adiada para depois.
- Atualizador não instala silenciosamente. EXE/Setup não assinados. Defender reportou Trojan:Win32/Bearfoos.A!ml; não prometer falso positivo resolvido nem pedir para desligar proteção.

## 5. Convenções

- Português brasileiro. Preservar nomes de métrica como publicados quando tradução mudar significado.
- IDs canônicos namespaced: champion:game:<id>, augment:game:<id>, item:game:<id>. Aliases externos separados; identidade incerta fica namespaced pela fonte, sem correspondência aproximada ambígua.
- Preservar fonte, patch, data, modo, população, escopo, unidade/denominador e hash. Tiers de fontes diferentes não são promediados; indefinido fica indefinido.
- Runs são imutáveis; ponteiro current.json muda após verificação. Não apagar históricos nem ativar candidata durante preparação.
- Conferir .gitignore e git status. Pesquisa, dados de usuário/QA, logs, capturas, chaves e instaladores não devem entrar no Git inadvertidamente.
- Mudança de comportamento deve ter testes unittest e evidência apropriada. Fixtures sintéticas devem ser chamadas sintéticas. Usar dados históricos versionados para regressões de snapshots.
- Build/release em árvore limpa; manifesto registra commit e existência de alterações locais.
- Histórico usa Conventional Commits em inglês, por exemplo fix: .... Escopo mais detalhado: a confirmar.
- Não fazer commit, push, tag ou release sem pedido explícito.

## 6. Estado atual

### Patch 26.23

Atualização preparada em 24–25/11/2026 a partir da base 26.21 e notas oficiais 26.22/26.23. Detalhes em docs/data/patch-26.23.md.

- Pesquisa run bee73c504243a143c57cf308 (1.775 artefatos originais).
- Runtime ativo 3aff5eabe51bd301f00a3753.
- Arsenais 59ded3f4309181acf7e9a234: 403 conjuntos, 173 campeões.
- Classificador b48a65db55a36166894f9f4e; concordância 77,42% com rótulos ARAMKit, não é validação em partidas.
- Frescor: ARAMKit 16.23; Blitz 16.23; OP.GG catálogo/itens 16.23, patch da estatística de cartas desconhecido; arammayhem 26.23; ARAMGG 16.23.2; LemonNation editorial sem patch. Não equalizar versões automaticamente.
- Cartas novas IDs 3060, 3159, 3262, 3263, 3264, 3265 conferidas nos catálogos PT/EN e ofertas sintéticas; falta OCR em jogo.
- Sete revisões concluídas (ingame_smoke relatado pelo usuário em 29/11); ready_for_packaging_review verdadeiro; publicado na v0.1.0-alpha.14.
- data/local/launcher-qa/patch-26.23-tests-accepted.log: 296 testes, 294 passaram, 2 skipped, zero falhas.
- data/local/launcher-qa/patch-26.23-installed-self-test.json: self-test passou no alpha.13 instalado, incluindo OCR sintético, cartas/combos, 173 campeões e 403 arsenais.
- Dados foram aplicados ao projeto e copiados para instalação local para teste; não criam nova build nem atualizam amigos.

### Git e release

- master em 347ac88, sincronizado com origin. Commits: 4fd3532 (workflow de patch), df2636f (CLAUDE.md), 347ac88 (alpha.14).
- Release v0.1.0-alpha.14 publicada (não pré-release) com Setup, ZIP portátil, data-3aff5eabe51bd301f00a3753.zip, INSTALL.md, runtime-current.json e SHA256SUMS.txt. Recibo em data/local/releases/v0.1.0-alpha.14/published.json.
- Build limpa (source_dirty falso), self-test do EXE com perfil isolado ok, e o atualizador seleciona e verifica a alpha.14 a partir da alpha.13.
- HANDOFF.md continua fora do Git.

### Release alpha.16 (30/11/2026): FPS em partida

- Usuário confirmou que o overlay derrubava o LoL de 200+ para ~130 FPS: captura contínua da tela inteira (~12,7/s, 73% de um núcleo; cada grab ~100 ms em partida, independente da área).
- Correção em tools/live/visual_collector.py + visual_evidence.py: tela inteira só com oferta/animação/tags/TAB (+2,5 s); fora disso, sonda do retângulo PROBE_BOX 2×/s e TAB pelo estado da tecla. Testes em tests/test_capture_probe.py (equivalência sonda × tela inteira nos fixtures reais). 314 testes ok.
- Publicada v0.1.0-alpha.16 (fix c666cd7, release 5a1ebb3, tag no origin), mesmo runtime 9ebd0fedaf2723c33c33268f. Build limpa, self-test ok, atualizador da alpha.15 encontra e verifica a alpha.16. Recibo em data/local/releases/v0.1.0-alpha.16/published.json.
- Falta confirmar o ganho de FPS em partida. Medido na alpha.16 em partida: overlay 18% de um núcleo (antes 73%), LoL 128%; usuário disse que "não resolveu muito".
- Medido em partida com a alpha.18 (01/12): LoL 193 FPS (relato do usuário), overlay 10% de um núcleo, ~1,9 capturas completas/s e 0,6 sondas/s em média; rerolls trocaram marcação sem piscar.
- Não commitado (03/12): passar o mouse numa carta abre a caixa de descrição no meio do painel; o detector via painel fechado + placar do TAB e apagava as marcações (relato ao vivo, Tristana, quadro real conferido antes de ser sobrescrito). visual_evidence.panel_state aceita o painel com a caixa (bordas de cima + bordas externas x=440/1482), só em quadro completo; offer_occluded() faz o CardTags não vencer o prazo de 2 s enquanto a caixa cobre as cartas. 166 quadros reais sem mudança de classificação; 321 testes ok. Loja: tem o mesmo fundo escuro do placar e mantinha capturas completas + OCR de TAB enquanto aberta; agora o placar só conta com TAB pressionado (visual_collector.tab_held, TAB_GRACE=0,5 s, também no probe). Placar em modo alternância (toggle) do LoL não é suportado — o overlay de TAB já exigia a tecla. 322 testes ok.
- Publicada v0.1.0-alpha.19 (feat c5c908f, release 0ad1f3d, tag no origin, runtime bdc2a7b0614fd5edccea6a53): títulos dos arsenais sem "Keitinha · " e com a popularidade do caminho no fim (`Ambessa · Lutador · 67%`; 405 de 449 com número). Arsenais 0998e7256d26f886a152ed72 (static-item-sets-7), runtime bdc2a7b0614fd5edccea6a53. Importação renomeia os antigos pelo UID. 319 testes ok; self-test ok (449 arsenais, títulos/ordem); updater alpha.18→19 verificado. A confirmar: títulos no menu da loja em partida real (corte de texto).
- Pendência adiada pelo usuário: numa escolha (03:18:40) a animação foi vista mas a carta não foi confirmada (card_id None); resolvida pelo ícone no TAB 7 s depois. Hipótese a confirmar: before_effect fica velho (>0,6 s) quando o mouse está sobre a carta antes do clique. Caso único; observar se repete.
- Publicada v0.1.0-alpha.18 (fix 3968ffe, release 5d8c30a, tag no origin; mesmo runtime): marcações das cartas não piscam mais — tools/live/card_tags.py mantém a marcação como reserva (troca só com OCR de outra carta, some após 0,6 s de painel fechado ou 2 s de face diferente sem confirmação); safety de 20 s em debug_overlay. 318 testes ok; replay real 11→3 remoções.
- Publicada v0.1.0-alpha.17 (fix d5dc3ab, release 83e2005, tag no origin), mesmo runtime: sonda a cada 2 s com rajada de 2/s por 20 s após subida de nível (API local), scoreboard limitado a 3 quadros completos/s, API a cada 1 s sem depender de quadro novo. 315 testes ok. Hipótese a confirmar: o custo vem de cada captura GDI forçar composição do quadro do jogo.

### Release alpha.15 (30/11/2026)

- Publicada v0.1.0-alpha.15 (commit c103b95, tag no origin; feat em 77fc15f). Assets: Setup, ZIP, data-9ebd0fedaf2723c33c33268f.zip, INSTALL.md, runtime-current.json, SHA256SUMS.txt. Recibo em data/local/releases/v0.1.0-alpha.15/published.json.
- Conteúdo: reserva `unfiltered` nos arsenais (449 conjuntos), itens ligados às cartas (até 3 ícones; 90 ícones do Data Dragon 16.22.1) e seletor/indicador AD · AP · Tanque (37 campeões com seletor).
- Build limpa, self-test do EXE ok, módulos novos no pacote, atualizador da alpha.14 encontra e verifica a alpha.15. 307 testes ok.
- Ainda não visto em tela: a prévia visual nunca foi conferida (usuário estava em partida) e não houve teste em partida real das novidades.

### Implementado, mas precisa validação real

- tools/live/tracking.py, offer_reader.py, visual_evidence.py, ocr_session.py: reconhecimento em camadas; smoke test 26.23 ainda pendente. Calibrado para 1920×1080; OCR depende de recursos do Windows.
- tools/items/watcher.py/import_sets.py: importador existe; validar escrita/loja e evitar execução concorrente com outro importador sem entender o conflito.
- tools/recommendation/keitinha_score.py: score calculado localmente e exibido; não é verdade universal.
- tools/data/patches.py e scripts de candidata: fluxo manual por patch, não scheduler/orquestrador completo.

### Agentes do Claude Code (03/12/2026, não commitado)

- `.claude/agents/`: `test-writer` (testes a partir da spec, grava `tests/test_spec_*.py`, não edita fora de `tests/`), `test-runner`, `rules-reviewer`, `data-auditor` (os três últimos só leitura).
- `.claude/settings.json`: `ask` para commit/push/tag/release, `pipeline.py build`, `data_pack build`, `build_windows`, ativação de candidata e coleta ARAMGG.
- Regra no CLAUDE.md: quem implementa não escreve os testes de comportamento.
- Primeiro uso (03/12): `tests/test_spec_keitinha_score.py`, 39 testes vindos de docs/data/keitinha-score.md, todos passando. A confirmar: sinal "−" (U+2212) vale −5?; população OP.GG incompleta = fonte ausente?; UI sempre com 1 casa decimal? Ainda faltam: troca de cartas adquiridas, cache/JSON por carta, rótulo Tk.
- Papéis (04/12): `rules-reviewer` = arquiteto de software (regras + desenho: fronteiras, contratos, desempenho em partida); `test-writer` = QA sênior (risco, partições/limites, negativos, estados, invariantes); `test-runner` = tech lead de QA (triagem, severidade, cobertura do diff, veredito; agora usa o modelo da sessão em vez de sonnet); `data-auditor` = engenheiro de dados (linhagem, contrato, qualidade, variação entre gerações, frescor; continua em sonnet). Os nomes dos arquivos não mudaram.
- Agentes criados no meio de uma sessão só ficam disponíveis na sessão seguinte. A restrição "só `tests/`" do test-writer é instrução, não bloqueio técnico.

## 7. Próximos passos

1. Acompanhar a alpha.14 nos PCs dos amigos (atualizador, OCR das cartas novas, importação dos 403 arsenais, alerta do Defender).
2. Se houver falha, guardar logs e comparar campeão, patch, fonte, geração e evidência antes de corrigir.
3. Revisar docs gerais com contagens antigas (ex.: docs/data/static-item-sets.md com 485 conjuntos).
4. Depois, decidir evolução de manutenção por patch. Até lá, notas são acompanhadas sob demanda; não há polling agendado.

### Plano aprovado (03/12): dados diários sem release do app (nada implementado ainda)

Decisões do usuário: job diário no GitHub Actions; ARAMGG diário com a chave como segredo do GitHub (exceção à regra de só digitar a chave); patch novo troca sozinho se passar nas checagens automáticas (sem teste em partida antes); app aplica dados novos entre partidas (recarregar sem reabrir); manter as 7 gerações de pesquisa mais recentes + a última de cada patch (cada uma ~2,5 GB; antes nada era apagado), pacotes do app por 14 dias; estado privado do job em releases de um repositório GitHub privado.

Parte 0 feita (03/12): branch ci/data-probe (commit 77844d6, workflow .github/workflows/data-probe.yml + tools/data/ci_probe.py). Run 47246334520 no ubuntu do GitHub: as 8 fontes (Riot, Data Dragon, ARAMKit, Blitz, OP.GG, arammayhem, LemonNation, ARAMGG config) responderam 200, sem bloqueio; 14 módulos de dados importam no Linux; coleta completa estimada ~28 min. ARAMKit publica release datada (16.23-20261202), arammayhem 20261203, ARAMGG config.json público com dataVersion (checagem grátis de novidade). Correções (relatório sem corpos; chave ecoada em qualquer resposta para o programa) e tests/test_spec_ci_probe.py (25 ok) enviados no commit 68c1bfc; run 47246689616 ok, relatório só com status/versões. Artifact antigo com corpos (run 47246334520) apagado. Segredo ARAMGG_API_KEY criado pelo usuário; run 47247124106 (workflow_dispatch) fez a requisição com crédito do GitHub: 200, custo 1, restantes 199 de 200; chave ausente do relatório. Parte 0 concluída.
Parte 1 implementada (04/12, não commitada): tools/launcher/data_updates.py (índice data-index.json na release fixa data-latest, download verificado — hash do zip, zip só com arquivos na raiz, arquivos contra o manifest — pasta do usuário data-packs/runs, staged → troca só com launcher 'connected'/'offline' e sem processo da partida, mantém o anterior); data_paths.active_pack escolhe o mais novo (source_metadata.created_at) entre o pacote do app e o baixado (baixados só no app instalado ou com ARAM_CARTINHA_DATA_UPDATES=1); launcher/overlay/retratos/watcher recarregam sem reabrir; linha 'Dados de DD/MM · <patch ARAMKit>' (data local) na página Atualizações. Checagem 20 s após abrir, a cada 3 h, retry 30 min. tests/test_spec_data_updates.py (67, test-writer); suíte completa 453 ok. Índice e pacotes ainda não existem no GitHub (parte 2).
Parte 2 implementada (04/12, não commitada, nada publicado): tools/release/publish_data.py (`python -m tools.release.publish_data [--runtime] [--publish] [--report]`). Checa o ZIP do runtime (não a pasta), padrão é teste; --publish só se tudo passa. Checagens sempre: formato suportado, todo campeão com arsenal, launcher = campeões, cartas nos dois idiomas. Contra o último publicado (baixado e verificado como o app): mais novo, nenhum campeão perdido, arsenais caem ≤5%, cartas ausentes ≤10%, linhas por fonte caem ≤10%, nenhuma fonte volta no tempo (data desconhecida não reprova). Limites exatos passam (comparação inteira). Índice 404 = primeira publicação; outro erro de rede aborta. Publica ZIP → data-index.json → remove ZIPs fora do índice (retenção 14 dias por created_at); min_app_version 0.1.0-alpha.20. Dry run no pacote atual bdc2a7b0: tudo ok (173 campeões, 449 arsenais, 276 cartas). Comparado ao pacote antigo f4dd79ea, 485→449 arsenais (−7,4%) reprovaria. tests/test_spec_publish_data.py (57, test-writer); suíte completa 510 ok. Primeiro --publish só faz sentido junto com a alpha.20 (app que lê o índice).
Fluxo de agentes (04/12): por parte, implementar → rules-reviewer → test-writer; test-runner só ao fim da feature inteira (partes 0–4); data-auditor a cada atualização de dados. rules-reviewer revisou as partes 1–2 (sem violação) e as correções foram feitas: publicar sem nada para comparar exige --first (índice ausente nunca pula checagens); assets sobem como next-<nome> e só então substituem o antigo; app rejeita pacote cujo created_at difere do índice; falha ao recarregar volta ao pacote anterior (rollback) e não reoferece a geração na sessão; created_at comparado como instante UTC (data_paths.instant). Specs: publish_data 78 ok, data_updates 95 ok. No job das partes 3/4 as checagens do auditor (pipeline verify, patches check, data_pack verify) entram como etapa determinística antes do publish_data; o agente em si roda localmente (Actions exigiria chave da API Anthropic, a confirmar).
Parte 3 implementada (04/12, não commitada, nunca rodada de verdade): `python -m tools.data.daily --aramgg-key-prompt [--publish] [--first] [--resume]`. Intake novo data/intake/daily-<UTC>; registro (estado, logs por passo, publish.json) em data/local/daily-data/runs/<nome>/, resumo em data/local/daily-data/latest.json; trava contra execução dupla. Passos: fetch 4 fontes públicas → ARAMGG (chave só no stdin do coletor) → condicionais ARAMKit → referências de itens (arammayhem, opgg, lemonnation) → pipeline build (baseline = última diária publicada, senão data/pipeline do projeto) → verify → derive_patch_candidate → verificação runtime×pesquisa → publish_data. Falha para o job (failed, --resume continua do passo); checagens reprovadas = checks_failed (final). Retenção em toda saída: 7 rodadas + a última completa de cada patch + atual e baseline; só pastas daily-*. Revisado pelo rules-reviewer (corrigidos: falha de rede na publicação vira failed retomável, retenção também em falha, stdin isolado, chave só quando o passo ARAMGG falta). Limitações: campeão novo exige atualizar research/launcher-assets do projeto à mão (tools/release/launcher_assets.py collect) — o job falha visivelmente até lá; o intake é semeado do projeto, então a ARAMGG é coletada inteira (~180 créditos) a cada dia enquanto a release dela diferir da do projeto; cada intake ~5 GB (7 rodadas ≈ 35 GB).
Parte 4 implementada (04/12, não commitada): .github/workflows/data-daily.yml (cron 10:00 UTC + disparo manual com publish/first; restaura estado → job com --publish → salva estado se publicou → resumo → keepalive via PUT enable (eficácia a confirmar) → artifact com logs 14 dias; cada secret só no passo que usa, checkout sem credencial). tools/data/ci_state.py: estado entre rodadas como release state-<rodada> (state.tar.gz + state.json com sha256) no repositório privado luishferreira/aram-cartinha-data-state (criado em 04/12 pela API, com autorização do usuário). Conteúdo: seed da intake (mayhem_data.fetch.SEED_PATTERNS/SEED_FILES) + launcher-assets + lista LemonNation (research/item-sources/2026-11-06/manifest.json) + JSONs do run de pesquisa (sem SQLite); ~67 MB, 3.215 arquivos; nunca inclui config versionada (data/config, export-exclusions). Retenção: 7 + mais nova de cada patch. Token DATA_STATE_TOKEN (fine-grained, só o repo privado, Contents RW) — o usuário vai criar. daily.py: nenhum passo herda segredos (só publish recebe GITHUB_TOKEN). rules-reviewer revisou e as correções foram feitas; specs ci_state + daily_job 124 ok. Falta: secret DATA_STATE_TOKEN, `python -m tools.data.ci_state bootstrap`, commit+push no master, disparo com first=true, data-auditor no pacote publicado, test-runner na suíte, release alpha.20 para o app consumir.
Partes: 0) teste de coleta num runner do GitHub (bloqueio de fontes, Linux); 1) app atualiza só dados (índice, download verificado, pasta do usuário, troca entre partidas, linha "Dados de … · patch"); 2) publicar dados sem release (índice + pacote numa release fixa, checagens automáticas); 3) job local de um comando; 4) GitHub Actions agendado (estado privado, segredos, retenção, alerta).

## 8. Problemas conhecidos

- Teste ingame 26.23 falta. OCR sintético/self-test não validam seleção real.
- Estatística OP.GG não publica patch em um endpoint; não atribuir patch 16.23 do catálogo a ela.
- Patches 16.xx e 26.xx não têm equivalência confirmada. ARAMGG inclui histórico; linhas históricas/trios não são live. Queue 450 é ARAM normal, excluída.
- 47 identidades arammayhem sem ID nativo: 44 marcadas retiradas, 3 ativas (shark_tempest, surge_field, yowch_my_coins). Conflitos availability/sourceStatus ficam separados; não são veto automático.
- 3.425 linhas de desempenho histórico ARAMGG e 314 trios históricos arquivados; interface live os exclui.
- Relações editoriais são hipóteses, não prova causal. Ausências/conflitos de disponibilidade exigem revisão; não inventar regras.
- Outro app como Blitz pode competir ao importar Arsenal. Proteções/backups existem, mas concorrência e resultado visual na loja precisam teste.
- Defender sinalizou alpha.13 como Trojan:Win32/Bearfoos.A!ml em mais de um PC; assinatura de editor ausente. Não sugerir desligar Defender.
- Overlay exige borderless; isso já explicou HUD ausente num PC amigo. Abrir depois da seleção pode perder importação.
- OCR calibrado para 1920×1080/PT-BR; outras resoluções/idiomas sem cobertura ampla.
- README e documentos antigos têm contagens/pointers desatualizados, como 485 conjuntos e geração 08/11. Para 26.23, preferir docs/data/patch-26.23.md, recibos e ponteiros atuais; revisar documentos gerais depois do smoke test.
- Preview/demo são simulados. Self-test não é partida nem validação de termos da Riot.
- Processo 26.23 não commitado; dados grandes são ignorados pelo Git. Conferir .gitignore e status antes de compartilhar.

## 9. Preferências do usuário

- Português claro, conciso e colaborativo; valoriza dados, evidências, incertezas e limites. Evitar texto na interface que explique o intuitivo.
- Avançar no trabalho autorizado sem repetir perguntas respondidas. Perguntar quando uma decisão mudar materialmente o escopo ou for necessária; fazer trabalho reversível antes de pedir decisão de publicação.
- Respeitar pedido de apenas analisar/desenhar sem implementar.
- Diferenciar observação, hipótese, correlação e causalidade; não inventar dados. Marcar dúvidas “a confirmar”.
- Mostrar dimensões originais das fontes mesmo com score próprio; popularidade importa e não pode duplicar tier OP.GG.
- Mayhem é aleatório: cobertura total é mais representativa que poucos campeões.
- Nunca usar Overwolf. Não contornar bloqueios HTTP; não capturar/injetar cliques globais.
- Não sugerir desligar Defender.
- Não fazer commit/push/release sem autorização explícita; usuário gerencia GitHub e pede essas etapas separadamente.
- Para mudanças visuais, prefere interface limpa e compacta; mostrar preview quando fizer parte da tarefa.


