# 02 — Servidor VPS, Instalação Facilitada e Segurança Multi-Perfil

## 1. Objetivo Arquitetural

Para que o **Pulse** atinja todo o seu potencial — acompanhando projetos enquanto o usuário dorme, orquestrando agentes e respondendo instantaneamente pelo **App Android (`.apk`)** e pelo **Discord** — o modo servidor do Orin (`orin serve`) deixa de ser experimental (`docs/SERVER.md`) e torna-se uma plataforma de produção completa em VPS Linux.

Dois requisitos inegociáveis guiam esta arquitetura:
1. **Facilidade extrema de instalação e uso para não-técnicos ("Ready Out of the Box"):** subir o servidor em 1 clique/1 comando com Wizard Web visual (em inglês nativo ou português) e permitir que **pessoas não-técnicas convidadas para perfis do servidor entrem via Link/QR Mágico e já tenham IA, Voz e Pulse funcionando na hora, sem precisar configurar nenhuma API Key**.
2. **Isolamento real de execução e dados por perfil:** na VPS, tanto o **Pulse** quanto sessões interativas de **Orin Code** (shell, CLIs `claude`/`codex`/`agy`, `mcp_stdio`, `VerifyProject`) rodam dentro de um **sandbox Linux dedicado por perfil (`user_id`)**, impedindo que um perfil (ou um prompt injection em repositório/web) acesse dados do host, chaves mestras ou arquivos de outros perfis.

---

## 2. Instalação e Operação Facilitada na VPS (`orin server`)

### 2.1 Instalador 1-Comando e Wizard Guiado
Em uma VPS Linux (x86_64 ou ARM64, Ubuntu 22.04/24.04+ ou Debian 12+):

```bash
curl -fsSL https://orin.sh/install-server.sh | sudo bash
```

O instalador executa de forma idempotente:
1. Verifica pré-requisitos do kernel (namespaces de usuário, `cgroups v2`, espaço em disco, RAM/swap — cria arquivo de swap automático se a VPS tiver `<= 4 GB` RAM para evitar OOM de CLIs/builds).
2. Instala o runtime isolado do Orin em `/opt/orin`, binário de sandbox (`bubblewrap` / `podman` rootless) e proxy reverso leve (`Caddy`) opcional.
3. Dispara `orin server init`, um wizard no terminal (também suportando flags não-interativas `--domain`, `--admin-user`, `--tls letsencrypt|cloudflare|internal|none`):
   - Configura domínio público (`ORIN_PUBLIC_URL=https://orin.seudominio.com`) e emissão automática de certificado TLS Let's Encrypt via Caddy (ou modo porta local atrás de Nginx/Cloudflare Tunnel existente).
   - Gera a chave mestra de criptografia de 256 bits (`ORIN_MASTER_KEY`) armazenada com permissão `0600` exclusiva do usuário de sistema `orin-daemon` (nunca exposta aos sandboxes de perfil).
   - Registra e inicia as unidades `systemd` (`orin-server.service` + `orin-backup.timer` diário com retenção rotativa).
   - Exibe no terminal: URL pública, link direto para o **Wizard Web Visual (`/setup` em Liquid Glass, `en` + `pt-BR`)** **e um QR Code ASCII** pronto para parear o App Android do admin imediatamente após concluir o setup.

