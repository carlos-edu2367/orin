import { Component, type CSSProperties, type ErrorInfo, type ReactNode } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { ApiError } from '../api/errors'
import { redactDiagnosticText } from '../lib/redactDiagnostic'

export type AppErrorBoundaryProps = {
  children: ReactNode
  scope?: 'app' | 'route'
  fallback?: ReactNode
  resetKey?: string
  onGoHome?: () => void
}

type AppErrorBoundaryState = {
  hasError: boolean
  error: unknown
  componentStack: string | null
  copied: boolean
  copyFailed: boolean
}

const MAX_MESSAGE_CHARS = 500
const MAX_STACK_LINES = 12
const MAX_STACK_CHARS = 1200
const MAX_COMPONENT_STACK_LINES = 10
const MAX_COMPONENT_STACK_CHARS = 800

function sanitizeDiagnosticText(raw: string, maxChars: number): string {
  const redacted = redactDiagnosticText(raw).trim()
  return redacted.length > maxChars ? `${redacted.slice(0, maxChars - 1)}…` : redacted
}

function truncateLines(raw: string, maxLines: number, maxChars: number): string {
  const lines = raw
    .split(/\r?\n/)
    .map((line) => line.trimEnd())
    .filter((line) => line.length > 0)
    .slice(0, maxLines)
    .join('\n')
  return sanitizeDiagnosticText(lines, maxChars)
}

function extractUnavailableInfo(error: unknown): { isUnavailable: boolean; retryAfter: number | null } {
  if (error instanceof ApiError && error.status === 503) {
    return { isUnavailable: true, retryAfter: error.retryAfter }
  }
  if (error && typeof error === 'object') {
    const candidate = error as { status?: unknown; retryAfter?: unknown }
    if (typeof candidate.status === 'number' && candidate.status === 503) {
      const retryAfter =
        typeof candidate.retryAfter === 'number' && Number.isFinite(candidate.retryAfter) && candidate.retryAfter >= 0
          ? candidate.retryAfter
          : null
      return { isUnavailable: true, retryAfter }
    }
  }
  return { isUnavailable: false, retryAfter: null }
}

function readAppVersion(): string {
  const env = (import.meta as { env?: Record<string, unknown> }).env
  if (env && typeof env.VITE_APP_VERSION === 'string' && env.VITE_APP_VERSION.trim()) {
    return env.VITE_APP_VERSION.trim()
  }
  return '0.13.8'
}

export function buildDiagnosticText(
  error: unknown,
  scope: 'app' | 'route',
  componentStack: string | null,
): string {
  const routePath = redactDiagnosticText(
    typeof window !== 'undefined' ? window.location.pathname || '/' : '/',
  )
  const timestamp = new Date().toISOString()
  const version = readAppVersion()
  const message =
    error instanceof Error
      ? sanitizeDiagnosticText(error.message || error.name, MAX_MESSAGE_CHARS)
      : sanitizeDiagnosticText(String(error ?? 'Erro desconhecido'), MAX_MESSAGE_CHARS)
  const stack = error instanceof Error && typeof error.stack === 'string'
    ? truncateLines(error.stack, MAX_STACK_LINES, MAX_STACK_CHARS)
    : ''
  const compStack = componentStack
    ? truncateLines(componentStack, MAX_COMPONENT_STACK_LINES, MAX_COMPONENT_STACK_CHARS)
    : ''

  const lines = [
    'Orin — Diagnóstico de erro da interface',
    `Data: ${timestamp}`,
    `Versão: ${version}`,
    `Escopo: ${scope}`,
    `Rota: ${routePath}`,
    `Mensagem: ${message}`,
  ]
  if (stack) {
    lines.push('Stack:', stack)
  }
  if (compStack) {
    lines.push('Componentes:', compStack)
  }
  return lines.join('\n')
}

export class AppErrorBoundary extends Component<AppErrorBoundaryProps, AppErrorBoundaryState> {
  state: AppErrorBoundaryState = {
    hasError: false,
    error: null,
    componentStack: null,
    copied: false,
    copyFailed: false,
  }

  static getDerivedStateFromError(error: unknown): Partial<AppErrorBoundaryState> {
    return {
      hasError: true,
      error,
      copied: false,
      copyFailed: false,
    }
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    this.setState({ componentStack: info.componentStack ?? null })
    console.error('[Orin] Uncaught UI error:', error, info.componentStack)
  }

  componentDidUpdate(prevProps: AppErrorBoundaryProps): void {
    if (this.state.hasError && prevProps.resetKey !== this.props.resetKey) {
      this.handleReset()
    }
  }

  private handleReset = (): void => {
    this.setState({
      hasError: false,
      error: null,
      componentStack: null,
      copied: false,
      copyFailed: false,
    })
  }

  private handleGoHome = (): void => {
    this.props.onGoHome?.()
    if (!this.props.resetKey || this.props.resetKey === '/') {
      this.handleReset()
    }
  }

  private handleCopyDiagnostic = async (): Promise<void> => {
    const scope = this.props.scope ?? 'app'
    const text = buildDiagnosticText(this.state.error, scope, this.state.componentStack)
    try {
      if (typeof navigator !== 'undefined' && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(text)
        this.setState({ copied: true, copyFailed: false })
        return
      }
      this.setState({ copied: false, copyFailed: true })
    } catch {
      this.setState({ copied: false, copyFailed: true })
    }
  }

  private handleOpenLogs = (): void => {
    if (typeof window !== 'undefined' && typeof window.orinDesktop?.openLogs === 'function') {
      void window.orinDesktop.openLogs()
    }
  }

