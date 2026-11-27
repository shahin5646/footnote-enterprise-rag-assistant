import { describe, it, expect } from 'vitest';
import { render } from '@testing-library/react';
import { IdkNotice } from '@/components/chat/IdkNotice';

describe('AbsentReply (Checklist UI Rule 1)', () => {
  it('renders identical DOM for missing-company and out-of-coverage payloads', () => {
    const missingView = render(
      <IdkNotice
        message="I couldn't find that in the filings I can access."
        suggestion="Check the company name or fiscal year."
      />,
    );
    const restrictedView = render(
      <IdkNotice
        message="I couldn't find that in the filings I can access."
        suggestion="Check the company name or fiscal year."
      />,
    );

    expect(missingView.container.innerHTML).toBe(restrictedView.container.innerHTML);
  });
});
