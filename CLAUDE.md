# CLAUDE.md — Aram Cartinha Overlay

App Windows privado (usuário e amigos) para **League of Legends ARAM Mayhem**: launcher pré-jogo, overlay, leitura de cartas por captura/OCR, comparação de evidências de cinco fontes, Keitinha Score e importação de caminhos de itens para o Arsenal do cliente.

**Estado atual, números de geração e próximos passos ficam em [HANDOFF.md](HANDOFF.md)** — leia antes de começar qualquer tarefa. Este arquivo guarda só o que é estável.

## Regras inegociáveis

- **Nunca usar Overwolf.** Overlay Windows independente.
- Não ler memória do jogo, não injetar, não simular cliques/capturar input global. Campeão vem da API local do LoL (LCU); cartas vêm de captura passiva/OCR e sinais visuais/TAB.
- Não contornar bloqueios HTTP das fontes.
- Não sugerir desligar o Windows Defender (o EXE não assinado já foi sinalizado como `Trojan:Win32/Bearfoos.A!ml`; não prometer que é falso positivo resolvido).
- **Não fazer commit, push, tag ou release sem pedido explícito.** O usuário gerencia o GitHub e pede essas etapas separadamente.
- Sem IA na versão atual (decisão de arquitetura; local, offline e explicável).
- Nunca colocar a chave ARAMGG em argumentos, código, logs ou docs — ela é lida por prompt oculto (`--key-prompt`).

## Stack

- Python 3.12, Tkinter, Pillow, NumPy. Captura/OCR via APIs do Windows (PowerShell: `tools/live/capture_game.ps1`, `tools/live/ocr_server.ps1`).
- SQLite para pesquisa e pacote de runtime.
- PyInstaller + Inno Setup para distribuição (`packaging/windows/`).
- Dependências fixadas: `requirements-debug.txt` (app), `requirements-build-windows.txt` (build), `requirements-data.txt` (só aquisição/MCP, não vai no app).
- Versão do app em `tools/version.py`.
- Testes: `unittest`. Lint: nenhum configurado.

## Mapa do código

- `tools/launcher/` — launcher pré-jogo (`window.py`, `state.py`, `updates.py`).
- `tools/ui/` — tokens de tema (`theme.py`); por enquanto só o launcher usa.
- `tools/live/` — overlay, captura, OCR, ofertas, tracking, evidências (`debug_overlay.py` é o entry point de dev; `compact_overlay.py`, `offer_reader.py`, `ocr_session.py`, `tracking.py`, `source_cards.py`, `visual_evidence.py`).
- `tools/items/` — classificação de builds, arsenais, importação e LCU (`static_sets.py`, `import_sets.py`, `watcher.py`, `lcu.py`, `classification_cli.py`).
- `tools/recommendation/` — política/vetos, evidência de cartas, Keitinha Score, bench offline.
- `tools/data/` — pipeline de pesquisa (`pipeline.py`, `mayhem_data/`) e manutenção por patch (`patches.py`, `derive_patch_candidate.py`, `activate_patch_candidate.py`, `refresh_item_references.py`).
- `tools/release/` — `data_pack.py` (runtime) e `build_windows.py`.
- `research/` — coletores e relatórios; respostas brutas não vão para o Git.
- `data/config/` — configuração versionada (fontes, aliases, regras, workflow de patch). O resto de `data/` é local/gerado.
- `docs/` — arquitetura, dados, decisões (`docs/architecture-decisions.md`) e notas de release.

Fluxo de dados: coletores preservam respostas brutas → adaptadores mantêm fonte/patch/escopo/unidade → pipeline valida e cria SQLite num **run imutável** (`data/pipeline/`, ponteiro `current.json`) → exportadores geram classificações, arsenais e runtime (`data/runtime/`) → o app lê só o runtime. Pesquisa ≠ runtime. Preparar candidata, ativar no projeto, atualizar instalação e publicar release são operações **separadas**.

## Comandos

```powershell
# Rodar o overlay em dev (ou "Iniciar Debug.cmd"; "Preview Debug.cmd" = demo simulada)
python -m pip install -r requirements-debug.txt
python tools/live/debug_overlay.py
# Ctrl+F8 oculta/mostra, Ctrl+F9 encerra; --stop encerra; --demo prévia

# Testes
python -m unittest discover -s tests -v
python -m unittest tests.test_spec_keitinha_score -v

# Dados (somente leitura/verificação)
python tools/data/pipeline.py status
python tools/data/pipeline.py verify
python tools/data/pipeline.py changes
python -m tools.data.patches status <patch>
python -m tools.data.patches check

# Runtime e build
python -m tools.release.data_pack build
python -m tools.release.data_pack verify
```

