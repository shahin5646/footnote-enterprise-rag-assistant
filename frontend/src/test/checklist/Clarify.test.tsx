import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { ClarifyNotice } from '@/components/chat/ClarifyNotice';
import { MessageList } from '@/components/chat/MessageList';
import { GOLDEN_DEV_EXAMPLES } from '@/lib/emptyExamples.generated';

describe('Clarify & Empty State (Checklist UI Rule 9 + UI pass items 5-6)', () => {
  it('renders company + FY chips instead of free text and submits chip selection', () => {
    const onSelect = vi.fn();
    render(
      <ClarifyNotice
        question="Which company and fiscal year are you asking about?"
        companies={['AAPL', 'MSFT']}
        fiscalYears={[2024, 2025]}
        onSelectClarification={onSelect}
      />,
    );
    const box = screen.getByTestId('clarify-notice');
    expect(box).toHaveTextContent('Clarification needed');
    // Free-text prompt sentence is omitted inside visible body in favor of interactive chips
    expect(box).not.toHaveTextContent('Which company and fiscal year are you asking about?');

    fireEvent.click(screen.getByRole('button', { name: 'AAPL' }));
    fireEvent.click(screen.getByRole('button', { name: 'FY2025' }));
    fireEvent.click(screen.getByRole('button', { name: 'Apply selection' }));
    expect(onSelect).toHaveBeenCalledWith('AAPL FY2025');
  });

  it('renders empty state with one-line scope and 4 generated golden_v1 dev examples', () => {
    const onExample = vi.fn();
    render(
      <MessageList
        turns={[]}
        onSelectCitation={vi.fn()}
        onSelectExample={onExample}
      />,
    );
    const empty = screen.getByTestId('empty-state');
    expect(empty).toHaveTextContent(/Scope:.*AAPL.*NVDA.*FY21-FY25.*10-K \/ 10-Q/i);
    expect(GOLDEN_DEV_EXAMPLES).toHaveLength(4);
    for (const ex of GOLDEN_DEV_EXAMPLES) {
      expect(screen.getByRole('button', { name: ex.question })).toBeInTheDocument();
    }
    fireEvent.click(screen.getByRole('button', { name: GOLDEN_DEV_EXAMPLES[0].question }));
    expect(onExample).toHaveBeenCalledWith(GOLDEN_DEV_EXAMPLES[0].question);
  });
});
