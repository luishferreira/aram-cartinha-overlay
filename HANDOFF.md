# HANDOFF — Aram Cartinha Overlay

Atualizado em 29/11/2026.

## 1. Visão geral

Aplicativo privado para o usuário e amigos que jogam League of Legends, focado em ARAM Mayhem. Combina launcher pré-jogo, overlay, leitura automática de cartas, comparação de evidências, recomendações contextuais e importação de caminhos de itens para o Arsenal do cliente.

Builds de Arena, fases 1 e 2 (10/12/2026, não commitado). Desenho em `docs/arena/design.md`, seção "Builds de Arena".
- **Arsenal fica fora da v1:** os itens de Arena vêm com `displayInItemSets: false` no cliente. A build vai aparecer numa aba "Itens" do painel TAB.
- **Coleta:** a OP.GG também coleta o catálogo de itens (`/api/meta/items?hl=`). Se esse catálogo falhar, a rodada fica sem itens, mas a OP.GG continua.
- **Pesquisa:** esquema 3, com as tabelas `items`, `item_entries`, `item_entry_items`, `item_stats` e `item_scopes`.
  - O grupo de cada item vem do que a OP.GG e o ArenaSweats publicam, nunca da faixa do ID.
  - O item 0 da Blitz é excluído, e a exclusão fica registrada.
  - Se a leitura dos itens falhar, a pesquisa sai sem itens e as cartas seguem.
  - O runtime aceita os esquemas 2 e 3 e ainda não lê itens, então o pacote de cartas não muda.
- **Rodada nova:** `data/arena/intake/2026-12-10/`, com as 3 fontes completas.
  - A run `2026-12-10-e12284910569` está ok, mas **não foi ativada**.
  - Ela tem 191 itens: 48 prismáticos, 8 botas, 119 lendários e 16 sem grupo, sem conflitos.
- **Revisão e testes:**
  - O rules-reviewer foi aplicado.
  - O test-writer criou `tests/test_spec_arena_items.py` e ajustou `test_spec_arena_runtime/pipeline/acquire`.
  - Os 392 testes de Arena passam.
- **Fase 3 (10/12/2026, não commitada):** o pacote de runtime ganhou o esquema 2, com cartas e itens; o leitor do app abre os esquemas 1 e 2 (`champion_items`, `has_items`).
  - O canal publica as duas versões da mesma pesquisa numa única atualização do índice. O app novo ordena por data e depois por esquema (`channel.rank`), e as beta.5/6 continuam recebendo o esquema 1.
  - Portões de itens: `item_sources_present`, `items_in_catalog`, `item_rows` e `no_champion_lost_items`. O `first_items` só passa com `--first`, então **a primeira publicação com itens precisa de um disparo manual do workflow com `first`**, depois do push.
  - O job diário monta e publica os dois esquemas (`generations`).
  - Revisões: o rules-reviewer foi aplicado. O test-writer criou `tests/test_spec_arena_items_pack.py` e ajustou `channel/items/aliases`. Os 633 testes `test_spec_arena_*` passam.
  - Decisão do usuário: manter os itens. Um app com esquema 2 nunca volta para o esquema 1 (`channel.replaces`).
- **Teste do Arsenal na Arena (10/12):** três conjuntos "TESTE Arena A/B/C" foram gravados no cliente para todos os campeões, pelo `data/local/arena-qa/itemset_probe.py`. Resultado: só o B (todos os mapas) apareceu na loja, com os itens 22xxxx compráveis. Os três já foram removidos.
- **Limpeza feita a pedido do usuário:** apagados os arquivos antigos do Blitz `Config/Global/Recommended/!!!blitz-0.json` e `!!!blitz-1.json` (arsenais "Blitz: Crit Aphelios", que valiam para todo campeão).
- **Aba Arena no launcher (10/12, não commitada):** `tools/arena/launcher.py` mostra os 173 campeões por fonte (tier, média, top, 1º lugar, escolha, jogos), mais um detalhe com as três fontes. A janela importa só esse módulo, dentro de um try. Ainda sem cartas e sem build. Os testes novos são `test_spec_arena_launcher.py` e o de isolamento atualizado; os 692 `test_spec_arena_*` passam. A janela só foi medida (layout cabe), nunca vista na tela.
- **Próximo:** fase 4, a aba Itens no painel TAB. A suíte completa (test-runner) roda no fim da feature.
- **Ideia do usuário, decisão pendente:** uma aba Arena no launcher, com campeões por fonte, melhores cartas, build e depois duplas (`synergies`/`teammates`/"Best partners"). Para isso o launcher teria que importar um módulo de Arena, o que muda a fronteira entre Mayhem e Arena.

Testes (10/12/2026, commit 67e7b29), liberados pelo usuário:
- Suíte completa: 1631 testes, todos ok depois da correção do `tree_snapshot` (o tamanho de pasta no NTFS oscila); 8 pulados.
  - 6 de janela só rodam com `ARAM_CARTINHA_GUI_TESTS=1`; com a variável, passaram.
  - 2 de atalhos (`test_overlay_hotkeys`) ficaram sem validar, porque o app instalado segurava Ctrl+F8/F9.
- Self-test da beta.6 ok (`data/local/launcher-qa/release-beta6-self-test.json`). O pacote de Arena embutido abre verificado.
- A confirmar: o commit b419752 reescreveu `test_spec_overlay_redesign.py` junto com o código (cobertura fora do cabeçalho); falta uma revisão independente do test-writer.

