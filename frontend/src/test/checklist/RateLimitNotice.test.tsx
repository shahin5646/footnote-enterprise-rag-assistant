import React, { useState } from 'react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, act } from '@testing-library/react';
import { Composer } from '@/components/chat/Composer';
import { RateLimitNotice } from '@/components/chat/RateLimitNotice';

function Harness(): React.ReactElement {
  const [locked, setLocked] = useState(true);
  return (
    <div>
      {locked && (
        <RateLimitNotice
          retryAfterSeconds={3}
          onCountdownEnd={() => setLocked(false)}
        />
      )}
      <Composer disabled={locked} onSubmit={vi.fn()} />
    </div>
  );
}

describe('RateLimitNotice (Checklist UI Rule 7)', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('shows Retry-After countdown, disables composer until zero, then re-enables', () => {
    render(<Harness />);
    const textarea = screen.getByLabelText('Ask a question');
    expect(textarea).toBeDisabled();
    expect(screen.getByTestId('rate-limit-notice')).toHaveTextContent('3s');

    act(() => {
      vi.advanceTimersByTime(3000);
    });

    expect(screen.queryByTestId('rate-limit-notice')).not.toBeInTheDocument();
    expect(textarea).not.toBeDisabled();
  });
});
