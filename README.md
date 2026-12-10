# Aram Cartinha Overlay

App para Windows que ajuda a escolher cartas e itens no **ARAM Mayhem** e na **Arena** do League of Legends.

**[Baixar a versão mais recente](https://github.com/luishferreira/aram-cartinha-overlay/releases/latest)**: use o Setup x64.

## Como funciona

- **Antes da partida:** o launcher mostra tier, win rate e a build provável do seu campeão, e importa os caminhos de itens para o Arsenal do cliente.
- **Na escolha de cartas:** cada carta oferecida ganha os dados de cinco fontes (Blitz, OP.GG, ARAMKit, arammayhem.com e ARAMGG) e o Keitinha Score.
- **Na Arena:** segure TAB para ver as melhores cartas do seu campeão. Na tela de cartas aparecem os números de cada fonte.
- **Dados:** são atualizados todo dia, sozinhos, sem precisar de nova versão.

Abra o app antes da seleção de campeão e jogue em modo **sem bordas**, de preferência em 1920×1080. `Ctrl+F8` oculta o overlay e `Ctrl+F9` fecha.

Não usa Overwolf, não lê a memória do jogo e não clica por você: o campeão vem da API local do LoL e as cartas, da leitura da tela.

## Desenvolvimento

```powershell
python -m pip install -r requirements-debug.txt
python tools/live/debug_overlay.py
python -m unittest discover -s tests
```

- [Decisões de arquitetura](docs/architecture-decisions.md)
- [Base de dados e pipeline](docs/data/pipeline.md)
- [Keitinha Score](docs/data/keitinha-score.md)
- [Arena](docs/arena/design.md)
- [Build e instalador Windows](docs/windows-distribution.md)
- [Arquivos versionados e dados locais](docs/repository-files.md)
