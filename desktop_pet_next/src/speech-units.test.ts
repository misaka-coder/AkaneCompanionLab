import { describe, expect, it, vi } from 'vitest';
import { voiceQueueItem } from './speech-units.js';
import { createTtsController } from './pet/tts.js';

describe('speech-units first-bubble sync', () => {
  it('trims display_text in voiceQueueItem and treats whitespace-only text as non-reply', () => {
    const item = voiceQueueItem({
      text: ' おかえりなさい！ ',
      display_text: '  欢迎回来～  \n',
      style: 'gentle',
      unit_index: 0,
      presentation_key: '1:0:0'
    });
    expect(item.text).toBe('おかえりなさい！');
    expect(item.displayText).toBe('欢迎回来～');
    expect(item.reply).toBe(true);

    const blank = voiceQueueItem({
      text: 'うん',
      display_text: '   ',
      unit_index: 1,
      presentation_key: '1:0:1'
    });
    expect(blank.displayText).toBe('');
    expect(blank.reply).toBe(false);
  });

  it('does not re-render the first previewed reply bubble when audio playback starts with trimmed-equal display_text', async () => {
    const audioListeners = new Map<string, Set<() => void>>();
    const voicePlayer = {
      src: '',
      currentTime: 0,
      volume: 1,
      paused: true,
      addEventListener(type: string, fn: () => void) {
        if (!audioListeners.has(type)) audioListeners.set(type, new Set());
        audioListeners.get(type)!.add(fn);
      },
      removeEventListener(type: string, fn: () => void) {
        audioListeners.get(type)?.delete(fn);
      },
      pause() {
        this.paused = true;
      },
      play() {
        this.paused = false;
        for (const fn of [...(audioListeners.get('playing') || [])]) fn();
        setTimeout(() => {
          this.paused = true;
          for (const fn of [...(audioListeners.get('ended') || [])]) fn();
        }, 5);
        return Promise.resolve();
      }
    };

    const showBubbleText = vi.fn();
    const setAudioSpeaking = vi.fn();
    const markSpeechUnitPresented = vi.fn();
    const setPetMotion = vi.fn();

    const originalCreateObjectURL = URL.createObjectURL;
    const originalRevokeObjectURL = URL.revokeObjectURL;
    URL.createObjectURL = vi.fn(() => 'blob:mock-audio');
    URL.revokeObjectURL = vi.fn();

    try {
      const tts = createTtsController({
        els: {
          voicePlayer,
          bubbleText: { textContent: '欢迎回来，今天辛苦啦。' }
        },
        state: { voiceEnabled: true, voiceVolume: 1 },
        resourceState: { tts: { enabled: true, provider: 'irodori' } },
        lifecycle: {
          setTimeout: (fn: () => void, ms: number) => globalThis.setTimeout(fn, ms),
          clearTimeout: (id: unknown) => globalThis.clearTimeout(id as ReturnType<typeof setTimeout>)
        },
        platformPort: {
          isTauriRuntime: false,
          backendFetch: vi.fn(async () => ({
            ok: true,
            headers: { get: () => 'audio/wav' },
            arrayBuffer: async () => new Uint8Array([82, 73, 70, 70]).buffer
          }))
        },
        backendPort: { buildBackendEndpointUrl: () => 'http://127.0.0.1:12001/tts' },
        characterPort: { buildBackendCharacterContext: () => ({}) },
        statusPort: { setRuntimeStatus: vi.fn(), updateActivityControls: vi.fn() },
        bubblePort: {
          bubbleKind: 'reply',
          bubbleTimer: 0,
          bubbleToken: 1,
          streamedReplySegments: [],
          shouldSyncReplyToTts: () => true,
          clearQueuedReplySegments: vi.fn(),
          scheduleBubbleReset: vi.fn(),
          setPetMotion,
          setAudioSpeaking,
          markSpeechUnitPresented,
          showBubbleText,
          getSegmentDisplayDelay: () => 50
        },
        chatPort: { isTurnActive: () => true, activeTurnToken: 1 },
        voicePort: { setVoiceEnabled: vi.fn(), readBackendErrorMessage: async () => 'err' },
        settingsPort: { scheduleSettingsSnapshot: vi.fn() },
        getActiveCharacterText: () => 'test'
      });

      tts.beginSpeechUnits(1);
      tts.queueSpeechUnitAudio({
        type: 'voice_segment',
        unit_index: 0,
        text: 'おかえりなさい、今日もおつかれさま。',
        display_text: '  欢迎回来，今天辛苦啦。 \n',
        style: 'gentle',
        presentation_key: '1:0:0'
      }, 1);
      tts.finishSpeechUnitAudio({
        type: 'voice_unit_end',
        unit_index: 0,
        display_text: '欢迎回来，今天辛苦啦。',
        has_voice: true,
        presentation_key: '1:0:0'
      }, 1);

      await new Promise((resolve) => setTimeout(resolve, 40));

      expect(markSpeechUnitPresented).toHaveBeenCalledWith('1:0:0');
      expect(setAudioSpeaking).toHaveBeenCalledWith(true);
      expect(setAudioSpeaking).toHaveBeenCalledWith(false);
      expect(showBubbleText).not.toHaveBeenCalled();
    } finally {
      URL.createObjectURL = originalCreateObjectURL;
      URL.revokeObjectURL = originalRevokeObjectURL;
    }
  });
});
