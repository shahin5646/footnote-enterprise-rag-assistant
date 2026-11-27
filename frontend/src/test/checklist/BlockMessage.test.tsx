import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { ErrorNotice } from '@/components/chat/ErrorNotice';
import { GENERIC_BLOCK_MESSAGE, resolveBlockMessage } from '@/lib/blockMessages';

describe('BlockMessage (Checklist UI Rule 2)', () => {
  it('renders backend message for known codes and generic message without code text for unknown codes', () => {
    const backendStockMsg =
      "I can't recommend buying, selling or holding a security. I can show what the filings disclose about the company, with sources.";
    expect(resolveBlockMessage('stock_pick', backendStockMsg)).toBe(backendStockMsg);

    render(<ErrorNotice code="internal_detector_xyz" message="raw detector leaked" />);
    expect(screen.getByText(GENERIC_BLOCK_MESSAGE)).toBeInTheDocument();
    expect(screen.queryByText(/internal_detector_xyz/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/raw detector leaked/i)).not.toBeInTheDocument();
  });
});