  render(): ReactNode {
    if (!this.state.hasError) {
      return this.props.children
    }
    if (this.props.fallback !== undefined) {
      return this.props.fallback
    }

    const scope = this.props.scope ?? 'app'
    const { isUnavailable, retryAfter } = extractUnavailableInfo(this.state.error)
    const canOpenLogs = typeof window !== 'undefined' && typeof window.orinDesktop?.openLogs === 'function'

    const containerStyle: CSSProperties = {
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'center',
      minHeight: scope === 'app' ? '100vh' : '60vh',
      padding: '24px',
      background: 'var(--orin-page-bg)',
      color: 'var(--orin-text-primary)',
      fontFamily: 'var(--orin-font-sans)',
    }

    const cardStyle: CSSProperties = {
      width: '100%',
      maxWidth: '520px',
      padding: '24px',
      borderRadius: '14px',
      background: isUnavailable ? 'var(--orin-surface)' : 'var(--orin-surface-2)',
      border: '1px solid var(--orin-border)',
      display: 'flex',
      flexDirection: 'column',
      gap: '14px',
    }

    const titleStyle: CSSProperties = {
      margin: 0,
      fontSize: '18px',
      fontWeight: 600,
      color: 'var(--orin-text-primary)',
    }

    const bodyStyle: CSSProperties = {
      margin: 0,
      fontSize: '14px',
      lineHeight: 1.5,
      color: 'var(--orin-text-secondary)',
    }

    const actionsStyle: CSSProperties = {
      display: 'flex',
      flexWrap: 'wrap',
      gap: '10px',
      marginTop: '4px',
    }

    const primaryButtonStyle: CSSProperties = {
      padding: '8px 14px',
      borderRadius: '8px',
      border: '1px solid var(--orin-accent-border)',
      background: 'var(--orin-accent)',
      color: 'var(--orin-accent-ink)',
      fontSize: '13px',
      fontWeight: 600,
      cursor: 'pointer',
    }

    const secondaryButtonStyle: CSSProperties = {
      padding: '8px 14px',
      borderRadius: '8px',
      border: '1px solid var(--orin-border-strong)',
      background: 'var(--orin-surface-3)',
      color: 'var(--orin-text-primary)',
      fontSize: '13px',
      fontWeight: 500,
      cursor: 'pointer',
    }

    if (isUnavailable) {
      const waitHint =
        retryAfter !== null && retryAfter > 0
          ? `O serviço local do Orin está temporariamente indisponível. Tente novamente em cerca de ${Math.ceil(retryAfter)} s.`
          : 'O serviço local do Orin está temporariamente indisponível. Aguarde alguns instantes e tente novamente.'

      return (
        <main style={containerStyle}>
          <section
            style={cardStyle}
            role="status"
            aria-live="polite"
            data-tone="neutral"
            data-error-scope={scope}
          >
            <h1 style={titleStyle}>Serviço temporariamente indisponível</h1>
            <p style={bodyStyle}>{waitHint}</p>
            <div style={actionsStyle}>
              <button type="button" style={primaryButtonStyle} onClick={this.handleReset}>
                Tentar novamente
              </button>
              {scope === 'route' && this.props.onGoHome && (
                <button type="button" style={secondaryButtonStyle} onClick={this.handleGoHome}>
                  Voltar ao início
                </button>
              )}
              {canOpenLogs && (
                <button type="button" style={secondaryButtonStyle} onClick={this.handleOpenLogs}>
                  Abrir pasta de logs
                </button>
              )}
            </div>
          </section>
        </main>
      )
    }

    const heading =
      scope === 'app'
        ? 'Algo inesperado interrompeu a interface'
        : 'Não foi possível exibir esta tela'

    return (
      <main style={containerStyle}>
        <section
          style={cardStyle}
          role="alert"
          data-tone="error"
          data-error-scope={scope}
        >
          <h1 style={titleStyle}>{heading}</h1>
          <p style={bodyStyle}>
            O Orin encontrou um erro inesperado. Você pode tentar novamente ou copiar o diagnóstico técnico para análise.
          </p>
          <div style={actionsStyle}>
            <button type="button" style={primaryButtonStyle} onClick={this.handleReset}>
              Tentar novamente
            </button>
            {scope === 'route' && this.props.onGoHome && (
              <button type="button" style={secondaryButtonStyle} onClick={this.handleGoHome}>
                Voltar ao início
              </button>
            )}
            <button
              type="button"
              style={secondaryButtonStyle}
              onClick={() => { void this.handleCopyDiagnostic() }}
            >
              {this.state.copied ? 'Diagnóstico copiado' : 'Copiar diagnóstico'}
            </button>
            {canOpenLogs && (
              <button type="button" style={secondaryButtonStyle} onClick={this.handleOpenLogs}>
                Abrir pasta de logs
              </button>
            )}
          </div>
          {this.state.copyFailed && (
            <p style={{ ...bodyStyle, fontSize: '12px' }}>
              Não foi possível copiar automaticamente para a área de transferência.
            </p>
          )}
        </section>
      </main>
    )
  }
}

export function RouteErrorBoundary({
  children,
  fallback,
}: {
  children: ReactNode
  fallback?: ReactNode
}) {
  const location = useLocation()
  const navigate = useNavigate()
  return (
    <AppErrorBoundary
      scope="route"
      fallback={fallback}
      resetKey={location.pathname}
      onGoHome={() => {
        navigate('/')
      }}
    >
      {children}
    </AppErrorBoundary>
  )
}
