# 04 — App Mobile Android (`.apk`) Exclusivo para o Pulse

## 1. Propósito e Escopo do Produto Mobile

O aplicativo Android do Orin `1.0.0` (`Orin Pulse.apk`) **não é uma cópia espremida da IDE do Orin Code**. Ele é um cliente nativo ultra-minimalista, fluido (60/120fps) e tátil, desenhado especificamente para quem mantém o Orin rodando em servidor/VPS e deseja carregar seus **Pulses** no bolso:

- Conversar por voz natural ou texto com qualquer Pulse do perfil **no idioma de preferência do usuário** (qualquer idioma humano — Inglês, Português, Espanhol, Japonês, Francês, etc. — enquanto a interface do app roda nativamente em **Inglês `en`** com tradução completa em **Português `pt-BR`**).
- **Experiência 100% pensada para pessoas não-técnicas:** zero configuração manual obrigatória — escanear 1 QR Code de convite ou pareamento já deixa servidor, perfil, idioma e notificações Push prontos em segundos.
- Receber **notificações push imediatas ou resumos matinais** sobre descobertas, lembretes, documentos preparados e bloqueios acompanhados pelos agentes na VPS.
- **Aprovar, ajustar ou rejeitar iniciativas** com um gesto ou direto da barra de notificações do Android.
- Gerenciar objetivos ativos, personalizar o mascote/orb do Pulse, configurar o Discord e **alternar instantaneamente entre diferentes perfis ou diferentes servidores Orin**.

---

## 2. Stack Tecnológica (`mobile/`)

| Camada | Tecnologia Escolhida | Justificativa Técnica |
| --- | --- | --- |
| **Runtime & Build** | **React Native (New Architecture / Fabric) + Expo Prebuild (CNG)** em `mobile/` | Compartilha TypeScript e contratos da API com o Orin, gera `.apk` nativo standalone assinado (`gradlew assembleRelease`) sem depender da Expo Cloud. |
| **Shaders, Orbs & Liquid Glass** | **`@shopify/react-native-skia` + `react-native-reanimated` v3** | Permite shaders SkSL reais de refração líquida (*Liquid Glass* da `image (34).png`), blur dinâmico e esferas/mascotes fluidos a 120fps na thread de UI/GPU, superando limitações de blur do WebView/Android padrão. |
| **Gestos & Feedback Tátil** | `react-native-gesture-handler` + `expo-haptics` | Swipes físicos nos cards de iniciativa do Pulse, bottom sheets elásticos e resposta háptica sutil em cada aprovação ou mudança de estado da voz. |
| **Áudio & Voz em Tempo Real** | `react-native-webrtc` / WebSocket PCM Streaming + VAD nativo | Baixa latência full-duplex com cancelamento de eco de hardware (AEC) do Android e suporte a conversa com tela bloqueada / fone Bluetooth. |
| **Cofre de Credenciais** | `expo-secure-store` (Android Keystore AES-256-GCM) | Armazena tokens de dispositivo, API Keys e perfis cadastrados com criptografia apoiada em hardware. |
| **Estado & Cache Offline** | `@tanstack/react-query` + `react-native-mmkv` | Abertura instantânea (< 150ms) exibindo o último estado do Feed, dos Pulses e do histórico mesmo em rede móvel instável, sincronizando deltas ao reconectar. |

---

## 3. Conexão ao Servidor, API Keys e Multi-Perfil

Como o app é voltado a servidores auto-hospedados (VPS), a experiência de conexão e troca de contas é tratada como fluxo de primeira classe (inspirado no onboarding Liquid Glass da `image (34).png`):

### 3.1 Conexão Zero-Config na Primeira Abertura (Foco em Não-Técnicos)
1. **1-Scan QR Code — Pareamento ou Convite Mágico (Padrão Recomendado — < 10 segundos):**
   - A tela inicial do app destaca um único botão primário luminoso: **`Scan QR Code`** (`Escanear QR Code`).
   - Aceita tanto o **QR de Pareamento** gerado por um perfil já logado na Web (`Settings → Channels & Mobile → Pair Phone`) quanto o **QR de Convite Mágico** enviado pelo administrador do servidor para um familiar, cliente ou membro da equipe não-técnico.
   - Em uma única leitura, o app configura automaticamente a `URL do Servidor`, valida o certificado TLS, cria a `DeviceSession` no Android Keystore, registra o canal de Push Notification, detecta o idioma preferido da pessoa e já abre o Pulse pronto para conversar (aproveitando o *Shared AI Pool* do servidor, sem pedir nenhuma chave de API!).
