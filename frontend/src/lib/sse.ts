/**
 * Strict SSE event types and runtime parser for POST /chat/stream.
 * Matches backend/src/app/api/schemas.py 1:1 (architecture §§6, 6a).
 */

export type NoticeKind =
  | 'withheld'
  | 'missing_evidence'
  | 'degraded'
  | 'safe_mode';

export type RefusalKind = 'out_of_scope' | 'blocked';

export type DoneMode = 'normal' | 'fallback' | 'safe';

export type RefusalReason = 'advice' | 'not_about_filings' | 'blocked';

export interface ResolvedPlanScope {
  tickers?: string[];
  fiscal_years?: number[];
  forms?: string[];
}

export interface CitationPayload {
  chunk_id: string;
  company: string;
  form: string;
  fiscal_year: number;
  printed_page: number;
  source_url: string;
  label: string;
  section?: string;
  quote_span?: string;
}

export interface StatusEvent {
  type: 'status';
  message: string;
  scope?: ResolvedPlanScope;
}

export interface SentenceEvent {
  type: 'sentence';
  text: string;
  citations: CitationPayload[];
}

export interface NoticeEvent {
  type: 'notice';
  kind: NoticeKind;
  message: string;
  missing: string[];
  withheld_count?: number;
  reason?: string;
  gate?: string;
  verified_figures?: string[];
}

export interface RefusalEvent {
  type: 'refusal';
  kind: RefusalKind;
  message: string;
  reason?: RefusalReason;
}

export interface ClarifyEvent {
  type: 'clarify';
  question: string;
  companies?: string[];
  fiscal_years?: number[];
}

export interface IdkEvent {
  type: 'idk';
  message: string;
  suggestion: string | null;
}

export interface ErrorEvent {
  type: 'error';
  code: string;
  message: string;
  retry_after_seconds: number | null;
}

export interface DoneEvent {
  type: 'done';
  cached: boolean;
  mode: DoneMode;
  trace_id: string | null;
}

export type StreamEvent =
  | StatusEvent
  | SentenceEvent
  | NoticeEvent
  | RefusalEvent
  | ClarifyEvent
  | IdkEvent
  | ErrorEvent
  | DoneEvent;

const NOTICE_KINDS = new Set<NoticeKind>([
  'withheld',
  'missing_evidence',
  'degraded',
  'safe_mode',
]);
const REFUSAL_KINDS = new Set<RefusalKind>(['out_of_scope', 'blocked']);
const DONE_MODES = new Set<DoneMode>(['normal', 'fallback', 'safe']);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isCitationPayload(value: unknown): value is CitationPayload {
  if (!isRecord(value)) return false;
  return (
    typeof value.chunk_id === 'string' &&
    typeof value.company === 'string' &&
    typeof value.form === 'string' &&
    typeof value.fiscal_year === 'number' &&
    typeof value.printed_page === 'number' &&
    typeof value.source_url === 'string' &&
    typeof value.label === 'string' &&
    (value.section === undefined || typeof value.section === 'string') &&
    (value.quote_span === undefined || typeof value.quote_span === 'string')
  );
}

function parseResolvedScope(value: unknown): ResolvedPlanScope | undefined {
  if (!isRecord(value)) return undefined;
  const scope: ResolvedPlanScope = {};
  if (Array.isArray(value.tickers)) {
    scope.tickers = value.tickers.filter((t): t is string => typeof t === 'string');
  }
  if (Array.isArray(value.fiscal_years)) {
    scope.fiscal_years = value.fiscal_years.filter((y): y is number => typeof y === 'number');
  }
  if (Array.isArray(value.forms)) {
    scope.forms = value.forms.filter((f): f is string => typeof f === 'string');
  }
  return scope.tickers || scope.fiscal_years || scope.forms ? scope : undefined;
}

/**
 * Validate and narrow one parsed JSON payload into a StreamEvent.
 * Throws Error on malformed payloads or unknown event types/variants.
 */
