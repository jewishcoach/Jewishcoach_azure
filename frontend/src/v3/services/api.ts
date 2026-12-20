import { getApiBase } from '../../config';
import type { ChatResponseV2, StageIntroPayload, StageSummaryPayload } from '../types';
import type { ToolSubmitResponse } from '../types';

// Re-export shared API functions that don't depend on UX version
export {
  QuotaExceededError,
  ConflictError,
  listConversations,
  loadConversation,
  createConversation,
  fetchUserGender,
  fetchDeepAnalysis,
  grantAnalysisConsent,
} from '../../v2/services/api';
export type { ConversationListItem, ConversationLoadData, DeepViewLetter } from '../../v2/services/api';

const UX_VERSION_HEADER = { 'X-UX-Version': '3' };

/** Browser time zone — the backend picks local help lines for safety responses. */
const TIMEZONE_HEADER: Record<string, string> = ((): Record<string, string> => {
  try {
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
    return tz ? { 'X-User-Timezone': tz } : {};
  } catch {
    return {};
  }
})();

/** Card content rejected by the server (e.g. gibberish) — message is user-facing Hebrew. */
export class ToolValidationError extends Error {}

async function authHeaders(
  getToken: (opts?: { skipCache?: boolean }) => Promise<string | null>,
  skipCache = false,
): Promise<Record<string, string>> {
  const token = await getToken(skipCache ? { skipCache: true } : undefined);
  return {
    'Content-Type': 'application/json',
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...UX_VERSION_HEADER,
    ...TIMEZONE_HEADER,
  };
}

export async function fetchWithAuthRetry(
  url: string,
  getToken: (opts?: { skipCache?: boolean }) => Promise<string | null>,
  init?: RequestInit,
): Promise<Response> {
  const headers = await authHeaders(getToken);
  const res = await fetch(url, { ...init, headers: { ...headers, ...((init?.headers as Record<string, string>) || {}) } });
  if (res.status === 401) {
    const freshHeaders = await authHeaders(getToken, true);
    return fetch(url, { ...init, headers: { ...freshHeaders, ...((init?.headers as Record<string, string>) || {}) } });
  }
  return res;
}

// ---------------------------------------------------------------------------
// Chat — identical to V2 but sends X-UX-Version: 3
// ---------------------------------------------------------------------------

import { QuotaExceededError, ConflictError } from '../../v2/services/api';

export async function sendMessageV3(
  message: string,
  conversationId: number,
  language: string,
  getToken: (opts?: { skipCache?: boolean }) => Promise<string | null>,
): Promise<ChatResponseV2> {
  const base = getApiBase();
  const body = JSON.stringify({ message, conversation_id: conversationId, language });

  const res = await fetchWithAuthRetry(`${base}/chat/v2/message`, getToken, { method: 'POST', body });
  if (res.ok) return res.json();
  if (res.status === 429) throw new QuotaExceededError();
  if (res.status === 409) throw new ConflictError();
  throw new Error(`Chat failed: ${res.status}`);
}

// ---------------------------------------------------------------------------
// Stage transitions — same endpoints, V3 header
// ---------------------------------------------------------------------------

/** The client's plan, for the "פעיל ✓" mark next to "המנוי שלי" in the menu. */
export async function fetchCurrentPlan(getToken: (opts?: { skipCache?: boolean }) => Promise<string | null>): Promise<string | null> {
  try {
    const res = await fetchWithAuthRetry(`${getApiBase()}/billing/overview`, getToken);
    return res.ok ? ((await res.json()).current_plan ?? null) : null;
  } catch {
    return null;
  }
}

/** Admin account? (/users/me) — the V3 menu shows "ניהול" only to admins. */
export async function fetchIsAdmin(getToken: (opts?: { skipCache?: boolean }) => Promise<string | null>): Promise<boolean> {
  try {
    const res = await fetchWithAuthRetry(`${getApiBase()}/users/me`, getToken);
    return res.ok ? !!(await res.json()).isAdmin : false;
  } catch {
    return false;
  }
}

export class DashboardAccessError extends Error {
  code: 'wrong_password' | 'not_set' | 'forbidden';
  constructor(code: 'wrong_password' | 'not_set' | 'forbidden') {
    super(code);
    this.code = code;
  }
}

/** The journey dashboard (numbers only). The dashboard password goes in a header, never in the URL. */
export async function fetchJourney(
  getToken: (opts?: { skipCache?: boolean }) => Promise<string | null>,
  password: string,
  days: number,
): Promise<JourneyData> {
  const res = await fetchWithAuthRetry(`${getApiBase()}/admin/journey?days=${days}`, getToken, {
    headers: { 'X-Admin-Password': password },
  });
  if (res.status === 503) throw new DashboardAccessError('not_set');
  if (res.status === 403) {
    const code = (await res.json().catch(() => ({})))?.detail?.code;
    throw new DashboardAccessError(code === 'wrong_dashboard_password' ? 'wrong_password' : 'forbidden');
  }
  if (!res.ok) throw new Error(`journey ${res.status}`);
  return res.json();
}

