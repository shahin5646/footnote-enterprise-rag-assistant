import React from 'react';
import { AlertCircle } from 'lucide-react';
import { resolveBlockMessage } from '@/lib/blockMessages';

export interface ErrorNoticeProps {
  code?: string;
  message: string;
}

export function ErrorNotice({
  code = '',
  message,
}: ErrorNoticeProps): React.ReactElement {
  const safeText = code ? resolveBlockMessage(code, message) : message;
  return (
    <div
      role="alert"
      data-testid="error-notice"
      className="flex items-start gap-2.5 rounded-lg border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-sm text-rose-900 dark:border-rose-800 dark:bg-rose-950/50 dark:text-rose-200"
    >
      <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600 dark:text-rose-400" />
      <p>{safeText}</p>
    </div>
  );
}
