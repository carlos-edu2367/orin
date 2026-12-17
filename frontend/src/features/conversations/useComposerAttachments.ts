import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { ApiClient } from '../../api/client'
import { deleteUpload, uploadFile } from '../../api/uploads'
import type { ComposerAttachment } from './AttachmentChips'

const SESSION_STORAGE_PREFIX = 'orin.composer.attachments.v1:'
const MAX_CACHED_KEYS = 24
const MAX_THUMB_DIM = 280
const MAX_THUMB_DATA_URL_LEN = 160_000

type PersistedAttachment = {
  id: string
  filename: string
  kind: ComposerAttachment['kind']
  bytes: number
  state: 'ready'
  upload_id: string
  previewDataUrl?: string
}

const memoryCache = new Map<string, ComposerAttachment[]>()
const thumbCache = new Map<string, string>()

function guessKind(file: File): ComposerAttachment['kind'] {
  if (file.type.startsWith('image/')) return 'image'
  if (file.type.startsWith('audio/')) return 'audio'
  if (file.type.startsWith('video/')) return 'video'
  if (file.type === 'application/pdf') return 'pdf'
  if (file.type.includes('officedocument')) return 'office'
  return 'text'
}

function revokeIfBlob(url?: string): void {
  if (url && url.startsWith('blob:') && typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
    try {
      URL.revokeObjectURL(url)
    } catch {
      // Ignore revoke failures in restricted or mocked environments.
    }
  }
}

function storageKey(draftKey: string): string {
  return `${SESSION_STORAGE_PREFIX}${draftKey}`
}

function writeSessionCache(draftKey: string, items: ComposerAttachment[]): void {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return
    const persistable: PersistedAttachment[] = items
      .filter((item): item is ComposerAttachment & { upload_id: string } => item.state === 'ready' && Boolean(item.upload_id))
      .map((item) => {
        const previewDataUrl =
          thumbCache.get(item.id)
          ?? (item.previewUrl && item.previewUrl.startsWith('data:image/') && item.previewUrl.length <= MAX_THUMB_DATA_URL_LEN
            ? item.previewUrl
            : undefined)
        return {
          id: item.id,
          filename: item.filename,
          kind: item.kind,
          bytes: item.bytes,
          state: 'ready',
          upload_id: item.upload_id,
          ...(previewDataUrl ? { previewDataUrl } : {}),
        }
      })
    if (persistable.length === 0) {
      window.sessionStorage.removeItem(storageKey(draftKey))
      return
    }
    window.sessionStorage.setItem(storageKey(draftKey), JSON.stringify(persistable))
  } catch {
    // Quota exceeded or private storage: in-memory cache still preserves tab switches.
  }
}

function readSessionCache(draftKey: string): ComposerAttachment[] {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return []
    const raw = window.sessionStorage.getItem(storageKey(draftKey))
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    const out: ComposerAttachment[] = []
    for (const entry of parsed) {
      if (!entry || typeof entry !== 'object') continue
      const item = entry as Partial<PersistedAttachment>
      if (typeof item.id !== 'string' || typeof item.filename !== 'string' || typeof item.upload_id !== 'string') continue
      if (item.previewDataUrl && typeof item.previewDataUrl === 'string') {
        thumbCache.set(item.id, item.previewDataUrl)
      }
      out.push({
        id: item.id,
        filename: item.filename,
        kind: item.kind ?? 'text',
        bytes: typeof item.bytes === 'number' ? item.bytes : 0,
        state: 'ready',
        upload_id: item.upload_id,
        previewUrl: typeof item.previewDataUrl === 'string' ? item.previewDataUrl : undefined,
      })
    }
    return out
  } catch {
    return []
  }
}

function removeSessionCache(draftKey: string): void {
  try {
    if (typeof window !== 'undefined' && window.sessionStorage) {
      window.sessionStorage.removeItem(storageKey(draftKey))
    }
  } catch {
    // Ignore storage errors.
  }
}

function setMemoryCache(draftKey: string, items: ComposerAttachment[]): void {
  if (items.length === 0) {
    memoryCache.delete(draftKey)
    removeSessionCache(draftKey)
    return
  }
  if (memoryCache.has(draftKey)) {
    memoryCache.delete(draftKey)
  }
  memoryCache.set(draftKey, items)
  while (memoryCache.size > MAX_CACHED_KEYS) {
    const oldestKey = memoryCache.keys().next().value
    if (oldestKey === undefined) break
    const evicted = memoryCache.get(oldestKey) ?? []
    evicted.forEach((item) => {
      revokeIfBlob(item.previewUrl)
      thumbCache.delete(item.id)
    })
    memoryCache.delete(oldestKey)
    removeSessionCache(oldestKey)
  }
  writeSessionCache(draftKey, items)
}