Release **v0.1.0-beta.11** (11/12/2026): ofertas de itens na tela de cartas da Arena (5d85a8c; versão bce30b6; tag no origin). A suíte completa deu 2166 testes, ok, 8 pulados; o self-test ficou ok (`data/local/launcher-qa/release-beta11-self-test.json`).

**Ofertas de itens na tela de cartas (11/12, commitada em 5d85a8c):** na Arena, a oferta de itens prismáticos e lendários em cartas passa a ser lida e a ganhar uma etiqueta por fonte, como as cartas. Os itens entraram no índice de nomes com ID `item:<id>`, e as linhas vêm de `panel.item_offer_rows`.
- Validado com as ofertas reais dos logs da beta.9: 10 de 16 lidas.
- A regra de sufixo tira só dois itens do índice: 4011 Espada da Alvorada Florescente e 228002 Chapéu Mágico de Wooglet. São recompensas de carta, então não aparecem como oferta.
- A etiqueta ficou com 350 px e a coluna do selo com 5 caracteres; a mais larga medida foi de 347 px.
- O rules-reviewer foi aplicado. O test-writer criou `tests/test_spec_arena_item_offers.py` (39 testes) e todos os testes de Arena passam. Detalhes em `docs/arena/design.md`, "Ofertas de itens".
- Ideia do usuário em aberto: apagar o selo de tier quando a amostra é pequena (corte nosso, por exemplo menos de 100 jogos, a decidir).

Release **v0.1.0-beta.10** (11/12/2026): aba Itens no painel TAB da Arena e arsenais de Arena (2325bdb; versão 68b0dcb; tag no origin).
- A suíte completa (test-runner) deu 2127 testes, 0 falhas e 8 pulados: 6 de janela e 2 de atalhos, que o app instalado segurava. O self-test ficou ok (`data/local/launcher-qa/release-beta10-self-test.json`), e `item_sets`/`panel`/`overlay` estão no PYZ.
- O build embute o pacote de Arena c2f6c398 (esquema 1); o app baixa o c3f6206e (esquema 2) pelo canal.
- A nota da release avisa que os arsenais de Arena estão em teste. O primeiro teste real não importou, e o diagnóstico segue em segundo plano (`<scratch>/arena_sets_debug.py`). Ele roda num processo separado do app, então a `COLLECTION_LOCK` não vale entre os dois. Se ambos gravarem, a checagem de concorrência e a comparação de conteúdo evitam a perda de conjuntos.
- Pendente: o spec do lado Mayhem da trava (`Importer.sync`/`restore` esperam a `COLLECTION_LOCK`), sugerido pelo test-runner.

Anterior: release **v0.1.0-beta.9** (10/12/2026): a Arena passa a detectar ofertas de prata e ouro (815a407; versão c38ef2a; dublês de teste aab2d5d, tag no origin). Antes, as bordas das cartas da Arena ficavam alguns px fora dos pontos do Mayhem, e só o brilho das prismáticas passava.
- Sem suíte completa e sem self-test, porque o usuário estava entrando em partida. Rodaram os testes sem janela da área (Arena, visual, ofertas e coletor): OK. A função nova está no PYZ.
- Validado em dois replays 1080p do usuário (`Videos/obs/Replay 2026-12-10 19-41-11` e `20-00-33`): itens, bigorna de prata e cartas de ouro com estrela de nível. A estrela não muda a geometria. As únicas falhas eram quadros com a webcam do OBS sobre a carta 1.
- Teste dos arsenais na Arena (fila nova 1750 "Arena 3x6", `CHERRY`, mapa 30): só aparece o conjunto com todos os mapas. Os conjuntos presos ao mapa 30 não aparecem. Os itens de Arena (22xxxx) aparecem e dá para comprar. Os conjuntos de teste já foram removidos, com backup em `data/local/arena-qa/itemset-probe/`.
- Pendente: confirmar a beta.9 numa partida real de Arena; suíte completa e self-test quando o usuário liberar; e a ideia de importar arsenais de Arena (todos os mapas, criados ao entrar na partida de Arena e apagados ao sair).

**Arsenal da Arena (10/12, não commitado):** `tools/arena/item_sets.py` grava três conjuntos ("Arena · OP.GG/ArenaSweats/Blitz", só botas e lendários, para todos os mapas) na seleção de Arena e os remove fora dela. O casco liga o módulo por `tools.arena.overlay.start_item_sets`. Há uma trava nova, `tools.items.lcu.COLLECTION_LOCK`, segurada também pelo `Importer` do Mayhem (`sync` e `restore`), sem mudar o resultado dele.
- Dry-run contra o cliente, com o pacote de esquema 2 montado no scratch (a4b90752): 173 de 173 campeões com 3 conjuntos, todos os IDs no catálogo do cliente. Nada foi gravado.
- **Ainda não funciona no app:** nenhum pacote de esquema 2 foi publicado nem ativado. Antes, falta a primeira publicação com itens (disparo manual com `first` e data-auditor). Até lá o módulo registra `no_item_data`.
- O rules-reviewer foi aplicado: thread protegida, trava compartilhada, nada removido com a sessão ilegível, runtime fechado, checagem mais espaçada no jogo. Desenho e riscos estão em `docs/arena/design.md`, "Arsenal".
- Primeiro teste real (10/12, a partir do projeto, com o pacote do scratch): não importou. O watcher ficou em `idle`, sem erro e sem registrar o que leu. Hipótese, a confirmar: a leitura do campeão na seleção da fila 1750. Há um runner de diagnóstico em segundo plano (`<scratch>/arena_sets_debug.py`, log `arena-sets-debug.jsonl` e `arena-champselect-snapshot.json`) esperando a próxima seleção de Arena.
- A loja da Arena vende na "Bigorna" os itens genéricos da OP.GG (220001–220007, por exemplo "Item Lendário de Tanque", 2250). Hoje eles ficam fora dos arsenais por não terem grupo; podem entrar depois.

