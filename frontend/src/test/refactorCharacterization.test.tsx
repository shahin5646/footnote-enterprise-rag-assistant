import React, { Profiler, useState } from 'react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react';
import { Composer } from '@/components/chat/Composer';
import { RateLimitNotice } from '@/components/chat/RateLimitNotice';
import { SourcePanel } from '@/components/citations/SourcePanel';
import { AnswerView } from '@/components/chat/AnswerView';
import { MessageList, type ChatTurn } from '@/components/chat/MessageList';
import type { SourceChunkDetail } from '@/lib/api';
import type { CitationPayload, SentenceEvent } from '@/lib/sse';

function CountdownHarness(): React.ReactElement {
  const [locked, setLocked] = useState(true);
  const [ticks, setTicks] = useState(0);
  return (
    <div>
      {locked && (
        <RateLimitNotice
          retryAfterSeconds={3}
          onCountdownEnd={() => setLocked(false)}
        />
      )}
      <button type="button" onClick={() => setTicks((n) => n + 1)}>
        Bump {ticks}
      </button>
      <Composer disabled={locked} onSubmit={vi.fn()} />
    </div>
  );
}

describe('Phase 2 Frontend Characterization', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('pins RateLimitNotice exact 1s tick sequence before expiring', () => {
    render(<CountdownHarness />);
    const timeline: Array<[number, string | null, boolean]> = [];
    const snap = (ms: number) => {
      const notice = screen.queryByTestId('rate-limit-notice');
      const textarea = screen.getByLabelText('Ask a question') as HTMLTextAreaElement;
      timeline.push([ms, notice ? notice.textContent : null, textarea.disabled]);
    };

    snap(0);
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    snap(1000);
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    snap(2000);
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    snap(3000);

    expect(timeline[0][1]).toContain('(3s)');
    expect(timeline[0][2]).toBe(true);
    expect(timeline[1][1]).toContain('(2s)');
    expect(timeline[1][2]).toBe(true);
    expect(timeline[2][1]).toContain('(1s)');
    expect(timeline[2][2]).toBe(true);
    expect(timeline[3]).toEqual([3000, null, false]);
  });

  it('pins RateLimitNotice timer reset on mid-countdown parent rerender with inline callback', () => {
    render(<CountdownHarness />);
    act(() => {
      vi.advanceTimersByTime(400);
    });
    // Inline onCountdownEnd in parent changes identity on rerender, restarting 1s interval.
    fireEvent.click(screen.getByRole('button', { name: /Bump/i }));
    act(() => {
      vi.advanceTimersByTime(600);
    });
    expect(screen.getByTestId('rate-limit-notice').textContent).toContain('(3s)');
    act(() => {
      vi.advanceTimersByTime(400);
    });
    expect(screen.getByTestId('rate-limit-notice').textContent).toContain('(2s)');
  });

  it('preserves SourcePanel table highlight DOM across panel resize events', () => {
    Element.prototype.scrollIntoView = vi.fn();
    const cit: CitationPayload = {
      chunk_id: 'syn-c1',
      company: 'SYNTH',
      form: '10-K',
      fiscal_year: 2025,
      printed_page: 12,
      source_url: 'https://www.sec.gov/synth.htm',
      label: 'Synth Corp, 10-K, FY2025, p. 12',
      quote_span: '$150',
    };
    const detail: SourceChunkDetail = {
      chunk_id: 'syn-c1',
      company: 'SYNTH',
      form: '10-K',
      fiscal_year: 2025,
      printed_page: 12,
      section: 'Item 7',
      kind: 'table',
      header: 'Synth | 10-K | FY2025',
      text: '| Metric | FY2025 |\n|---|---|\n| Alpha | $150 |\n| Beta | $200 |',
      source_url: 'https://www.sec.gov/synth.htm',
    };

    render(<SourcePanel citation={cit} detail={detail} onClose={vi.fn()} />);
    expect(screen.getByTestId('cited-cell-highlight')).toHaveTextContent('$150');

    const aside = screen.getByTestId('source-panel');
    const sep = screen.getByRole('separator', { name: /Resize source panel/i });
    const expectedClampedWidth = Math.min(780, Math.max(360, window.innerWidth - 400));
    fireEvent.mouseDown(sep);
    fireEvent.mouseMove(window, { clientX: 400 });
    expect(aside.style.getPropertyValue('--source-panel-width')).toBe(`${expectedClampedWidth}px`);
    fireEvent.mouseMove(window, { clientX: 350 });
    fireEvent.mouseUp(window);

    expect(screen.getByTestId('cited-cell-highlight')).toHaveTextContent('$150');
    expect(screen.getByTestId('cited-row-highlight')).toHaveTextContent('Alpha');
    expect(screen.getAllByRole('row')).toHaveLength(4);
  });

  it('pins AnswerView global citation ordering and clean copy text', async () => {
    vi.useRealTimers();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });

    const c1: CitationPayload = {
      chunk_id: 's-c1',
      company: 'SYNTH',
      form: '10-K',
      fiscal_year: 2025,
      printed_page: 10,
      source_url: 'https://www.sec.gov/s1',
      label: 'Synth, 10-K, FY2025, p. 10',
    };
    const c2: CitationPayload = {
      chunk_id: 's-c2',
      company: 'SYNTH',
      form: '10-K',
      fiscal_year: 2025,
      printed_page: 14,
      source_url: 'https://www.sec.gov/s2',
      label: 'Synth, 10-K, FY2025, p. 14',
    };
    const sentences: SentenceEvent[] = [
      { type: 'sentence', text: 'First metric was $100 [P1].', citations: [c1] },
      { type: 'sentence', text: 'Second metric was $200 [P1][P2].', citations: [c1, c2] },
    ];

    render(<AnswerView sentences={sentences} onSelectCitation={vi.fn()} />);
    expect(screen.getAllByRole('button', { name: /Jump to source 1/i })).toHaveLength(2);
    expect(screen.getAllByRole('button', { name: /Jump to source 2/i })).toHaveLength(1);

    fireEvent.click(screen.getByRole('button', { name: 'Copy answer' }));
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith('First metric was $100. Second metric was $200.');
    });
  });

  it('pins incremental SSE stream DOM output and records Profiler renders across MessageList + AnswerView', () => {
    vi.useRealTimers();
    const c1: CitationPayload = {
      chunk_id: 'prof-c1',
      company: 'SYNTH',
      form: '10-K',
      fiscal_year: 2025,
      printed_page: 12,
      source_url: 'https://www.sec.gov/prof1',
      label: 'Synth, 10-K, FY2025, p. 12',
    };
    const completedTurn: ChatTurn = {
      id: 'done-1',
      question: 'Prior question?',
      statusSteps: ['Searching SYNTH'],
      sentences: [{ type: 'sentence', text: 'Prior revenue was $90 [P1].', citations: [c1] }],
      notices: [],
      done: { cached: false, mode: 'normal', trace_id: null },
      isStreaming: false,
    };
    const renderPhases: string[] = [];

    const onSelectCitation = vi.fn();
    const { rerender } = render(
      <Profiler id="message-list" onRender={(_id, phase) => renderPhases.push(phase)}>
        <MessageList
          turns={[completedTurn, { id: 'stream-2', question: 'Growth?', statusSteps: ['Searching SYNTH'], sentences: [], notices: [], isStreaming: true }]}
          onSelectCitation={onSelectCitation}
        />
      </Profiler>,
    );

    const streamSentences: SentenceEvent[] = [
      { type: 'sentence', text: 'Revenue grew $50 (computed: $150 − $100 = $50) [P1].', citations: [c1] },
      { type: 'sentence', text: 'Margin reached 25% [P1].', citations: [c1] },
    ];
    rerender(
      <Profiler id="message-list" onRender={(_id, phase) => renderPhases.push(phase)}>
        <MessageList
          turns={[completedTurn, { id: 'stream-2', question: 'Growth?', statusSteps: ['Searching SYNTH'], sentences: [streamSentences[0]], notices: [], isStreaming: true }]}
          onSelectCitation={onSelectCitation}
        />
      </Profiler>,
    );
    rerender(
      <Profiler id="message-list" onRender={(_id, phase) => renderPhases.push(phase)}>
        <MessageList
          turns={[
            completedTurn,
            {
              id: 'stream-2',
              question: 'Growth?',
              statusSteps: ['Searching SYNTH'],
              sentences: streamSentences,
              notices: [],
              done: { cached: false, mode: 'normal', trace_id: null },
              isStreaming: false,
            },
          ]}
          onSelectCitation={onSelectCitation}
        />
      </Profiler>,
    );

    expect(renderPhases[0]).toBe('mount');
    expect(renderPhases.length).toBeGreaterThanOrEqual(3);
    const outcomes = screen.getAllByTestId('answered-outcome');
    expect(outcomes).toHaveLength(2);
    expect(outcomes[0]).toHaveTextContent(/Prior revenue was \$90\./);
    expect(outcomes[1]).toHaveTextContent(/Margin reached 25%\./);
    expect(screen.getByTestId('computed-block')).toHaveTextContent('Computed: $150 − $100 = $50');
    expect(screen.getAllByRole('button', { name: /Jump to source 1: Synth, 10-K, FY2025, p. 12/i })).toHaveLength(3);
  });

  it('pins SourcePanel resize separator widths and close callback across closed-to-open transitions', () => {
    vi.useRealTimers();
    Element.prototype.scrollIntoView = vi.fn();
    const onClose = vi.fn();
    const cit: CitationPayload = {
      chunk_id: 'sp-c1',
      company: 'SYNTH',
      form: '10-K',
      fiscal_year: 2025,
      printed_page: 5,
      source_url: 'https://www.sec.gov/sp',
      label: 'Synth, 10-K, FY2025, p. 5',
      quote_span: '$420',
    };
    const detail: SourceChunkDetail = {
      chunk_id: 'sp-c1',
      company: 'SYNTH',
      form: '10-K',
      fiscal_year: 2025,
      printed_page: 5,
      section: 'Item 7',
      kind: 'text',
      header: 'Synth | FY2025',
      text: 'Operating income reached $420 million.',
      source_url: 'https://www.sec.gov/sp',
    };

    const { rerender } = render(<SourcePanel citation={null} detail={null} onClose={onClose} />);
    expect(screen.queryByTestId('source-panel')).not.toBeInTheDocument();

    rerender(<SourcePanel citation={cit} detail={detail} onClose={onClose} />);
    const aside = screen.getByTestId('source-panel');
    const sep = screen.getByRole('separator', { name: /Resize source panel/i });
    const startWidth = aside.style.getPropertyValue('--source-panel-width');
    fireEvent.keyDown(sep, { key: 'ArrowLeft' });
    expect(aside.style.getPropertyValue('--source-panel-width')).not.toBe(startWidth);

    fireEvent.click(screen.getByRole('button', { name: /Close source panel/i }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('attaches SourcePanel window resize listeners only while dragging', () => {
    vi.useRealTimers();
    Element.prototype.scrollIntoView = vi.fn();
    const addSpy = vi.spyOn(window, 'addEventListener');
    const removeSpy = vi.spyOn(window, 'removeEventListener');

    const cit: CitationPayload = {
      chunk_id: 'sp-drag-1',
      company: 'SYNTH',
      form: '10-K',
      fiscal_year: 2025,
      printed_page: 5,
      source_url: 'https://www.sec.gov/sp',
      label: 'Synth, 10-K, FY2025, p. 5',
      quote_span: '$420',
    };
    const detail: SourceChunkDetail = {
      chunk_id: 'sp-drag-1',
      company: 'SYNTH',
      form: '10-K',
      fiscal_year: 2025,
      printed_page: 5,
      section: 'Item 7',
      kind: 'text',
      header: 'Synth | FY2025',
      text: 'Operating income reached $420 million.',
      source_url: 'https://www.sec.gov/sp',
    };

    try {
      render(<SourcePanel citation={cit} detail={detail} onClose={vi.fn()} />);
      const dragEvents = (calls: unknown[][]) =>
        calls.map((c) => c[0]).filter((ev) => ev === 'mousemove' || ev === 'mouseup');

      expect(dragEvents(addSpy.mock.calls)).toEqual([]);

      fireEvent.mouseDown(screen.getByRole('separator', { name: /Resize source panel/i }));
      expect(dragEvents(addSpy.mock.calls)).toEqual(['mousemove', 'mouseup']);

      fireEvent.mouseUp(window);
      expect(dragEvents(removeSpy.mock.calls)).toEqual(['mousemove', 'mouseup']);
    } finally {
      addSpy.mockRestore();
      removeSpy.mockRestore();
    }
  });

  it('skips completed-turn MessageList/AnswerView recomputation during active streaming updates', () => {
    vi.useRealTimers();
    const c1: CitationPayload = {
      chunk_id: 'memo-c1',
      company: 'SYNTH',
      form: '10-K',
      fiscal_year: 2025,
      printed_page: 12,
      source_url: 'https://www.sec.gov/memo',
      label: 'Synth, 10-K, FY2025, p. 12',
    };
    const completedTurn: ChatTurn = {
      id: 'memo-done',
      question: 'Completed Q?',
      statusSteps: ['Done'],
      sentences: [{ type: 'sentence', text: 'Revenue was $100 [P1].', citations: [c1] }],
      notices: [],
      done: { cached: false, mode: 'normal', trace_id: null },
      isStreaming: false,
    };
    const flatMapSpy = vi.spyOn(completedTurn.sentences, 'flatMap');
    const mapSpy = vi.spyOn(completedTurn.sentences, 'map');
    const onSelectCitation = vi.fn();

    try {
      const { rerender } = render(
        <MessageList
          turns={[
            completedTurn,
            { id: 'memo-live', question: 'Live Q?', statusSteps: [], sentences: [], notices: [], isStreaming: true },
          ]}
          onSelectCitation={onSelectCitation}
        />,
      );
      expect(flatMapSpy).toHaveBeenCalledTimes(1);
      expect(mapSpy).toHaveBeenCalledTimes(1);

      rerender(
        <MessageList
          turns={[
            completedTurn,
            {
              id: 'memo-live',
              question: 'Live Q?',
              statusSteps: ['Searching SYNTH'],
              sentences: [{ type: 'sentence', text: 'Next turn revenue was $200 [P1].', citations: [c1] }],
              notices: [],
              isStreaming: true,
            },
          ]}
          onSelectCitation={onSelectCitation}
        />,
      );
      expect(flatMapSpy).toHaveBeenCalledTimes(1);
      expect(mapSpy).toHaveBeenCalledTimes(1);
    } finally {
      flatMapSpy.mockRestore();
      mapSpy.mockRestore();
    }
  });
});
