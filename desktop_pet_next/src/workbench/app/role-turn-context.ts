import type { HostState } from "../transport/api";

export interface RoleTurnContextPayload {
  voice_output_enabled?: boolean;
  current_visual?: Record<string, unknown>;
  desktop_activity?: Record<string, unknown>;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function nonEmptyString(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function identityFieldMatches(snapshotValue: unknown, expectedValue: string): boolean {
  const actual = nonEmptyString(snapshotValue);
  const expected = nonEmptyString(expectedValue);
  if (!actual || !expected) return true;
  return actual === expected;
}

/**
 * Project the pet window's live runtime snapshot into optional fields sent on
 * desktop role-session turns (`agent_id === ""`), keeping the prompt contract
 * and live expression/voice state aligned with `/think`.
 *
 * Returns an empty object whenever no matching snapshot has arrived yet so
 * stale character/session state is never leaked across scope switches.
 */
export function extractRoleTurnContext(
  snapshot: unknown,
  context: HostState | null | undefined,
): RoleTurnContextPayload {
  const root = asRecord(snapshot);
  if (!root || !context) return {};

  const state = asRecord(root.state);
  if (!state) return {};

  if (
    !identityFieldMatches(state.profileUserId, context.profileUserId) ||
    !identityFieldMatches(state.sessionId, context.sessionId) ||
    !identityFieldMatches(state.characterPackId, context.characterPackId) ||
    !identityFieldMatches(state.boundBotId, context.boundBotId)
  ) {
    return {};
  }

  const result: RoleTurnContextPayload = {};
  if (typeof state.voiceEnabled === "boolean") {
    result.voice_output_enabled = state.voiceEnabled;
  }

  const currentVisual = asRecord(root.currentVisual);
  if (
    currentVisual &&
    Object.keys(currentVisual).length > 0 &&
    identityFieldMatches(currentVisual.character_pack_id, context.characterPackId)
  ) {
    result.current_visual = currentVisual;
  }

  const desktopActivity = asRecord(root.desktopActivity);
  if (desktopActivity && Object.keys(desktopActivity).length > 0) {
    result.desktop_activity = desktopActivity;
  }

  return result;
}
