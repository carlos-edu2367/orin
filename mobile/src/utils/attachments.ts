import * as DocumentPicker from 'expo-document-picker';
import * as ImagePicker from 'expo-image-picker';

export type AttachmentSource = 'camera' | 'gallery' | 'document';

export interface PendingAttachment {
  readonly id: string;
  readonly uri: string;
  readonly name: string;
  readonly mimeType: string;
  readonly sizeBytes?: number;
}

export type PickAttachmentResult =
  | { readonly status: 'picked'; readonly items: readonly PendingAttachment[] }
  | { readonly status: 'canceled' }
  | { readonly status: 'permission_denied'; readonly source: 'camera' | 'gallery' }
  | { readonly status: 'error'; readonly message: string };

let attachmentSeq = 0;

function nextAttachmentId(): string {
  attachmentSeq += 1;
  return `att-${Date.now()}-${attachmentSeq}`;
}

function inferFilenameFromUri(uri: string, fallback: string): string {
  const clean = uri.split('?')[0]?.split('#')[0] ?? '';
  const tail = clean.slice(clean.lastIndexOf('/') + 1).trim();
  return tail || fallback;
}

function inferMimeType(name: string, fallback: string): string {
  const lower = name.toLowerCase();
  if (lower.endsWith('.jpg') || lower.endsWith('.jpeg')) return 'image/jpeg';
  if (lower.endsWith('.png')) return 'image/png';
  if (lower.endsWith('.webp')) return 'image/webp';
  if (lower.endsWith('.gif')) return 'image/gif';
  if (lower.endsWith('.mp4')) return 'video/mp4';
  if (lower.endsWith('.mov')) return 'video/quicktime';
  if (lower.endsWith('.pdf')) return 'application/pdf';
  if (lower.endsWith('.txt') || lower.endsWith('.md')) return 'text/plain';
  return fallback;
}

export async function pickAttachmentFromSource(
  source: AttachmentSource,
): Promise<PickAttachmentResult> {
  try {
    if (source === 'camera') {
      const perm = await ImagePicker.requestCameraPermissionsAsync();
      if (!perm?.granted && perm?.status !== 'granted') {
        return { status: 'permission_denied', source: 'camera' };
      }
      const res = await ImagePicker.launchCameraAsync({
        mediaTypes: ['images', 'videos'],
        quality: 0.85,
      });
      if (res.canceled || !res.assets || res.assets.length === 0) {
        return { status: 'canceled' };
      }
      return {
        status: 'picked',
        items: res.assets.map((asset, idx) => {
          const name =
            asset.fileName?.trim() || inferFilenameFromUri(asset.uri, `foto-${idx + 1}.jpg`);
          return {
            id: nextAttachmentId(),
            uri: asset.uri,
            name,
            mimeType: asset.mimeType?.trim() || inferMimeType(name, 'image/jpeg'),
            sizeBytes: typeof asset.fileSize === 'number' ? asset.fileSize : undefined,
          };
        }),
      };
    }

    if (source === 'gallery') {
      const perm = await ImagePicker.requestMediaLibraryPermissionsAsync();
      if (!perm?.granted && perm?.status !== 'granted') {
        return { status: 'permission_denied', source: 'gallery' };
      }
      const res = await ImagePicker.launchImageLibraryAsync({
        mediaTypes: ['images', 'videos'],
        allowsMultipleSelection: true,
        quality: 0.85,
      });
      if (res.canceled || !res.assets || res.assets.length === 0) {
        return { status: 'canceled' };
      }
      return {
        status: 'picked',
        items: res.assets.map((asset, idx) => {
          const name =
            asset.fileName?.trim() || inferFilenameFromUri(asset.uri, `midia-${idx + 1}.jpg`);
          return {
            id: nextAttachmentId(),
            uri: asset.uri,
            name,
            mimeType: asset.mimeType?.trim() || inferMimeType(name, 'image/jpeg'),
            sizeBytes: typeof asset.fileSize === 'number' ? asset.fileSize : undefined,
          };
        }),
      };
    }

    const docRes = await DocumentPicker.getDocumentAsync({
      type: '*/*',
      copyToCacheDirectory: true,
      multiple: true,
    });
    if (docRes.canceled || !docRes.assets || docRes.assets.length === 0) {
      return { status: 'canceled' };
    }
    return {
      status: 'picked',
      items: docRes.assets.map((asset, idx) => {
        const name =
          asset.name?.trim() || inferFilenameFromUri(asset.uri, `documento-${idx + 1}`);
        return {
          id: nextAttachmentId(),
          uri: asset.uri,
          name,
          mimeType: asset.mimeType?.trim() || inferMimeType(name, 'application/octet-stream'),
          sizeBytes: typeof asset.size === 'number' ? asset.size : undefined,
        };
      }),
    };
  } catch (err) {
    return {
      status: 'error',
      message: err instanceof Error ? err.message : String(err),
    };
  }
}
