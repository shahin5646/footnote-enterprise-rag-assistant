import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { ErrorNotice } from '@/components/chat/ErrorNotice';
import { IdkNotice } from '@/components/chat/IdkNotice';
import { MessageList } from '@/components/chat/MessageList';
import { RefusalNotice } from '@/components/chat/RefusalNotice';
import { GOLDEN_DEV_EXAMPLES } from '@/lib/emptyExamples.generated';

describe('RefusalNotice (Checklist UI Rule 3 + UI Pass 2/3 out-of-scope card)', () => {
  it('renders general out-of-scope card with calm editorial heading and 3 golden_v1 example pills while keeping advice distinct', () => {
    const oosMsg =
      'I answer questions about the SEC 10-K and 10-Q filings in Footnote. Ask me about a covered company, a fiscal year, or a figure in its filings.';
    const adviceMsg =
      "I can't recommend buying, selling or holding a security. I can show what the filings disclose about the company, with sources.";

    const onSelectExample = vi.fn();
    const oos = render(
      <RefusalNotice
        message={oosMsg}
        kind="out_of_scope"
        reason="not_about_filings"
        onSelectExample={onSelectExample}
      />,
    );
    const oosBox = oos.getByTestId('refusal-notice');
    expect(oosBox).toHaveAttribute('data-refusal-variant', 'out_of_scope');
    expect(oosBox).toHaveTextContent("That's outside what Footnote covers.");
    expect(oosBox).toHaveTextContent(oosMsg);
    for (const ex of GOLDEN_DEV_EXAMPLES.slice(0, 3)) {
      expect(oos.getByRole('button', { name: ex.question })).toBeInTheDocument();
    }
    fireEvent.click(oos.getByRole('button', { name: GOLDEN_DEV_EXAMPLES[0].question }));
    expect(onSelectExample).toHaveBeenCalledWith(GOLDEN_DEV_EXAMPLES[0].question);

    // Advice refusal stays visually distinct
    const advice = render(
      <RefusalNotice message={adviceMsg} kind="out_of_scope" reason="advice" />,
    );
    const adviceBox = advice.container.querySelector('[data-testid="refusal-notice"]');
    expect(adviceBox).toHaveAttribute('data-refusal-variant', 'advice');
    expect(adviceBox).toHaveTextContent('Refused · Investment advice');
    expect(adviceBox?.innerHTML).not.toBe(oosBox.innerHTML);

    const idk = render(<IdkNotice message="I couldn't find that in the filings I can access." />);
    const err = render(<ErrorNotice message="Request failed" />);
    expect(advice.container.innerHTML).not.toBe(idk.container.innerHTML);
    expect(advice.container.innerHTML).not.toBe(err.container.innerHTML);

    // Refusal turn inside MessageList never renders StatusSteps ("Analyzing question")
    render(
      <MessageList
        turns={[
          {
            id: 't-refusal',
            question: 'hi',
            statusSteps: ['Analyzing question'],
            sentences: [],
            notices: [],
            refusal: { kind: 'out_of_scope', reason: 'not_about_filings', message: oosMsg },
            isStreaming: false,
          },
        ]}
        onSelectCitation={vi.fn()}
      />,
    );
    expect(screen.queryByText('Analyzing question')).not.toBeInTheDocument();
    expect(screen.queryByTestId('status-inline')).not.toBeInTheDocument();
  });
});
