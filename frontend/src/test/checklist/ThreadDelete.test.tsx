import React, { useState } from 'react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { ThreadSidebar } from '@/components/chat/ThreadSidebar';
import { formatScopeThreadTitle } from '@/lib/scopeUtils';
import type { ThreadSummary } from '@/lib/api';

function ThreadHarness({
  onDeleteSpy,
}: {
  onDeleteSpy: (id: string) => void;
}): React.ReactElement {
  const nowIso = new Date().toISOString();
  const yesterdayIso = new Date(Date.now() - 86_400_000).toISOString();
  const [threads, setThreads] = useState<ThreadSummary[]>([
    {
      id: 'tid-1',
      title: formatScopeThreadTitle(
        { tickers: ['AAPL'], fiscal_years: [2025], forms: ['10-K'] },
        'fallback',
      ),
      has_answered_turn: true,
      created_at: nowIso,
      updated_at: nowIso,
    },
    {
      id: 'tid-2',
      title: 'Microsoft total revenue',
      has_answered_turn: true,
      created_at: yesterdayIso,
      updated_at: yesterdayIso,
    },
    {
      id: 'tid-unanswered',
      title: 'write python',
      has_answered_turn: false,
      created_at: nowIso,
      updated_at: nowIso,
    },
  ]);

  return (
    <ThreadSidebar
      threads={threads}
      activeThreadId="tid-1"
      onSelectThread={vi.fn()}
      onNewThread={vi.fn()}
      onDeleteThread={(id) => {
        onDeleteSpy(id);
        setThreads((prev) => prev.filter((t) => t.id !== id));
      }}
    />
  );
}

describe('ThreadDelete & UI Pass 2/3 sidebar features', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('generates scope thread titles, groups by Today/Yesterday, filters via Search, hides unanswered threads, and uses undo toast', () => {
    vi.useFakeTimers();
    const deleteSpy = vi.fn();
    render(<ThreadHarness onDeleteSpy={deleteSpy} />);

    expect(screen.getByRole('button', { name: /New conversation/i })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Today' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Yesterday' })).toBeInTheDocument();
    expect(screen.getByText('AAPL · FY2025 · 10-K')).toBeInTheDocument();
    expect(screen.getByText('Microsoft total revenue')).toBeInTheDocument();
    expect(screen.queryByText('write python')).not.toBeInTheDocument();

    // Client-side search filters threads
    const search = screen.getByRole('searchbox', { name: 'Search conversations' });
    fireEvent.change(search, { target: { value: 'microsoft' } });
    expect(screen.getByText('Microsoft total revenue')).toBeInTheDocument();
    expect(screen.queryByText('AAPL · FY2025 · 10-K')).not.toBeInTheDocument();
    fireEvent.change(search, { target: { value: '' } });

    const delBtn = screen.getByRole('button', { name: /Delete thread AAPL · FY2025 · 10-K/i });
    expect(delBtn.className).toContain('min-h-[44px]');
    expect(delBtn.className).toContain('min-w-[44px]');

    // Clicking delete hides thread immediately and opens undo toast without calling DELETE API yet
    fireEvent.click(delBtn);
    expect(screen.queryByText('AAPL · FY2025 · 10-K')).not.toBeInTheDocument();
    expect(screen.getByTestId('undo-delete-toast')).toHaveTextContent(/Deleted/i);
    expect(deleteSpy).not.toHaveBeenCalled();

    // Clicking Undo cancels deletion and restores the thread
    fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
    expect(screen.getByText('AAPL · FY2025 · 10-K')).toBeInTheDocument();
    expect(deleteSpy).not.toHaveBeenCalled();

    // Re-deleting without undo commits deletion after 5 seconds
    fireEvent.click(screen.getByRole('button', { name: /Delete thread AAPL · FY2025 · 10-K/i }));
    act(() => {
      vi.advanceTimersByTime(5000);
    });
    expect(deleteSpy).toHaveBeenCalledWith('tid-1');
  });
});