### 2.1.1 Deploy em 1 Clique na Nuvem (Zero Terminal) + Pool Compartilhado para Convidados
Para quem não quer operar terminal SSH ou está montando um servidor para família, clientes ou equipe não-técnica:
1. **Templates Oficiais 1-Click Cloud:** templates prontos para **Coolify, Railway, Render, Hetzner/DigitalOcean Cloud-Init e Docker Compose** — basta apontar o domínio e concluir tudo pelo **Wizard Web Visual** no navegador (conectar 1 provedor de IA, escolher idioma padrão e escanear o QR Code no celular).
2. **Instance Shared AI & Voice Pool (IA Pronta de Fábrica para Perfis `member`):**
   - O administrador pode marcar provedores configurados na instância (ex.: OpenRouter, OpenAI, Anthropic, Gemini, Busca Web e motor de Voz) como **Compartilhados com Perfis Convidados**, definindo apenas um teto amigável de uso diário/mensal por perfil (`fair_use_budget`), sem nunca expor a chave bruta aos membros.
   - Resultado para pessoas não-técnicas: **o convidado não precisa saber o que é uma API Key, um provedor ou um ID de modelo** — ao aceitar o convite, o `Orin Auto`, o Pulse e a Voz ao Vivo já funcionam imediatamente! (Usuários avançados continuam podendo adicionar suas próprias chaves/assinaturas pessoais no próprio perfil).
3. **Convites Mágicos por Link e QR Code (`security_invites`):**
   - Em vez de enviar manualmente `"URL do servidor + usuário + senha provisória"`, o Admin clica em **`Invite Person`** (`Convidar Pessoa`) e compartilha um **Link Mágico de uso único** ou **QR Code de Convite**.
   - Ao abrir no navegador ou escanear no `Orin Pulse.apk`, a URL do servidor já vem preenchida; a pessoa só escolhe seu nome, seu **idioma preferido de conversa** (qualquer idioma) e define sua senha/biometria em 15 segundos.

### 2.2 Novos Subcomandos de Operação na VPS
Evolução de `src/agentos/launcher/cli.py` e `serve.py`:
- `orin server init`: wizard inicial ou reconfiguração segura de domínio/TLS/limites.
- `orin server status`: saúde de todos os workers, uso de CPU/RAM por sandbox de perfil, fila do Pulse, certificado TLS e espaço em disco.
- `orin server doctor`: auditoria completa de segurança (verifica permissões de arquivo, funcionamento real do sandbox de perfil, bloqueio SSRF, validade de TLS e integridade do banco), exportando relatório redigido.
- `orin server backup [--now | --restore <arquivo>]`: backup quente consistente (SQLite `VACUUM INTO` / pg_dump + manifesto cifrado de segredos) com verificação SHA-256 automática antes de qualquer `orin update`.
- `orin user create | list | disable | reset-password | quota`: gestão completa via CLI além da interface Admin Web.

---

## 3. Sandbox Multi-Perfil na VPS (Para Pulse e Orin Code)

### 3.1 Evolução de `InstanceCapabilities`
Hoje `src/agentos/configuration/capabilities.py` desativa `shell`, `mcp_stdio` e `plugin_hooks` quando `mode == RuntimeMode.SERVER`. Na `v1.0.0`, introduzimos o campo `sandbox_mode` (`none | bwrap | container`):

- Quando `RuntimeMode.SERVER` sobe com `ProfileSandboxManager` saudável e verificado no boot (`self_test()` obrigatório antes de abrir a porta HTTP!):
  - `shell = True` (**executado exclusivamente dentro do sandbox do `user_id` autenticado**)
  - `mcp_stdio = True` (**processos MCP stdio nascem dentro do sandbox do `user_id`**)
  - `profile_files = True` (workspaces gerenciados por perfil em `<data>/users/<user_id>/workspaces/`)
  - `host_folders = False` (perfis nunca montam pastas arbitrárias do sistema operacional da VPS fora de sua jaula `<data>/users/<user_id>/`)
  - `omniroute = False` por perfil (gerenciado apenas no nível de instância pelo Admin, se habilitado)
- **Fail-Closed:** se a VPS estiver em um kernel/container quebrado onde o `self_test()` do sandbox falhe no boot, o Orin recusa habilitar `shell`/`mcp_stdio` (ou aborta a subida se `ORIN_REQUIRE_SANDBOX=1`, padrão em produção) explicando exatamente qual flag de kernel falta.

