# Orin PC — MVP (modo Observador)

Data: 2026-12-10. Status: aprovado em 10/12/2026 (WSL2 dedicada; captura a cada mensagem; leitura de tela, contexto e arquivos; spike e depois todas as fases).
Base: especificação "Orin PC" enviada pelo usuário em 10/12/2026. A primeira versão terá **somente o modo Observador**.

## 1. Objetivo do MVP

O usuário liga um computador Linux persistente dentro do Orin e trabalha nele como num PC comum. Ao lado, um chat com o agente que enxerga a tela e o contexto estruturado (janela ativa, seleção, terminal, editor, navegador), sem precisar anexar screenshot.

No modo Observador, **o agente nunca envia mouse, teclado nem comandos ao PC**. Ele só lê.

## 2. Avaliação: onde roda o Linux

Máquina de referência (a do usuário): Windows 11 Pro 26300, 12 threads, 32 GB, WSL 2.6.3 com WSLg 1.0.71 já instalado; distros existentes: Ubuntu, docker-desktop, kali-linux.

| Critério | WSL2 com distro dedicada (`orin-pc`) | VM Hyper-V | Container Docker (ex.: webtop) |
|---|---|---|---|
| Edições do Windows | Home e Pro | Só Pro/Enterprise | Qualquer, mas exige Docker Desktop |
| Admin para provisionar | Só para instalar o WSL (uma vez); depois não | Sim (criar VM, switch) | Instalar Docker Desktop |
| Boot | 1 a 3 s | 20 a 40 s | 2 a 5 s, mais o Docker Desktop |
| Memória | Dinâmica, devolvida ao Windows | Reservada ou dinâmica com balão | Dinâmica (VM do Docker) |
| Persistência | `ext4.vhdx` esparso numa pasta do Orin | VHDX | Volume |
| Isolamento do Windows | Médio: precisa desligar automount e interop no `wsl.conf` | Alto (kernel próprio) | Médio a alto |
| Distribuição | `wsl --install --name --location` ou `wsl --import` com tar verificado por SHA-256 | Distribuir VHDX de 2 a 3 GB ou cloud-init | Imagem pública; licença do Docker Desktop restringe empresas |
| Desktop dentro do Orin | Xvnc + noVNC (WSLg não serve: abre janelas soltas no Windows, não um desktop embutível) | xrdp/VNC | KasmVNC/Selkies |

**Recomendação: WSL2 com distro dedicada.** Já está presente em quase toda máquina de dev, sobe em segundos, não pede admin depois do WSL instalado e funciona no Windows Home. O isolamento menor é mitigado (seção 5). A VM Hyper-V fica como backend futuro para quem precisar de isolamento forte; a arquitetura abaixo isola o backend atrás de uma interface (`PcHost`) para permitir isso e, mais tarde, o Orin PC Cloud em Linux nativo.

## 3. Arquitetura

```
Orin (Windows)                                    Distro WSL2 "orin-pc" (Debian 13)
─────────────────────────────────────────         ─────────────────────────────────────────
Frontend /orin-pc                                 Xvnc :1 (TigerVNC) em socket Unix, sem TCP
  PcScreen (noVNC/RFB) ── WS /v1/orin-pc/screen ─┐   XFCE4, xfce4-terminal, Thunar
  Chat lateral (conversa vinculada ao PC)        │   Chromium (CDP só no loopback)
                                                 │   VS Code + extensão "orin-pc-context"
Backend src/agentos/orin_pc/                     │
  WslRunner (wsl.exe, shell=False, env mínimo)   │ orin-pc-agent (Python, JSON por linha no stdio)
  Provisioner (instala, provisiona, versiona) ───┼──► snapshot, screenshot, read_file, list_dir,
  PcManager (estado, start/stop/restart, keeper) │    terminal_tail, browser_page, set_resolution,
  ScreenBridge (WS ⇄ socket VNC via agente) ─────┘    health, vnc_relay
  Captura por turno + tools somente leitura
```