export function parseSseEvent(raw: string): StreamEvent {
  let obj: unknown;
  try {
    obj = JSON.parse(raw);
  } catch (err) {
    throw new Error(`Malformed SSE JSON payload: ${(err as Error).message}`);
  }

  if (!isRecord(obj) || typeof obj.type !== 'string') {
    throw new Error('SSE payload missing string type field');
  }

  switch (obj.type) {
    case 'status': {
      if (typeof obj.message !== 'string') {
        throw new Error('Invalid status event');
      }
      const out: StatusEvent = { type: 'status', message: obj.message };
      const parsedScope = parseResolvedScope(obj.scope);
      if (parsedScope) out.scope = parsedScope;
      return out;
    }

    case 'sentence':
      if (
        typeof obj.text !== 'string' ||
        !Array.isArray(obj.citations) ||
        !obj.citations.every(isCitationPayload)
      ) {
        throw new Error('Invalid sentence event');
      }
      return { type: 'sentence', text: obj.text, citations: obj.citations };

    case 'notice': {
      const kind = obj.kind as NoticeKind;
      if (!NOTICE_KINDS.has(kind) || typeof obj.message !== 'string') {
        throw new Error(`Invalid notice event kind: ${String(obj.kind)}`);
      }
      const missing = Array.isArray(obj.missing)
        ? obj.missing.filter((item): item is string => typeof item === 'string')
        : [];
      const out: NoticeEvent = { type: 'notice', kind, message: obj.message, missing };
      if (typeof obj.withheld_count === 'number') out.withheld_count = obj.withheld_count;
      if (typeof obj.reason === 'string') out.reason = obj.reason;
      if (typeof obj.gate === 'string') out.gate = obj.gate;
      if (Array.isArray(obj.verified_figures)) {
        out.verified_figures = obj.verified_figures.filter((f): f is string => typeof f === 'string');
      }
      return out;
    }

    case 'refusal': {
      const kind = obj.kind as RefusalKind;
      if (!REFUSAL_KINDS.has(kind) || typeof obj.message !== 'string') {
        throw new Error(`Invalid refusal event kind: ${String(obj.kind)}`);
      }
      const out: RefusalEvent = { type: 'refusal', kind, message: obj.message };
      if (
        obj.reason === 'advice' ||
        obj.reason === 'not_about_filings' ||
        obj.reason === 'blocked'
      ) {
        out.reason = obj.reason;
      }
      return out;
    }

    case 'clarify': {
      if (typeof obj.question !== 'string') {
        throw new Error('Invalid clarify event');
      }
      const out: ClarifyEvent = { type: 'clarify', question: obj.question };
      if (Array.isArray(obj.companies)) {
        out.companies = obj.companies.filter((c): c is string => typeof c === 'string');
      }
      if (Array.isArray(obj.fiscal_years)) {
        out.fiscal_years = obj.fiscal_years.filter((y): y is number => typeof y === 'number');
      }
      return out;
    }

    case 'idk':
      if (
        typeof obj.message !== 'string' ||
        (obj.suggestion !== undefined &&
          obj.suggestion !== null &&
          typeof obj.suggestion !== 'string')
      ) {
        throw new Error('Invalid idk event');
      }
      return {
        type: 'idk',
        message: obj.message,
        suggestion: obj.suggestion ?? null,
      };

    case 'error':
      if (
        typeof obj.code !== 'string' ||
        typeof obj.message !== 'string' ||
        (obj.retry_after_seconds !== undefined &&
          obj.retry_after_seconds !== null &&
          typeof obj.retry_after_seconds !== 'number')
      ) {
        throw new Error('Invalid error event');
      }
      return {
        type: 'error',
        code: obj.code,
        message: obj.message,
        retry_after_seconds: obj.retry_after_seconds ?? null,
      };

    case 'done': {
      const mode = (obj.mode ?? 'normal') as DoneMode;
      if (
        typeof obj.cached !== 'boolean' ||
        !DONE_MODES.has(mode) ||
        (obj.trace_id !== undefined &&
          obj.trace_id !== null &&
          typeof obj.trace_id !== 'string')
      ) {
        throw new Error(`Invalid done event mode: ${String(obj.mode)}`);
      }
      return {
        type: 'done',
        cached: obj.cached,
        mode,
        trace_id: obj.trace_id ?? null,
      };
    }

    default:
      throw new Error(`Unknown SSE event type: ${obj.type}`);
  }
}

export interface SseFrameResult {
  events: StreamEvent[];
  remainder: string;
}

/**
 * Parse SSE frame buffer incrementally across arbitrary chunk boundaries.
 * Returns decoded StreamEvents and the unconsumed trailing buffer.
 */
export function parseSseBuffer(buffer: string): SseFrameResult {
  const normalized = buffer.replace(/\r\n/g, '\n');
  const frames = normalized.split('\n\n');
  const remainder = frames.pop() ?? '';
  const events: StreamEvent[] = [];

  for (const frame of frames) {
    if (!frame.trim()) continue;
    const dataLines: string[] = [];
    for (const line of frame.split('\n')) {
      if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).trimStart());
      }
    }
    if (dataLines.length > 0) {
      events.push(parseSseEvent(dataLines.join('\n')));
    }
  }

  return { events, remainder };
}
