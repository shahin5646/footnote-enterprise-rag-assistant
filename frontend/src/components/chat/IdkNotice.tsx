import React from 'react';
import { FileQuestion } from 'lucide-react';

export interface IdkNoticeProps {
  message: string;
  suggestion?: string | null;
}

export function IdkNotice({
  message,
  suggestion = null,
}: IdkNoticeProps): React.ReactElement {
  return (
    <div
      role="status"
      data-testid="idk-notice"
      className="flex items-start gap-2.5 rounded-lg border border-slate-200 bg-slate-50 px-3.5 py-2.5 text-sm text-slate-800 dark:border-slate-700 dark:bg-slate-800/70 dark:text-slate-200"
    >
      <FileQuestion className="mt-0.5 h-4 w-4 shrink-0 text-slate-500 dark:text-slate-400" />
      <div className="space-y-1">
        <p>{message}</p>
        {suggestion && (
          <p className="text-xs text-slate-500 dark:text-slate-400">{suggestion}</p>
        )}
      </div>
    </div>
  );
}