### 3.1 Distro
- Nome `orin-pc`, disco em `orin_paths().data / "orin-pc"`. Sem VHDX esparso: o WSL 2.6 desativou o recurso por risco de corrupção e só o libera com `--allow-unsafe`.
- Instalação: `wsl --install Debian --name orin-pc --location <dir> --no-launch` quando suportado (WSL ≥ 2.4.4); fallback `wsl --import` com o tarball oficial listado em `DistributionInfo.json` da Microsoft, conferindo SHA-256.
- Debian 13 em vez de Ubuntu: Chromium e Firefox são `.deb` de verdade (no Ubuntu são snap, que exige systemd e pesa no WSL).
- Provisionamento por script idempotente e versionado (`PROVISION_VERSION`), rodado como root: usuário `orin`, locale pt-BR, XFCE, TigerVNC, Chromium, VS Code (repositório da Microsoft), `xdotool`, `wmctrl`, `xclip`, `maim`, fontes. Reaplicado quando o Orin atualiza a versão.
- Instalado: cerca de 2,5 GB. Download: 600 a 900 MB.

### 3.2 Stream do desktop
- Xvnc com `-rfbunixpath` e `-rfbport -1`: nenhuma porta TCP aberta.
- O backend abre `wss` autenticado em `/v1/orin-pc/screen` (ticket de uso único com propósito novo `ws.orin_pc`, checagem de Origin, só o dono da instalação) e faz ponte de bytes para o socket VNC através do `orin-pc-agent`.
- Frontend usa `@novnc/novnc` (MPL-2.0). Resolução: presets (1280x720, 1600x900, 1920x1080) ou "ajustar ao painel" (redimensionamento de sessão do TigerVNC).
- Até 2 visualizadores simultâneos (tela principal e janela independente).

### 3.3 Contexto estruturado (não depender só de screenshot)
`orin-pc-agent snapshot` devolve JSON com:

| Fonte | Como |
|---|---|
| Janela ativa, lista de janelas, PID e classe | `xdotool`, `wmctrl -lpx` |
| Posição do cursor | `xdotool getmouselocation` |
| Texto selecionado | seleção PRIMARY do X11 (`xclip -o -selection primary`), funciona em qualquer app |
| Saída do terminal | shells interativos gravam via `script -f` num log por sessão; o agente mapeia janela ativa → shell → últimas N linhas, sem ANSI |
| Editor | extensão do VS Code grava arquivo ativo, seleção, intervalo visível e diagnósticos (erros) num JSON de estado |
| Navegador | CDP no loopback da distro: URL, título, seleção, trecho do texto visível |

O clipboard do PC **não** entra no snapshot (pode ter segredos). Screenshot: `maim` em PNG, normalizado no Windows para JPEG de no máximo 1568 px.

### 3.4 Chat com contexto
- A conversa do painel é uma conversa normal do Orin com a flag nova `conversations.orin_pc_linked` (migração `0089`, Boolean, `render_as_batch`).
- A cada mensagem enviada com "Contexto visual" ligado, antes de despachar o turno:
  1. screenshot → `UploadStaging` → `promote_uploads` → anexo da mensagem (o usuário vê a miniatura do que o agente viu); funciona em todos os provedores pelo caminho de anexos já existente (Claude CLI via `view_file`, Codex via `--image`, agy via `read_file` nativo, API/Ollama via pré-leitura);
  2. snapshot estruturado → bloco de contexto do turno marcado como dado não confiável (mesmo mecanismo do `memory_user_context`), nunca no system prompt.
- Tools somente leitura disponíveis só em conversa vinculada (gate pelo banco, não pelo modelo): `PcScreenshot`, `PcContext`, `PcReadFile`, `PcListDir`, `PcTerminalOutput`, `PcBrowserPage`. Retornam também o caminho do arquivo para o agy, que descarta imagens grandes vindas de MCP.
- Evento de atividade `orin_pc.capture` (horário, origem: mensagem ou tool, janela ativa; sem imagem nem texto no payload).

