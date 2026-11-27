import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { MessageList, type ChatTurn } from '@/components/chat/MessageList';

function makeTurn(id: string, overrides: Partial<ChatTurn> = {}): ChatTurn {
  return {
    id,
    question: `Question ${id}`,
    statusSteps: [],
    sentences: [],
    notices: [],
    isStreaming: false,
    ...overrides,
  };
}

function mockScrollMetrics(
  el: HTMLElement,
  { scrollHeight, clientHeight, initialTop = 0 }: { scrollHeight: number; clientHeight: number; initialTop?: number },
): { setScrollHeight: (h: number) => void } {
  let height = scrollHeight;
  let top = initialTop;

  Object.defineProperty(el, 'clientHeight', {
    configurable: true,
    get: () => clientHeight,
  });
  Object.defineProperty(el, 'scrollHeight', {
    configurable: true,
    get: () => height,
  });
  Object.defineProperty(el, 'scrollTop', {
    configurable: true,
    get: () => top,
    set: (v: number) => {
      top = v;
    },
  });

  return {
    setScrollHeight: (h: number) => {
      height = h;
    },
  };
}

describe('MessageList auto-scroll behavior', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('auto-scrolls during streaming updates and after response completion', () => {
    const turn1 = makeTurn('t1', { statusSteps: ['Analyzing question'], isStreaming: true });
    const { rerender } = render(
      <MessageList turns={[turn1]} onSelectCitation={vi.fn()} />,
    );

    const container = screen.getByTestId('chat-scroll-container');
    const metrics = mockScrollMetrics(container, { scrollHeight: 1200, clientHeight: 600 });

    // Streaming sentence 1 grows scrollHeight
    metrics.setScrollHeight(1450);
    rerender(
      <MessageList
        turns={[
          makeTurn('t1', {
            statusSteps: ['Analyzing question', 'Searching NVDA'],
            sentences: [{ type: 'sentence', text: 'First sentence [P1].', citations: [] }],
            isStreaming: true,
          }),
        ]}
        onSelectCitation={vi.fn()}
      />,
    );
    expect(container.scrollTop).toBe(1450);

    // Long response continues & completes with done badge/feedback
    metrics.setScrollHeight(2100);
    rerender(
      <MessageList
        turns={[
          makeTurn('t1', {
            statusSteps: ['Analyzing question', 'Searching NVDA'],
            sentences: [
              { type: 'sentence', text: 'First sentence [P1].', citations: [] },
              { type: 'sentence', text: 'Second longer sentence [P1].', citations: [] },
            ],
            done: { cached: false, mode: 'normal', trace_id: null },
            isStreaming: false,
          }),
        ]}
        onSelectCitation={vi.fn()}
        onRateTurn={vi.fn()}
      />,
    );
    expect(container.scrollTop).toBe(2100);
  });

  it('pauses auto-scroll when the user scrolls up and resumes when returning near bottom or asking a new question', () => {
    const { rerender } = render(
      <MessageList
        turns={[
          makeTurn('t1', {
            sentences: [{ type: 'sentence', text: 'Prior answer.', citations: [] }],
            isStreaming: true,
          }),
        ]}
        onSelectCitation={vi.fn()}
      />,
    );

    const container = screen.getByTestId('chat-scroll-container');
    const metrics = mockScrollMetrics(container, { scrollHeight: 1600, clientHeight: 600, initialTop: 1000 });

    // User scrolls up to read earlier history
    container.scrollTop = 300;
    fireEvent.scroll(container);

    // New streamed sentence and done arrive -> viewport stays at user position (300)
    metrics.setScrollHeight(1900);
    rerender(
      <MessageList
        turns={[
          makeTurn('t1', {
            sentences: [
              { type: 'sentence', text: 'Prior answer.', citations: [] },
              { type: 'sentence', text: 'New streamed sentence.', citations: [] },
            ],
            done: { cached: false, mode: 'normal', trace_id: null },
            isStreaming: false,
          }),
        ]}
        onSelectCitation={vi.fn()}
      />,
    );
    expect(container.scrollTop).toBe(300);

    // Submitting a new question re-engages auto-scroll to bottom
    metrics.setScrollHeight(2300);
    rerender(
      <MessageList
        turns={[
          makeTurn('t1', {
            sentences: [
              { type: 'sentence', text: 'Prior answer.', citations: [] },
              { type: 'sentence', text: 'New streamed sentence.', citations: [] },
            ],
            done: { cached: false, mode: 'normal', trace_id: null },
            isStreaming: false,
          }),
          makeTurn('t2', { statusSteps: ['Analyzing question'], isStreaming: true }),
        ]}
        onSelectCitation={vi.fn()}
      />,
    );
    expect(container.scrollTop).toBe(2300);

    // Wheel up disables stickiness; scrolling back near bottom re-enables it
    fireEvent.wheel(container, { deltaY: -120 });
    container.scrollTop = 900;
    fireEvent.scroll(container);
    metrics.setScrollHeight(2500);
    rerender(
      <MessageList
        turns={[
          makeTurn('t1'),
          makeTurn('t2', { sentences: [{ type: 'sentence', text: 'Part 1.', citations: [] }], isStreaming: true }),
        ]}
        onSelectCitation={vi.fn()}
      />,
    );
    expect(container.scrollTop).toBe(900);

    // Scroll back within threshold (2500 - 1875 - 600 = 25 <= 48)
    container.scrollTop = 1875;
    fireEvent.scroll(container);
    metrics.setScrollHeight(2700);
    rerender(
      <MessageList
        turns={[
          makeTurn('t1'),
          makeTurn('t2', {
            sentences: [
              { type: 'sentence', text: 'Part 1.', citations: [] },
              { type: 'sentence', text: 'Part 2.', citations: [] },
            ],
            done: { cached: false, mode: 'normal', trace_id: null },
            isStreaming: false,
          }),
        ]}
        onSelectCitation={vi.fn()}
      />,
    );
    expect(container.scrollTop).toBe(2700);
  });

  it('re-scrolls via ResizeObserver when long content grows without turns reference changing structure', () => {
    const resizeCallbacks: ResizeObserverCallback[] = [];
    class MockResizeObserver {
      constructor(cb: ResizeObserverCallback) {
        resizeCallbacks.push(cb);
      }
      observe() {}
      disconnect() {}
    }
    vi.stubGlobal('ResizeObserver', MockResizeObserver);

    render(
      <MessageList
        turns={[makeTurn('t1', { statusSteps: ['Searching AAPL'], isStreaming: true })]}
        onSelectCitation={vi.fn()}
      />,
    );
    const container = screen.getByTestId('chat-scroll-container');
    const metrics = mockScrollMetrics(container, { scrollHeight: 1100, clientHeight: 500, initialTop: 600 });

    metrics.setScrollHeight(1420);
    resizeCallbacks[0]?.([], {} as ResizeObserver);
    expect(container.scrollTop).toBe(1420);
  });
});
