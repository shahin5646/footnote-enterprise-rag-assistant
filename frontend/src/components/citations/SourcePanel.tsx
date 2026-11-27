import React, { useEffect, useMemo, useRef, useState } from 'react';
import { ExternalLink, Info, X } from 'lucide-react';
import { Button } from '@/components/ui/button';
import type { SourceChunkDetail } from '@/lib/api';
import type { CitationPayload } from '@/lib/sse';
import {
  findTableMatches,
  parseMarkdownTable,
  splitInlineHighlight,
  type InlineMatchSlices,
  type ParsedSourceTable,
  type TableMatchResult,
} from './sourceHighlight';
import { SourceTableView } from './SourceTableView';

export interface SourcePanelProps {
  citation: CitationPayload | null;
  detail: SourceChunkDetail | null;
  loading?: boolean;
  error?: string | null;
  onClose: () => void;
}

const DEFAULT_PANEL_WIDTH = 500;
const MIN_PANEL_WIDTH = 360;
const MAX_PANEL_WIDTH = 780;

type PassageMatch =
  | { kind: 'table'; table: ParsedSourceTable; matches: TableMatchResult; spanMatched: boolean }
  | { kind: 'pre' | 'text'; text: string; slices: InlineMatchSlices | null; spanMatched: boolean };

function computePassageMatch(detail: SourceChunkDetail, quoteSpan: string): PassageMatch {
  if (detail.kind === 'table') {
    const parsedTable = parseMarkdownTable(detail.text);
    if (parsedTable) {
      const matches = findTableMatches(parsedTable.bodyRows, quoteSpan);
      return {
        kind: 'table',
        table: parsedTable,
        matches,
        spanMatched: matches.matchedRowIndices.size > 0 || matches.matchedCellCoords.size > 0,
      };
    }
    const slices = splitInlineHighlight(detail.text, quoteSpan);
    return { kind: 'pre', text: detail.text, slices, spanMatched: slices !== null };
  }
  const slices = splitInlineHighlight(detail.text, quoteSpan);
  return { kind: 'text', text: detail.text, slices, spanMatched: slices !== null };
}

function renderHighlightedText(
  text: string,
  slices: InlineMatchSlices | null,
  highlightRef: React.RefObject<HTMLElement>,
): React.ReactNode {
  if (!slices) return text;
  return (
    <>
      {slices.before}
      <mark
        ref={highlightRef}
        data-testid="cited-span-highlight"
        className="rounded bg-amber-200 px-1 py-0.5 font-medium text-slate-950 ring-1 ring-amber-400 dark:bg-amber-500/35 dark:text-amber-50 dark:ring-amber-400/60"
      >
        {slices.match}
      </mark>
      {slices.after}
    </>
  );
}

