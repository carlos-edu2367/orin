# agy 1.5.18: ferramentas Orin sob demanda

## Evidência real (Windows, Gemini 4 Neon High)

- Dois subagentes Neon reproduziram a ausência de Read/Edit/Bash/Grep/Agent.
  ToolSearch(select:Read) dizia already_available; palavras-chave só encontravam MCPs externos.
- Spike controlado com NativeTurnRequest e schemas reais:
  - 31 ferramentas alwaysLoad: Read ausente; o modelo só conseguiu chamar ToolSearch.
  - 5 ferramentas, incluindo o MESMO schema de Read: chamada Read executada.
  - Inicialmente só ToolSearch; após tools_changed=True/SSE, Read não se tornou chamável
    no mesmo turno. Não habilitamos tool_list_changed sem suporte comprovado.
- Isso comprova omissão dependente do conjunto anunciado, não bloqueio de filesystem
  nem incompatibilidade individual de Read. O teto exato e algoritmo interno não foram medidos.

## Correção

Antigravity anuncia alwaysLoad apenas para o núcleo e CallMcpTool.
ToolSearch mantém pesquisável o catálogo nativo permitido e orienta:
CallMcpTool(server="orin", tool=<nome>, arguments={...}).

RuntimeToolExecutor resolve esse envelope antes de batching e executa o alvo pelo
pipeline normal: restrições, fases, permissões, hooks, contabilidade, cancelamento,
imagens e eventos continuam associados à ferramenta real. Não chama handlers nativos
diretamente nem habilita built-ins da CLI. Outros adaptadores mantêm o comportamento padrão.

A configuração invalida o cache de definições criado pelo prompt, garantindo que o
dispatcher exista mesmo sem nenhum MCP externo conectado. As instruções são mantidas
antes do histórico tanto na criação quanto na atualização do prompt do agy.

## Validação empírica da correção

Neon real + RuntimeToolExecutor real em workspace temporário:
Read -> Edit -> ToolSearch -> ListFiles via dispatcher -> Grep -> Bash -> Agent via dispatcher.

Arquivo final: after ORIN_REAL_PROBE.
Shell: echo ORIN_SHELL_OK, exit=0.
Eventos reais: read_file, edit_file, search_mcp_tools, list_files, search_files,
run_command, run_subagent. Nenhum MCP externo foi usado.
Agent usou callback de teste (o roteamento foi real; não foi lançado um filho adicional).

Testes de regressão: tests/unit/agentic/test_native_tool_dispatcher.py.
Os scripts locais do spike ficam em .orin/tmp/spike_orin_inventory.py e
.orin/tmp/spike_orin_fixed.py (não distribuídos).

A alteração ainda precisa ser publicada/instalada; uma sessão agy já aberta não
recebe novas declarações automaticamente.
