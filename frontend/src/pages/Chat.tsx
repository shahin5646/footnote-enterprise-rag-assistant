import React, { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Composer } from '@/components/chat/Composer';
import { MessageList, type ChatTurn } from '@/components/chat/MessageList';
import { ThreadSidebar } from '@/components/chat/ThreadSidebar';
import { SourcePanel } from '@/components/citations/SourcePanel';
import { api, streamChatQuestion, type SourceChunkDetail, type ThreadSummary } from '@/lib/api';
import { useAuth } from '@/lib/authContext';
import { ApiError } from '@/lib/http';
import { extractScopeFromStatusAndCitations, formatScopeThreadTitle } from '@/lib/scopeUtils';
import type { CitationPayload } from '@/lib/sse';

const SLOW_RESPONSE_MS = 3000;

interface LocalThreadMeta {
  title?: string;
  hasAnsweredTurn: boolean;
}

export interface ChatProps {
  onRequireLogin?: (reason?: string) => void;
}

export const Chat = memo(function Chat({ onRequireLogin }: ChatProps = {}): React.ReactElement {
  const { session } = useAuth();
  const accessToken = session?.access_token ?? null;
  const [threads, setThreads] = useState<ThreadSummary[]>([]);
  const [threadMetaById, setThreadMetaById] = useState<Record<string, LocalThreadMeta>>({});
  const [activeThreadId, setActiveThreadId] = useState<string | null>(null);
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [rateLimited, setRateLimited] = useState(false);

  const [selectedCitation, setSelectedCitation] = useState<CitationPayload | null>(null);
  const [sourceDetail, setSourceDetail] = useState<SourceChunkDetail | null>(null);
  const [sourceLoading, setSourceLoading] = useState(false);
  const [sourceError, setSourceError] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const slowTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const refreshThreads = useCallback(async () => {
    try {
      const list = await api.listThreads();
      setThreads(list);
    } catch {
      // Unauthenticated stub tests stay quiet until user interacts
    }
  }, []);

  useEffect(() => {
    if (!accessToken) {
      setThreads([]);
      setThreadMetaById({});
      setActiveThreadId(null);
      setTurns([]);
      setSelectedCitation(null);
      setSourceDetail(null);
      setSourceError(null);
      setRateLimited(false);
      return;
    }
    void refreshThreads();
  }, [accessToken, refreshThreads]);

  const handleSelectThread = useCallback(async (threadId: string): Promise<void> => {
    setActiveThreadId(threadId);
    try {
      const detail = await api.getThread(threadId);
      const paired: ChatTurn[] = [];
      let anyAnswered = false;
      const allCitations: CitationPayload[] = [];

      for (const msg of detail.messages) {
        if (msg.role === 'user') {
          paired.push({
            id: msg.id,
            question: msg.content,
            statusSteps: [],
            sentences: [],
            notices: [],
            isStreaming: false,
          });
        } else if (paired.length > 0) {
          const last = paired[paired.length - 1];
          last.messageId = msg.id;
          last.sentences = msg.content
            ? [{ type: 'sentence', text: msg.content, citations: msg.citations }]
            : [];
          if (msg.citations.length > 0) {
            anyAnswered = true;
            allCitations.push(...msg.citations);
          }
          if (msg.notice) {
            last.notices = [
              {
                type: 'notice',
                kind: msg.notice.kind as 'withheld' | 'missing_evidence' | 'degraded' | 'safe_mode',
                message: msg.notice.message,
                missing: msg.notice.missing ?? [],
              },
            ];
          }
          last.done = {
            cached: false,
            mode: (msg.done_mode as 'normal' | 'fallback' | 'safe') ?? 'normal',
            trace_id: msg.trace_id,
          };
        }
      }
      const derivedScope = extractScopeFromStatusAndCitations([], detail.resolved_scope, allCitations);
      const derivedTitle = formatScopeThreadTitle(derivedScope, detail.title);
      setThreadMetaById((prev) => ({
        ...prev,
        [threadId]: { title: derivedTitle, hasAnsweredTurn: anyAnswered },
      }));
      setTurns(paired);
    } catch {
      setTurns([]);
    }
  }, []);

  const handleDeleteThread = useCallback(async (threadId: string): Promise<void> => {
    await api.deleteThread(threadId);
    setThreads((prev) => prev.filter((t) => t.id !== threadId));
    if (activeThreadId === threadId) {
      setActiveThreadId(null);
      setTurns([]);
    }
  }, [activeThreadId]);

  const handleCancelStream = useCallback((): void => {
    abortRef.current?.abort();
  }, []);

  const handleSelectCitation = useCallback(async (citation: CitationPayload): Promise<void> => {
    setSelectedCitation(citation);
    setSourceDetail(null);
    setSourceError(null);
    setSourceLoading(true);
    try {
      const data = await api.getSourceChunk(citation.chunk_id);
      setSourceDetail(data);
    } catch (err) {
      setSourceError(err instanceof Error ? err.message : 'Unable to load source passage.');
    } finally {
      setSourceLoading(false);
    }
  }, []);

  const handleSubmitQuestion = useCallback(async (question: string): Promise<void> => {
    if (!accessToken) {
      onRequireLogin?.(
        'Sign in with your Driftwood email to ask questions and inspect cited filings.',
      );
      return;
    }

    const turnId = `${Date.now()}-${Math.random().toString(16).slice(2)}`;
    setTurns((prev) => [
      ...prev,
      {
        id: turnId,
        question,
        statusSteps: [],
        sentences: [],
        notices: [],
        isStreaming: true,
        isSlow: false,
      },
    ]);

    const controller = new AbortController();
    abortRef.current = controller;
    if (slowTimerRef.current) clearTimeout(slowTimerRef.current);
    slowTimerRef.current = setTimeout(() => {
      setTurns((prev) =>
        prev.map((t) => (t.id === turnId ? { ...t, isSlow: true } : t)),
      );
    }, SLOW_RESPONSE_MS);

    let streamThreadId = activeThreadId;
    const collectedSteps: string[] = [];
    const collectedCitations: CitationPayload[] = [];
    let collectedScope = undefined as ChatTurn['resolvedScope'];
    let hadSentence = false;

    try {
      await streamChatQuestion(question, {
        threadId: activeThreadId,
        signal: controller.signal,
        onThreadId: (tid) => {
          streamThreadId = tid;
          setActiveThreadId(tid);
        },
        onEvent: (ev) => {
          if (ev.type === 'status') {
            collectedSteps.push(ev.message);
            if (ev.scope) collectedScope = ev.scope;
          } else if (ev.type === 'sentence') {
            hadSentence = true;
            collectedCitations.push(...ev.citations);
          }

          setTurns((prev) =>
            prev.map((t) => {
              if (t.id !== turnId) return t;
              switch (ev.type) {
                case 'status':
                  return {
                    ...t,
                    statusSteps: [...t.statusSteps, ev.message],
                    resolvedScope: ev.scope ?? t.resolvedScope,
                  };
                case 'sentence':
                  return { ...t, sentences: [...t.sentences, ev] };
                case 'notice':
                  return { ...t, notices: [...t.notices, ev] };
                case 'refusal':
                  return {
                    ...t,
                    refusal: { kind: ev.kind, message: ev.message, reason: ev.reason },
                  };
                case 'clarify':
                  return {
                    ...t,
                    clarify: {
                      question: ev.question,
                      companies: ev.companies,
                      fiscalYears: ev.fiscal_years,
                    },
                  };
                case 'idk':
                  return {
                    ...t,
                    idk: { message: ev.message, suggestion: ev.suggestion },
                  };
                case 'error':
                  if (ev.retry_after_seconds) {
                    setRateLimited(true);
                  }
                  return {
                    ...t,
                    error: {
                      code: ev.code,
                      message: ev.message,
                      retryAfterSeconds: ev.retry_after_seconds,
                    },
                  };
                case 'done':
                  return {
                    ...t,
                    isStreaming: false,
                    isSlow: false,
                    done: { cached: ev.cached, mode: ev.mode, trace_id: ev.trace_id },
                  };
              }
            }),
          );
        },
      });
      if (streamThreadId) {
        const normalized = extractScopeFromStatusAndCitations(
          collectedSteps,
          collectedScope,
          collectedCitations,
        );
        const generatedTitle = formatScopeThreadTitle(normalized, question.slice(0, 60));
        setThreadMetaById((prev) => {
          const priorAnswered = prev[streamThreadId as string]?.hasAnsweredTurn ?? false;
          return {
            ...prev,
            [streamThreadId as string]: {
              title: hadSentence ? generatedTitle : prev[streamThreadId as string]?.title,
              hasAnsweredTurn: priorAnswered || hadSentence,
            },
          };
        });
      }
      void refreshThreads();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setTurns((prev) => prev.filter((t) => t.id !== turnId));
        onRequireLogin?.('Your session expired. Sign in again to continue.');
        return;
      }
      if (err instanceof ApiError && err.status === 429) {
        setRateLimited(true);
      }
      setTurns((prev) =>
        prev.map((t) =>
          t.id === turnId
            ? {
                ...t,
                isStreaming: false,
                isSlow: false,
                error: {
                  code: err instanceof ApiError ? String(err.status) : 'network_error',
                  message:
                    err instanceof Error ? err.message : 'Unable to reach Footnote server.',
                  retryAfterSeconds: err instanceof ApiError ? err.retryAfterSeconds : null,
                },
              }
            : t,
        ),
      );
    } finally {
      if (slowTimerRef.current) {
        clearTimeout(slowTimerRef.current);
        slowTimerRef.current = null;
      }
      setTurns((prev) =>
        prev.map((t) => (t.id === turnId ? { ...t, isStreaming: false } : t)),
      );
    }
  }, [accessToken, activeThreadId, onRequireLogin, refreshThreads]);

  const handleRateTurn = useCallback(async (turn: ChatTurn, rating: 1 | -1): Promise<void> => {
    if (!turn.messageId) return;
    await api.submitFeedback(turn.messageId, rating);
  }, []);

  const handleNewThread = useCallback((): void => {
    setActiveThreadId(null);
    setTurns([]);
  }, []);

  const handleRateLimitExpire = useCallback((): void => {
    setRateLimited(false);
  }, []);

  const handleCloseSource = useCallback((): void => {
    setSelectedCitation(null);
  }, []);

  const displayThreads = useMemo(
    () =>
      threads.map((t) => {
        const local = threadMetaById[t.id];
        const scopeTitle = t.resolved_scope
          ? formatScopeThreadTitle(
              extractScopeFromStatusAndCitations([], t.resolved_scope),
              t.title,
            )
          : t.title;
        return {
          ...t,
          title: local?.title ?? scopeTitle,
          has_answered_turn: local?.hasAnsweredTurn ?? t.has_answered_turn,
        };
      }),
    [threads, threadMetaById],
  );

  const streamingNow = useMemo(() => turns.some((t) => t.isStreaming), [turns]);

  const onSelectThreadSync = useCallback(
    (id: string) => {
      void handleSelectThread(id);
    },
    [handleSelectThread],
  );
  const onSelectCitationSync = useCallback(
    (cit: CitationPayload) => {
      void handleSelectCitation(cit);
    },
    [handleSelectCitation],
  );
  const onSubmitQuestionSync = useCallback(
    (q: string) => {
      void handleSubmitQuestion(q);
    },
    [handleSubmitQuestion],
  );
  const onClarifySelectSync = useCallback(
    (origQ: string, selection: string) => {
      void handleSubmitQuestion(`${origQ} (${selection})`);
    },
    [handleSubmitQuestion],
  );

  return (
    <div className="flex min-h-[calc(100vh-3.5rem)] flex-col md:h-[calc(100vh-3.5rem)] md:flex-row md:overflow-hidden">
      <ThreadSidebar
        threads={displayThreads}
        activeThreadId={activeThreadId}
        onSelectThread={onSelectThreadSync}
        onNewThread={handleNewThread}
        onDeleteThread={handleDeleteThread}
      />

      <section className="flex min-h-0 min-w-0 flex-1 flex-col bg-[#f6f7f6] dark:bg-[#0e1311]">
        <MessageList
          turns={turns}
          onSelectCitation={onSelectCitationSync}
          onSelectExample={onSubmitQuestionSync}
          onClarifySelect={onClarifySelectSync}
          onCancelStream={handleCancelStream}
          onRateTurn={handleRateTurn}
          onRateLimitExpire={handleRateLimitExpire}
        />
        <div className="bg-[#f6f7f6]/90 px-4 pb-4 pt-2 dark:bg-[#0e1311]/90">
          <div className="mx-auto w-full max-w-[720px]">
            <Composer
              disabled={rateLimited}
              isStreaming={streamingNow}
              onSubmit={onSubmitQuestionSync}
              onCancel={handleCancelStream}
            />
          </div>
        </div>
      </section>

      <SourcePanel
        citation={selectedCitation}
        detail={sourceDetail}
        loading={sourceLoading}
        error={sourceError}
        onClose={handleCloseSource}
      />
    </div>
  );
});