**Primeira publicação de Arena com itens (11/12/2026 ~01:13Z):** dispatch do `arena-data-daily.yml` com `publish` e `first` (run 48686215924, success). O índice agora tem `c3f6206e` (esquema 2, 11,3 MB) e `434706af` (esquema 1), da pesquisa `daily-2026-12-11-ea237407ac91`, e ainda `de18da3e`. O data-auditor achou o pacote saudável:
- os hashes conferem, e os dois esquemas trazem as mesmas cartas;
- 173 campeões com cartas e itens nas três fontes; 191 itens, 0 conflitos;
- a beta.9 escolhe o `c3f6206e`.

Alertas leves:
- o item 226660 vem sem `name_en`;
- 16 itens ficam sem grupo, entre eles os genéricos 22000x da Bigorna;
- a Blitz publica sem `position`;
- a exclusão da fila 450 não dá para verificar no pacote (a confirmar);
- as botas da OP.GG subiram de 1.005 para 1.153 entradas em relação à pesquisa de 10/12 (a confirmar).

**Aba Itens no painel TAB da Arena (10/12, não commitada):** abas "Cartas | Itens" no `ArenaPanel`, com `panel.best_items` por fonte. Revisada, e os ajustes do revisor foram aplicados: grupo "Sem grupo" na Blitz, `when` em português, `covered` pelas linhas. Medida numa janela oculta: no máximo uns 780 px de altura e dentro dos 330 px de largura. Com o pacote atual de esquema 1 ela mostra "ainda não tem builds"; só ganha conteúdo depois da primeira publicação de esquema 2.

Anterior: release **v0.1.0-beta.8** (10/12/2026): colunas da aba Arena ordenáveis pelo cabeçalho, OP.GG primeiro (f3ba3ab, release f21d626, tag no origin). Build limpo na worktree lol-overlay-beta7 (source_dirty false), mesmos pacotes da beta.7; suíte 2009 testes ok (8 pulados); self-test ok (`data/local/launcher-qa/release-beta8-self-test.json`). Recibo em data/local/releases/v0.1.0-beta.8/published.json. https://github.com/luishferreira/aram-cartinha-overlay/releases/tag/v0.1.0-beta.8

Anterior: release **v0.1.0-beta.7** (10/12/2026): aba Arena no launcher. https://github.com/luishferreira/aram-cartinha-overlay/releases/tag/v0.1.0-beta.7
- Commits 395fcae (itens de Arena: pesquisa, pacote e canal), 3c021ba (aba Arena) e 7debdea (versão), com tag no origin.
- Build limpo na worktree C:/Projects/lol-overlay-beta7 (source_dirty false). Embute o pacote do Mayhem 234417d3 e o de Arena c2f6c398 (esquema 1, sem itens).
- Suíte completa 1964 ok, 8 pulados (6 de janela, 2 de atalhos ocupados). Self-test ok (`data/local/launcher-qa/release-beta7-self-test.json`). `tools.arena.launcher` está no PYZ.
- Recibo em data/local/releases/v0.1.0-beta.7/published.json; script data/local/launcher-qa/publish-beta7.py.
- Pendente: ver a aba na tela; a primeira publicação de Arena com itens (disparo manual com `first` + data-auditor); remover as worktrees beta2, beta3, beta5 e beta7.

Dados de Arena publicados (10/12/2026): primeira publicação do canal `arena-data-latest`.
- Execução 48467206552 do workflow `arena-data-daily.yml`, disparada com `first`. Sucesso em cerca de 15 min, e as três fontes responderam a partir dos runners do GitHub.
- Pacote `de18da3eac36a461cf000862` (5,8 MB), da run `daily-2026-12-10-036a0fd9c59b`. O download foi verificado com o código do app (stage, activate e open).
- O data-auditor achou o pacote saudável: contagens e identidades iguais às da `c2f6c398` embutida, sem órfãos nem nulos, e a carta 393 continua juntada.
- Alerta do auditor: o rótulo de patch da Blitz oscila entre coletas sem mudança de dado (11 campeões voltaram de 16.24 para 16.23 com o mesmo `source_date`). É hipótese de cache ou do endpoint, a confirmar.
- O app (beta.5/6) troca para esse pacote sozinho, fora da partida. A próxima execução agendada é às 11:00 UTC.

