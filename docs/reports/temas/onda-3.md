# Onda 3: editor, peças, imagens e layout

**Situação em 23/12/2026:** 3A, 3B e 3E aprovados pelo Red Team. Faltam 3C (editor) e 3D (inspeção e imagens), e com eles o aceite da onda.

## O que entrou

| Pacote | Entrega |
|---|---|
| 3A | Sidebar, cabeçalho, densidade, composer e painel do Code por `data-layout-*`; "Usar o layout do tema"; suporte de prévia no runtime |
| 3B | Galeria em Configurações > Geral > Aparência: aplicar, por modo, duplicar, renomear, importar, exportar e excluir |
| 3E | Balões `rounded`, `square`, `cut`, `manga` e `pixel`, com cauda; cores do terminal pelo tema |

## Provas

| Prova | Resultado |
|---|---|
| `npm run test:themes` | 9 provas sem falha, incluindo as novas `theme-layout`, `theme-bubbles` e `theme-gallery` |
| Recaptura de Chat, Code e Pulse com o CSS final | 56.806 elementos em 132 combinações, 0 diferenças |
| Equivalência sem tema, 1.200 combinações | 18 das 20 telas com 0 diferenças. `settings-general` e `modal-preferences` mudam de propósito: mostram a galeria |

## Defeitos achados pelas provas

- **Cauda cortada:** `.bubble--settled` usa `content-visibility`, que recorta na borda da caixa. Só o último balão mostrava a cauda. `overflow-clip-margin` resolve sem perder a otimização.
- **Texto borrado no mangá:** o traço de 2,5px punha o conteúdo em meio pixel.
- **Tema reaplicado a cada consulta:** `/active` idêntico agora é ignorado.

## Red Team

Quatro rodadas até `APPROVED`:

- Um tema de modo quebrado fazia a sidebar mudar de lado.
- O composer flutuante cobria "Ir para o fim", a gaveta de arquivos, a Visão geral e o fim da Cena. A reserva passou para o contêiner de rolagem, que cobre o que entrar depois.
- `Esc` num diálogo da galeria fechava as Configurações inteiras.

## Fica para depois

- **3C:** limpar a prévia ao desmontar; ela volta ao sair do modo seguro.
- **Já existia sem tema:** a 1120px com a Bancada aberta, a central de atividades invade 23px da área reservada aos botões do Windows. O modal de agente da Cena pode ficar sob o rodapé (deduzido do CSS, não visto).
- O menu do cabeçalho do chat não explica quando o tema define a largura; só Configurações explica.
- Sombra não aparece nos balões recortados (declarado na especificação).