export function SourcePanel({
  citation,
  detail,
  loading = false,
  error = null,
  onClose,
}: SourcePanelProps): React.ReactElement | null {
  const [panelWidth, setPanelWidth] = useState(DEFAULT_PANEL_WIDTH);
  const [isResizing, setIsResizing] = useState(false);
  const highlightRef = useRef<HTMLElement>(null);

  const isOpen = citation !== null;
  const quoteSpan = (citation?.quote_span ?? '').trim();

  // Attach global pointer listeners only during an active resize drag.
  useEffect(() => {
    if (!isResizing || !isOpen) return undefined;
    const onPointerMove = (ev: MouseEvent) => {
      const next = Math.min(
        MAX_PANEL_WIDTH,
        Math.max(MIN_PANEL_WIDTH, window.innerWidth - ev.clientX),
      );
      setPanelWidth(next);
    };
    const onPointerUp = () => {
      setIsResizing(false);
    };
    window.addEventListener('mousemove', onPointerMove);
    window.addEventListener('mouseup', onPointerUp);
    return () => {
      window.removeEventListener('mousemove', onPointerMove);
      window.removeEventListener('mouseup', onPointerUp);
    };
  }, [isResizing, isOpen]);

  useEffect(() => {
    if (!detail || !quoteSpan) return;
    const target = highlightRef.current;
    if (target && typeof target.scrollIntoView === 'function') {
      target.scrollIntoView({ block: 'center', behavior: 'smooth' });
    }
  }, [detail, quoteSpan]);

  const passageMatch = useMemo(
    () => (detail ? computePassageMatch(detail, quoteSpan) : null),
    [detail, quoteSpan],
  );

  if (!citation) return null;

  const sourceUrl = detail?.source_url || citation.source_url;
  const showMissingSpanNotice =
    !loading && !error && detail !== null && (!quoteSpan || !passageMatch?.spanMatched);

  return (
    <aside
      aria-label="Source passage panel"
      data-testid="source-panel"
      style={{ '--source-panel-width': `${panelWidth}px` } as React.CSSProperties}
      className="relative flex h-full w-full shrink-0 flex-col border-t border-[#dce0dd] bg-white p-4 dark:border-[#2b3531] dark:bg-[#151b18] md:h-full md:w-[var(--source-panel-width)] md:border-l md:border-t-0"
    >
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize source panel"
        tabIndex={0}
        onMouseDown={() => setIsResizing(true)}
        onKeyDown={(e) => {
          if (e.key === 'ArrowLeft') {
            setPanelWidth((w) => Math.min(MAX_PANEL_WIDTH, w + 24));
          } else if (e.key === 'ArrowRight') {
            setPanelWidth((w) => Math.max(MIN_PANEL_WIDTH, w - 24));
          }
        }}
        className="hidden md:block absolute left-0 top-0 h-full w-1.5 cursor-col-resize hover:bg-sky-400/50 focus-visible:bg-sky-500/60 focus-visible:outline-none"
      />

      <div className="flex items-start justify-between gap-2 border-b border-slate-200 pb-3 dark:border-slate-800">
        <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
          {citation.label}
        </h2>
        <Button
          variant="ghost"
          size="icon"
          aria-label="Close source panel"
          onClick={onClose}
          className="h-9 w-9 shrink-0"
        >
          <X className="h-4 w-4" />
        </Button>
      </div>

      <div className="mt-3 flex-1 space-y-3 overflow-y-auto">
        {loading && <p className="text-xs text-slate-500">Loading filing passage...</p>}
        {error && (
          <p role="alert" className="text-xs text-rose-700 dark:text-rose-300">
            {error}
          </p>
        )}
        {showMissingSpanNotice && (
          <div
            data-testid="missing-span-notice"
            className="flex items-start gap-2 rounded-md border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-600 dark:border-slate-700 dark:bg-slate-800/60 dark:text-slate-300"
          >
            <Info className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-500" aria-hidden="true" />
            <span>
              {quoteSpan
                ? `Cited span "${quoteSpan}" was not found verbatim in this passage; showing the full source excerpt.`
                : 'No quoted figure span was provided for this citation; showing the full source passage.'}
            </span>
          </div>
        )}
        {!loading && !error && passageMatch?.kind === 'table' && (
          <SourceTableView
            table={passageMatch.table}
            matches={passageMatch.matches}
            highlightRef={highlightRef}
          />
        )}
        {!loading && !error && passageMatch?.kind === 'pre' && (
          <pre className="overflow-x-auto whitespace-pre-wrap rounded border border-slate-200 bg-slate-50 p-3 font-mono text-xs dark:border-slate-700 dark:bg-slate-800/60">
            {renderHighlightedText(passageMatch.text, passageMatch.slices, highlightRef)}
          </pre>
        )}
        {!loading && !error && passageMatch?.kind === 'text' && (
          <p className="whitespace-pre-wrap text-sm leading-relaxed text-slate-800 dark:text-slate-200">
            {renderHighlightedText(passageMatch.text, passageMatch.slices, highlightRef)}
          </p>
        )}
      </div>

      {sourceUrl && (
        <div className="mt-4 border-t border-slate-200 pt-3 dark:border-slate-800">
          <a
            href={sourceUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1.5 text-xs font-medium text-sky-700 hover:underline dark:text-sky-400"
          >
            <span>Open original SEC filing</span>
            <ExternalLink className="h-3.5 w-3.5" />
          </a>
        </div>
      )}
    </aside>
  );
}
