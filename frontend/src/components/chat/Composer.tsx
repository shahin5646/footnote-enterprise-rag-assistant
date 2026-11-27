import React, { useState } from 'react';
import { ArrowUp, Square } from 'lucide-react';
import { Button } from '@/components/ui/button';
import {
  COVERED_FORMS,
  COVERED_FY_SPAN,
  COVERED_TICKERS,
} from '@/lib/emptyExamples.generated';

export interface ComposerProps {
  disabled?: boolean;
  isStreaming?: boolean;
  placeholder?: string;
  onSubmit: (question: string) => void;
  onCancel?: () => void;
}

export function Composer({
  disabled = false,
  isStreaming = false,
  placeholder = 'Ask about a company or a figure',
  onSubmit,
  onCancel,
}: ComposerProps): React.ReactElement {
  const [text, setText] = useState('');

  const handleFormSubmit = (event: React.FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    const trimmed = text.trim();
    if (!trimmed || disabled || isStreaming) return;
    setText('');
    onSubmit(trimmed);
  };

  return (
    <div className="space-y-1.5">
      <form
        onSubmit={handleFormSubmit}
        className="flex items-end gap-2 rounded-2xl border border-[#dce0dd] bg-white px-3.5 py-2 shadow-sm dark:border-[#2b3531] dark:bg-[#18201d]"
      >
        <textarea
          rows={1}
          value={text}
          disabled={disabled}
          placeholder={placeholder}
          aria-label="Ask a question"
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              const trimmed = text.trim();
              if (trimmed && !disabled && !isStreaming) {
                setText('');
                onSubmit(trimmed);
              }
            }
          }}
          className="min-h-[38px] max-h-36 flex-1 resize-none bg-transparent py-1.5 text-sm text-[#161b18] placeholder:text-[#727c77] focus:outline-none disabled:opacity-50 dark:text-[#e8ecea] dark:placeholder:text-[#7f8c86]"
        />
        {isStreaming && onCancel ? (
          <Button
            variant="outline"
            size="icon"
            aria-label="Stop response"
            onClick={onCancel}
            className="h-9 w-9 shrink-0 rounded-full border-[#dce0dd] dark:border-[#2b3531]"
          >
            <Square className="h-3.5 w-3.5" />
          </Button>
        ) : (
          <Button
            type="submit"
            size="icon"
            disabled={disabled || !text.trim()}
            aria-label="Send question"
            className="h-9 w-9 shrink-0 rounded-full bg-[#161b18] text-white hover:bg-[#26302a] disabled:bg-[#cfd5d2] disabled:text-white dark:bg-[#e8ecea] dark:text-[#0e1311] dark:disabled:bg-[#2b3531] dark:disabled:text-[#6d7973]"
          >
            <ArrowUp className="h-4 w-4" />
          </Button>
        )}
      </form>
      <p
        data-testid="composer-scope-hint"
        className="text-center text-[11px] text-[#5b6560] dark:text-[#94a09a]"
      >
        Enter sends, Shift+Enter adds a line. Answers cite filing pages. Scope: {COVERED_TICKERS.join(', ')} · {COVERED_FY_SPAN} · SEC {COVERED_FORMS}.
      </p>
    </div>
  );
}
