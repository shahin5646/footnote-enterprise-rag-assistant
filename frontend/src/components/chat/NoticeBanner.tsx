import React, { useState } from 'react';
import { AlertTriangle, Ban, ChevronDown, ChevronRight, Info } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import type { DoneMode, NoticeEvent } from '@/lib/sse';

export interface NoticeBannerProps {
  notices: NoticeEvent[];
  doneMode?: DoneMode | null;
}

function formatWithheldReasonDetail(reason: string): string {
  switch (reason.toLowerCase()) {
    case 'ungrounded number':
      return 'A figure in the draft answer could not be matched directly to a cited filing passage or a verified calculation between the cited figures.';
    case 'missing citation':
      return 'A statement in the draft answer did not reference a valid filing passage citation.';
    case 'fiscal year mismatch':
      return 'A fiscal year stated in the draft answer did not match the cited filing periods.';
    case 'claim support check':
      return 'A statement in the draft answer could not be confirmed by the cited filing passages.';
    default:
      return reason
        ? `The draft answer did not pass ${reason}.`
        : 'The draft answer did not pass numeric and citation verification.';
  }
}

export function NoticeBanner({
  notices,
  doneMode = null,
}: NoticeBannerProps): React.ReactElement | null {
  const [expandedDetailIdx, setExpandedDetailIdx] = useState<number | null>(null);
  const showModeBanner = doneMode === 'fallback' || doneMode === 'safe';
  if (notices.length === 0 && !showModeBanner) return null;

  return (
    <div className="space-y-2">
      {notices.map((notice, idx) => {
        const isWithheld = notice.kind === 'withheld';
        const isIncomplete = isWithheld || notice.kind === 'missing_evidence';
        const isSafeMode = notice.kind === 'safe_mode';
        const withheldCount = notice.withheld_count ?? 1;
        const shortReason = (notice.reason ?? '').trim() || 'verification check';
        const verifiedFigures = (notice.verified_figures ?? []).filter(Boolean);
        const isDetailOpen = expandedDetailIdx === idx;

        return (
          <div
            key={`${notice.kind}-${idx}`}
            role="status"
            data-testid={isWithheld ? 'withheld-outcome' : `notice-${notice.kind}`}
            className="flex flex-col gap-1.5 rounded-lg border border-amber-300 bg-amber-50/90 px-3.5 py-2.5 text-xs text-amber-950 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-200"
          >
            <div className="flex flex-wrap items-center gap-2">
              {isWithheld ? (
                <Ban className="h-3.5 w-3.5 shrink-0 text-amber-700 dark:text-amber-300" aria-hidden="true" />
              ) : (
                <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-700 dark:text-amber-300" aria-hidden="true" />
              )}
              {isIncomplete && <Badge variant="amber">Incomplete</Badge>}
              {isWithheld ? (
                <span className="font-semibold">
                  {withheldCount} sentence(s) withheld: {shortReason}
                </span>
              ) : (
                <span className="font-medium">{notice.message}</span>
              )}
            </div>

            {isWithheld && (
              <div className="space-y-1 pl-5">
                <p className="text-[11px] opacity-90">{notice.message}</p>
                <button
                  type="button"
                  onClick={() => setExpandedDetailIdx(isDetailOpen ? null : idx)}
                  aria-expanded={isDetailOpen}
                  className="inline-flex items-center gap-1 rounded px-1 py-0.5 text-[11px] font-medium text-amber-900 underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-amber-600 dark:text-amber-300"
                >
                  {isDetailOpen ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
                  <span>Details</span>
                </button>
                {isDetailOpen && (
                  <div data-testid="withheld-detail" className="space-y-1 text-[11px] opacity-90">
                    <p>{formatWithheldReasonDetail(shortReason)}</p>
                    {verifiedFigures.length > 0 ? (
                      <div>
                        <p className="font-medium">Verified cited figures:</p>
                        <ul className="list-disc pl-4">
                          {verifiedFigures.map((fig) => (
                            <li key={fig}>{fig}</li>
                          ))}
                        </ul>
                      </div>
                    ) : (
                      <p>No verified cited figures were confirmed before withholding.</p>
                    )}
                  </div>
                )}
              </div>
            )}

            {notice.missing.length > 0 && (
              <p className="pl-5 text-[11px] opacity-90">
                Missing: {notice.missing.join(', ')}
              </p>
            )}
            {notice.kind === 'degraded' && (
              <p className="pl-5 text-[11px] opacity-90">
                Answers may be slower or limited while services recover.
              </p>
            )}
            {isSafeMode && (
              <p className="pl-5 text-[11px] opacity-90">
                Showing keyword results only; answers may be slower or limited.
              </p>
            )}
          </div>
        );
      })}

      {showModeBanner && !notices.some((n) => n.kind === 'degraded' || n.kind === 'safe_mode') && (
        <div
          role="status"
          className="flex items-center gap-2 rounded-md border border-sky-200 bg-sky-50 px-3 py-2 text-xs text-sky-950 dark:border-sky-800 dark:bg-sky-950/40 dark:text-sky-200"
        >
          <Info className="h-3.5 w-3.5 shrink-0" />
          <span>
            {doneMode === 'safe'
              ? 'Safe mode active: showing keyword results only; answers may be limited.'
              : 'Fallback mode active: answers were generated with degraded ranking and may be slower or less complete.'}
          </span>
        </div>
      )}
    </div>
  );
}
