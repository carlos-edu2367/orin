import { isValidElement, memo, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import ReactMarkdown, { defaultUrlTransform, type Components } from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Link, useInRouterContext } from 'react-router-dom'
import type { ApiClient } from '../../api/client'
import { ActivityCard } from './ActivityCard'
import { copyTextToClipboard } from '../../utils/clipboard'
import { hasResidualToolMarkers, parseResidualToolBlocks } from './residualToolBlocks'
import {
  InlineWorkspaceFilePill,
  parseWorkspaceReference,
  previewKindFor,
  workspaceFileUrl,
  type WorkspaceFilePreviewHandler,
} from './WorkspaceFileCard'

export type MarkdownMessageProps = {
  content: string
  conversationId?: string
  client?: ApiClient
  onPreview?: WorkspaceFilePreviewHandler
  onPreviewWorkspaceFile?: (path: string, label?: string) => void
  openExternalLinksInNewTab?: boolean
}

/** App routes the Pulse links to from its messages (e.g. a finished task's conversation). */
const INTERNAL_APP_ROUTE = /^\/(?:chats|pulse|projects)\/[A-Za-z0-9_\-./]+$/

export function isInternalAppRoute(href: string | undefined): href is string {
  return typeof href === 'string' && INTERNAL_APP_ROUTE.test(href) && !href.includes('..')
}

/** Navigates inside the app instead of reloading it; falls back to a plain link outside a router. */
function InternalAppLink({ href, children }: { href: string; children: ReactNode }) {
  const inRouter = useInRouterContext()
  return inRouter ? <Link to={href}>{children}</Link> : <a href={href}>{children}</a>
}

function extractTextContent(node: ReactNode): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(extractTextContent).join('')
  if (isValidElement<{ children?: ReactNode }>(node)) return extractTextContent(node.props.children)
  return ''
}

function extractCodeLanguage(node: ReactNode): string {
  if (Array.isArray(node)) {
    for (const child of node) {
      const found = extractCodeLanguage(child)
      if (found !== 'código') return found
    }
    return 'código'
  }
  if (isValidElement<{ className?: string; children?: ReactNode }>(node)) {
    const className = node.props.className ?? ''
    const match = /language-([\w+-]+)/i.exec(className)
    if (match?.[1]) {
      return match[1].toLowerCase()
    }
    if (node.props.children) {
      return extractCodeLanguage(node.props.children)
    }
  }
  return 'código'
}

function MarkdownCodeBlock({ children }: { children?: ReactNode }) {
  const [copied, setCopied] = useState(false)
  const timerRef = useRef<number | null>(null)
  const language = extractCodeLanguage(children)
  const codeText = extractTextContent(children).replace(/\n$/, '')

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current)
      }
    }
  }, [])

  const handleCopy = async () => {
    const ok = await copyTextToClipboard(codeText)
    if (!ok) return
    setCopied(true)
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current)
    }
    timerRef.current = window.setTimeout(() => {
      setCopied(false)
      timerRef.current = null
    }, 1500)
  }

  return (
    <div className="markdown-code-block" data-testid="markdown-code-block" data-language={language}>
      <div className="markdown-code-block__header">
        <span className="markdown-code-block__lang" data-testid="markdown-code-language">
          {language}
        </span>
        <button
          type="button"
          className="markdown-code-block__copy"
          aria-label="Copiar código"
          onClick={() => void handleCopy()}
        >
          {copied ? 'Copiado!' : 'Copiar'}
        </button>
      </div>
      <pre>{children}</pre>
    </div>
  )
}

const REMARK_PLUGINS = [remarkGfm]

export function markdownUrlTransform(url: string): string {
  if (url.startsWith('workspace://')) {
    return url
  }
  const transformed = defaultUrlTransform(url)
  if (!transformed) {
    return ''
  }
  if (/^\s*https?:/i.test(transformed)) {
    try {
      const parsed = new URL(transformed)
      if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
        if (parsed.username !== '' || parsed.password !== '') {
          return ''
        }
      }
    } catch {
      return ''
    }
  }
  return transformed
}