### 3.2 Arquitetura do `ProfileSandboxManager` (`src/agentos/sandbox/`)
Todo processo filho disparado por um turno de **Orin Code**, por uma iniciativa do **Pulse**, por um **CLI de provedor** (`claude`, `codex`, `agy`) ou por **MCP stdio** na VPS passa pelo `ProfileSandboxRunner`:

```text
+-----------------------------------------------------------------------------------+
| HOST VPS (usuario: orin-daemon)                                                   |
| - Detem orin.db, ORIN_MASTER_KEY, tokens cifrados e Gateway FastAPI               |
| - Descriptografa apenas em memoria o token estritamente necessario para o turno   |
+-----------------------------------------+-----------------------------------------+
                                          | spawn via ProfileSandboxRunner(user_id)
                                          v
+-----------------------------------------------------------------------------------+
| JAULA DE EXECUCAO DO PERFIL (Linux User/Mount/PID/IPC/UTS Namespaces + cgroups v2)|
|                                                                                   |
| Filesystem (Mount Namespace):                                                     |
|   /usr, /bin, /lib, /opt/orin-toolchains  -> Read-Only bind mount                 |
|   /home/orin                              -> <data>/users/<user_id>/home (RW)     |
|   /workspaces                             -> <data>/users/<user_id>/workspaces(RW)|
|   /tmp                                    -> tmpfs efemero isolado (nosuid,nodev) |
|   /proc                                   -> novo procfs (oculta PIDs do host!)   |
|   BLOQUEADO (inexistente no mount ns):    orin.db, /opt/orin/config, outros users |
|                                                                                   |
| Credenciais de CLIs Isoladas:                                                     |
|   HOME=/home/orin -> logins OAuth de Claude/Codex/Antigravity, .gitconfig e       |
|   chaves SSH pertencem exclusivamente a este perfil, zero vazamento cross-user.   |
|                                                                                   |
| Rede (Network Egress Guard):                                                      |
|   Todo trafego sai via Egress Proxy por perfil (evolucao de browser/local_proxy): |
|   - BLOQUEIA loopback do host (127.0.0.0/8, ::1), redes internas RFC1918/link-    |
|     local e Cloud Metadata (169.254.169.254) -> previne SSRF contra VPS/Orin API  |
|   - Permite HTTPS/SSH externos + callback controlado apenas ao MCP socket efemero |
|     do proprio turno com token de escopo unico.                                   |
|                                                                                   |
| Recursos (cgroups v2 por perfil):                                                 |
|   memory.max (ex.: 4G), cpu.max, pids.max (ex.: 256 anti-forkbomb), disk quota    |
+-----------------------------------------------------------------------------------+
```

### 3.3 Dois Backends Suportados Automaticamente
1. **Padrão Leve (`bwrap` + `systemd-run --user --scope` / `cgroups v2`):** overhead próximo de zero (< 15ms por comando `Bash`), ideal para VPS de 2 a 8 vCPUs sem precisar de Docker daemon rodando como root.
2. **Isolamento Máximo Opcional (`podman` rootless por perfil):** mantém um container quente por perfil ativo (`orin-profile-<hash>`), com rootfs de imagem customizável (Python, Node, Rust, Go, Playwright) e snapshot/reset instantâneo do ambiente do perfil.

### 3.4 Preview de Aplicações Web no Orin Code em VPS
Quando o usuário usa `Orin Code` conectado à VPS e o agente sobe um servidor dev (`PreviewStart` na porta `5173` dentro do sandbox do perfil), o Gateway expõe um **túnel reverso autenticado por perfil** (`/preview/<session_slug>/...` ou subdomínio autenticado), acessível somente pelo `user_id` dono da conversa!

---

## 4. Camada de Segurança de Borda e Autenticação Mobile/API

### 4.1 Modelo de Credenciais: Web Cookies + Device Tokens / API Keys
Hoje `SessionSecurityService` (`src/agentos/accounts/session_security.py`) exige cookie `HttpOnly` + `Origin == ORIN_PUBLIC_URL`, adequado para navegadores mas incompatível com um APK nativo Android. Na `v1.0.0`, formalizamos **três mecanismos coexistentes e auditados**:

