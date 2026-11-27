import React from 'react';
import { Badge } from '@/components/ui/badge';
import type { AdminFeedbackItem } from '@/lib/api';

export interface FeedbackTableProps {
  items: AdminFeedbackItem[];
  selectedId: string | null;
  onSelect: (feedbackId: string) => void;
}

function formatDate(iso: string): string {
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) {
    return iso;
  }
  return dt.toLocaleDateString('en-US', {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
  });
}

export function FeedbackTable({
  items,
  selectedId,
  onSelect,
}: FeedbackTableProps): React.ReactElement {
  return (
    <div className="overflow-x-auto rounded-lg border border-slate-200 dark:border-slate-800">
      <table className="w-full border-collapse text-left text-sm">
        <thead className="bg-slate-50 text-xs font-medium uppercase tracking-wide text-slate-600 dark:bg-slate-900/70 dark:text-slate-400">
          <tr>
            <th className="px-3 py-2.5">Question &amp; note</th>
            <th className="px-3 py-2.5">Mode</th>
            <th className="px-3 py-2.5">Status</th>
            <th className="px-3 py-2.5">Submitted</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-200 dark:divide-slate-800">
          {items.map((item) => {
            const isSelected = item.feedback_id === selectedId;
            return (
              <tr
                key={item.feedback_id}
                className={
                  isSelected
                    ? 'bg-emerald-50/70 dark:bg-emerald-950/30'
                    : 'bg-white hover:bg-slate-50 dark:bg-slate-950/20 dark:hover:bg-slate-900/40'
                }
              >
                <td className="px-3 py-2.5 align-top">
                  <button
                    type="button"
                    onClick={() => onSelect(item.feedback_id)}
                    aria-pressed={isSelected}
                    className="w-full text-left focus-visible:outline-none focus-visible:underline"
                  >
                    <p className="font-medium text-slate-900 dark:text-slate-100">
                      {item.question}
                    </p>
                    <p className="mt-0.5 text-xs text-slate-600 dark:text-slate-400">
                      {item.note ? `Note: ${item.note}` : 'No analyst note'}
                    </p>
                  </button>
                </td>
                <td className="px-3 py-2.5 align-top text-xs text-slate-700 dark:text-slate-300">
                  {item.done_mode ?? 'unknown'}
                </td>
                <td className="px-3 py-2.5 align-top">
                  <Badge variant={item.promoted ? 'emerald' : 'amber'}>
                    {item.promoted ? 'Promoted' : 'Needs review'}
                  </Badge>
                </td>
                <td className="whitespace-nowrap px-3 py-2.5 align-top text-xs text-slate-600 dark:text-slate-400">
                  {formatDate(item.created_at)}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
