import React, { useState } from 'react';
import { PromoteButton } from '@/components/admin/PromoteButton';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import type { AdminFeedbackItem, PromoteFeedbackResponse } from '@/lib/api';

export interface AnswerDetailProps {
  item: AdminFeedbackItem;
  promotionPreview: PromoteFeedbackResponse | null;
  promoting: boolean;
  promoteError: string | null;
  onPromote: (feedbackId: string) => void;
}

function buildYamlSnippet(preview: PromoteFeedbackResponse): string {
  const { candidate } = preview;
  const companies = candidate.required_companies.length
    ? `[${candidate.required_companies.join(', ')}]`
    : '[]';
  const years = candidate.target_fiscal_years.length
    ? `[${candidate.target_fiscal_years.join(', ')}]`
    : '[]';
  const quotedQuestion = candidate.question.replace(/"/g, '\\"');
  return [
    `- id: ${candidate.candidate_id}`,
    `  question: "${quotedQuestion}"`,
    '  category: regression_candidate',
    `  required_companies: ${companies}`,
    `  target_fiscal_years: ${years}`,
    `  source_feedback_id: ${preview.feedback_id}`,
    `  audit_log_id: ${preview.audit_log_id}`,
  ].join('\n');
}

export function AnswerDetail({
  item,
  promotionPreview,
  promoting,
  promoteError,
  onPromote,
}: AnswerDetailProps): React.ReactElement {
  const [copiedYaml, setCopiedYaml] = useState(false);

  const handleCopyYaml = async (): Promise<void> => {
    if (!promotionPreview) return;
    try {
      await navigator.clipboard.writeText(buildYamlSnippet(promotionPreview));
      setCopiedYaml(true);
      globalThis.setTimeout(() => setCopiedYaml(false), 1500);
    } catch {
      // Clipboard unavailable outside secure/browser contexts
    }
  };

  return (
    <section
      aria-label="Feedback answer detail"
      className="space-y-4 rounded-lg border border-slate-200 bg-slate-50/70 p-4 dark:border-slate-800 dark:bg-slate-900/50"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-xs font-medium uppercase tracking-wide text-slate-500 dark:text-slate-400">
            Selected thumbs-down answer
          </p>
          <h3 className="mt-1 text-base font-semibold text-slate-900 dark:text-slate-100">
            {item.question}
          </h3>
        </div>
        <PromoteButton
          promoted={item.promoted}
          promoting={promoting}
          onPromote={() => onPromote(item.feedback_id)}
        />
      </div>

      <div className="flex flex-wrap items-center gap-2 text-xs">
        <Badge variant="rose">Rating: {item.rating}</Badge>
        <Badge variant="neutral">Mode: {item.done_mode ?? 'unknown'}</Badge>
        {item.trace_id && <Badge variant="sky">Trace: {item.trace_id}</Badge>}
        {item.promoted && <Badge variant="emerald">Golden candidate</Badge>}
      </div>

      {promoteError && (
        <p role="alert" className="text-xs font-medium text-rose-700 dark:text-rose-300">
          {promoteError}
        </p>
      )}

      <div>
        <h4 className="text-xs font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">
          Analyst note
        </h4>
        <p className="mt-1 text-sm text-slate-800 dark:text-slate-200">
          {item.note ?? 'No analyst note submitted.'}
        </p>
      </div>

      <div>
        <h4 className="text-xs font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">
          Assistant answer
        </h4>
        <div className="mt-1 whitespace-pre-wrap rounded-md border border-slate-200 bg-white p-3 text-sm text-slate-900 dark:border-slate-800 dark:bg-slate-950/60 dark:text-slate-100">
          {item.answer}
        </div>
      </div>

      <div>
        <h4 className="text-xs font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">
          Citations ({item.citations.length})
        </h4>
        {item.citations.length === 0 ? (
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            No passage citations recorded on this answer.
          </p>
        ) : (
          <ul className="mt-1 space-y-1 text-xs text-slate-700 dark:text-slate-300">
            {item.citations.map((cit) => (
              <li
                key={cit.chunk_id}
                className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-200 bg-white px-2.5 py-1.5 dark:border-slate-800 dark:bg-slate-950/40"
              >
                <span className="font-medium">{cit.label}</span>
                <span className="font-mono text-[11px] text-slate-500 dark:text-slate-400">
                  {cit.chunk_id}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>

      {promotionPreview && (
        <div
          data-testid="golden-candidate-preview"
          className="space-y-2 rounded-md border border-emerald-300 bg-emerald-50/70 p-3 dark:border-emerald-800 dark:bg-emerald-950/40"
        >
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-semibold text-emerald-900 dark:text-emerald-200">
              Golden candidate YAML ({promotionPreview.candidate.candidate_id})
            </span>
            <Button
              size="sm"
              variant="outline"
              onClick={() => void handleCopyYaml()}
              aria-label={copiedYaml ? 'Copied golden YAML' : 'Copy golden YAML'}
            >
              {copiedYaml ? 'Copied' : 'Copy YAML'}
            </Button>
          </div>
          <pre className="overflow-x-auto text-xs text-slate-800 dark:text-slate-200">
            {buildYamlSnippet(promotionPreview)}
          </pre>
        </div>
      )}
    </section>
  );
}
