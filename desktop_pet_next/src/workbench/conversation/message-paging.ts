import type { MessageView } from '../app/models';

/** What the reader is currently looking at, as far as paging is concerned. */
export interface PageView {
  /** Trace copies never render the body; the final copy does. */
  traceOnly?: boolean;
  /** A file-edit diff stays unread until its own disclosure is open. */
  editOpen?: boolean;
}

/**
 * Whether this message still has text the reader has to be shown.
 *
 * The event row only carries the beginning of the body, so a long final answer
 * or diff arrives as its first page. The view reads the rest on its own instead
 * of asking the reader to press "继续读取": the body of a finished message and an
 * opened diff both continue until `textOffset` runs out. A page that is already
 * loading, or one that failed, is never retried automatically — the failure stays
 * visible with an explicit retry so a broken read cannot turn into a request loop.
 */
export function needsNextPage(message: MessageView, view: PageView): boolean {
  if (!message.sequence || !message.textTotal || message.text.length >= message.textTotal) return false;
  if (message.textOffset === null || message.textLoading || message.textError) return false;
  if (message.edit) return !!view.editOpen;
  return !view.traceOnly && message.role !== 'user' &&
    !['streaming', 'thinking', 'waiting'].includes(message.phase || '');
}

/**
 * Identity of one attempted page. A response that returns without growing the
 * text keeps this marker unchanged, which is what stops the automatic read from
 * re-requesting the same page forever.
 */
export function pageMarker(message: MessageView): string {
  return `${message.sequence}:${message.textOffset ?? ''}:${message.text.length}`;
}
