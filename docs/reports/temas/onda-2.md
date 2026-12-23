# Onda 2: motor, armazenamento e tema por modo

Objetivo: um tema em JSON é importado, aplicado por modo, exportado e reimportado com o mesmo resultado.

## O que entrou

| Pacote | Entrega |
|---|---|
| 2A | Armazenamento por usuário, rascunho, ETag, imagens, fontes e pacote `.orintheme` |
| 2B | Migração `0092_user_themes`, 20 rotas e evento `theme.changed` |
| 2C | Compilador: tokens em OKLCH, peças, estados, contraste e correção |
| 2D | Aplicação no app por modo, cache por usuário, abertura sem clarão e modo seguro |
| 2E | Barra e fundo da janela do Windows seguem o tema |

## Provas

| Prova | Resultado |
|---|---|
| Ponta a ponta com servidor real isolado: criar, aplicar por modo, exportar, apagar, importar e aplicar | Mesmo ETag; 4.098 elementos em 5 telas, claro e escuro, 0 diferenças |
| Backend: temas, rotas, eventos e isolamento | 174 de 174 na rodada de aprovação; depois dos ajustes menores, 54 de 54 nos dois arquivos alterados |
| Desktop | 65 de 65 |
| `npm run test:themes` | Peças, protegidas, vitória do tema, pixels, abertura e avisos sem falha |
| Equivalência sem tema | Ver abaixo |

**Equivalência sem tema.** A primeira captura acusou 548 e 964 diferenças, todas em uma única combinação de cada conjunto. Não eram do CSS: o simulador respondia `{}` em `/v1/themes/active`, o app tentava de novo por cerca de 6 s e reaplicava as preferências por cima das injetadas pela captura. O simulador passou a responder "sem tema", e o app deixou de reaplicar um `/active` idêntico. O resultado da captura repetida está em `onda-3.md`, porque ela já inclui o CSS dessa onda.

**Suíte única do front (23/12/2026, commit `815235db`, já com 3A, 3B e 3E):** typecheck, lint e build ok; Vitest 2.278 de 2.278.

## Red Team

Backend: 3 rodadas até `APPROVED`. Frontend: 4 rodadas até `APPROVED`. O que mais mudou por causa delas:

- **Pacote hostil:** bzip2 e LZMA estouravam a memória na importação.
- **Publicação interrompida:** corrompia o tema de vez; hoje há um único ponto de troca.
- **Clarão na abertura:** o tema embutido aparecia antes do tema da pessoa.
- **Contraste:** a correção deixava cores derivadas com o valor antigo.
- **Aviso do modo seguro:** cobria o botão de enviar.

## Não provado

- Queda real de energia durante a gravação; só falhas injetadas.
- Barra de título nativa no Electron aberto; só pelos testes do desktop.