function readCachedAttachments(draftKey: string | null | undefined): ComposerAttachment[] {
  if (!draftKey) return []
  const inMemory = memoryCache.get(draftKey)
  if (inMemory) return inMemory
  const fromSession = readSessionCache(draftKey)
  if (fromSession.length > 0) {
    memoryCache.set(draftKey, fromSession)
  }
  return fromSession
}

function generateImageThumbnail(file: File, onReady: (dataUrl: string) => void): void {
  if (!file.type.startsWith('image/') || typeof FileReader === 'undefined') return
  try {
    const reader = new FileReader()
    reader.onload = () => {
      const rawUrl = typeof reader.result === 'string' ? reader.result : ''
      if (!rawUrl) return
      if (rawUrl.length <= MAX_THUMB_DATA_URL_LEN) {
        onReady(rawUrl)
        return
      }
      if (typeof Image === 'undefined' || typeof document === 'undefined') return
      const img = new Image()
      img.onload = () => {
        try {
          const maxSide = Math.max(img.width || 1, img.height || 1)
          const scale = Math.min(1, MAX_THUMB_DIM / maxSide)
          const canvas = document.createElement('canvas')
          canvas.width = Math.max(1, Math.round((img.width || 1) * scale))
          canvas.height = Math.max(1, Math.round((img.height || 1) * scale))
          const ctx = canvas.getContext('2d')
          if (!ctx) return
          ctx.drawImage(img, 0, 0, canvas.width, canvas.height)
          const compressed = canvas.toDataURL('image/jpeg', 0.78)
          if (compressed && compressed.length <= MAX_THUMB_DATA_URL_LEN) {
            onReady(compressed)
          }
        } catch {
          // Canvas unavailable (e.g. headless DOM without 2d context).
        }
      }
      img.src = rawUrl
    }
    reader.readAsDataURL(file)
  } catch {
    // Best-effort thumbnail generation only.
  }
}

export type ComposerAttachmentsController = {
  attachments: ComposerAttachment[]
  onAttach: (files: File[]) => void
  onRemoveAttachment: (id: string) => void
  /** False while any attachment is still uploading — the composer must block sending. */
  canSend: boolean
  /** The `upload_id`s ready to send, in attachment order. */
  readyUploadIds: () => string[]
  /** Clears the staged attachments and revokes their preview URLs, after a successful send. */
  reset: () => void
}

/**
 * Staging for files picked before they belong to any message yet.
 *
 * A file is uploaded the moment it is picked so the person can see and remove
 * it before sending; the conversation (or message) it ends up on is only
 * decided at submit time, by which `upload_id`s are still staged and ready.
 * When `draftKey` is supplied, staged attachments stay cached across tab and
 * conversation switches (and across reloads via `sessionStorage`) until the
 * message is sent or the person explicitly removes them.
 */
