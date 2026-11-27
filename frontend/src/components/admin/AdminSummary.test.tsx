import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { AdminSummary } from '@/components/admin/AdminSummary';
import { api, type AdminFeedbackItem, type PromoteFeedbackResponse } from '@/lib/api';
import { ApiError } from '@/lib/http';

afterEach(() => {
  vi.restoreAllMocks();
});

const SAMPLE_ITEMS: AdminFeedbackItem[] = [
  {
    feedback_id: 'fb-11111111-1111-1111-1111-111111111111',
    message_id: 'msg-1',
    thread_id: 'thr-1',
    user_id: 'usr-1',
    rating: -1,
    note: 'Missing FY2024 comparator.',
    question: 'Compare Apple Services gross margin FY2024 vs FY2025.',
    answer: 'Apple Services net sales were $209,586 million [P1].',
    citations: [
      {
        chunk_id: 'aapl-2025-10k-p28-c1',
        company: 'AAPL',
        form: '10-K',
        fiscal_year: 2025,
        printed_page: 28,
        source_url: 'https://www.sec.gov/example',
        label: 'Apple, 10-K, FY2025, p. 28',
        section: 'Item 7',
      },
    ],
    done_mode: 'fallback',
    trace_id: 'trace-123',
    promoted: false,
    promoted_at: null,
    created_at: '2026-05-01T12:00:00Z',
  },
];

describe('AdminSummary M8 feedback triage', () => {
  it('displays access denied alert when an analyst receives 403', async () => {
    vi.spyOn(api, 'listAdminFeedback').mockRejectedValue(
      new ApiError('Partner or admin access required.', {
        status: 403,
        detail: 'Partner or admin access required.',
      }),
    );

    render(<AdminSummary />);
    expect(
      await screen.findByText(/Partner or admin access required to view and triage feedback/i),
    ).toBeInTheDocument();
  });

  it('lists thumbs-down items, inspects detail, and promotes to golden candidate', async () => {
    vi.spyOn(api, 'listAdminFeedback').mockResolvedValue({
      items: SAMPLE_ITEMS,
      total: 1,
      promoted_count: 0,
    });
    const promoResp: PromoteFeedbackResponse = {
      feedback_id: SAMPLE_ITEMS[0].feedback_id,
      promoted: true,
      already_promoted: false,
      audit_log_id: 'aud-999',
      promoted_at: '2026-05-01T12:05:00Z',
      candidate: {
        candidate_id: 'cand-fb-11111',
        question: SAMPLE_ITEMS[0].question,
        answer_excerpt: SAMPLE_ITEMS[0].answer,
        note: SAMPLE_ITEMS[0].note,
        required_companies: ['AAPL'],
        target_fiscal_years: [2025],
        source_chunk_ids: ['aapl-2025-10k-p28-c1'],
        done_mode: 'fallback',
        trace_id: 'trace-123',
      },
    };
    const promoSpy = vi
      .spyOn(api, 'promoteFeedbackCandidate')
      .mockResolvedValue(promoResp);

    render(<AdminSummary />);

    expect(await screen.findByText('Needs review: 1')).toBeInTheDocument();
    expect(screen.getByText('Apple, 10-K, FY2025, p. 28')).toBeInTheDocument();
    expect(screen.getByText('Missing FY2024 comparator.')).toBeInTheDocument();

    const promoteBtn = screen.getByRole('button', { name: /Promote to golden candidate/i });
    fireEvent.click(promoteBtn);

    await waitFor(() => {
      expect(promoSpy).toHaveBeenCalledWith(SAMPLE_ITEMS[0].feedback_id);
    });
    expect(await screen.findByTestId('golden-candidate-preview')).toHaveTextContent(
      'cand-fb-11111',
    );
    expect(screen.getByText('Promoted: 1')).toBeInTheDocument();
  });

  it('shows empty state when no thumbs-down items exist', async () => {
    vi.spyOn(api, 'listAdminFeedback').mockResolvedValue({
      items: [],
      total: 0,
      promoted_count: 0,
    });

    render(<AdminSummary />);
    expect(
      await screen.findByText(/No thumbs-down feedback awaiting review/i),
    ).toBeInTheDocument();
  });
});
