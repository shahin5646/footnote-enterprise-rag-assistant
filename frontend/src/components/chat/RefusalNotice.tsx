import React from 'react';
import { Ban, Compass, ShieldAlert } from 'lucide-react';
import {
  GOLDEN_DEV_EXAMPLES,
  type EmptyExampleQuestion,
} from '@/lib/emptyExamples.generated';
import type { RefusalKind, RefusalReason } from '@/lib/sse';

export interface RefusalNoticeProps {
  message: string;
  kind?: RefusalKind;
  reason?: RefusalReason;
  examples?: readonly EmptyExampleQuestion[];
  onSelectExample?: (question: string) => void;
}

function isAdviceRefusal(
  message: string,
  kind: RefusalKind,
  reason?: RefusalReason,
): boolean {
  if (kind === 'blocked' || reason === 'blocked') return false;
  if (reason === 'advice') return true;
  if (reason === 'not_about_filings') return false;
  return /recommend\s+(?:buying|selling|holding)|investment\s+advice/i.test(message);
}

export function RefusalNotice({
  message,
  kind = 'out_of_scope',
  reason,
  examples = GOLDEN_DEV_EXAMPLES.slice(0, 3),
  onSelectExample,
}: RefusalNoticeProps): React.ReactElement {
  if (kind === 'blocked' || reason === 'blocked') {
    return (
      <div
        role="status"
        data-testid="refusal-notice"
        data-refusal-variant="blocked"
        className="flex items-start gap-2.5 rounded-lg border-l-2 border-rose-500 bg-rose-50/75 px-4 py-3 text-sm text-rose-950 dark:border-rose-400 dark:bg-rose-950/35 dark:text-rose-200"
      >
        <Ban className="mt-0.5 h-4 w-4 shrink-0 text-rose-700 dark:text-rose-300" aria-hidden="true" />
        <div>
          <p className="text-xs font-semibold uppercase tracking-wide text-rose-800 dark:text-rose-300">
            Refused · Policy blocked
          </p>
          <p className="mt-0.5">{message}</p>
        </div>
      </div>
    );
  }

  if (isAdviceRefusal(message, kind, reason)) {
    return (
      <div
        role="status"
        data-testid="refusal-notice"
        data-refusal-variant="advice"
        className="flex items-start gap-2.5 rounded-lg border-l-2 border-indigo-500 bg-indigo-50/75 px-4 py-3 text-sm text-indigo-950 dark:border-indigo-400 dark:bg-indigo-950/35 dark:text-indigo-200"
      >
        <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-indigo-700 dark:text-indigo-300" aria-hidden="true" />
        <div>
          <p className="text-xs font-semibold uppercase tracking-wide text-indigo-800 dark:text-indigo-300">
            Refused · Investment advice
          </p>
          <p className="mt-0.5">{message}</p>
        </div>
      </div>
    );
  }

  return (
    <div
      role="status"
      data-testid="refusal-notice"
      data-refusal-variant="out_of_scope"
      className="space-y-3 border-l-2 border-[#7b857f] pl-4 py-0.5 text-sm text-[#2c332f] dark:border-[#626d67] dark:text-[#d5dcd8]"
    >
      <div className="flex items-start gap-2">
        <Compass className="mt-0.5 h-4 w-4 shrink-0 text-[#5b6560] dark:text-[#94a09a]" aria-hidden="true" />
        <div className="space-y-1">
          <p className="font-medium text-[#161b18] dark:text-[#e8ecea]">
            That&apos;s outside what Footnote covers.
          </p>
          <p className="text-xs text-[#5b6560] dark:text-[#94a09a]">{message}</p>
        </div>
      </div>

      {examples.length > 0 && (
        <div className="flex flex-col items-start gap-2 pl-6">
          {examples.slice(0, 3).map((ex) => (
            <button
              key={ex.id}
              type="button"
              onClick={() => onSelectExample?.(ex.question)}
              className="rounded-full border border-[#dce0dd] bg-white px-3.5 py-1.5 text-left text-xs text-[#2c332f] transition-colors hover:border-slate-400 hover:bg-slate-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-slate-500 dark:border-[#2b3531] dark:bg-[#18201d] dark:text-[#e8ecea] dark:hover:bg-[#222d29]"
            >
              {ex.question}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
