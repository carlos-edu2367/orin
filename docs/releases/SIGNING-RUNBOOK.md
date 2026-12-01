# Runbook de Assinatura Ed25519 de Releases (R-28)

1. No repositório GitHub, acesse **Settings -> Environments -> New environment** e crie o environment `release` com **Required reviewers** habilitado.
2. Em uma máquina confiável (offline ou segura), gere o par de chaves Ed25519:
   `PYTHONPATH=src python scripts/sign_release.py --keygen --key-id release-2026-v1`
3. Salve o valor privado impresso no secret **`ORIN_RELEASE_ED25519_PRIVATE_KEY`** dentro do Environment `release` (nunca no repositório nem em secrets globais sem aprovação).
4. Adicione a linha `ReleasePublicKey(...)` impressa em `RELEASE_SIGNING_PUBLIC_KEYS` no arquivo `src/agentos/installation/signing.py` e publique um commit revisado.
5. Antes de gerar a tag `vX.Y.Z`, garanta que `docs/releases/X.Y.Z.md` existe com as notas da versão e que o workflow `ci.yml` concluiu verde no commit alvo.
6. O job `publish` de `.github/workflows/release.yml` assina `release.json` (bytes exatos) e cada pacote (`orin-archive-sha256-v1`), verifica contra `RELEASE_SIGNING_PUBLIC_KEYS` e publica os `.sig` junto aos ativos.
7. **Rotação de chaves:** gere um novo par com novo `--key-id`, adicione a nova chave pública em `RELEASE_SIGNING_PUBLIC_KEYS` **mantendo a chave anterior** durante a janela de transição, atualize `ORIN_RELEASE_ED25519_PRIVATE_KEY` + `ORIN_RELEASE_KEY_ID`, e só remova a chave antiga quando todas as instalações ativas tiverem migrado.