Cuidado:
- `python tools/data/pipeline.py build` **publica uma geração** na pesquisa padrão. Não rodar sobre dados ativos ao preparar candidata sem ler `docs/data/pipeline.md` e `docs/data/patch-workflow.md`.
- Coletas (especialmente ARAMGG autenticada) são onerosas: ler `docs/data/patch-workflow.md` antes de repetir. Aquisição nova vai em `data/intake/<rodada>/`.
- `ARAM_CARTINHA_USER_DIR` (caminho absoluto) isola perfil/logs em QA.
- Diagnóstico do app instalado: `AramCartinhaOverlay.exe --self-test [--report <caminho>.json]`. Self-test e demo **não** validam partida real.
- Build/release só em árvore limpa; o manifesto registra o commit.

## Convenções de dados

- IDs canônicos namespaced: `champion:game:<id>`, `augment:game:<id>`, `item:game:<id>`. Aliases externos ficam separados; identidade incerta fica namespaced pela fonte — sem correspondência aproximada ambígua.
- Preservar fonte, patch, data, modo, população, escopo, unidade/denominador e hash.
- **Nunca promediar tiers de fontes diferentes nem somar métricas de escopos distintos.** Indefinido fica indefinido; desconhecido não vira veto.
- Patches 16.xx e 26.xx não são equivalentes por inferência; ausência num catálogo não prova remoção. Queue 450 (ARAM normal) é excluída. Não atribuir o patch do catálogo OP.GG às estatísticas de cartas OP.GG.
- Keitinha Score (modelo 1.1.0): pesos iguais para tiers ARAMKit e Blitz + popularidade OP.GG normalizada (tier OP.GG excluído para não contar a fonte duas vezes; tier arammayhem fora desde 19/12/2026, só top 6 quase todo S); ausências redistribuem peso; evidência bruta sempre visível. Ver `docs/data/keitinha-score.md`.
- Conteúdo editorial (arammayhem, LemonNation) é hipótese, não prova causal. Não inventar regras.
- Runs são imutáveis; não apagar histórico nem ativar candidata durante a preparação.
- Cobertura deve ser de todos os campeões — Mayhem é aleatório, testes com poucos campeões não validam cobertura.

## Convenções de código e Git

- Mudança de comportamento exige teste `unittest`. Fixtures sintéticas devem ser nomeadas como sintéticas; regressões de snapshot usam dados históricos versionados.
- **Quem implementa não escreve os testes de comportamento.** Delegar ao subagente `test-writer` (`.claude/agents/`), passando o comportamento esperado e a área, não o diff. Ele deriva expectativas das regras/docs e grava `tests/test_spec_*.py`; teste de spec falhando é possível bug, não teste a corrigir. Fluxo por parte de um desenvolvimento: implementar → `rules-reviewer` (diff × regras, antes dos testes; corrigir o que apontar) → `test-writer`. A suíte completa roda pelo `test-runner` só quando a feature inteira termina, não entre partes. `data-auditor` (dados, só leitura) roda sempre que os dados são atualizados: job diário, ativação e publicação. `.claude/settings.json` pede confirmação para commit/push/tag/release, `pipeline.py build`, `data_pack build`, ativação de candidata e coleta ARAMGG.
- Muitos testes dependem de dados locais (ignorados pelo Git); um clone limpo não tem a base completa.
- Conferir `.gitignore` e `git status` antes de qualquer commit: pesquisa, dados de usuário/QA, logs, capturas, chaves, SQLite e instaladores não entram no Git. Ver `docs/repository-files.md`.
- Commits: Conventional Commits em inglês (`fix: ...`, `feat: ...`, `chore: ...`).
- Há alterações locais não commitadas em andamento (ver HANDOFF.md §6): preservar, revisar diffs, nunca reverter às cegas.
- README e docs gerais antigos têm contagens desatualizadas; para o patch atual, preferir `docs/data/patch-*.md`, recibos em `data/patches/<patch>/` e os ponteiros atuais.

## Contexto de uso

- Configuração mais comum: LoL em PT-BR, **borderless**, 1920×1080. OCR calibrado para isso; outras resoluções/idiomas têm pouca cobertura.
- Overlay exige borderless. O app deve abrir antes da seleção de campeão para o watcher importar arsenais.
- Importação: só na seleção de Mayhem, só para o campeão selecionado, com backup e preservando conjuntos de outros apps (ex.: Blitz pode competir).
- Tela Maestro (quatro cartas) está adiada.

## Como trabalhar com o usuário

- Responder em **português brasileiro**, claro, conciso e colaborativo. Preservar nomes de métrica como publicados quando traduzir mudaria o sentido.
- Diferenciar observação, hipótese, correlação e causalidade. Não inventar dados; marcar dúvidas como "a confirmar".
- Avançar no trabalho autorizado sem repetir perguntas já respondidas; perguntar só quando a decisão muda o escopo. Fazer o trabalho reversível antes de pedir decisão de publicação.
- Se o pedido for só analisar/desenhar, não implementar.
- UI: limpa e compacta; evitar texto que explica o óbvio; mostrar preview quando for parte da tarefa.
- Mostrar as dimensões originais das fontes mesmo com score próprio; popularidade importa.
- Ao terminar uma sessão significativa, atualizar o HANDOFF.md com o estado atual.
