import { describe, it, expect } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { NoticeBanner } from '@/components/chat/NoticeBanner';

describe('NoticeBanner (Checklist UI Rule 8 + plain-language details)', () => {
  it('shows Incomplete, withheld reason, and plain-language Details with verified figures and no gate names', () => {
    const { rerender } = render(
      <NoticeBanner
        notices={[
          {
            type: 'notice',
            kind: 'withheld',
            message: 'The rest of this answer could not be verified and was withheld.',
            missing: [],
            withheld_count: 1,
            reason: 'ungrounded number',
            gate: 'stream_validator',
            verified_figures: [
              '$68,425 million (Apple, 10-K, FY2021, p. 29)',
              '$109,158 million (Apple, 10-K, FY2025, p. 29)',
            ],
          },
        ]}
      />,
    );
    expect(screen.getByText('Incomplete')).toBeInTheDocument();
    expect(screen.getByText('1 sentence(s) withheld: ungrounded number')).toBeInTheDocument();
    expect(
      screen.getByText(/could not be verified and was withheld/i),
    ).toBeInTheDocument();

    expect(screen.queryByTestId('withheld-detail')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Details/i }));
    const detail = screen.getByTestId('withheld-detail');
    expect(detail).toHaveTextContent(/could not be matched directly to a cited filing passage/i);
    expect(detail).toHaveTextContent('Verified cited figures:');
    expect(detail).toHaveTextContent('$68,425 million (Apple, 10-K, FY2021, p. 29)');
    expect(detail).toHaveTextContent('$109,158 million (Apple, 10-K, FY2025, p. 29)');
    expect(detail).not.toHaveTextContent(/gate:/i);
    expect(detail).not.toHaveTextContent(/stream_validator|claim_verifier/i);

    rerender(
      <NoticeBanner
        notices={[
          {
            type: 'notice',
            kind: 'missing_evidence',
            message: 'Missing evidence for GOOGL FY2024.',
            missing: ['GOOGL FY2024'],
          },
        ]}
      />,
    );
    expect(screen.getByText('Incomplete')).toBeInTheDocument();
    expect(screen.getByText(/Missing: GOOGL FY2024/)).toBeInTheDocument();
  });
});
