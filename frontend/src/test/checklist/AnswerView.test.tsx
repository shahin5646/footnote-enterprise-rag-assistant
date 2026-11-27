import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { AnswerView } from '@/components/chat/AnswerView';
import { Composer } from '@/components/chat/Composer';
import { FeedbackButtons } from '@/components/chat/FeedbackButtons';
import { MessageList } from '@/components/chat/MessageList';
import { StatusSteps } from '@/components/chat/StatusSteps';
import type { SentenceEvent } from '@/lib/sse';

describe('AnswerView, StatusSteps & UI Pass 2 items 3, 4, 6, 7, 10', () => {
  it('renders Figures checked against source + tooltip, Copy button, larger citation badge, and interpreted scope chips', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });

    const onSelect = vi.fn();
    const sentences: SentenceEvent[] = [
      {
        type: 'sentence',
        text: 'iPhone net sales were $209,586 million in fiscal 2025 [P1].',
        citations: [
          {
            chunk_id: 'c1',
            company: 'AAPL',
            form: '10-K',
            fiscal_year: 2025,
            printed_page: 23,
            source_url: 'https://www.sec.gov/example',
            label: 'Apple, 10-K, FY2025, p. 23',
            section: 'Item 7',
          },
        ],
      },
      {
        type: 'sentence',
        text: 'Mac margin changed (6)% year over year.',
        citations: [],
      },
    ];

    render(<AnswerView sentences={sentences} onSelectCitation={onSelect} />);
    const outcome = screen.getByTestId('answered-outcome');
    expect(outcome).toHaveTextContent('Figures checked against source');
    expect(outcome).not.toHaveTextContent('Verified answer');
    expect(outcome).toHaveTextContent(/\$209,586/);
    expect(outcome).toHaveTextContent(/\(6\)%/);
    expect(outcome.textContent).not.toContain('[P1]');

    // Tooltip shows what was checked and what was not
    const infoBtn = screen.getByRole('button', {
      name: /What figures checked against source means/i,
    });
    fireEvent.click(infoBtn);
    const tip = screen.getByTestId('figures-checked-tooltip');
    expect(tip).toHaveTextContent(/each figure appears in a cited passage/i);
    expect(tip).toHaveTextContent(/interpretation and completeness/i);

    // Copy button copies clean text
    fireEvent.click(screen.getByRole('button', { name: 'Copy answer' }));
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith(
        'iPhone net sales were $209,586 million in fiscal 2025. Mac margin changed (6)% year over year.',
      );
    });
    expect(screen.getByRole('button', { name: 'Copied answer' })).toBeInTheDocument();

    // Larger clickable & keyboard-focusable numbered badge (not [1] chip duplication)
    const badgeBtn = screen.getByRole('button', { name: /Jump to source 1/i });
    expect(badgeBtn).toHaveTextContent('1');
    expect(badgeBtn.className).toContain('h-6');
    fireEvent.click(badgeBtn);
    expect(onSelect).toHaveBeenCalledWith(sentences[0].citations[0]);

    // StatusSteps: before answer starts -> slow cancel; finished Searching row -> scope chips
    const onCancel = vi.fn();
    const { rerender } = render(
      <StatusSteps
        steps={['Analyzing question', 'Searching AAPL FY2025']}
        isStreaming={true}
        hasAnswerStarted={false}
        isSlow={true}
        onCancel={onCancel}
      />,
    );
    expect(screen.getByTestId('status-inline')).toHaveTextContent(/Taking longer than usual/i);
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(onCancel).toHaveBeenCalledTimes(1);

    rerender(
      <StatusSteps
        steps={['Analyzing question', 'Searching AAPL FY2025']}
        isStreaming={false}
        hasAnswerStarted={true}
        isSlow={false}
        resolvedScope={{ tickers: ['AAPL'], fiscal_years: [2025], forms: ['10-K'] }}
      />,
    );
    const collapsed = screen.getByTestId('status-collapsed');
    expect(collapsed).toHaveTextContent('Searching AAPL FY2025');
    const chips = screen.getByTestId('interpreted-scope-chips');
    expect(chips).toHaveTextContent('AAPL');
    expect(chips).toHaveTextContent('FY2025');
    expect(chips).toHaveTextContent('10-K');

    // Planner chips always appear in Searching row even when withheld with 0 emitted sentences
    rerender(
      <StatusSteps
        steps={['Analyzing question', 'Searching AAPL']}
        isStreaming={false}
        hasAnswerStarted={false}
        isSlow={false}
        resolvedScope={{ tickers: ['AAPL'], fiscal_years: [2021, 2025], forms: [] }}
      />,
    );
    const inlineChips = screen.getByTestId('interpreted-scope-chips');
    expect(inlineChips).toHaveTextContent('AAPL');
    expect(inlineChips).toHaveTextContent('FY2021');
    expect(inlineChips).toHaveTextContent('FY2025');
  });

  it('uses ~720px max left-aligned turn container, larger feedback buttons, and composer scope hint', () => {
    render(
      <>
        <MessageList
          turns={[
            {
              id: 't1',
              question: 'What were iPhone sales?',
              messageId: 'm1',
              statusSteps: ['Searching AAPL'],
              sentences: [{ type: 'sentence', text: 'Sales were $209,586 million.', citations: [] }],
              notices: [],
              done: { cached: false, mode: 'normal', trace_id: null },
              isStreaming: false,
            },
          ]}
          onSelectCitation={vi.fn()}
          onRateTurn={vi.fn()}
        />
        <FeedbackButtons onRate={vi.fn()} />
        <Composer onSubmit={vi.fn()} />
      </>,
    );

    const turnBox = screen.getByTestId('message-turn-container');
    expect(turnBox.className).toContain('max-w-[720px]');
    expect(turnBox.firstElementChild?.className).toContain('justify-start');

    const thumbs = screen.getAllByRole('button', { name: /Thumbs up/i })[0];
    expect(thumbs.className).toContain('h-10');
    expect(thumbs.className).toContain('w-10');

    expect(screen.getByTestId('composer-scope-hint')).toHaveTextContent(
      /Scope:.*AAPL.*NVDA.*FY21-FY25.*SEC 10-K \/ 10-Q/i,
    );
  });

  it('keeps citation badges wrapped with the final word and separates computed blocks with proper minus sign', () => {
    const onSelect = vi.fn();
    const cit = {
      chunk_id: 'c-services',
      company: 'AAPL',
      form: '10-K',
      fiscal_year: 2025,
      printed_page: 28,
      source_url: 'https://www.sec.gov/example',
      label: 'Apple, 10-K, FY2025, p. 28',
      section: 'Item 7',
    };
    const sentences: SentenceEvent[] = [
      {
        type: 'sentence',
        text: 'Services revenue rose by $17,613 million (computed: (209,586 - 191,973) / 191,973 = 9.2%) [P1].',
        citations: [cit],
      },
      {
        type: 'sentence',
        text: 'Operating delta was flat-ish (computed: 100 - 40 = 60) and net delta (-50) (computed: (-50 - -20) = -30).',
        citations: [],
      },
    ];

    render(<AnswerView sentences={sentences} onSelectCitation={onSelect} />);

    // Badge shares a whitespace-nowrap wrapper with the trailing word/punctuation
    const badgeBtn = screen.getByRole('button', { name: /Jump to source 1/i });
    const nowrapWrapper = badgeBtn.closest('span.whitespace-nowrap');
    expect(nowrapWrapper).not.toBeNull();
    expect(nowrapWrapper?.textContent).toContain('million.');
    expect(nowrapWrapper?.textContent).not.toContain('Services revenue');

    // Prose sentence does not contain inline "(computed: ...)" text
    const paragraph = nowrapWrapper?.closest('p');
    expect(paragraph).toHaveTextContent('Services revenue rose by $17,613 million.');
    expect(paragraph?.textContent).not.toContain('computed:');

    // Computed blocks render separately with unicode minus (−) and intact unary negatives
    const blocks = screen.getAllByTestId('computed-block');
    expect(blocks).toHaveLength(3);
    expect(blocks[0]).toHaveTextContent('Computed: (209,586 \u2212 191,973) / 191,973 = 9.2%');
    expect(blocks[1]).toHaveTextContent('Computed: 100 \u2212 40 = 60');
    expect(blocks[2]).toHaveTextContent('Computed: (-50 \u2212 -20) = -30');

    fireEvent.click(badgeBtn);
    expect(onSelect).toHaveBeenCalledWith(cit);
  });
});