const MarkdownSegmentView = memo(function MarkdownSegmentView({
  content,
  conversationId,
  onPreview,
  onPreviewWorkspaceFile,
  openExternalLinksInNewTab = false,
}: {
  content: string
  conversationId?: string
  onPreview?: WorkspaceFilePreviewHandler
  onPreviewWorkspaceFile?: (path: string, label?: string) => void
  openExternalLinksInNewTab?: boolean
}) {
  const components = useMemo<Components>(
    () => ({
      pre: ({ children }) => <MarkdownCodeBlock>{children}</MarkdownCodeBlock>,
      img: ({ src, alt }) => {
        const reference = src ? parseWorkspaceReference(src, conversationId ?? '') : null
        if (!reference) {
          return <img src={src} alt={alt ?? ''} loading="lazy" />
        }
        const inlineUrl = workspaceFileUrl(reference, 'inline')
        const kind = previewKindFor(reference.path)
        if (kind === 'audio') {
          return <audio className="workspace-file-card__media workspace-file-card__audio" controls preload="metadata" src={inlineUrl} aria-label={alt || reference.name || reference.path} />
        }
        if (kind === 'video') {
          return <video className="workspace-file-card__media workspace-file-card__video" controls preload="metadata" src={inlineUrl} aria-label={alt || reference.name || reference.path} />
        }
        return <img className="workspace-file-card__media workspace-file-card__image" src={inlineUrl} alt={alt || reference.name || reference.path} loading="lazy" />
      },
      a: ({ href, children }) => {
        const reference = href ? parseWorkspaceReference(href, conversationId ?? '') : null
        if (!reference) {
          if (isInternalAppRoute(href)) {
            return <InternalAppLink href={href}>{children}</InternalAppLink>
          }
          const isExternalHttp = Boolean(openExternalLinksInNewTab && href && /^https?:\/\//i.test(href))
          return isExternalHttp ? (
            <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>
          ) : (
            <a href={href}>{children}</a>
          )
        }
        const workspacePath = reference.path
        const labelText = extractTextContent(children).trim() || reference.name || workspacePath
        const handlePreview = (path: string, label?: string) => {
          if (onPreviewWorkspaceFile) {
            onPreviewWorkspaceFile(path, label)
          } else if (onPreview) {
            onPreview({
              conversationId: conversationId ?? '',
              path,
              name: label || reference.name,
            })
          }
        }
        return (
          <InlineWorkspaceFilePill
            path={workspacePath}
            label={labelText}
            conversationId={conversationId}
            onPreview={onPreviewWorkspaceFile || onPreview ? handlePreview : undefined}
          />
        )
      },
    }),
    [conversationId, onPreview, onPreviewWorkspaceFile, openExternalLinksInNewTab],
  )

  return (
    <ReactMarkdown
      remarkPlugins={REMARK_PLUGINS}
      urlTransform={markdownUrlTransform}
      components={components}
    >
      {content}
    </ReactMarkdown>
  )
})

export const MarkdownMessage = memo(function MarkdownMessage({
  content,
  conversationId,
  client,
  onPreview,
  onPreviewWorkspaceFile,
  openExternalLinksInNewTab = false,
}: MarkdownMessageProps) {
  const hasMarkers = useMemo(() => hasResidualToolMarkers(content), [content])
  const segments = useMemo(
    () => (hasMarkers ? parseResidualToolBlocks(content) : null),
    [content, hasMarkers],
  )
  const effectivePreview = useMemo<WorkspaceFilePreviewHandler | undefined>(
    () =>
      onPreview ??
      (onPreviewWorkspaceFile
        ? ({ path, name }) => {
            onPreviewWorkspaceFile(path, name)
          }
        : undefined),
    [onPreview, onPreviewWorkspaceFile],
  )

  if (!hasMarkers || !segments) {
    return (
      <div className="markdown-message">
        <MarkdownSegmentView
          content={content}
          conversationId={conversationId}
          onPreview={onPreview}
          onPreviewWorkspaceFile={onPreviewWorkspaceFile}
          openExternalLinksInNewTab={openExternalLinksInNewTab}
        />
      </div>
    )
  }

  return (
    <div className="markdown-message">
      {segments.map((segment, index) => {
        if (segment.kind === 'activity') {
          return (
            <ActivityCard
              key={segment.group.id || `activity-${index}`}
              group={segment.group}
              conversationId={conversationId}
              client={client}
              onPreview={effectivePreview}
            />
          )
        }
        if (!segment.content.trim()) {
          return null
        }
        return (
          <MarkdownSegmentView
            key={`markdown-${index}`}
            content={segment.content}
            conversationId={conversationId}
            onPreview={onPreview}
            onPreviewWorkspaceFile={onPreviewWorkspaceFile}
            openExternalLinksInNewTab={openExternalLinksInNewTab}
          />
        )
      })}
    </div>
  )
})