export function useComposerAttachments(
  client: ApiClient,
  draftKey?: string | null,
): ComposerAttachmentsController {
  const normalizedKey = draftKey?.trim() || null
  const [attachments, setAttachments] = useState<ComposerAttachment[]>(() => readCachedAttachments(normalizedKey))
  const attachmentsRef = useRef(attachments)
  const keyRef = useRef<string | null>(normalizedKey)
  const mountedRef = useRef(true)

  useEffect(() => {
    attachmentsRef.current = attachments
  }, [attachments])

  useLayoutEffect(() => {
    const prevKey = keyRef.current
    if (prevKey === normalizedKey) return
    if (prevKey) {
      setMemoryCache(prevKey, attachmentsRef.current)
    } else {
      attachmentsRef.current.forEach((item) => {
        revokeIfBlob(item.previewUrl)
        thumbCache.delete(item.id)
      })
    }
    keyRef.current = normalizedKey
    const next = readCachedAttachments(normalizedKey)
    attachmentsRef.current = next
    setAttachments(next)
  }, [normalizedKey])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      const currentKey = keyRef.current
      if (currentKey) {
        // Persist staged attachments so returning to this conversation restores them.
        setMemoryCache(currentKey, attachmentsRef.current)
      } else {
        // Without a draft key, leaving mid-upload must not leak the preview blob.
        attachmentsRef.current.forEach((item) => {
          revokeIfBlob(item.previewUrl)
          thumbCache.delete(item.id)
        })
      }
    }
  }, [])

  function applyUpdateForKey(targetKey: string | null, updater: (items: ComposerAttachment[]) => ComposerAttachment[]) {
    if (targetKey) {
      const base = mountedRef.current && keyRef.current === targetKey
        ? attachmentsRef.current
        : readCachedAttachments(targetKey)
      const next = updater(base)
      setMemoryCache(targetKey, next)
      if (mountedRef.current && keyRef.current === targetKey) {
        attachmentsRef.current = next
        setAttachments(next)
      }
      return
    }
    if (!mountedRef.current || keyRef.current !== null) return
    setAttachments((current) => {
      const next = updater(current)
      attachmentsRef.current = next
      return next
    })
  }

  function onAttach(files: File[]) {
    const targetKey = keyRef.current
    for (const file of files) {
      const id = crypto.randomUUID()
      const previewUrl = file.type.startsWith('image/') ? URL.createObjectURL(file) : undefined
      const stagedItem: ComposerAttachment = {
        id,
        filename: file.name,
        kind: guessKind(file),
        bytes: file.size,
        state: 'uploading',
        previewUrl,
      }
      applyUpdateForKey(targetKey, (current) => [...current, stagedItem])

      if (targetKey && file.type.startsWith('image/')) {
        generateImageThumbnail(file, (dataUrl) => {
          const list = targetKey ? readCachedAttachments(targetKey) : attachmentsRef.current
          if (!list.some((item) => item.id === id)) return
          thumbCache.set(id, dataUrl)
          writeSessionCache(targetKey, list)
        })
      }

      uploadFile(client, file)
        .then((uploaded) => {
          const currentList = targetKey
            ? (mountedRef.current && keyRef.current === targetKey ? attachmentsRef.current : readCachedAttachments(targetKey))
            : attachmentsRef.current
          const stillPresent = currentList.some((item) => item.id === id)
          if (!stillPresent) {
            void deleteUpload(client, uploaded.upload_id).catch(() => undefined)
            return
          }
          applyUpdateForKey(targetKey, (current) => current.map((item) => (
            item.id === id
              ? { ...item, state: 'ready', upload_id: uploaded.upload_id, kind: uploaded.kind, bytes: uploaded.bytes }
              : item
          )))
        })
        .catch(() => {
          applyUpdateForKey(targetKey, (current) => current.map((item) => (
            item.id === id ? { ...item, state: 'failed', error: 'Não foi possível enviar.' } : item
          )))
        })
    }
  }

  function onRemoveAttachment(id: string) {
    const targetKey = keyRef.current
    applyUpdateForKey(targetKey, (current) => {
      const target = current.find((item) => item.id === id)
      revokeIfBlob(target?.previewUrl)
      thumbCache.delete(id)
      if (target?.upload_id) void deleteUpload(client, target.upload_id).catch(() => undefined)
      return current.filter((item) => item.id !== id)
    })
  }

  function readyUploadIds(): string[] {
    return attachments.filter((item) => item.state === 'ready').map((item) => item.upload_id!)
  }

  function reset() {
    const targetKey = keyRef.current
    applyUpdateForKey(targetKey, (current) => {
      current.forEach((item) => {
        revokeIfBlob(item.previewUrl)
        thumbCache.delete(item.id)
      })
      return []
    })
  }

  return {
    attachments,
    onAttach,
    onRemoveAttachment,
    canSend: attachments.every((item) => item.state !== 'uploading'),
    readyUploadIds,
    reset,
  }
}

/** Test helper: clears cached attachment drafts between unit tests. */
export function clearAttachmentDraftCacheForTests(): void {
  for (const items of memoryCache.values()) {
    items.forEach((item) => revokeIfBlob(item.previewUrl))
  }
  memoryCache.clear()
  thumbCache.clear()
  try {
    if (typeof window !== 'undefined' && window.sessionStorage) {
      const keysToDelete: string[] = []
      for (let i = 0; i < window.sessionStorage.length; i += 1) {
        const k = window.sessionStorage.key(i)
        if (k && k.startsWith(SESSION_STORAGE_PREFIX)) keysToDelete.push(k)
      }
      keysToDelete.forEach((k) => window.sessionStorage.removeItem(k))
    }
  } catch {
    // Ignore storage cleanup errors in tests.
  }
}
