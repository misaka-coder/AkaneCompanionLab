import { describe, expect, it } from 'vitest';
import { classifyEmotionReaction, detectPortraitTouchZone, pickZoneInteraction } from './pet-expression.js';

describe('pet-expression', () => {
  it('classifies expressive emotions into subtle reactions while leaving neutral states calm', () => {
    expect(classifyEmotionReaction('happy')).toBe('joy');
    expect(classifyEmotionReaction('微笑')).toBe('joy');
    expect(classifyEmotionReaction('giggle')).toBe('joy');
    expect(classifyEmotionReaction('surprised')).toBe('surprise');
    expect(classifyEmotionReaction('shy_blush')).toBe('shy');
    expect(classifyEmotionReaction('sad')).toBe('down');
    expect(classifyEmotionReaction('aggrieved')).toBe('down');
    expect(classifyEmotionReaction('angry')).toBe('puff');
    expect(classifyEmotionReaction('flushed_pout')).toBe('puff');
    expect(classifyEmotionReaction('normal')).toBe('');
    expect(classifyEmotionReaction('thinking')).toBe('');
    expect(classifyEmotionReaction('')).toBe('');
  });

  it('detects headpat clicks in the upper portrait band and falls back safely to body', () => {
    const img = {
      naturalWidth: 400,
      naturalHeight: 800,
      getBoundingClientRect: () => ({ left: 100, top: 50, width: 200, height: 400 })
    };
    // Visible contained rect is (100, 50, 200, 400): top 32% is y in [50, 178]
    expect(detectPortraitTouchZone({ clientX: 200, clientY: 95 }, img)).toBe('head');
    expect(detectPortraitTouchZone({ clientX: 200, clientY: 170 }, img)).toBe('head');
    expect(detectPortraitTouchZone({ clientX: 200, clientY: 260 }, img)).toBe('body');
    expect(detectPortraitTouchZone(null, img)).toBe('body');
    expect(detectPortraitTouchZone({ clientX: 200, clientY: 95 }, null)).toBe('body');
  });

  it('prefers gentle/joy/shy authored lines for headpat and falls back without inventing copy', () => {
    const lines = [
      { emotion: 'normal', text: '怎么啦？' },
      { emotion: 'shy', text: '唔，别突然摸头呀……' },
      { emotion: 'angry', text: '别乱戳！' }
    ];
    const head = pickZoneInteraction(lines, { zone: 'head', lastIndex: -1, random: () => 0 });
    expect(head.motion).toBe('headpat');
    expect(head.item?.emotion).toBe('shy');

    const fallbackOnly = [{ emotion: 'normal', text: '嗯？' }];
    const headFallback = pickZoneInteraction(fallbackOnly, { zone: 'head', lastIndex: -1, random: () => 0 });
    expect(headFallback.motion).toBe('headpat');
    expect(headFallback.item?.text).toBe('嗯？');

    const body = pickZoneInteraction(lines, { zone: 'body', lastIndex: 0, random: () => 0 });
    expect(body.motion).toBe('click');
    expect(body.index).not.toBe(0);
  });

  it('triggers and auto-clears subtle reactions on visualRenderer without blocking drag/click', async () => {
    const { createVisualRenderer } = await import('./visual-renderer.js');
    const stage = { dataset: {} as Record<string, string>, classList: { contains: () => false }, offsetWidth: 100 };
    const image = {
      dataset: {} as Record<string, string>,
      style: {} as Record<string, string>,
      getAttribute: () => '',
      addEventListener() {},
      removeEventListener() {},
      complete: false,
      naturalWidth: 0
    };
    const renderer = createVisualRenderer({ stage, image });
    expect(renderer.triggerReaction('joy')).toBe(true);
    expect(stage.dataset.reaction).toBe('joy');

    // Dragging clears and blocks reactions
    renderer.setMotion('dragging');
    expect(stage.dataset.reaction).toBeUndefined();
    expect(renderer.triggerReaction('surprise')).toBe(false);

    // Headpat motion is valid and accepted
    expect(renderer.setMotion('headpat')).toBe('headpat');
    expect(stage.dataset.motion).toBe('headpat');

    // Returning to idle allows reaction and cleans up on dispose
    renderer.setMotion('idle');
    expect(renderer.triggerReaction('shy')).toBe(true);
    expect(stage.dataset.reaction).toBe('shy');
    renderer.dispose();
    expect(stage.dataset.reaction).toBeUndefined();
  });
});