Estado em 10/12/2026: release mais recente **v0.1.0-beta.5**, a primeira com Arena.
- Commits 9698704 (feature) e c1774d4 (release), com tag no origin. https://github.com/luishferreira/aram-cartinha-overlay/releases/tag/v0.1.0-beta.5
- Build limpo na worktree C:/Projects/lol-overlay-beta5 (source_dirty false). Embute o pacote do Mayhem bdc2a7b0 e o pacote de Arena c2f6c398.
- A pedido do usuário, saiu **sem a suíte completa e sem o self-test** (o self-test abre Tk oculto). Rodaram os testes de Arena e do coletor sem janela. O zip foi inspecionado: pacote de Arena presente, módulos tools.arena no PYZ, nada local.
- Recibo em data/local/releases/v0.1.0-beta.5/published.json; script data/local/launcher-qa/publish-beta5.py.
- Fora do commit: as alterações da outra sessão (score_caption, testes do Keitinha e do overlay, docs de score, .claude/skills) e o workflow `.github/workflows/arena-data-daily.yml`. O workflow ficou de fora para não começar a rodar agendado sem a primeira publicação (`first`).
- Pendente: conferir em partida real de Arena; suíte completa e self-test quando o usuário liberar; remover as worktrees beta2, beta3 e beta5.

Anterior: release **v0.1.0-beta.4**. Commit f29d034, tag no origin; a feature está em 8837424 e lê ofertas de quatro cartas. O build é limpo, feito em worktree separada (já removida), com source_dirty false e o mesmo pacote bdc2a7b0. Self-test ok, e o ocr script empacotado tem a faixa de 4 cartas. O atualizador da beta.3 encontra a beta.4 e o SHA confere. Recibo em data/local/releases/v0.1.0-beta.4/published.json. Ainda não foi conferida em partida real de quatro cartas. Anterior: **v0.1.0-beta.3** de 07/12 (commit 0e3e01c, tag no origin): overlay de partida redesenhado (50edc5b), mesmo pacote de dados bdc2a7b0. Build limpo em worktree C:/Projects/lol-overlay-beta3 (source_dirty false), self-test ok (data/local/launcher-qa/release-beta3-self-test.json), demo do executável sem ui_error (layout compact-v2), atualizadores da beta.1 e da beta.2 encontram a beta.3. Suíte antes do commit: 1050/1053 (falha só do Python do ambiente em test_spec_daily_job; 2 atalhos pulados porque o app instalado segurava Ctrl+F8/F9); no commit limpo, 262 testes de overlay/launcher/score ok. Recibo em data/local/releases/v0.1.0-beta.3/published.json; script data/local/launcher-qa/publish-beta3.py. Pendente: conferir a beta.3 em partida real; remover worktrees lol-overlay-beta2 e lol-overlay-beta3.

Anterior: **v0.1.0-beta.2** (commit 98a552e, tag no origin): launcher redesenhado (92d1475), overlay e dados iguais à beta.1 (pacote embutido bdc2a7b0). Build limpo em worktree separada C:/Projects/lol-overlay-beta2 (source_dirty false), self-test ok (data/local/launcher-qa/release-beta2-self-test.json), atualizador da beta.1 encontra a beta.2 com Setup e SHA256SUMS. Suíte 895: 894 ok, 2 pulados; test_spec_daily_job.test_no_command_targets_project_active_data falha só quando rodada com o Python de data/local/windows-build-env (o teste vê o interpretador dentro de data/); com o Python do sistema passa. Recibo em data/local/releases/v0.1.0-beta.2/published.json; script data/local/launcher-qa/publish-beta2.py. Pendente: conferir a beta.2 em seleção/partida real; remover a worktree depois.

Anterior: **v0.1.0-beta.1** (commit 138f7cd, tag no origin; primeira beta, no lugar da alpha.20 planejada). Traz a atualização de dados sem release (data-latest), correções de cartas/loja (edea2d4) e tudo até a alpha.19. Build limpo em worktree separada (source_dirty false; pacote embutido bdc2a7b0), self-test ok, executável baixou e passou a usar o pacote publicado 2b40a169 (447 arsenais), atualizador da alpha.19 encontra a beta.1 e confere o SHA. 895 testes, 0 falhas, 2 atalhos pulados. Recibo em data/local/releases/v0.1.0-beta.1/published.json. Pendentes: commit da seção Verificação de docs/releases/v0.1.0-beta.1.md (já está no corpo da release); corpo da release data-latest ainda cita "alpha.20" (o código novo só usa o texto ao criar a release); conferir a beta em partida real. MIN_APP_VERSION dos pacotes continua '0.1.0-alpha.20' (versão que nunca existiu, mas fica entre alpha.19 e beta.1, então funciona). Anterior: alpha.19 (commit 0ad1f3d: popularidade nos títulos dos arsenais, sem prefixo Keitinha); patch 26.23 entrou na alpha.14. O usuário relatou o teste em partida; ingame_smoke registrado no workflow (recibo data/patches/26.23/reviews/ingame-smoke.json, sem logs anexados). Próximo foco: conferir a alpha.15 em partida (itens por carta, seletor de build, arsenais recuperados).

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
- tools/ui/theme.py: tokens de cor, tipo e espaçamento em três camadas (valor, papel, componente). Hoje só o launcher usa; o overlay mantém as próprias constantes até o redesenho dele ser agendado.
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
- Painel de quatro cartas: o usuário pediu em 07/12 e o suporte está implementado em 08/12, sem commit. O detector lê as duas assinaturas na mesma sonda, sem captura extra. A geometria fica em `tools/live/offer_layouts.py`. O layout segue para o OCR (faixa x 240–1680), o leitor, as marcações, a detecção da escolha e o overlay (4 colunas em Comparar fontes/Notas). Prévia: `--demo --demo-four`. Spec em `tests/test_spec_four_card_offer.py` (54, sendo 6 de UI que só rodam com `ARAM_CARTINHA_GUI_TESTS=1`) e `tests/test_spec_four_card_collector.py` (31). Suíte completa com UI: 1128 testes ok, 2 atalhos pulados. Fixture real em `tests/fixtures/four-card-offer/`. Calibrado só com um print real. Faltam o hover, a animação de escolha, a posição dos combos ante os botões desse painel e confirmar o `gameMode` dessas partidas pelo evento `match_mode`, porque o OCR só roda com KIWI. Detalhes em docs/debug-overlay.md.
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

