import React, { useEffect, useState } from 'react';
import { Clock } from 'lucide-react';

export interface RateLimitNoticeProps {
  retryAfterSeconds: number;
  message?: string;
  onCountdownEnd?: () => void;
}

export function RateLimitNotice({
  retryAfterSeconds,
  message,
  onCountdownEnd,
}: RateLimitNoticeProps): React.ReactElement | null {
  const [remaining, setRemaining] = useState<number>(Math.max(0, retryAfterSeconds));

  useEffect(() => {
    setRemaining(Math.max(0, retryAfterSeconds));
  }, [retryAfterSeconds]);

  useEffect(() => {
    if (remaining <= 0) {
      onCountdownEnd?.();
      return;
    }
    const id = globalThis.setInterval(() => {
      setRemaining((prev) => {
        if (prev <= 1) {
          globalThis.clearInterval(id);
          return 0;
        }
        return prev - 1;
      });
    }, 1000);
    return () => globalThis.clearInterval(id);
  }, [remaining, onCountdownEnd]);

  if (remaining <= 0) return null;

  return (
    <div
      role="alert"
      data-testid="rate-limit-notice"
      className="flex items-center gap-2 rounded-lg border border-amber-300 bg-amber-50 px-3.5 py-2.5 text-sm text-amber-950 dark:border-amber-800 dark:bg-amber-950/50 dark:text-amber-200"
    >
      <Clock className="h-4 w-4 shrink-0" />
      <span>
        {message ?? `You've reached the request limit. Try again in ${remaining} seconds.`}
        {' '}
        ({remaining}s)
      </span>
    </div>
  );
}
