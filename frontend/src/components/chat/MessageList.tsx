import React, { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef } from 'react';
import { AnswerView } from '@/components/chat/AnswerView';
import { CacheBadge } from '@/components/chat/CacheBadge';
import { ClarifyNotice } from '@/components/chat/ClarifyNotice';
import { ErrorNotice } from '@/components/chat/ErrorNotice';
import { FeedbackButtons } from '@/components/chat/FeedbackButtons';
import { IdkNotice } from '@/components/chat/IdkNotice';
import { NoticeBanner } from '@/components/chat/NoticeBanner';
import { RateLimitNotice } from '@/components/chat/RateLimitNotice';
import { RefusalNotice } from '@/components/chat/RefusalNotice';
import { StatusSteps } from '@/components/chat/StatusSteps';
import {
  COVERED_FORMS,
  COVERED_FY_SPAN,
  COVERED_TICKERS,
  GOLDEN_DEV_EXAMPLES,
} from '@/lib/emptyExamples.generated';
import type {
  CitationPayload,
  DoneMode,
  NoticeEvent,
  RefusalKind,
  RefusalReason,
  ResolvedPlanScope,
  SentenceEvent,
} from '@/lib/sse';

export interface ChatTurn {
  id: string;
  question: string;
  messageId?: string | null;
  statusSteps: string[];
  resolvedScope?: ResolvedPlanScope;
  sentences: SentenceEvent[];
  notices: NoticeEvent[];
  refusal?: { kind: RefusalKind; message: string; reason?: RefusalReason } | null;
  clarify?: { question: string; companies?: string[]; fiscalYears?: number[] } | null;
  idk?: { message: string; suggestion: string | null } | null;
  error?: { code: string; message: string; retryAfterSeconds?: number | null } | null;
  done?: { cached: boolean; mode: DoneMode; trace_id: string | null } | null;
  isStreaming: boolean;
  isSlow?: boolean;
}

const STICKY_BOTTOM_THRESHOLD_PX = 48;

export interface MessageListProps {
  turns: ChatTurn[];
  onSelectCitation: (citation: CitationPayload) => void;
  onSelectExample?: (question: string) => void;
  onClarifySelect?: (originalQuestion: string, selection: string) => void;
  onCancelStream?: () => void;
  onRateTurn?: (turn: ChatTurn, rating: 1 | -1) => Promise<void> | void;
  onRateLimitExpire?: () => void;
}

interface MessageTurnItemProps {
  turn: ChatTurn;
  onSelectCitation: (citation: CitationPayload) => void;
  onSelectExample?: (question: string) => void;
  onClarifySelect?: (originalQuestion: string, selection: string) => void;
  onCancelStream?: () => void;
  onRateTurn?: (turn: ChatTurn, rating: 1 | -1) => Promise<void> | void;
  onRateLimitExpire?: () => void;
}

const MessageTurnItem = memo(function MessageTurnItem({
  turn,
  onSelectCitation,
  onSelectExample,
  onClarifySelect,
  onCancelStream,
  onRateTurn,
  onRateLimitExpire,
}: MessageTurnItemProps): React.ReactElement {
  const turnCitations = useMemo(
    () => turn.sentences.flatMap((s) => s.citations),
    [turn.sentences],
  );
  const handleClarify = useCallback(
    (selection: string) => onClarifySelect?.(turn.question, selection),
    [onClarifySelect, turn.question],
  );
  const handleRate = useCallback(
    (rating: 1 | -1) => onRateTurn?.(turn, rating) ?? Promise.resolve(),
    [onRateTurn, turn],
  );

  return (
    <article
      data-testid="message-turn-container"
      className="mx-auto w-full max-w-[720px] space-y-3"
    >
      <div className="flex justify-start">
        <h2 className="w-full max-w-[720px] font-serif text-[19px] font-medium leading-snug text-[#161b18] dark:text-[#e8ecea]">
          {turn.question}
        </h2>
      </div>

      <div className="space-y-3">
        {!turn.refusal && (
          <StatusSteps
            steps={turn.statusSteps}
            isStreaming={turn.isStreaming}
            hasAnswerStarted={turn.sentences.length > 0}
            isSlow={turn.isSlow}
            resolvedScope={turn.resolvedScope}
            citations={turnCitations}
            onCancel={onCancelStream}
          />
        )}

        <NoticeBanner
          notices={turn.notices}
          doneMode={turn.done?.mode ?? null}
        />

        <AnswerView
          sentences={turn.sentences}
          onSelectCitation={onSelectCitation}
        />

        {turn.refusal && (
          <RefusalNotice
            message={turn.refusal.message}
            kind={turn.refusal.kind}
            reason={turn.refusal.reason}
            onSelectExample={onSelectExample}
          />
        )}
        {turn.clarify && (
          <ClarifyNotice
            question={turn.clarify.question}
            companies={turn.clarify.companies}
            fiscalYears={turn.clarify.fiscalYears}
            onSelectClarification={handleClarify}
          />
        )}
        {turn.idk && (
          <IdkNotice message={turn.idk.message} suggestion={turn.idk.suggestion} />
        )}

        {turn.error && turn.error.retryAfterSeconds ? (
          <RateLimitNotice
            retryAfterSeconds={turn.error.retryAfterSeconds}
            message={turn.error.message}
            onCountdownEnd={onRateLimitExpire}
          />
        ) : (
          turn.error && (
            <ErrorNotice code={turn.error.code} message={turn.error.message} />
          )
        )}

        {turn.done && (
          <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
            <CacheBadge cached={turn.done.cached} />
            {turn.sentences.length > 0 && onRateTurn && (
              <FeedbackButtons onRate={handleRate} />
            )}
          </div>
        )}
      </div>
    </article>
  );
});

