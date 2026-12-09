/**
 * `setInterval` que não dispara enquanto a aba/janela está oculta.
 *
 * O polling dos painéis (overview, tarefas, menu lateral, meta, pipeline, fallback do SSE global)
 * continuava batendo na API com a aba em segundo plano: até ~120 requisições/min por aba oculta com uma
 * conversa rodando. Aqui o tick é pulado enquanto `document.visibilityState === 'hidden'` e, ao voltar a
 * ficar visível, o callback roda uma vez na hora, para a tela não mostrar dado velho até o próximo tick.
 *
 * Retorna a função que para o intervalo e remove o listener.
 */
export function setVisibleInterval(callback: () => void, intervalMs: number): () => void {
  const doc: Document | undefined = typeof document === 'undefined' ? undefined : document
  const isHidden = () => doc?.visibilityState === 'hidden'
  let skippedWhileHidden = false
  const timer = globalThis.setInterval(() => {
    if (isHidden()) {
      skippedWhileHidden = true
      return
    }
    callback()
  }, intervalMs)
  const onVisibilityChange = () => {
    if (!isHidden() && skippedWhileHidden) {
      skippedWhileHidden = false
      callback()
    }
  }
  doc?.addEventListener('visibilitychange', onVisibilityChange)
  return () => {
    globalThis.clearInterval(timer)
    doc?.removeEventListener('visibilitychange', onVisibilityChange)
  }
}
