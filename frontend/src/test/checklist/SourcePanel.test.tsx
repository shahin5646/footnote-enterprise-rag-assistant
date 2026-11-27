import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { SourcePanel } from '@/components/citations/SourcePanel';
import type { SourceChunkDetail } from '@/lib/api';
import type { CitationPayload } from '@/lib/sse';

describe('SourcePanel (Checklist UI Rule 4 + UI Pass 2 items 1-2)', () => {
  it('highlights cited table cell/row from quote_span, scrolls it into view, keeps sticky first col, and omits duplicate subtitle', () => {
    const scrollSpy = vi.fn();
    Element.prototype.scrollIntoView = scrollSpy;

    const cit: CitationPayload = {
      chunk_id: 'c-tbl-1',
      company: 'AAPL',
      form: '10-K',
      fiscal_year: 2025,
      printed_page: 24,
      source_url: 'https://www.sec.gov/Archives/edgar/data/320193/exact-api-url.htm',
      label: 'Apple, 10-K, FY2025, p. 24',
      quote_span: '$209,586',
    };
    const detail: SourceChunkDetail = {
      chunk_id: 'c-tbl-1',
      company: 'AAPL',
      form: '10-K',
      fiscal_year: 2025,
      printed_page: 24,
      section: 'Item 7',
      kind: 'table',
      header: 'Apple Inc. | 10-K | FY2025 | Segment Net Sales',
      text: '| Segment | FY2025 |\n|---|---|\n| iPhone | $209,586 |\n| Mac | $33,708 |',
      source_url: 'https://www.sec.gov/Archives/edgar/data/320193/exact-api-url.htm',
    };

    render(<SourcePanel citation={cit} detail={detail} onClose={vi.fn()} />);

    const link = screen.getByRole('link', { name: /Open original SEC filing/i });
    expect(link).toHaveAttribute('href', cit.source_url);
    expect(screen.getByRole('table')).toBeInTheDocument();

    // Duplicated header / subtitle omitted; single citation title rendered once
    expect(screen.getAllByText('Apple, 10-K, FY2025, p. 24')).toHaveLength(1);
    expect(screen.queryByText(detail.header)).not.toBeInTheDocument();

    // Sticky first column and non-clipped cells
    const firstHeader = screen.getByText('Segment');
    expect(firstHeader.className).toContain('sticky');
    expect(firstHeader.className).toContain('left-0');
    expect(firstHeader.className).toContain('whitespace-nowrap');

    // Highlighted cell + row and scrollIntoView called
    expect(screen.getByTestId('cited-row-highlight')).toHaveTextContent('iPhone');
    expect(screen.getByTestId('cited-cell-highlight')).toHaveTextContent('$209,586');
    expect(scrollSpy).toHaveBeenCalled();
    expect(screen.queryByTestId('missing-span-notice')).not.toBeInTheDocument();

    // Full height + keyboard-resizable panel width
    const panel = screen.getByTestId('source-panel');
    expect(panel.className).toContain('h-full');
    const separator = screen.getByRole('separator', { name: /Resize source panel/i });
    fireEvent.keyDown(separator, { key: 'ArrowLeft' });
    expect(panel.style.getPropertyValue('--source-panel-width')).toBe('524px');
  });

  it('says explicitly in the panel when no quoted span is available', () => {
    const cit: CitationPayload = {
      chunk_id: 'c-prose-1',
      company: 'NVDA',
      form: '10-K',
      fiscal_year: 2024,
      printed_page: 18,
      source_url: 'https://www.sec.gov/nvda.htm',
      label: 'NVIDIA, 10-K, FY2024, p. 18',
    };
    const detail: SourceChunkDetail = {
      chunk_id: 'c-prose-1',
      company: 'NVDA',
      form: '10-K',
      fiscal_year: 2024,
      printed_page: 18,
      section: 'Item 1A',
      kind: 'text',
      header: 'NVIDIA | 10-K | FY2024',
      text: 'Export control restrictions may limit sales of certain data center products.',
      source_url: 'https://www.sec.gov/nvda.htm',
    };

    render(<SourcePanel citation={cit} detail={detail} onClose={vi.fn()} />);
    expect(screen.getByTestId('missing-span-notice')).toHaveTextContent(
      /No quoted figure span was provided/i,
    );
  });
});
