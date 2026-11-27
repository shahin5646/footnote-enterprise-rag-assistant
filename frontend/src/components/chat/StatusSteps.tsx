import React, { useState } from 'react';
import { CheckCircle2, ChevronDown, ChevronRight, Loader2 } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { extractScopeFromStatusAndCitations } from '@/lib/scopeUtils';
import type { CitationPayload, ResolvedPlanScope } from '@/lib/sse';

export interface StatusStepsProps {
  steps: string[];
  isStreaming: boolean;
  hasAnswerStarted?: boolean;
  isSlow?: boolean;
  resolvedScope?: ResolvedPlanScope;
  citations?: readonly CitationPayload[];
  onCancel?: () => void;
}

function ScopeChips({
  steps,
  resolvedScope,
  citations,
}: {
  steps: string[];
  resolvedScope?: ResolvedPlanScope;
  citations?: readonly CitationPayload[];
}): React.ReactElement | null {
  const scope = resolvedScope
    ? extractScopeFromStatusAndCitations([], resolvedScope, [])
    : extractScopeFromStatusAndCitations(steps, undefined, citations);
  const items: string[] = [
    ...scope.tickers,
    ...scope.fiscal_years.map((y) => `FY${y}`),
    ...scope.forms,
  ];
  if (items.length === 0) return null;

  return (
    <span
      data-testid="interpreted-scope-chips"
      className="inline-flex flex-wrap items-center gap-1"
    >
      {items.map((label) => (
        <span
          key={label}
          className="rounded border border-slate-300 bg-white px-1.5 py-0.5 font-mono text-[10px] font-medium text-slate-700 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
        >
          {label}
        </span>
      ))}
    </span>
  );
}

export function StatusSteps({
  steps,
  isStreaming,
  hasAnswerStarted = false,
  isSlow = false,
  resolvedScope,
  citations,
  onCancel,
}: StatusStepsProps): React.ReactElement | null {
  const [expanded, setExpanded] = useState(false);

  if (steps.length === 0 && !isStreaming && !isSlow) return null;

  const isSearchingStep = (text: string): boolean => /^searching\b/i.test(text.trim());

  if (hasAnswerStarted && !isSlow && steps.length > 0) {
    const latest = steps[steps.length - 1];
    return (
      <div aria-live="polite" data-testid="status-collapsed" className="text-xs text-slate-500 dark:text-slate-400">
        <button
          type="button"
          onClick={() => setExpanded((prev) => !prev)}
          aria-expanded={expanded}
          className="inline-flex flex-wrap items-center gap-1.5 rounded-full border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-slate-500 dark:border-slate-800 dark:bg-slate-900 dark:text-slate-300 dark:hover:bg-slate-800"
        >
          <CheckCircle2 className="h-3 w-3 text-emerald-600 dark:text-emerald-400" aria-hidden="true" />
          <span>{latest}</span>
          {isSearchingStep(latest) && (
            <ScopeChips steps={steps} resolvedScope={resolvedScope} citations={citations} />
          )}
          {expanded ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
        </button>
        {expanded && (
          <ul className="mt-1.5 space-y-1 pl-3 text-[11px]">
            {steps.map((step, idx) => (
              <li key={`${idx}-${step}`} className="flex flex-wrap items-center gap-1.5">
                <CheckCircle2 className="h-3 w-3 text-emerald-600 dark:text-emerald-400" />
                <span>{step}</span>
                {isSearchingStep(step) && (
                  <ScopeChips steps={steps} resolvedScope={resolvedScope} citations={citations} />
                )}
              </li>
            ))}
          </ul>
        )}
      </div>
    );
  }

  const latestStep = steps[steps.length - 1] ?? 'Working...';
  return (
    <div
      aria-live="polite"
      data-testid="status-inline"
      className="inline-flex flex-wrap items-center gap-2 rounded-full border border-slate-200 bg-slate-50 px-3 py-1 text-xs text-slate-600 dark:border-slate-800 dark:bg-slate-900/60 dark:text-slate-300"
    >
      {isStreaming ? (
        <Loader2 className="h-3.5 w-3.5 animate-spin text-slate-500" aria-hidden="true" />
      ) : (
        <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400" aria-hidden="true" />
      )}
      <span>{latestStep}</span>
      {isSearchingStep(latestStep) && (
        <ScopeChips steps={steps} resolvedScope={resolvedScope} citations={citations} />
      )}
      {isSlow && isStreaming && (
        <div className="flex items-center gap-2 border-l border-slate-300 pl-2 text-amber-800 dark:border-slate-700 dark:text-amber-300">
          <span>Taking longer than usual while verifying figures and citations...</span>
          {onCancel && (
            <Button size="sm" variant="outline" onClick={onCancel}>
              Cancel
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