### 3.5 Interface (`/orin-pc`, dentro do `WorkspaceShell`)
- Item novo na navegação primária (ao lado de Pulse, Agendamentos, Pipelines).
- Centro: `PcScreen`. Direita: chat redimensionável (`useResizableSplit` com `storageKey` própria).
- Barra: estado (desligado, ligando, ligado, erro), Ligar, Reiniciar, Desligar, resolução, tela cheia, abrir em janela, indicador "Orin vê a tela / Pausado" com botão de pausa, selo "Observador", indicador de atividade do agente.
- Instalação guiada: detecta WSL ausente ou virtualização desligada e explica o passo que exige admin e reinício; progresso do provisionamento por eventos.
- Chat: o `ChatPage` (3.464 linhas) não é embutível hoje (usa `useParams`, portais no header e slots do shell). Plano: extrair um `ConversationPane` reutilizável (lista, composer, seletor de modelo no slot `settings` do composer, cartões de permissão), mantendo o `ChatPage` como casca. Cobrir com os testes atuais do chat.
- Tokens `var(--orin-*)`, ícones SVG inline, nada de cores soltas; respeitar `design-guard.test.ts`.

### 3.6 Janela independente (Electron)
- IPC novo `desktop:open-orin-pc-window` cria uma segunda `BrowserWindow` (mesmos `webPreferences` e `protectNavigation`) na rota `/orin-pc/screen`, fora do `WorkspaceShell`: só o desktop, sem chat nem barra lateral. Serve para compartilhar em reunião sem expor conversas.
- Fechar essa janela não dispara o diálogo de saída do app.
- No navegador comum, fallback `window.open`.

## 4. Fora do MVP

Modos Colaborativo, Autônomo, Background e Live Coding; mouse/teclado/comandos pelo agente; cursor e anotações do Orin; voz; clipboard compartilhado; drag and drop; snapshots; múltiplos PCs; Orin PC Cloud; acesso pelo celular; áudio do PC; aceleração de GPU; modo servidor (o Orin PC só aparece no app local do Windows).

## 5. Segurança e privacidade

| Risco | Mitigação |
|---|---|
| PC lê arquivos do Windows | `/etc/wsl.conf` com `[automount] enabled=false`, `mountFsTab=false`, `[gpu] enabled=false`; conferido a cada start (hash) e restaurado se alterado. Root consegue montar `drvfs`, por isso o usuário `orin` não tem sudo sem senha |
| PC lê clipboard/microfone do Windows (WSLg) | `[general] guiApplications=false` por distro |
| PC executa `.exe` do Windows | `[interop] enabled=false`, `appendWindowsPath=false` |
| Porta VNC/CDP acessível | Portas TCP da distro aparecem no loopback do Windows: VNC só em socket Unix e CDP via `--remote-debugging-pipe` com ponte em socket Unix `0600`. Aviso quando o WSL estiver em `networkingMode=mirrored`, que faz o loopback do Linux enxergar o do Windows (API do Orin) |
| Outros perfis veem a tela do dono | Rotas INSTANCE com `authorize(installation.configure)`, WS com ticket `ws.orin_pc` e checagem de dono; acesso remoto recusado no MVP |
| Injeção de prompt por conteúdo da tela | Snapshot, terminal e páginas entram como dado não confiável; no Observador o agente não tem como agir no PC |
| Captura sem o usuário saber | Indicador permanente, pausa com efeito imediato (zero capturas, conferível pelo evento de atividade), miniatura do screenshot em cada mensagem |
| Segredos no ambiente do `wsl.exe` | `platform_environment()`; `WSLENV` vazio; sem `shell=True` |
| Avaliações e entrevistas | Pausa do contexto visual; janela independente sem chat |

O `.wslconfig` é global (afeta todas as distros): o Orin não o altera sem pedir.

## 6. Fases

| Fase | Entrega | Gate |
|---|---|---|
| 0. Spike (1 dia) | Script manual: distro, Xvnc em socket, ponte via `wsl.exe` stdio, página noVNC de teste | Medir: vazão e latência da ponte stdio; se a distro continua viva quando o `wsl.exe` sai; RAM ociosa; teclado ABNT2 (ç, acentos) pelo noVNC. Se a ponte stdio for ruim, cair para TCP no loopback com token |
| 1. Backend de ciclo de vida | `src/agentos/orin_pc/` (`WslRunner`, `Provisioner`, `PcManager`, estado em JSON no data dir), rotas `/v1/orin-pc/*` (status, install, start, stop, restart, settings, uninstall com confirmação) | Testes unitários com runner injetável; classificação em `test_profile_isolation.py` |
| 2. Imagem Linux | `provision.sh`, `orin-pc-agent`, extensão VSIX do VS Code, assets no `packaging/orin.spec` | Provisionamento do zero e reaplicação idempotente nesta máquina |
| 3. Stream | WS `/v1/orin-pc/screen`, propósito `ws.orin_pc`, `PcScreen` com noVNC, `ws: true` no proxy do Vite | Testes de auth do WS (sem ticket, Origin errada, outro perfil) |
| 4. Contexto e tools | Migração `0089`, captura por turno, bloco de contexto, 6 tools somente leitura, evento `orin_pc.capture` | Testes por provedor do anexo; pausa = zero capturas |
| 5. Interface | Página `/orin-pc`, navegação, `ConversationPane`, instalação guiada, i18n pt-BR/en | `typecheck`, `lint`, `vitest`, design guard |
| 6. Electron | Janela independente | `desktop/tests` |
| 7. Verificação | Suites do `AGENTS.md`, `alembic heads`, ruff baseline, E2E manual nesta máquina, revisão de segurança independente | Critérios da seção 7 |