2. **Conexão Manual Simplificada (`Connect with Server Address`):**
   - **URL do Servidor + Login de Perfil (`username` + `password` + `2FA` se ativo):** valida `/healthz` e HTTPS automaticamente (completando `https://` se o usuário digitar só `orin.meudominio.com`).
   - **URL do Servidor + API Key (`orin_pat_...`, recolhido em *Advanced*):** para usuários técnicos que preferem restringir o aparelho a escopos específicos (`pulse:read`, `pulse:interact`, `pulse:approve`).

### 3.2 Multi-Servidor e Multi-Perfil Nativo (`AccountSwitcherSheet`)
O app suporta registrar **múltiplos perfis no mesmo servidor** (ex.: perfil *Admin* e perfil *Projetos Pessoais*) ou **múltiplos servidores distintos** (ex.: *VPS Empresa* e *VPS Pessoal*):
- Um gesto de deslizar/tocar no avatar de perfil no canto abre o **Switcher Liquid Glass** listando todas as conexões salvas, com indicador online/offline de cada servidor e contagem de itens pendentes por perfil.
- Cada conta possui armazenamento local (`MMKV` namespace isolado por `server_id + user_id`) e registro próprio de Push Notification, evitando qualquer mistura de dados locais ao alternar de perfil.

---

## 4. Arquitetura de Telas e Experiência Visual do APK

Toda a navegação do APK foge de tabbars pesadas: usa um **palco limpo em tela cheia** com header flutuante translúcido e transições coreografadas em vidro líquido.

### 4.1 Header Global Minimalista (`en` Nativo + `pt-BR`, Padrão `image (33).png`)
```text
[ ≡ / Profile ]             [ ● Pulse · Main ▾ ]             [ ◉ Voice | Chat ]
```
- **Esquerda:** abre drawer translúcido (Histórico rápido de conversas do Pulse, Objetivos, Configurações & Switcher de Perfil/Servidor).
- **Centro (Pílula Liquid Glass):** mostra o Pulse ativo (`Pulse`, `KinoBy`, `Studies`, etc.) com mini-dot luminoso indicando seu estado ao vivo. Tocar abre um seletor em vidro para trocar entre o **Primary Pulse**, **Extra Pulses** ou criar um **`+ New Pulse`** com templates prontos de 1 toque direto pelo celular.
- **Direita (Pílula Toggle):** alterna com transição fluida entre os modos principais (**Feed/Chat** e **Voice Stage**).

### 4.2 Tela 1 — Pulse Feed & Presença (Home do App)
- **Topo:** `<PulseAvatarSkia />` médio respirando suavemente + saudação/síntese contextual curta (*"Bom dia, Carlos. Preparei 2 análises durante a noite."*).
- **Pilha de Iniciativas em Liquid Glass:**
  - Cards translúcidos com borda refrativa de `1px`, tag do objetivo/projeto, resumo direto e agentes que trabalharam.
  - **Gestos físicos rápidos:**
    - *Swipe Direita (com confirmação háptica):* **Aprovar / Continuar** (quando iniciativa está em `awaiting_approval`) ou **Marcar como Útil**.
    - *Swipe Esquerda:* **Adiar (Snooze)** ou **Dispensar** (com opção rápida *"Menos disso"* para calibrar o aprendizado do Pulse).
    - *Tap no Card:* expande sheet Liquid Glass com detalhes completos, arquivos/evidências, diff resumido (se houver branch preparada pelo agente) e botão **"Discutir com o Pulse"** (abre conversa já ancorada naquela iniciativa).
- **Cápsula Inferior Flutuante:** campo `Enviar mensagem ou objetivo...` + botão circular luminoso de microfone ao lado (um toque inicia ditado rápido; segurar ou tocar no modo Voz entra no `Voice Stage`).

### 4.3 Tela 2 — Pulse Voice Stage (Espelhando `3. Voice Chat` da Referência)
- Fundo atmosférico escuro profundo reagindo sutilmente às cores do mascote/orb do Pulse selecionado.
- **Centro:** `<PulseAvatarSkia size={220} />` (Orb iridescente fluido tipo *Aura* ou Mascote Orin Glass) renderizado em Skia com deformação harmônica em tempo real conforme a fala do usuário e a resposta do Pulse.
- **Legenda Viva Editorial:** transcrição e fala do Pulse centralizadas abaixo da esfera com fade vertical suave nas linhas anteriores (exatamente como na referência `image (33).png`).
- **Rodapé Minimalista:** badge sutil de estado (`Ouvindo`, `Pensando`, `Orquestrando Explorer...`), botão central circular luminoso de microfone (com halo pulsante e suporte a *barge-in* — falar interrompe naturalmente o Pulse) e dois ícones discretos nas extremidades (alto-falante/Bluetooth e retorno rápido ao Feed/Cards).

