import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { NoticeBanner } from '@/components/chat/NoticeBanner';

describe('ModeBanner (Checklist UI Rule 6)', () => {
  it('shows persistent banners for degraded, safe_mode, fallback, and safe modes', () => {
    const { rerender } = render(
      <NoticeBanner
        notices={[
          {
            type: 'notice',
            kind: 'degraded',
            message: 'Re-ranking unavailable; using vector order.',
            missing: [],
          },
        ]}
      />,
    );
    expect(screen.getByText(/slower or limited/i)).toBeInTheDocument();

    rerender(
      <NoticeBanner
        notices={[
          {
            type: 'notice',
            kind: 'safe_mode',
            message: 'Semantic vector search unavailable.',
            missing: [],
          },
        ]}
      />,
    );
    expect(screen.getByText(/keyword results only/i)).toBeInTheDocument();

    rerender(<NoticeBanner notices={[]} doneMode="fallback" />);
    expect(screen.getByText(/Fallback mode active/i)).toBeInTheDocument();

    rerender(<NoticeBanner notices={[]} doneMode="safe" />);
    expect(screen.getByText(/keyword results only/i)).toBeInTheDocument();
  });
});
