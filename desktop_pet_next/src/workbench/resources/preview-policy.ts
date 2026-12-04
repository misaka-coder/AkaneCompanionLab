import type { ResourceView } from '../app/models';
import type { PreviewMetadata } from '../app/artifact-preview-cache';

const MiB = 1024 * 1024;
const media = {
  audio: ['audio/mpeg','audio/mp3','audio/mp4','audio/x-m4a','audio/aac','audio/wav','audio/wave','audio/x-wav','audio/ogg','audio/webm','audio/flac','audio/x-flac'],
  video: ['video/mp4','video/webm','video/ogg','video/quicktime','video/x-m4v'],
  pdf: ['application/pdf'],
};
export const binaryLimits = {audio: 32 * MiB, video: 64 * MiB, pdf: 16 * MiB};
export type BinaryKind = keyof typeof media;
export function binaryKind(mime: string): BinaryKind | undefined {
  return (Object.keys(media) as BinaryKind[]).find(k => media[k].includes(mime.split(';')[0].trim().toLowerCase()));
}
export function resourceMetadata(data: PreviewMetadata) {
  const mime = data.mime_type.split(';')[0].trim().toLowerCase();
  const suffix = String(data.name).split('.').at(-1)?.toLowerCase();
  const kind: ResourceView['kind'] = mime.startsWith('image/') ? 'image'
    : binaryKind(mime) ?? (Array.isArray(data.table_rows) ? 'csv'
    : data.preview_unavailable || typeof data.text !== 'string' ? 'unknown'
    : ['html','htm'].includes(suffix ?? '') ? 'html'
    : ['md','markdown'].includes(suffix ?? '') ? 'markdown' : 'code');
  return {name: data.name, kind, mimeType: mime, imageCandidate: kind === 'image', itemType: data.item_type as string | undefined,
    description: `${data.size.toLocaleString()} 字节 · ${mime}`};
}