export interface JourneyWhere { kind: 'completed' | 'stage_intro' | 'stage_end' | 'card' | 'chat'; step: string; card?: string; next_stage?: string }
export interface JourneyData {
  generated_at: string;
  days: number;
  overview: {
    users_total: number; users_new: number; active_24h: number; active_7d: number; conversations: number;
    completed: number; completion_rate: number | null; stalled: number; couple_conversations: number;
    median_turns_to_complete: number | null;
  };
  steps: {
    step: string; reached: number; here_now: number; stalled_here: number; stalled_between_stages?: number; avg_turns: number | null;
    p90_turns: number | null; loops: number; median_minutes: number | null; latency_p50: number | null; latency_p90: number | null;
  }[];
  stage_feedback?: {
    stage_id: string; title_he: string; up: number; down: number;
    comments: { score: number; text: string; at: string | null }[];
  }[];
  users: {
    id: number; name: string | null; email: string | null; gender: string | null; plan: string; created_at: string | null;
    last_active: string | null; conversations: number; messages_used: number; messages_limit: number;
    latest: { step: string; where: JourneyWhere; status: string } | null;
  }[];
  conversations: {
    id: number; user_id: number; created_at: string | null; last_active: string; step: string; where: JourneyWhere;
    status: 'completed' | 'stalled' | 'active'; user_turns: number; most_turns_step: string; most_turns: number; couple: boolean; cards: number;
  }[];
  thresholds: { stall_hours: number; loop_turns: number };
}

/** Deletes the conversation with everything in it (messages, cards, the analyses that read it). */
export async function deleteConversation(
  conversationId: number,
  getToken: (opts?: { skipCache?: boolean }) => Promise<string | null>,
): Promise<void> {
  const res = await fetchWithAuthRetry(`${getApiBase()}/chat/conversations/${conversationId}`, getToken, { method: 'DELETE' });
  if (!res.ok) throw new Error(`Delete conversation failed: ${res.status}`);
}

/** Onboarding on screen: the server opens its DB and Azure connections for the first coach turn (best effort). */
export async function warmConnections(
  getToken: (opts?: { skipCache?: boolean }) => Promise<string | null>,
): Promise<void> {
  try {
    await fetchWithAuthRetry(`${getApiBase()}/chat/v2/warm`, getToken, { method: 'POST' });
  } catch { /* best effort */ }
}

export async function fetchStageIntro(
  conversationId: number,
  targetMacroStage: string,
  language: string,
  getToken: (opts?: { skipCache?: boolean }) => Promise<string | null>,
): Promise<StageIntroPayload> {
  const base = getApiBase();
  const res = await fetchWithAuthRetry(`${base}/chat/v2/stage-intro`, getToken, {
    method: 'POST',
    body: JSON.stringify({ conversation_id: conversationId, target_macro_stage: targetMacroStage, language }),
  });
  if (!res.ok) throw new Error(`Stage intro failed: ${res.status}`);
  return res.json();
}

export async function submitStageIntroAnswers(
  conversationId: number,
  macroStage: string,
  answers: Record<string, string[]>,
  language: string,
  getToken: (opts?: { skipCache?: boolean }) => Promise<string | null>,
): Promise<{ opening_message?: string; tool_call?: Record<string, unknown> | null }> {
  const base = getApiBase();
  const res = await fetchWithAuthRetry(`${base}/chat/v2/stage-intro-answers`, getToken, {
    method: 'POST',
    body: JSON.stringify({ conversation_id: conversationId, macro_stage: macroStage, answers, language }),
  });
  if (!res.ok) throw new Error(`Stage intro answers failed: ${res.status}`);
  return res.json();
}

export async function fetchStageSummary(
  conversationId: number,
  macroStage: string,
  language: string,
  getToken: (opts?: { skipCache?: boolean }) => Promise<string | null>,
): Promise<StageSummaryPayload> {
  const base = getApiBase();
  const res = await fetchWithAuthRetry(`${base}/chat/v2/stage-summary`, getToken, {
    method: 'POST',
    body: JSON.stringify({ conversation_id: conversationId, target_macro_stage: macroStage, language }),
  });
  if (!res.ok) throw new Error(`Stage summary failed: ${res.status}`);
  return res.json();
}

// ---------------------------------------------------------------------------
// Tool submission — V3 specific
// ---------------------------------------------------------------------------

export async function submitToolResponse(
  conversationId: number,
  toolType: string,
  data: Record<string, unknown>,
  getToken: (opts?: { skipCache?: boolean }) => Promise<string | null>,
): Promise<ToolSubmitResponse> {
  const base = getApiBase();
  const res = await fetchWithAuthRetry(`${base}/tools/${conversationId}/submit`, getToken, {
    method: 'POST',
    body: JSON.stringify({ tool_type: toolType, data }),
  });
  if (res.status === 422) {
    const body = await res.json().catch(() => null);
    const message = body?.detail?.message;
    if (message) throw new ToolValidationError(message);
  }
  if (!res.ok) throw new Error(`Tool submit failed: ${res.status}`);
  return res.json();
}

// ---------------------------------------------------------------------------
// Account — the client's own name and how to address them (PATCH /profile/me)
// ---------------------------------------------------------------------------

export interface MyProfile {
  display_name: string | null;
  email: string | null;
  gender: 'male' | 'female' | null;
}

export async function fetchMyProfile(
  getToken: (opts?: { skipCache?: boolean }) => Promise<string | null>,
): Promise<MyProfile> {
  const res = await fetchWithAuthRetry(`${getApiBase()}/profile/me`, getToken);
  if (!res.ok) throw new Error(`profile ${res.status}`);
  const d = await res.json();
  return { display_name: d.display_name ?? null, email: d.email ?? null, gender: d.gender ?? null };
}

export async function updateMyProfile(
  getToken: (opts?: { skipCache?: boolean }) => Promise<string | null>,
  update: { display_name?: string; gender?: 'male' | 'female' },
): Promise<MyProfile> {
  const res = await fetchWithAuthRetry(`${getApiBase()}/profile/me`, getToken, {
    method: 'PATCH',
    body: JSON.stringify(update),
  });
  if (!res.ok) throw new Error(`profile update ${res.status}`);
  const d = await res.json();
  return { display_name: d.display_name ?? null, email: d.email ?? null, gender: d.gender ?? null };
}
