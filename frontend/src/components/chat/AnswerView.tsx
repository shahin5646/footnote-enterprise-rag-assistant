import React, { memo, useCallback, useMemo, useState } from 'react';
import { Check, CheckCircle2, Copy, Info } from 'lucide-react';
import { CitationChip } from '@/components/citations/CitationChip';
import type { CitationPayload, SentenceEvent } from '@/lib/sse';

export interface AnswerViewProps {
  sentences: SentenceEvent[];
  onSelectCitation: (citation: CitationPayload) => void;
}

interface IndexedCitation {
  index: number;
  citation: CitationPayload;
}

function stripRawMarkers(text: string): string {
  return text
    .replace(/\s*(?:\[P?\d+\])+/g, '')
    .replace(/\s{2,}/g, ' ')
    .replace(/\s+([.,;:!?])/g, '$1')
    .trim();
}

function normalizeMinus(expr: string): string {
  return expr.replace(/\s-\s/g, ' \u2212 ');
}

function extractComputedBlocks(text: string): {
  prose: string;
  computedBlocks: string[];
} {
  const computedBlocks: string[] = [];
  const lower = text.toLowerCase();
  const segments: string[] = [];
  let cursor = 0;

  while (cursor < text.length) {
    const start = lower.indexOf('(computed:', cursor);
    if (start === -1) {
      segments.push(text.slice(cursor));
      break;
    }
    segments.push(text.slice(cursor, start));

    let depth = 0;
    let end = -1;
    for (let i = start; i < text.length; i++) {
      const ch = text[i];
      if (ch === '(') {
        depth++;
      } else if (ch === ')') {
        depth--;
        if (depth === 0) {
          end = i;
          break;
        }
      }
    }

    if (end === -1) {
      segments.push(text.slice(start));
      break;
    }

    const inner = text.slice(start + 1, end).replace(/^computed:\s*/i, '').trim();
    if (inner) {
      computedBlocks.push(normalizeMinus(inner));
    }
    cursor = end + 1;
  }

  const prose = segments
    .join(' ')
    .replace(/\s{2,}/g, ' ')
    .replace(/\s+([.,;:!?])/g, '$1')
    .trim();

  return { prose, computedBlocks };
}

function splitTrailingToken(text: string): {
  leading: string;
  trailing: string;
} {
  const match = text.match(/^([\s\S]*\S)\s+(\S+)$/);
  if (!match) {
    return { leading: '', trailing: text };
  }
  return { leading: match[1], trailing: match[2] };
}