### Redesenho do launcher (04/12/2026, commit 92d1475, publicado na v0.1.0-beta.2)

- Revisões de design publicadas como artifacts: v1 (stop-slop + leitura das telas) https://claude.ai/artifact/XQV55z656HqwpbDSj4WRqu e v2 (ui-ux-pro-max: contraste, estados, cor não pode ser o único sinal) https://claude.ai/artifact/K3kT4mxQDuZXCvK61EeswH. Skills instaladas em .claude/skills/: stop-slop, ui-ux-pro-max, design-system (não commitadas, junto com skills-lock.json).
- Decisão do usuário: implementar só o launcher agora; o overlay de jogo fica intocado enquanto os dados in-game mudam.
- Feito: tools/ui/theme.py; escala única de tier (S ouro, A verde, B azul, C lilás, D cinza); cabeçalho "Cartinha" sem breadcrumb, abas com sublinhado, "Sair do app" discreto e separado; selo de importação com texto por estado ("Arsenais de <campeão> prontos"); banco na ordem da LCU com contorno verde + "↑" para quem supera o seu campeão na mesma fonte (state.outranks: tier melhor ou mesmo tier com WR exibido maior; tier ausente/desconhecido nunca marca); porcentagens com 1 casa; fontes em grade (nome, tier, WR, patch); caminhos de build também na seleção; aba Atualizações compacta, botão desabilitado legível; foco de teclado visível; mínimo de 9 pt.
- rules-reviewer: sem violação; correções feitas (fins de linha LF, tier desconhecido, WR comparado como exibido, frame da grade sem índice). tests/test_spec_launcher_redesign.py (93, test-writer) achou tier com sufixo inválido ('Sx', 'S++') contando como S; corrigido com theme.known_tier. test_launcher_ui ajustado para 1 casa. Suíte completa 776 ok (test-runner: pronto com ressalvas; sem teste para fonte mínima, borda de foco, fallback da Bahnschrift). Os testes de janela pulam sem dados locais.
- Falta: conferir com um campeão de muitos caminhos na janela mínima 1000×680; abrir em seleção real. Redesenho do overlay feito em seguida (seção abaixo).

### Redesenho do overlay (06/12/2026, commit 50edc5b, publicado na v0.1.0-beta.3)

- Pedido do usuário: implementar toda a nova versão da UI depois de os dados estabilizarem. Base: revisão v2 (artifact K3kT4mxQDuZXCvK61EeswH).
- Feito: overlay lê tools/ui/theme.py (fundo quase preto 0,92, escala de tier única, mínimo 9 pt); cabeçalho com Keitinha Score inteiro em destaque, quatro tiers com sigla, "Pick #26/215", "AP ▲11,8"; estados lendo / carta sem leitura / base falhou; faixa de combo em uma linha com chip e altura igual nas três cartas; Comparar fontes agrupado (uma casa, melhor valor em negrito só na mesma fonte; AM por raridade e conjunto sem destaque; rodapé); Observações → "Notas" em tabela, incompletos agrupados; botões fixos "Fontes"/"Notas"; seletor de build diz o motivo da escolha automática; painel lateral sem legenda/atalhos fixos (legenda só nas 3 primeiras partidas, legend-hint.json no perfil; fixa no launcher, aba Atualizações); carta incerta cinza com "?". Log layout compact-v2.
- Decisão do usuário: destaque dourado no maior Keitinha Score da oferta (valor exibido; empate ou menos de dois scores não marcam). Regra em keitinha_score.highest_score_slot; registrada em docs/architecture-decisions.md e keitinha-score.md.
- rules-reviewer: corrigidos chaves únicas na comparação, quadro preparado com as três cartas (prepare), percent único em source_cards (places), erro de base × erro de carta, docs. tests/test_spec_overlay_redesign.py (test-writer, 158) + asserções de apresentação atualizadas em 5 arquivos (em test_spec_keitinha_score só o método test_comparison_keeps_score_and_original_tiers; o resto do arquivo tem alterações de outra sessão).
- Falta: conferir em partida real 1080p (cortes, legibilidade, faixa vazia cobrindo o jogo); perguntas abertas do test-writer (dourado da marca × dourado do "Falta"; nota editorial literal × "Outras citadas").

### Limpeza da suíte de testes (06–07/12/2026, não commitada)

