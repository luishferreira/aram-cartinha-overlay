# Dados do patch 26.23

Coleta de 24/11/2026, preparada a partir da base 26.21 e das notas oficiais intermediárias 26.22 e 26.23. Publicada na release `0.1.0-alpha.14`. Suporte a quatro cartas permanece adiado por decisão do usuário.

## Fontes

| Base | Renovação | Limitação preservada |
| --- | --- | --- |
| ARAMKit | 173 campeões, cartas, itens, feitiços, builds gerais e condicionadas | Publica release `16.23-20261124-60fa9264602b` |
| Blitz | Tiers dos 173 campeões e catálogo | Publica `16.23`; builds Blitz continuam fora dos arsenais |
| OP.GG | Cartas dos 173 campeões, catálogos PT/EN e 173 páginas de itens Mayhem | Catálogo e itens indicam `16.23`; o endpoint de estatísticas de cartas não declara seu patch |
| arammayhem.com | Downloads completos, 656 consultas MCP e 173 páginas de builds | Publica `26.23`; 3.114 recomendações específicas por campeão; editoriais não provam causalidade |
| ARAMGG | Release `16.23.2`, catálogo e dados dos 173 campeões | Parte do desempenho/trios ainda é histórica e fica fora da exibição atual; builds de fila 450 excluídas |
| LemonNation | 66 páginas editoriais baixadas novamente | Patch desconhecido; sem estatísticas inventadas |

Os rótulos de patch das fontes foram mantidos como publicados, sem adicionar equivalência automática entre `16.xx` e `26.xx`.

## Catálogo novo

| ID de jogo | Português | Inglês |
| --- | --- | --- |
| 3060 | Estrela de Um Sucesso Só | One Hit Wonder |
| 3159 | ASCENDA | RISE |
| 3262 | Hora da Geleca | Slime Time |
| 3263 | Presença Inabalável | Steadfaster Presence |
| 3264 | Guarda Mística | Mystic Guard |
| 3265 | Fortalecido | Fortified |

Há 47 identidades próprias do arammayhem.com sem correspondência confirmada nos IDs de jogo: 44 marcadas como retiradas e três como ativas (`shark_tempest`, `surge_field`, `yowch_my_coins`). Elas continuam isoladas, sem alimentar notas ou sugestões de cartas nativas. Conflitos entre os campos de disponibilidade da fonte foram preservados. As regras locais que eram hipóteses continuam hipóteses.

## Artefatos e validação

- Pesquisa: `bee73c504243a143c57cf308`, 1.775 arquivos de origem preservados e verificados.
- Runtime: `3aff5eabe51bd301f00a3753`, com 173 campeões, equivalência de todas as linhas retidas e 12.147 respostas contextuais comparadas com a pesquisa.
- Arsenais: `59ded3f4309181acf7e9a234`, 403 conjuntos nos 173 campeões; registro com 324 caminhos gerais nativos. UIDs e regras de deduplicação mantidos.
- Classificador: `b48a65db55a36166894f9f4e`; política de afinidades mantida, treinamento renovado. Concordância do caminho principal com os rótulos ARAMKit: 77,42%, sem representar acerto medido em partidas.
- Código: 296 testes, 294 passaram e dois foram ignorados; nenhuma falha. Nomes das seis cartas novas conferidos nos dois idiomas e em quatro ofertas sintéticas. Isso não substitui uma captura real por OCR.
- A fórmula do Keitinha Score permanece igual e usa os novos dados em execução.

Correção de 30/11/2026: o escopo `filtered` do ARAMKit 16.23 exclui builds com itens vinculados a cartas, o que derrubou o registro de 433 para 324 caminhos. A reserva `unfiltered` (pelo menos 1% das partidas) recupera 72 caminhos: registro com 396 caminhos, arsenais `bb728a76f9e9cbe495c86f34` com 449 conjuntos e runtime `9ebd0fedaf2723c33c33268f`, que também leva os itens vinculados às cartas e os grupos de build AD · AP · Tanque. Detalhes em [arsenais](static-item-sets.md) e [painéis](live-source-panels.md).

O diário detalhado, os comprovantes de revisão e os ponteiros anteriores ficam em `data/patches/26.23/`. As gerações anteriores e os arquivos brutos continuam disponíveis. A etapa `ingame_smoke` foi registrada em 29/11/2026 a partir do teste em partida relatado pelo usuário, sem logs anexados ao recibo.

O protótipo histórico de compatibilidade `0.3.0` continua ligado à pesquisa 26.21. Seu carregador resolve catálogos antigos pelo arquivo bruto e manifesto originais, com hashes verificados; ele não passa a validar interações no 26.23. Regressões que citam números exatos do 26.21 usam explicitamente o pacote histórico. Testes do pacote atual conferem cobertura, proveniência e equivalência, sem exigir uma quantidade fixa de builds entre patches.