1. **Sessão Web (`agentos_session` Cookie + CSRF + Origin Check):** mantida para navegadores Desktop/Web na VPS (`SameSite=Lax`, `Secure`, `HttpOnly`, expiração deslizante).
2. **Device Sessions para o App Android (`security_devices`, nova tabela `0082`):**
   - Criadas via **Pareamento por QR Code de uso único** (validade de 120 segundos, gerado pelo usuário autenticado na Web em `Settings → Canais & Dispositivos → Parear Celular`) **ou** via login direto no app (`URL + usuário + senha` ou `API Key`).
   - Emite um **Access Token curto** (15 min) + **Refresh Token rotativo** vinculado ao identificador criptográfico do aparelho (chave pública gerada no Keystore do Android), com detecção de reuso de refresh token (revoga toda a família de tokens em caso de roubo).
   - Permite listar aparelhos conectados ("Pixel 9 Pro — último acesso há 2 min — São Paulo") e revogar qualquer celular com 1 clique.
3. **API Keys / Personal Access Tokens (`security_pats` evoluída):**
   - Prefixo identificável (`orin_pat_...`), armazenada apenas como hash `SHA-256` com salt de domínio no banco, nunca reexibida após criação.
   - **Escopos granulares obrigatórios:**
     - `pulse:read` (ler feed, objetivos e status)
     - `pulse:interact` (conversar com Pulses, voz ao vivo, criar objetivos)
     - `pulse:approve` (aprovar/rejeitar iniciativas do Pulse)
     - `code:full` (acessar e operar sessões Orin Code/Chat)
     - `admin` (exclusivo para administradores de instância)
   - Uma API Key gerada exclusivamente para usar no celular pode receber apenas `pulse:read`, `pulse:interact` e `pulse:approve`, seguindo o princípio do menor privilégio!

### 4.2 Defesa Ativa Contra Ataques em VPS Exposta à Internet
1. **Proteção de Autenticação e Brute-Force:**
   - Senhas com `Argon2id` (memória calibrada) e `burn_password_check` em tempo constante para impedir enumeração de nomes de perfis.
   - Rate-limit progressivo em duas camadas: por `(ip_subnet, endpoint)` e por `(username_normalizado)` com bloqueio exponencial e alerta opcional ao Admin via Pulse/Discord após rajadas suspeitas.
   - Suporte a **2FA TOTP (RFC 6238) / Passkeys (WebAuthn)** opcional por perfil e recomendável para contas `admin`.
2. **Endurecimento HTTP, SSE e WebSockets:**
   - Conexões SSE (`/v1/events/global`) e WebSockets de Voz (`LiveVoice`) em clientes não-cookie autenticam via **Ticket Efêmero de 30s** (`POST /v1/auth/stream-ticket`), evitando jamais trafegar tokens na query string da URL (que vazariam em logs de proxy).
   - Limite rígido de tamanho de body (`Content-Length` cap antes de bufferizar em memória), timeouts anti-Slowloris e cabeçalhos padrão (`Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `Frame-Ancestors 'none'`, `Content-Security-Policy` restritiva).
3. **Isolamento Absoluto Entre Perfis (Invariante Zero-Leak):**
   - Toda tabela de domínio (`pulse_*`, `conversations`, `agent_memories`, `projects`, `schedules`, `mcp_servers`, `provider_api_keys`, `discord_*`, `security_devices`) é particionada logicamente por `user_id`.
   - Segredos de provedores (`ProviderSecretCipher`) passam a usar **HKDF derivado por perfil** (`HKDF(ORIN_MASTER_KEY, info="user:" + user_id)`), garantindo separação criptográfica entre perfis mesmo no banco em repouso.
   - Qualquer tentativa de acesso a ID pertencente a outro `user_id` retorna invariavelmente `404 Not Found` (validado automaticamente em `tests/integration/api/test_profile_isolation.py`).
