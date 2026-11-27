import { describe, expect, it } from 'vitest';
import { parseSseBuffer, parseSseEvent, type StreamEvent } from './sse';

describe('lib/sse stream contract parser', () => {
  it('parses every required backend event type and variant', () => {
    const payloads: StreamEvent[] = [
      { type: 'status', message: 'Searching Apple FY2025' },
      {
        type: 'sentence',
        text: 'iPhone net sales were $209,586 million in fiscal 2025 [P1].',
        citations: [
          {
            chunk_id: 'c_v1_2315280563476afbdee9ff47',
            company: 'AAPL',
            form: '10-K',
            fiscal_year: 2025,
            printed_page: 23,
            source_url: 'https://www.sec.gov/Archives/edgar/data/320193/test.htm',
            label: 'Apple, 10-K, FY2025, p. 23',
          },
        ],
      },
      { type: 'notice', kind: 'withheld', message: 'The rest of this answer could not be verified and was withheld.', missing: [] },
      { type: 'notice', kind: 'missing_evidence', message: 'Missing FY2022', missing: ['NVDA FY2022'] },
      { type: 'notice', kind: 'degraded', message: 'Fused order fallback', missing: [] },
      { type: 'notice', kind: 'safe_mode', message: 'Keyword safe mode', missing: [] },
      { type: 'refusal', kind: 'out_of_scope', message: "I can't recommend buying, selling or holding a security." },
      { type: 'refusal', kind: 'blocked', message: 'Blocked.' },
      { type: 'clarify', question: 'Which company are you asking about?' },
      { type: 'idk', message: "I couldn't find that in the filings I can access.", suggestion: 'Try another year.' },
      { type: 'error', code: 'rate_limited', message: 'Wait 30 seconds.', retry_after_seconds: 30 },
      { type: 'done', cached: false, mode: 'normal', trace_id: 'trace-1' },
      { type: 'done', cached: true, mode: 'fallback', trace_id: 'trace-2' },
      { type: 'done', cached: false, mode: 'safe', trace_id: null },
    ];

    for (const expected of payloads) {
      const parsed = parseSseEvent(JSON.stringify(expected));
      expect(parsed).toEqual(expected);
    }
  });

  it('buffers and decodes partial chunks split across frame boundaries', () => {
    const wire =
      'event: status\n' +
      'data: {"type":"status","message":"Step 1"}\n\n' +
      'event: clarify\n' +
      'data: {"type":"clarify","question":"Which company?"}\n\n' +
      'event: done\n' +
      'data: {"type":"done","cached":true,"mode":"fallback","trace_id":null}\n\n';

    let buffer = '';
    const collected: StreamEvent[] = [];

    for (let i = 0; i < wire.length; i += 11) {
      buffer += wire.slice(i, i + 11);
      const { events, remainder } = parseSseBuffer(buffer);
      collected.push(...events);
      buffer = remainder;
    }

    expect(buffer).toBe('');
    expect(collected).toHaveLength(3);
    expect(collected[0]).toEqual({ type: 'status', message: 'Step 1' });
    expect(collected[1]).toEqual({ type: 'clarify', question: 'Which company?' });
    expect(collected[2]).toEqual({ type: 'done', cached: true, mode: 'fallback', trace_id: null });
  });

  it('rejects broken JSON and unknown notice.kind / refusal.kind / done.mode', () => {
    expect(() => parseSseEvent('{broken json')).toThrow(/Malformed SSE JSON/);
    expect(() =>
      parseSseEvent(JSON.stringify({ type: 'notice', kind: 'bogus', message: 'x' }))
    ).toThrow(/Invalid notice event kind/);
    expect(() =>
      parseSseEvent(JSON.stringify({ type: 'refusal', kind: 'bogus', message: 'x' }))
    ).toThrow(/Invalid refusal event kind/);
    expect(() =>
      parseSseEvent(JSON.stringify({ type: 'done', cached: false, mode: 'bogus' }))
    ).toThrow(/Invalid done event mode/);
  });

  it('parses additive citation.section, citation.quote_span, status.scope, refusal.reason, notice withheld metadata, and clarify chips', () => {
    const status = parseSseEvent(
      JSON.stringify({
        type: 'status',
        message: 'Searching AAPL FY2025',
        scope: { tickers: ['AAPL'], fiscal_years: [2025], forms: ['10-K'] },
      }),
    );
    expect(status).toEqual({
      type: 'status',
      message: 'Searching AAPL FY2025',
      scope: { tickers: ['AAPL'], fiscal_years: [2025], forms: ['10-K'] },
    });

    const sent = parseSseEvent(
      JSON.stringify({
        type: 'sentence',
        text: 'Sales were $209,586 million.',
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
            quote_span: '$209,586',
          },
        ],
      }),
    );
    expect(sent.type === 'sentence' && sent.citations[0].section).toBe('Item 7');
    expect(sent.type === 'sentence' && sent.citations[0].quote_span).toBe('$209,586');

    const refusal = parseSseEvent(
      JSON.stringify({
        type: 'refusal',
        kind: 'out_of_scope',
        reason: 'not_about_filings',
        message: 'Ask about SEC filings.',
      }),
    );
    expect(refusal).toEqual({
      type: 'refusal',
      kind: 'out_of_scope',
      reason: 'not_about_filings',
      message: 'Ask about SEC filings.',
    });

    const notice = parseSseEvent(
      JSON.stringify({
        type: 'notice',
        kind: 'withheld',
        message: 'Withheld.',
        missing: [],
        withheld_count: 1,
        reason: 'ungrounded number',
        gate: 'stream_validator',
      }),
    );
    expect(notice).toEqual({
      type: 'notice',
      kind: 'withheld',
      message: 'Withheld.',
      missing: [],
      withheld_count: 1,
      reason: 'ungrounded number',
      gate: 'stream_validator',
    });

    const clarify = parseSseEvent(
      JSON.stringify({
        type: 'clarify',
        question: 'Which company and fiscal year?',
        companies: ['AAPL', 'MSFT'],
        fiscal_years: [2024, 2025],
      }),
    );
    expect(clarify).toEqual({
      type: 'clarify',
      question: 'Which company and fiscal year?',
      companies: ['AAPL', 'MSFT'],
      fiscal_years: [2024, 2025],
    });
  });
});