- Feito: removidos testes espelho (constantes, literais, argv, cópias de allowlist), duplicados e fracos; argv do job diário agora é validado pelo argparse real de cada alvo; `tests/test_keitinha_score.py` apagado (casos úteis migrados para `test_spec_keitinha_score.py`); classe que fazia 3 builds reais de 2,6 GB trocada por intake sintético (cobre exclusão de arammayhem/opgg/blitz); regras de texto da UI testadas em funções puras + um teste com janela por superfície; um Tk por classe nas quatro suítes de UI.
- Referência nova: suíte completa 1043 testes em ~99,5 s (antes ~1065 em ~122,7 s), 0 falhas; 2 pulados em test_overlay_hotkeys quando Ctrl+F8/F9 já está registrado (rodar com overlay/launcher fechados). UI: 207 testes, verdes em duas ordens de módulo.
- Testes com janela Tk minimizam o LoL borderless: não rodar a suíte completa nem arquivos de UI enquanto o usuário joga. O usuário dispensou o auto-skip quando o jogo está aberto.
- Fragilidades conhecidas na suíte antiga, não corrigidas: "173" campeões fixo em test_launcher, test_launcher_ui, test_static_item_sets, test_runtime_data_pack e test_offline_bench; Yi com paths==5/6 conjuntos contra o pacote ativo; pacote histórico e fixtures gitignored sem skipUnless; teste duplicado em offer_reader (`test_unknown_name_is_not_replaced_by_nearest_card`); argv com Bypass em ocr_session; `test_system_process_returns_output...` em installed_paths.
- Perguntas abertas: `' a+ '` vale A+? ordem dos componentes do Keitinha é requisito? `--first` deve chegar ao publish com publish=False? ARAMGG pode ser excluída no job diário? rótulos exatos das 5 linhas de Comparar fontes não citadas na doc? vale teste real do `window.json` (layout compact-v2)? CLAUDE.md ainda cita `tests.test_keitinha_score` (agora `tests.test_spec_keitinha_score`).

### Modo Arena, fase 1: aquisição (09/12/2026, não commitado)

- Desenho e decisões em `docs/arena/design.md`. A Arena fica separada do Mayhem em config, intake, runs, runtime, pacote, código (`tools/arena/`), IDs e testes.
- Fontes automáticas: Blitz (`arena_champion`), OP.GG (rotas de Arena do app desktop) e ArenaSweats (HTML, permitido pelo robots).
- Fora da coleta automática:
  - METAsrc: responde 403 a cliente HTTP e o robots bloqueia `/api/`.
  - Arena Assistant: os termos proíbem scraping. O usuário pediu autorização ao autor pelo Discord e aguarda resposta.
  - U.GG: sem dados de Arena hoje e atrás da Cloudflare.
  - LoLProfile: só tem estatísticas globais.
- Coletor `python -m tools.arena.acquire --round <data>`.
  - Rodada `data/arena/intake/2026-12-09/` completa:
    - 173 campeões na OP.GG 16.23, na Blitz e no ArenaSweats 26.24;
    - a Blitz mistura patches entre campeões: 108 no 16.24 e 65 no 16.23;
    - 88 IDs do catálogo sem dados na Blitz.
  - Rodada `smoke-test` é descartável.
- Revisado pelo rules-reviewer, correções aplicadas. Testes `tests/test_spec_arena_acquire.py` e `tests/test_spec_arena_isolation.py`: 53 ok.
- Fase 2 (pipeline de pesquisa): `tools/arena/adapters.py` + `tools/arena/pipeline.py` (`build`/`verify`/`activate`/`status`, separados). **Run ativa: `data/arena/pipeline/runs/2026-12-09-6d146f0e58c9/`**:
  - 173 campeões nas três fontes, 246 cartas e 393.826 números;
  - 0 erros e 0 avisos.
  - Carta 393 ("Quest: Icathia's Fall" no ArenaSweats × "Icathia's Fall" na OP.GG) juntada por alias explícito decidido pelo usuário, em `data/config/arena/identity-aliases.json` (versionado).
  - Revisada pelo rules-reviewer (pipeline e aliases) e auditada pelo data-auditor; runs anteriores preservadas.
- Sugestão do revisor, pendente do usuário: incluir `tools.arena.acquire`, `tools.arena.pipeline build` e `tools.arena.pipeline activate` nas confirmações de `.claude/settings.json`.
- Fase 3 (runtime): `tools/arena/runtime.py` (`build`/`verify`/`activate`/`status`) e leitor do app `tools/arena/runtime_reader.py`, que usa só biblioteca padrão e não importa coleta nem pipeline. **Geração ativa: `data/runtime-arena/runs/c2f6c3980fa33bce836e267e/`**:
  - 14 MB, com todos os valores da pesquisa sem alteração;
  - ausência numa fonte = sem entrada, nunca zero;
  - auditada pelo data-auditor e revisada pelo rules-reviewer.
  - O `code_fingerprint` do pipeline agora cobre só `adapters.py`, `pipeline.py` e `common.py`.
- Fase 4 (app único, decisão do usuário): toda fila `gameMode` CHERRY é Arena. O LCU listou a 1740 "Arena da Bravura" como disponível; 1700/1710 estão desativadas.
  - `tools/arena/mode.py`, `panel.py` e `overlay.py`.
  - Costura só em `tools/live/debug_overlay.py` (`note_live`/`show_arena`), em `tools/live/visual_collector.py` (uma chamada) e em `tools/launcher/state.py`/`window.py` (estado `arena`). Registrada em `docs/architecture-decisions.md`, com o teste de isolamento atualizado.
  - Na partida, o TAB mostra o painel de Arena: melhores cartas do campeão, uma fonte por vez, 4 por raridade, sem score.
  - Revisado pelo rules-reviewer; testes em `tests/test_spec_arena_panel.py`.
  - **Não verificado na tela:** o usuário pediu para não abrir janelas. Também não rodaram a suíte completa nem os testes Tk.
