# Onda 1: base sem mudança visual

Objetivo: preparar o CSS e o JSX para temas sem que nada mude para quem não usa tema.

## O que entrou

| Pacote | Entrega |
|---|---|
| 1A | Comparador de estilo computado no Chromium (`frontend/scripts/css-equivalence*`): 20 telas, 44 combinações no conjunto padrão e 16 no extra |
| 1B | Os componentes leem `--orin-part-<peça>-<ajuste>` com o valor original como reserva. `themeParts.css`, gerado do contrato, cobre as propriedades que o componente não declara |
| 1C | Contrato público `parts.json`: 18 peças, controles neutros e superfícies protegidas, com guarda no front e no back |
| 1D | Superfícies protegidas: aprovação, permissão, segredo e ação sem volta não seguem o tema |

## Provas

| Prova | O que garante | Resultado |
|---|---|---|
| Equivalência, conjunto extra | Sem tema, nada mudou: desktop, contraste reforçado, balão em barra, movimento, hover, active e foco com descendentes | 110.336 elementos, 0 diferenças |
| Equivalência, conjunto completo | Sem tema, nada mudou: 4 variantes, acentos, vidro, larguras e estados | 351.120 elementos em 880 combinações, 0 diferenças |
| `npm run test:themes` (peças) | Com tema, cada peça obedece às próprias variáveis | 1.699 casos x 8, 0 falhas |
| `npm run test:themes` (protegidas) | Tema hostil não altera superfície protegida | 47 superfícies x 2, 0 vazamentos |

O teste das protegidas falha de propósito quando a proteção é retirada (110 problemas ao remover `[data-orin-protected]` do bloco de tokens de `agentos.css`).

**Suíte única do front (22/12/2026, commit `d07b8fcc`):** typecheck, lint e build ok; Vitest 2.198 de 2.199. A única falha foi a guarda que exige zerar as variáveis `-rest` nas superfícies protegidas; corrigida e repetida sozinha (15 de 15).

## Red Team

Quatro rodadas nos pacotes 1A e 1B e cinco no 1C e 1D, até `APPROVED` nos quatro. O que mais mudou por causa delas:

- **Moldura inerte:** `border: ...` zera `border-image`, então a moldura nunca apareceria. Os testes de leitura passavam. Daí nasceu a prova no navegador, que achou outras 2.129 combinações sem efeito, inclusive botões primários.
- **Segredos sem proteção:** senha provisória, QR do acesso remoto, login OAuth das contas CLI e autonomia padrão do Modo Code.
- **Estados comuns tratados como alerta:** o composer em execução voltava ao visual original.

## Fica para depois

- Comparação por pixels, `active`, foco e `disabled` com tema: onda 2, no teste hostil.
- Um tema com borda de largura 0 apaga estados marcados só pela cor da borda. O compilador da onda 2 precisa decidir o mínimo.
- `--orin-project-*` existe só no bloco escuro de `theme.css` (já era assim).
