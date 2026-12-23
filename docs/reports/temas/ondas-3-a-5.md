# Ondas 3 (3C e 3D), 4 e 5: fechamento

**Situação em 23/12/2026:** concluídas. Editor, inspeção, imagens, CSS livre, ferramentas de IA e exemplos aprovados pelo Red Team.

## O que entrou

| Pacote | Entrega |
|---|---|
| 3C | Editor ao lado do app: cores, peças, imagens, fontes, layout e CSS; rascunho, desfazer, contraste |
| 3D | "Selecionar no app", as nove posições de imagem, véu automático e adesivos |
| 4A e 4B | Filtro com `tinycss2`, rotas de verificar, aprovar e servir, tela de aprovação |
| 4C e 4D | `ListThemes`, `ReadTheme`, `CreateTheme`, `UpdateTheme` e o cartão `theme_proposal` |
| 5A | Mangá, Cyberpunk neon, Pixel retrô e Aconchegante |
| 5C e 5D | Dados no executável e no pacote Python; `docs/THEMES.md` |

## Mudança em relação à especificação

**Salvar nunca aprova CSS.** A versão original permitia aprovar junto com "Salvar" em um caso. O Red Team achou furos nessa regra em duas rodadas seguidas, sempre por não ser possível saber com certeza de onde veio o texto. Agora só o botão da tela de aprovação aprova, e um teste impede outra chamada (seção 9.3).

## Defeitos achados pelo Red Team e corrigidos

- **Filtro:** com regras permitidas, bordas e espaços somados em peças aninhadas empurravam "Permitir" e "Negar" para fora da tela.
- **Aprovação:** a tela podia mostrar um texto e aprovar outro; caracteres invisíveis podiam inverter o texto exibido.
- **Editor:** salvar apagava o CSS do tema; uma edição feita durante a publicação se perdia ou travava a aba.
- **Cartão do agente:** "Aplicar" podia publicar um rascunho da pessoa que o cartão não mostrava.
- **Servidor:** `pip install .` não levava contratos nem exemplos, e os temas falhariam no Docker.
- **App:** a cor padrão aparecia por instantes ao recarregar, e a barra lateral mudava de medida entre modos.

## Provas

| Prova | Resultado |
|---|---|
| Sem tema: 4 telas principais, 44 combinações cada | 71.148 elementos, 0 diferenças |
| `parts-respond` | 2.000 casos em 20 cenários, 0 falhas |
| Editor contra o servidor real (`theme-editor-real`) | Passou, com 18 documentos validados em Python |
| Executável empacotado, em perfil isolado | Exemplos, cópia, filtro, aprovação, aplicar, exportar e importar |
| Pacote Python instalado de um wheel | Os 4 exemplos listados |
| Medidas da barra e do cabeçalho entre modos (`theme-layout`) | 0px, com os 4 exemplos e o visual embutido |
| Recarregar com tema, 42 vezes, com atraso de rede | 0 quadros com a cor errada |
| Aplicar um tema (mediana) | 43 a 74 ms; 102 ms no primeiro uso do Pixel retrô |
| Rolagem de 200 mensagens, pior tema contra o padrão | +3,5% no p95 sem limite de quadros |

## Fica para depois

- **Já existia sem tema:** a 900px, o botão do menu cobre o começo do título; o selo "ativa(s)" encosta no nome "orin".
- O backup do servidor não leva os arquivos dos temas (declarado na especificação).