- A confirmar: se o histórico do Mayhem deve ignorar partidas CHERRY (o tracker as registra); a fila 3270 "ARAM: Desordem" (KIWI) existe e o app só reconhece a 2400.
- Leitura das ofertas de Arena: a tela é idêntica à de 3 cartas do Mayhem, segundo o usuário. O coletor lê os títulos contra o índice de nomes do pacote de Arena e mostra uma etiqueta por carta com uma linha por fonte. Nada da Arena entra no ledger, no tracker nem nas etiquetas do Mayhem.
  - Revisado pelo rules-reviewer, com dois bloqueantes corrigidos (identidade incerta no índice; API local falhando mandava a oferta ao Mayhem).
  - Leituras falhas são registradas como `arena_offer_unread`, para calibração.
  - **Não verificado na tela nem em partida real.**
- Canal de dados de Arena (fase 5), separado do Mayhem:
  - release `arena-data-latest`, loja `arena-data-packs`;
  - código em `tools/arena/channel.py`, `publish.py` e `daily.py`;
  - workflow `arena-data-daily.yml`.

  Detalhes em `docs/arena/design.md`, seção "Canal de dados".
  - O instalador embute o pacote de Arena ativo, como opcional (decisão do usuário, 10/12). A costura foi ampliada só para `build_windows.py` → `tools.arena.channel`. Sem pacote válido, o build segue só com o Mayhem (`arena_skipped`). O instalador apaga `{app}\data\runtime-arena` antes de cada atualização. O `--self-test` não cobre a Arena.
  - Revisado pelo rules-reviewer, sem bloqueantes.
  - Publicação e app testados offline: a simulação dá ok e o zip tem 5,6 MB.
  - **Nada publicado; o workflow não foi rodado.** A primeira publicação precisa de dispatch com `first`, por pedido do usuário.
  - Sugestão do revisor, a decidir pelo usuário: pôr `tools.arena.publish --publish` e `tools.arena.daily --publish` na lista de confirmação do `.claude/settings.json`.
- Próximo passo: jogar uma Arena com o app aberto (painel no TAB, etiquetas na tela de cartas) e mandar o log ou prints para calibrar; publicar o primeiro pacote de Arena quando o usuário pedir.

### Build provável no launcher (10/12/2026, não commitado)

- O texto "Caminhos de build" virou o cartão **Build provável** (`tools/launcher/builds.py`), na consulta e na seleção. Na seleção, o cartão fica numa coluna do meio, entre métricas e feitiços, e cabe em 1000×680.
- **Conteúdo do cartão:**
  - Chips com todos os caminhos e a popularidade do título da loja.
  - Para o caminho escolhido:
    - **Início**.
    - **Núcleo** na ordem de compra.
    - **Botas**: a bota real mais comum, com % e a % de "sem botas".
    - **Depois**: os 3 `laterItems` de maior amostra.
  - Nota com o patch e o n de partidas da rota.
- **Escopo:**
  - A rota é a mesma do arsenal (`static_sets.main_route`).
  - As % são parcelas individuais das partidas da rota. Não é uma build conjunta de 6 itens e não tem ordem de slot.
  - O ARAMKit não publica slot por caminho, e os slots gerais do campeão misturam caminhos. Detalhes em `docs/launcher.md` § Build provável.
- **Dados:**
  - `launcher.json` ganha `path_popularity`, `builds` e `item_names`. O nome em pt-BR vem do `item.json` fixado da Riot.
  - Pacote antigo sem `builds` mostra só os chips, sem afirmar "sem rota".
  - 396 builds em 173 campeões. Os 53 caminhos sem ARAMKit ficam sem build.
- **Ícones:** `launcher_assets items --version 16.22.1` baixou os ícones que faltavam (134 itens no manifesto). Rodar com `PYTHONPATH=data/local/overlay-deps` por causa do Pillow.
- **Pacote de runtime:** regenerado localmente (`data_pack build` e `verify` ok). Nada publicado.
- **Revisão e testes:**
  - O rules-reviewer foi aplicado.
  - `tests/test_spec_probable_build.py` tem 57 testes.
  - Em `test_spec_launcher_redesign.SelectShowsBuildPaths`, a leitura passou a ser `.summary`.
  - Na suíte completa, os únicos erros eram esses dois testes, já ajustados. A rodada final focada dá 142 OK.
- **A confirmar:**
  - Visual numa seleção real de Mayhem.
  - Itens exclusivos entre si: o catálogo não traz grupos únicos, então não são filtrados.
  - O job diário não roda `collect_items`. Item novo de patch aparece com "?" até alguém coletar de novo.
- **Publicado (10/12):** os 44 ícones novos entraram no estado da nuvem (`state-daily-20261210-1144`), e o run 48538608740 publicou a geração `6fee4ea7d5caa6a2e5de1137` (16.23), já com builds. A ref. de itens do OP.GG ficou degradada. O data-auditor não foi rodado sobre esse pacote, e o app instalado mostrando as builds ainda está a confirmar.
- O run agendado de 10/12 00:41Z falhou no `build` com "Validation rejected publication" (2 erros). A causa não foi investigada.

### Job diário: refazer só o que falhou (10/12/2026, não commitado)

