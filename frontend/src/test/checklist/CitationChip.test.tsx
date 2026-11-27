import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { CitationChip } from '@/components/citations/CitationChip';
import type { CitationPayload } from '@/lib/sse';

describe('CitationChip (Checklist UI Rule 4 + no duplicate [n])', () => {
  it('displays full company, FY, form, page, section without truncation and omits duplicate [1] text', () => {
    const cit: CitationPayload = {
      chunk_id: 'c-1',
      company: 'AAPL',
      form: '10-K',
      fiscal_year: 2025,
      printed_page: 23,
      source_url: 'https://www.sec.gov/Archives/edgar/data/320193/aapl-2025.htm',
      label: 'Apple, 10-K, FY2025, p. 23',
      section: 'Item 7',
    };
    const onSelect = vi.fn();

    render(<CitationChip citation={cit} index={1} onSelect={onSelect} />);
    const btn = screen.getByRole('button', { name: /Open source 1/i });
    expect(btn).toHaveTextContent('Apple, 10-K, FY2025, p. 23, Item 7');
    expect(btn.textContent).not.toContain('[1]');
    expect(btn.className).not.toContain('truncate');

    fireEvent.click(btn);
    expect(onSelect).toHaveBeenCalledWith(cit);
  });
});
