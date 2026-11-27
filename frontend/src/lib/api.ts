import { getClientEnv } from '@/lib/env';
import { ApiError, requestJson } from '@/lib/http';
import {
  parseSseBuffer,
  type CitationPayload,
  type ResolvedPlanScope,
  type StreamEvent,
} from '@/lib/sse';
import { getAccessToken } from '@/lib/supabase';

export interface SourceChunkDetail {
  chunk_id: string;
  company: string;
  form: string;
  fiscal_year: number;
  printed_page: number;
  section: string;
  kind: string;
  header: string;
  text: string;
  source_url: string;
}

export interface ThreadSummary {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  has_answered_turn?: boolean;
  resolved_scope?: ResolvedPlanScope;
}

export interface MessageRecord {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  citations: CitationPayload[];
  notice: { kind: string; message: string; missing?: string[] } | null;
  done_mode: string | null;
  trace_id: string | null;
  created_at: string;
}

export interface ThreadDetail extends ThreadSummary {
  messages: MessageRecord[];
}

export interface FeedbackResponse {
  id: string;
  message_id: string;
  rating: number;
}

export interface AdminFeedbackItem {
  feedback_id: string;
  message_id: string;
  thread_id: string;
  user_id: string;
  rating: number;
  note: string | null;
  question: string;
  answer: string;
  citations: CitationPayload[];
  done_mode: string | null;
  trace_id: string | null;
  promoted: boolean;
  promoted_at: string | null;
  created_at: string;
}

export interface AdminFeedbackListResponse {
  items: AdminFeedbackItem[];
  total: number;
  promoted_count: number;
}

export interface GoldenCandidatePreview {
  candidate_id: string;
  question: string;
  answer_excerpt: string;
  note: string | null;
  required_companies: string[];
  target_fiscal_years: number[];
  source_chunk_ids: string[];
  done_mode: string | null;
  trace_id: string | null;
}

export interface PromoteFeedbackResponse {
  feedback_id: string;
  promoted: boolean;
  already_promoted: boolean;
  audit_log_id: string;
  promoted_at: string;
  candidate: GoldenCandidatePreview;
}

export const api = {
  listThreads: (): Promise<ThreadSummary[]> => requestJson<ThreadSummary[]>('/threads'),
  getThread: (threadId: string): Promise<ThreadDetail> =>
    requestJson<ThreadDetail>(`/threads/${encodeURIComponent(threadId)}`),
  deleteThread: (threadId: string): Promise<{ deleted: boolean; thread_id: string }> =>
    requestJson<{ deleted: boolean; thread_id: string }>(
      `/threads/${encodeURIComponent(threadId)}`,
      { method: 'DELETE' },
    ),
  getSourceChunk: (chunkId: string): Promise<SourceChunkDetail> =>
    requestJson<SourceChunkDetail>(`/sources/chunks/${encodeURIComponent(chunkId)}`),
  submitFeedback: (
    messageId: string,
    rating: 1 | -1,
    note?: string,
  ): Promise<FeedbackResponse> =>
    requestJson<FeedbackResponse>('/feedback', {
      method: 'POST',
      body: JSON.stringify({ message_id: messageId, rating, note: note ?? null }),
    }),
  listAdminFeedback: (limit = 50): Promise<AdminFeedbackListResponse> =>
    requestJson<AdminFeedbackListResponse>(`/admin/feedback?limit=${encodeURIComponent(String(limit))}`),
  promoteFeedbackCandidate: (feedbackId: string): Promise<PromoteFeedbackResponse> =>
    requestJson<PromoteFeedbackResponse>(
      `/admin/feedback/${encodeURIComponent(feedbackId)}/promote`,
      { method: 'POST' },
    ),
};

export async function streamChatQuestion(
  question: string,
  opts: {
    threadId?: string | null;
    signal?: AbortSignal;
    onThreadId?: (threadId: string) => void;
    onEvent: (event: StreamEvent) => void;
  },
): Promise<void> {
  const { apiBaseUrl } = getClientEnv();
  const token = await getAccessToken();
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }

  let response: Response;
  try {
    response = await fetch(`${apiBaseUrl}/chat/stream`, {
      method: 'POST',
      headers,
      body: JSON.stringify({ question, thread_id: opts.threadId ?? null }),
      signal: opts.signal,
    });
  } catch (err) {
    throw new ApiError(
      err instanceof Error ? err.message : 'Network error connecting to stream.',
      { status: 0, isNetworkError: true },
    );
  }

  if (!response.ok) {
    const retryHeader = response.headers.get('Retry-After');
    const retrySec = retryHeader ? Number.parseInt(retryHeader, 10) : NaN;
    throw new ApiError(response.statusText || 'Stream failed', {
      status: response.status,
      retryAfterSeconds: Number.isFinite(retrySec) ? retrySec : null,
      isNetworkError: false,
    });
  }

  const headerTid = response.headers.get('X-Thread-Id');
  if (headerTid && opts.onThreadId) {
    opts.onThreadId(headerTid);
  }

  if (!response.body) {
    throw new ApiError('Stream response has no body.', { status: response.status });
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let sseBuffer = '';

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    sseBuffer += decoder.decode(value, { stream: true });
    const parsed = parseSseBuffer(sseBuffer);
    sseBuffer = parsed.remainder;
    for (const ev of parsed.events) {
      opts.onEvent(ev);
    }
  }
  const trailing = decoder.decode();
  if (trailing || sseBuffer.trim()) {
    const flushed = parseSseBuffer(`${sseBuffer}${trailing}\n\n`);
    for (const ev of flushed.events) {
      opts.onEvent(ev);
    }
  }
}