## 7. Critérios de aceite

1. Do zero, com WSL já instalado: provisionamento completo em até 15 min numa conexão de 100 Mbps, sem terminal.
2. Ligar com a distro já provisionada: desktop visível em até 10 s.
3. Uso local fluido: digitar e arrastar janelas sem atraso perceptível; ç e acentos corretos.
4. Persistência: arquivo criado e software instalado continuam lá depois de desligar e religar o PC e de reiniciar o Orin.
5. Isolamento: `ls /mnt` sem `c`; `cmd.exe` não executa dentro do PC.
6. Contexto: sem anexar nada, o agente responde corretamente a "o que esse erro significa?" com um erro no terminal, "me explica esse código" com trecho selecionado no VS Code e "do que trata essa página?" no Chromium.
7. Captura mais contexto em até 1,5 s por mensagem.
8. Com o contexto pausado, nenhuma captura acontece.
9. Janela independente mostra só o desktop.
10. Todos os checks do `AGENTS.md` passam; versões alinhadas na release.

## 8. Resultado do spike (Fase 0, 10/12/2026, distro descartável `orin-pc-spike`)

| Medida | Resultado |
|---|---|
| `wsl --install Debian --name --location --no-launch` | Funciona no WSL 2.6.3; 18 s; Debian 13 (trixie) |
| apt de XFCE, TigerVNC, Chromium e ferramentas | 94 s; 1,7 GB em disco |
| VS Code 1.150 (repositório Microsoft) | +70 s; 3,0 GB no total; roda no Xvnc |
| Ponte `wsl.exe` stdio | 31 MB/s Linux→Windows (com apt rodando junto), 687 MB/s Windows→Linux, RTT p50 0,11 ms, abrir `wsl.exe` ~90 ms |
| noVNC → WS → `wsl.exe` + `socat` → socket Unix do Xvnc | Conecta em 53 a 78 ms; tráfego < 0,1 MB/s em uso de escritório |
| Teclado | `ação ÇÁ ê õ ü ~ ^` e teclas mortas (´+e, ~+a) chegam corretos |
| Contexto estruturado (xdotool, wmctrl, xprop, xclip) | 20 ms |
| Screenshot 1600x900 (`maim`) | PNG 66 ms / 120 KB; JPEG 20 ms / 95 KB |
| CDP do Chromium | 11 ms |
| Ida e volta completa (`wsl.exe` + python + captura) | 312 ms |
| RAM com XFCE + terminal + Chromium | ~0,9 GB usados na distro |
| Vida útil | Processos com `setsid` sobrevivem ao fim do `wsl.exe` se tiverem tempo de subir; a distro segue `Running` sem cliente ligado |

Achados que mudaram o desenho:

1. **Root lê o disco do Windows**: mesmo com `automount` desligado, `mount -t drvfs C:` funciona como root. O usuário `orin` **não** terá sudo sem senha; a senha é definida pelo usuário na instalação e pode ser redefinida pelo Orin (`wsl -u root chpasswd`).
2. **WSLg vaza a área de transferência e o microfone do Windows**: qualquer processo lia o clipboard do Windows por `DISPLAY=:0`. Resolvido por distro com `[general] guiApplications=false`; também `[gpu] enabled=false` (remove a montagem 9p de drivers) e `[network] hostname=orin-pc`. Sem WSLg, `/tmp/.X11-unix` precisa de `chmod 1777`.
3. **Portas TCP da distro aparecem no `127.0.0.1` do Windows** (o CDP em 9222 respondeu no Windows). Nada de TCP: VNC em socket Unix, CDP via `--remote-debugging-pipe` com ponte para socket Unix `0600`.
4. **XFCE precisa de `dbus-run-session`** (`dbus-launch --exit-with-session` morre sem tty).
5. **VS Code em WSL pergunta se o usuário prefere o do Windows**: exportar `DONT_PROMPT_WSL_INSTALL=1` na sessão.
6. Sem WSLg não há áudio no PC (coerente com o MVP).

## 9. Riscos

- WSL ausente ou virtualização desligada na BIOS: exige admin e reinício. O Orin explica e dispara o instalador com UAC, mas não resolve BIOS.
- Máquinas corporativas que bloqueiam o WSL: o Orin PC fica indisponível, com mensagem clara.
- Ciclo de vida do WSL: a distro pode desligar por ociosidade quando nenhum `wsl.exe` está ativo. O `orin-pc-agent` mantém um `wsl.exe` vivo enquanto o Orin roda. O comportamento ao fechar o Orin sai do spike.
- `.wslconfig` global limita a memória de todas as distros juntas.
- VNC não carrega áudio nem vídeo fluido; serve para trabalho de escritório e código. Upgrade futuro: KasmVNC ou WebRTC (Selkies).
- Licenças: noVNC (MPL-2.0) e VS Code (licença Microsoft, instalado do repositório oficial na máquina do usuário, não redistribuído).

## 10. Resultado da E2E pela interface (10/12/2026, Orin de desenvolvimento na porta 8010)

| Etapa | Resultado |
|---|---|
| Instalação do zero pela tela `/orin-pc` (senha no cartão, botão Instalar) | 419 s; progresso só sobe (0 → 5 → 18 → 21 → 28 → 35 → 47 → 55 → 67 → 96%); termina em `stopped` sem erro |
| Ligar e abrir a tela (noVNC pelo WS com ticket `ws.orin_pc`) | `running` em ~1 s; canvas conectado; 1 visualizador; resolução "Ajustar ao painel" redimensiona a sessão |
| Pergunta no chat lateral sem anexo ("O que esse erro significa e como eu resolvo?") com `ZeroDivisionError` no terminal do PC | Captura JPEG anexada à mensagem, evento `orin_pc.capture` com a janela ativa; o agente usou `PcReadFile` em `/home/orin/proj/calc.py` e explicou o erro com duas correções |
| "O Orin vê a tela" desligado | Evento `Captura do Orin PC ignorada (context_sharing_paused)`, nenhum anexo; as 6 ferramentas `Pc*` também recusam (corrigido nesta rodada: antes só a captura por mensagem parava) |
| Isolamento na distro instalada | `/mnt/c` vazio, sem montagem drvfs/9p, `sudo` pede senha, sem WSLg/`DISPLAY`, clipboard do Windows inacessível, CDP não exposto no Windows, `cmd.exe` não executa (interop desligado na distro) |

## 11. Limitações conhecidas do isolamento por WSL2

1. **Rede compartilhada entre distros**: todas as distros WSL2 rodam na mesma VM e dividem a pilha de rede. Serviços em `localhost` de outras distros do usuário (ex.: Redis de outra distro) são alcançáveis de dentro do Orin PC e vice-versa. Por isso tela (VNC) e navegador (CDP) do Orin PC usam somente socket Unix `0600`.
2. **`root` pode montar o disco do Windows** (`mount -t drvfs C:`), mesmo com `automount` desligado. O usuário `orin` não consegue (só com `sudo`, que exige a senha definida na instalação). O agente não executa nada no modo Observador. Isolamento total exigiria uma VM Hyper-V própria (opção avaliada e descartada na seção 2).
3. **Registro `WSLInterop` do kernel** aparece como `enabled` quando outra distro com interop está ligada; mesmo assim, no Orin PC, executar um `.exe` falha porque o interop está desligado na configuração da própria distro.
4. Antes de liberar os modos Colaborativo e Autônomo (o agente digitando e executando), reavaliar os itens 1 e 2: por exemplo, regras de firewall na distro e `sudo` restrito.