- **`--only` com lista** (`daily.py`):
  - Fontes aceitas: `aramkit`, `opgg`, `blitz`, `arammayhem`, `aramgg` e `items:*`. `aramkit` traz as condicionais. `items:*` exige `aramkit` ou `blitz`, as fontes que mostram troca de patch.
  - O fetch coleta só as fontes públicas escolhidas. As demais mantêm o último pacote e ficam declaradas stale.
  - Uma fonte escolhida que falha, inclusive dentro de um fetch que deu 0, deixa a rodada `failed` sem fallback, e o `--resume` repete só ela.
  - Registros antigos com `only='aramgg'` continuam valendo.
- **Retomada na nuvem** (`ci_state.py` e workflow):
  - Uma rodada `failed`, ou `running` por timeout do passo de coleta (130 min, contra 150 do job), é salva como release `partial-<rodada>` com a coleta e o registro, sem as saídas geradas.
  - Fica só um parcial; uma publicação apaga os parciais.
  - O input `resume` restaura o estado e o parcial e continua da etapa que falhou. O build e as etapas seguintes rodam de novo, com a `data/config` do checkout.
  - A retomada é recusada se outro estado foi publicado depois.
  - O input booleano `only_aramgg` virou o texto `only`.
- **Doc e testes:**
  - Doc em `docs/data/aramgg-api.md`.
  - O rules-reviewer foi aplicado.
  - `tests/test_spec_daily_partial_resume.py` tem 95 testes e pegou um bug (`--only aramkit` normalizado duas vezes), já corrigido.
- **A confirmar:**
  - O workflow ainda não foi exercitado no GitHub; o tamanho do parcial depende do seed copiado (limite de 2 GB).
  - `collected_at` usa a hora do passo `sources`, então uma retomada dias depois data a coleta como mais nova.
  - Uma rodada `--only` sem `aramkit`/`blitz` não detecta troca de patch.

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
Partes 1–4 commitadas e enviadas (c564726, cac2a6b, 940075d). Retry e falha por fonte (04/12, commit a9c4d69, a pedido do usuário após a ARAMGG responder HTTP 545 e a rodada perder tudo): tools/data/mayhem_data/retry.py repete rede/timeout/5xx até 3 vezes (30 s, 120 s), nunca 4xx; ARAMGG paga repete só 5xx (timeout pode ter sido cobrado). Fonte pública que falha volta aos últimos dados bons (transação por fonte em fetch.py, resistente a interrupção; intake 'partial'); ARAMGG/condicionais mantêm o ponteiro anterior; referências de itens caem para research/item-sources/last-good (vai no estado da nuvem). Decisão do usuário: fonte falha → últimos dados bons com datas originais, declarada em source_metadata.stale_sources; trocou o patch (rótulo do ARAMKit, senão Blitz, sempre da mesma fonte) e a fonte segue parada → excluída e declarada em excluded_sources (gate source_excluded). Param a rodada (--resume): nenhuma fonte nova, ARAMKit excluído, referência de itens presa no patch anterior, condicionais falhando com release nova do ARAMKit. Specs: test_spec_source_failures (102) + _extra (35, acharam o FK do arammayhem excluído, corrigido); suíte completa 838 ok. Estado refeito: state-bootstrap-20261204-1937 (3.638 arquivos, com last-good).
Produção (04/12): run 47411078900 com first=true publicou a primeira geração 6175c8a8585b823b11477eec (16.23, 173 campeões, 447 arsenais, 276 cartas) em data-latest; ARAMGG degradada (545 no campeão 53 após retries, ~70 créditos restantes) e publicada com os dados de 22–23/11. data-auditor: saudável com alertas — stale_sources.aramgg sem data (last_collected/run nulos: o registro de fontes não existia na primeira rodada); amostras do ARAMKit ~5,3× maiores que no pacote local de 25/11 (a confirmar: janela cumulativa?); OP.GG −2,4% linhas; champions.json com meta.version 16.21. Depois (04/12, não commitado): ARAMGG pula campeão com 5xx persistente e falha no fim sem publicar o snapshot; disjuntor em 3 seguidos ou 10 no total; a pasta parcial vai no estado e a próxima rodada na mesma release paga só o que falta. Stale sem registro usa release_rechecked_at do snapshot em uso (last_collected_from='source_files'). Specs em test_spec_source_failures_extra (66 ok); suíte completa não rodada (pedido do usuário). Modo só ARAMGG (input only_aramgg do workflow / `daily --only aramgg`): reaproveita o estado do último pacote publicado (confere restored-state.json × data-index), coleta só a ARAMGG, mesmo build/checagens/publicação; 'unchanged' se o snapshot não mudou; falha retomável. Doc em docs/data/aramgg-api.md; tests/test_spec_daily_only_aramgg.py (21 ok). Commits 2a7ebe5 e 501a30f. Primeira rodada só ARAMGG (05/12 00:05Z, run 47451749126, 15 min): reaproveitou a coleta parcial, completou a ARAMGG 16.23.4 (~73 créditos, 126 restantes, sem 545) e publicou 2b40a169034b978f1621a46e; data-auditor: saudável, só a ARAMGG mudou (estatísticas 01–02/12), demais fontes idênticas e declaradas stale com 04/12; checagens de variação rodaram pela primeira vez contra pacote publicado, todas ok. Falta: release alpha.20 para o app consumir o índice; conferir o gate de variação na próxima rodada diária.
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


