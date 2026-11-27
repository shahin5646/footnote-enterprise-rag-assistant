import React from 'react';
import { FileText } from 'lucide-react';
import type { CitationPayload } from '@/lib/sse';

export interface CitationChipProps {
  citation: CitationPayload;
  index: number;
  onSelect: (citation: CitationPayload) => void;
}

function formatFullCitationText(citation: CitationPayload): string {
  const baseLabel = citation.label.trim();
  const hasAllCore =
    baseLabel.includes(citation.form) &&
    baseLabel.includes(String(citation.fiscal_year)) &&
    baseLabel.includes(String(citation.printed_page));
  const core = hasAllCore
    ? baseLabel
    : `${citation.company}, ${citation.form}, FY${citation.fiscal_year}, p. ${citation.printed_page}`;
  const sec = (citation.section ?? '').trim();
  if (sec && !core.includes(sec)) {
    return `${core}, ${sec}`;
  }
  return core;
}

export function CitationChip({
  citation,
  index,
  onSelect,
}: CitationChipProps): React.ReactElement {
  const fullText = formatFullCitationText(citation);
  return (
    <button
      type="button"
      onClick={() => onSelect(citation)}
      className="inline-flex max-w-full flex-wrap items-center gap-1.5 rounded-md border border-slate-300 bg-slate-100 px-2.5 py-1.5 text-left text-xs font-medium text-slate-800 whitespace-normal hover:bg-slate-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-slate-500 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100 dark:hover:bg-slate-700"
      aria-label={`Open source ${index}: ${fullText}`}
    >
      <FileText className="h-3.5 w-3.5 shrink-0 text-slate-500 dark:text-slate-400" />
      <span className="whitespace-normal break-words">{fullText}</span>
    </button>
  );
}