### 4.4 Tela 3 — Pulse Chat Contínuo (Espelhando `4. Chat` da Referência)
- Conversa limpa com o Pulse selecionado, sem ruído técnico de logs brutos de ferramentas.
- Quando o Pulse referencia outro contexto, objetivo ou sessão de código que ele iniciou na VPS, renderiza um **Card Linkado em Vidro** dentro da mensagem (ex.: `[ Fix Session Leak · branch pulse/fix-leak   há 12m  > ]`), exatamente como o card `Training 6d. ago >` da referência enviada.
- Suporte a envio de fotos da câmera, prints, áudios curtos e documentos para alimentar objetivos e investigações do Pulse na hora.

### 4.5 Tela 4 — Personalização Viva, Objetivos & Discord Mobile
- **Studio do Pulse (Estilo `image (34).png`):**
  - Escolha visual entre *Orbs Luminosos* e *Mascotes*, cores, nível de refração, timbre de voz, nome do Pulse e slider tátil de **Nível de Autonomia (`0` a `4`)** com explicação clara do que muda em cada nível.
- **Gestão de Objetivos:** aprovar objetivos inferidos, criar novos objetivos em 10 segundos e pausar/arquivar metas antigas.
- **Controle Completo do Discord & Notificações:** ativar/pausar bot Discord, vincular canais por Pulse, definir Horário de Silêncio e ajustar urgência de notificações Push por perfil.

---

## 5. Arquitetura de Push Notifications para Servidores Auto-Hospedados

Notificações push em software *self-hosted* (onde cada pessoa roda sua própria VPS) enfrentam um desafio clássico: o dono da VPS não deve ser obrigado a criar conta no Google Cloud/Firebase nem compilar seu próprio APK para receber push, e ao mesmo tempo **nenhum dado sensível do usuário pode vazar para servidores externos**.

Resolvemos isso com uma **Arquitetura Dual-Mode com Wake Criptografado Zero-Knowledge**:

```text
[VPS do Usuario (Orin Server)]
       |
       +---> Modo A (Padrao Zero-Config): envia apenas Wake Payload opaco/cifrado
       |     { server_id_hash, event_id, urgency } via HTTPS para [Orin Push Gateway]
       |     -> FCM entrega o sinal de despertar ao APK oficial instalado
       |     -> O APK acorda em background, conecta DIRETO na VPS do usuario com seu
       |        Device Token, baixa o titulo/resumo real e exibe a Rich Notification!
       |
       +---> Modo B (100% Soberano / Sem Google / LAN / Tailscale):
             Servico leve Android (UnifiedPush ou Foreground SSE KeepAlive opcional
             com reconexao adaptativa) conectado diretamente em /v1/events/mobile-stream
             na VPS do usuario, zero trafego passando por Google ou relay externo.
```

### 5.1 Notificações Ricas Acionáveis no Android
- **Canais de Notificação Nativos do Android (separados por urgência):**
  - `Pulse · Aprovações e Urgentes` (som suave customizado + vibração tátil; respeita Horário de Silêncio salvo exceções críticas configuradas).
  - `Pulse · Descobertas e Propostas` (entrega silenciosa ou padrão).
  - `Pulse · Resumo Diário` (agrupado no horário matinal escolhido pelo usuário).
- **Botões Diretos na Notificação (sem precisar abrir o app):**
  - Para pedidos de aprovação: **`[ Aprovar ]`** · **`[ Adiar 2h ]`** · **`[ Rejeitar ]`** (executam chamada autenticada em background direto à VPS e atualizam o estado imediatamente no Web e no Discord).
  - Para mensagens/perguntas do Pulse: **`[ Responder ]`** (`RemoteInput` nativo do Android direto da notificação).

---

## 6. Distribuição, Assinatura e Atualização do `.apk`

1. **Build Oficial Reprodutível (`release.yml`):**
   - Pipeline dedicado no GitHub Actions compila `orin-pulse-v1.0.0-arm64-v8a.apk` e `orin-pulse-v1.0.0-universal.apk`, assinados com certificado oficial de release Android V2/V3/V4.
2. **Download Facilitado Direto da Própria VPS:**
   - Na tela `Settings → Canais & Dispositivos` da VPS do usuário, além do link oficial do GitHub Release, o Orin exibe um QR Code de download rápido apontando para a versão exata do `.apk` compatível com aquele servidor.
3. **Verificador de Atualização Integrado:**
   - O APK consulta `/v1/mobile/compatibility` na VPS conectada (`min_apk_version`, `latest_apk_version`, `apk_download_url`, `sha256`), avisando com um card discreto quando houver nova versão disponível e validando o hash SHA-256 antes de acionar o instalador pacote do Android.
