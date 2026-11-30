import { describe, expect, it } from 'vitest';
import type { MessageView } from '../app/models';
import { needsNextPage, pageMarker } from './message-paging';

const body = (changes: Partial<MessageView> = {}): MessageView => ({
  id: 'event:1', role: 'assistant', speaker: 'Akane', time: '', sequence: 1,
  text: 'a'.repeat(1000), textTotal: 20000, textOffset: 1000, ...changes,
});

describe('long bodies are read without a second click', () => {
  it('asks for the rest of a finished answer as soon as it renders', () => {
    expect(needsNextPage(body(), {})).toBe(true);
    expect(needsNextPage(body({ phase: 'completed' }), {})).toBe(true);
  });

  it('never asks for text that is already complete or has no pages left', () => {
    expect(needsNextPage(body({ textOffset: null }), {})).toBe(false);
    expect(needsNextPage(body({ textTotal: 1000 }), {})).toBe(false);
    expect(needsNextPage(body({ textTotal: undefined }), {})).toBe(false);
    expect(needsNextPage(body({ sequence: undefined }), {})).toBe(false);
  });

  it('leaves streaming, trace copies and human input to their own paths', () => {
    for (const phase of ['streaming', 'thinking', 'waiting'] as const)
      expect(needsNextPage(body({ phase }), {})).toBe(false);
    expect(needsNextPage(body(), { traceOnly: true })).toBe(false);
    expect(needsNextPage(body({ role: 'user' }), {})).toBe(false);
  });

  it('stops while a page is in flight and keeps a failure for an explicit retry', () => {
    expect(needsNextPage(body({ textLoading: true }), {})).toBe(false);
    expect(needsNextPage(body({ textError: '读取失败' }), {})).toBe(false);
  });
});

describe('diffs follow their own disclosure', () => {
  const diff = (changes: Partial<MessageView> = {}) => body({
    text: '--- a\n+++ b\n', textOffset: 10, edit: { path: 'a.ts', operation: 'update', truncated: false }, ...changes,
  });

  it('reads nothing while the diff is folded', () => {
    expect(needsNextPage(diff(), { editOpen: false })).toBe(false);
  });

  it('reads the whole diff once it is open, and stops when it is complete', () => {
    expect(needsNextPage(diff(), { editOpen: true })).toBe(true);
    expect(needsNextPage(diff({ textOffset: null }), { editOpen: true })).toBe(false);
    expect(needsNextPage(diff({ textError: '差异读取失败' }), { editOpen: true })).toBe(false);
  });
});

describe('an unchanged response cannot loop', () => {
  it('keeps one marker per attempted page and moves it only when text grows', () => {
    const first = body();
    expect(pageMarker(first)).toBe('1:1000:1000');
    // Same page state (e.g. the request returned nothing new): no new request.
    expect(pageMarker({ ...first, textLoading: false })).toBe(pageMarker(first));
    // The page landed: the marker moves, so the next page may be requested.
    expect(pageMarker({ ...first, text: first.text + 'b'.repeat(16000), textOffset: 17000 }))
      .not.toBe(pageMarker(first));
    expect(pageMarker(body({ textOffset: null }))).toBe('1::1000');
  });
});