export const MessageList = memo(function MessageList({
  turns,
  onSelectCitation,
  onSelectExample,
  onClarifySelect,
  onCancelStream,
  onRateTurn,
  onRateLimitExpire,
}: MessageListProps): React.ReactElement {
  const scrollContainerRef = useRef<HTMLDivElement | null>(null);
  const contentRef = useRef<HTMLDivElement | null>(null);
  const bottomAnchorRef = useRef<HTMLDivElement | null>(null);
  const stickToBottomRef = useRef(true);
  const lastProgrammaticTopRef = useRef<number | null>(null);
  const prevTurnsMetaRef = useRef({ count: 0, firstId: '', lastId: '' });

  const scrollToBottom = useCallback((): void => {
    const container = scrollContainerRef.current;
    if (!container) return;
    if (container.scrollHeight > container.clientHeight + 2) {
      container.scrollTop = container.scrollHeight;
      lastProgrammaticTopRef.current = container.scrollTop;
    } else if (typeof bottomAnchorRef.current?.scrollIntoView === 'function') {
      lastProgrammaticTopRef.current = container.scrollTop;
      bottomAnchorRef.current.scrollIntoView({ block: 'end' });
    } else {
      container.scrollTop = container.scrollHeight;
      lastProgrammaticTopRef.current = container.scrollTop;
    }
  }, []);

  const handleScroll = useCallback((): void => {
    const container = scrollContainerRef.current;
    if (!container) return;
    const currentTop = container.scrollTop;
    if (
      lastProgrammaticTopRef.current !== null &&
      Math.abs(currentTop - lastProgrammaticTopRef.current) <= 2
    ) {
      lastProgrammaticTopRef.current = null;
      return;
    }
    lastProgrammaticTopRef.current = null;

    const distanceFromBottom = Math.max(
      0,
      container.scrollHeight - currentTop - container.clientHeight,
    );
    stickToBottomRef.current = distanceFromBottom <= STICKY_BOTTOM_THRESHOLD_PX;
  }, []);

  useLayoutEffect(() => {
    const count = turns.length;
    const firstId = turns[0]?.id ?? '';
    const lastId = turns[count - 1]?.id ?? '';
    const prev = prevTurnsMetaRef.current;
    prevTurnsMetaRef.current = { count, firstId, lastId };

    if (count === 0) {
      stickToBottomRef.current = true;
      lastProgrammaticTopRef.current = null;
      return;
    }

    const threadChanged = firstId !== prev.firstId;
    const newTurnAdded = count > prev.count && lastId !== prev.lastId;
    if (threadChanged || newTurnAdded) {
      stickToBottomRef.current = true;
    }

    if (stickToBottomRef.current) {
      scrollToBottom();
    }
  }, [turns, scrollToBottom]);

  const hasTurns = turns.length > 0;
  useEffect(() => {
    if (!hasTurns) return;
    const contentEl = contentRef.current;
    if (!contentEl || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => {
      if (stickToBottomRef.current) {
        scrollToBottom();
      }
    });
    observer.observe(contentEl);
    return () => observer.disconnect();
  }, [hasTurns, scrollToBottom]);

  if (turns.length === 0) {
    return (
      <div
        data-testid="empty-state"
        className="flex flex-1 flex-col items-center justify-center p-6 text-center text-sm text-[#5b6560] dark:text-[#94a09a]"
      >
        <p className="font-serif text-xl font-medium text-[#161b18] dark:text-[#e8ecea]">
          Footnote<sup className="ml-0.5 text-xs text-[#1f5e43] dark:text-emerald-400">1</sup> research
        </p>
        <p className="mt-1.5 text-xs font-medium text-[#5b6560] dark:text-[#94a09a]">
          Scope: {COVERED_TICKERS.join(', ')} · {COVERED_FY_SPAN} · {COVERED_FORMS}
        </p>

        <div className="mt-5 grid w-full max-w-[720px] gap-2.5 sm:grid-cols-2">
          {GOLDEN_DEV_EXAMPLES.map((ex) => (
            <button
              key={ex.id}
              type="button"
              onClick={() => onSelectExample?.(ex.question)}
              className="rounded-xl border border-[#dce0dd] bg-white px-3.5 py-2.5 text-left text-xs text-[#2c332f] transition-colors hover:border-slate-400 hover:bg-slate-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-slate-500 dark:border-[#2b3531] dark:bg-[#18201d] dark:text-[#e8ecea] dark:hover:bg-[#222d29]"
            >
              {ex.question}
            </button>
          ))}
        </div>
      </div>
    );
  }

  return (
    <div
      ref={scrollContainerRef}
      data-testid="chat-scroll-container"
      onScroll={handleScroll}
      onWheel={(e) => {
        if (e.deltaY < 0) {
          stickToBottomRef.current = false;
        }
      }}
      className="flex-1 overflow-y-auto px-4 py-6"
    >
      <div ref={contentRef} className="space-y-8">
        {turns.map((turn) => (
          <MessageTurnItem
            key={turn.id}
            turn={turn}
            onSelectCitation={onSelectCitation}
            onSelectExample={onSelectExample}
            onClarifySelect={onClarifySelect}
            onCancelStream={onCancelStream}
            onRateTurn={onRateTurn}
            onRateLimitExpire={onRateLimitExpire}
          />
        ))}
      </div>
      <div ref={bottomAnchorRef} aria-hidden="true" className="h-px shrink-0" />
    </div>
  );
});