export const AnswerView = memo(function AnswerView({
  sentences,
  onSelectCitation,
}: AnswerViewProps): React.ReactElement | null {
  const [tooltipOpen, setTooltipOpen] = useState(false);
  const [copied, setCopied] = useState(false);

  const { byChunkId, globalCitations } = useMemo(() => {
    const map = new Map<string, IndexedCitation>();
    const list: IndexedCitation[] = [];
    for (const sent of sentences) {
      for (const cit of sent.citations) {
        if (!map.has(cit.chunk_id)) {
          const entry = { index: list.length + 1, citation: cit };
          map.set(cit.chunk_id, entry);
          list.push(entry);
        }
      }
    }
    return { byChunkId: map, globalCitations: list };
  }, [sentences]);

  const parsedSentences = useMemo(
    () =>
      sentences.map((sent) => {
        const cleanText = stripRawMarkers(sent.text);
        const { prose, computedBlocks } = extractComputedBlocks(cleanText);
        const { leading, trailing } = splitTrailingToken(prose);
        const sentEntries: IndexedCitation[] = [];
        const seenInSent = new Set<string>();
        for (const cit of sent.citations) {
          const mapped = byChunkId.get(cit.chunk_id);
          if (mapped && !seenInSent.has(cit.chunk_id)) {
            seenInSent.add(cit.chunk_id);
            sentEntries.push(mapped);
          }
        }
        return { prose, computedBlocks, leading, trailing, sentEntries };
      }),
    [sentences, byChunkId],
  );

  const handleCopy = useCallback(async (): Promise<void> => {
    const cleanBody = sentences.map((s) => stripRawMarkers(s.text)).join(' ');
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(cleanBody);
      }
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      // Clipboard API unavailable in restricted contexts
    }
  }, [sentences]);

  if (sentences.length === 0) return null;

  return (
    <div
      aria-live="polite"
      data-testid="answered-outcome"
      className="space-y-3 rounded-xl border border-[#dce0dd] border-l-2 border-l-[#1f5e43] bg-white px-5 py-4 text-sm leading-relaxed text-[#161b18] shadow-sm dark:border-[#2b3531] dark:border-l-emerald-500 dark:bg-[#18201d] dark:text-[#e8ecea]"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="relative flex items-center gap-1.5 text-xs font-semibold text-emerald-800 dark:text-emerald-300">
          <CheckCircle2 className="h-4 w-4 shrink-0" aria-hidden="true" />
          <span>Figures checked against source</span>
          <button
            type="button"
            aria-label="What figures checked against source means"
            aria-expanded={tooltipOpen}
            aria-describedby={tooltipOpen ? 'figures-checked-tooltip' : undefined}
            onClick={() => setTooltipOpen((prev) => !prev)}
            onMouseEnter={() => setTooltipOpen(true)}
            onMouseLeave={() => setTooltipOpen(false)}
            onFocus={() => setTooltipOpen(true)}
            onBlur={() => setTooltipOpen(false)}
            className="inline-flex h-5 w-5 items-center justify-center rounded-full text-emerald-700 hover:bg-emerald-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-600 dark:text-emerald-300 dark:hover:bg-emerald-900/60"
          >
            <Info className="h-3.5 w-3.5" aria-hidden="true" />
          </button>

          {tooltipOpen && (
            <div
              id="figures-checked-tooltip"
              role="tooltip"
              data-testid="figures-checked-tooltip"
              className="absolute left-0 top-full z-20 mt-1.5 w-72 rounded-md border border-slate-200 bg-white p-2.5 text-xs font-normal text-slate-700 shadow-lg dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200"
            >
              <p>
                <span className="font-semibold text-slate-900 dark:text-slate-100">Checked: </span>
                each figure appears in a cited passage and citations are present.
              </p>
              <p className="mt-1">
                <span className="font-semibold text-slate-900 dark:text-slate-100">Not checked: </span>
                interpretation and completeness of broader filing context.
              </p>
            </div>
          )}
        </div>

        <button
          type="button"
          onClick={() => void handleCopy()}
          aria-label={copied ? 'Copied answer' : 'Copy answer'}
          className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-slate-500 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200 dark:hover:bg-slate-800"
        >
          {copied ? (
            <>
              <Check className="h-3.5 w-3.5 text-emerald-600" aria-hidden="true" />
              <span>Copied</span>
            </>
          ) : (
            <>
              <Copy className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Copy</span>
            </>
          )}
        </button>
      </div>

      <div className="space-y-2">
        {parsedSentences.map(({ prose, computedBlocks, leading, trailing, sentEntries }, idx) => {
          const badges =
            sentEntries.length > 0
              ? sentEntries.map((entry) => (
                  <button
                    key={`${idx}-${entry.citation.chunk_id}`}
                    type="button"
                    onClick={() => onSelectCitation(entry.citation)}
                    aria-label={`Jump to source ${entry.index}: ${entry.citation.label}`}
                    className="inline-flex h-6 min-w-[1.5rem] items-center justify-center rounded-full border border-emerald-400/80 bg-emerald-100 px-1.5 text-xs font-semibold leading-none text-emerald-900 transition-colors hover:bg-emerald-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-600 focus-visible:ring-offset-1 dark:border-emerald-700 dark:bg-emerald-900/70 dark:text-emerald-200 dark:hover:bg-emerald-800"
                  >
                    {entry.index}
                  </button>
                ))
              : null;

          return (
            <div key={idx} className="space-y-1.5">
              {(prose || badges) && (
                <p className="leading-relaxed">
                  {prose ? (
                    badges ? (
                      <>
                        {leading && <span>{leading} </span>}
                        <span className="whitespace-nowrap">
                          {trailing}
                          <span className="ml-1.5 inline-flex items-center gap-1 align-middle">
                            {badges}
                          </span>
                        </span>
                      </>
                    ) : (
                      <span>{prose}</span>
                    )
                  ) : (
                    <span className="inline-flex items-center gap-1 align-middle">
                      {badges}
                    </span>
                  )}
                </p>
              )}
              {computedBlocks.map((block, bIdx) => (
                <div
                  key={`${idx}-computed-${bIdx}`}
                  data-testid="computed-block"
                  className="rounded-md border border-slate-200 bg-slate-50 px-3 py-1.5 font-mono text-xs text-slate-700 dark:border-slate-700 dark:bg-slate-900/50 dark:text-slate-300"
                >
                  <span className="font-sans font-medium text-slate-900 dark:text-slate-100">
                    Computed:{' '}
                  </span>
                  {block}
                </div>
              ))}
            </div>
          );
        })}
      </div>

      {globalCitations.length > 0 && (
        <div className="flex flex-wrap gap-1.5 border-t border-emerald-200/70 pt-2 dark:border-emerald-900/50">
          {globalCitations.map((entry) => (
            <CitationChip
              key={entry.citation.chunk_id}
              citation={entry.citation}
              index={entry.index}
              onSelect={onSelectCitation}
            />
          ))}
        </div>
      )}
    </div>
  );
});
