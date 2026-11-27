import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { AnswerDetail } from '@/components/admin/AnswerDetail';
import { FeedbackTable } from '@/components/admin/FeedbackTable';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  api,
  type AdminFeedbackItem,
  type PromoteFeedbackResponse,
} from '@/lib/api';
import { ApiError } from '@/lib/http';

type FilterMode = 'all' | 'pending' | 'promoted';

export function AdminSummary(): React.ReactElement {
  const [items, setItems] = useState<AdminFeedbackItem[]>([]);
  const [total, setTotal] = useState(0);
  const [promotedCount, setPromotedCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [errorStatus, setErrorStatus] = useState<number | null>(null);
  const [errorDetail, setErrorDetail] = useState<string | null>(null);
  const [filterMode, setFilterMode] = useState<FilterMode>('all');
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [promotingId, setPromotingId] = useState<string | null>(null);
  const [promoteError, setPromoteError] = useState<string | null>(null);
  const [previewsById, setPreviewsById] = useState<Record<string, PromoteFeedbackResponse>>({});

  const loadFeedback = useCallback(async (signalRef?: { cancelled: boolean }): Promise<void> => {
    setLoading(true);
    setErrorStatus(null);
    setErrorDetail(null);
    try {
      const resp = await api.listAdminFeedback();
      if (signalRef?.cancelled) return;
      setItems(resp.items);
      setTotal(resp.total);
      setPromotedCount(resp.promoted_count);
      setSelectedId((prev) => {
        if (prev && resp.items.some((item) => item.feedback_id === prev)) {
          return prev;
        }
        return resp.items[0]?.feedback_id ?? null;
      });
    } catch (err) {
      if (signalRef?.cancelled) return;
      if (err instanceof ApiError) {
        setErrorStatus(err.status);
        setErrorDetail(err.detail);
      } else {
        setErrorStatus(0);
        setErrorDetail(err instanceof Error ? err.message : 'Failed to load feedback queue.');
      }
    } finally {
      if (!signalRef?.cancelled) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    const signalRef = { cancelled: false };
    void loadFeedback(signalRef);
    return () => {
      signalRef.cancelled = true;
    };
  }, [loadFeedback]);

  const filteredItems = useMemo(() => {
    if (filterMode === 'pending') {
      return items.filter((item) => !item.promoted);
    }
    if (filterMode === 'promoted') {
      return items.filter((item) => item.promoted);
    }
    return items;
  }, [filterMode, items]);

  const selectedItem = useMemo(
    () =>
      filteredItems.find((item) => item.feedback_id === selectedId) ??
      filteredItems[0] ??
      null,
    [filteredItems, selectedId],
  );

  const handlePromote = useCallback(async (feedbackId: string): Promise<void> => {
    setPromotingId(feedbackId);
    setPromoteError(null);
    try {
      const result = await api.promoteFeedbackCandidate(feedbackId);
      setPreviewsById((prev) => ({ ...prev, [feedbackId]: result }));
      setItems((prev) => {
        const updated = prev.map((item) =>
          item.feedback_id === feedbackId
            ? { ...item, promoted: true, promoted_at: result.promoted_at }
            : item,
        );
        setPromotedCount(updated.filter((item) => item.promoted).length);
        return updated;
      });
    } catch (err) {
      setPromoteError(
        err instanceof ApiError
          ? err.detail
          : 'Failed to promote feedback item to golden candidate.',
      );
    } finally {
      setPromotingId(null);
    }
  }, []);

  return (
    <section className="space-y-4 rounded-lg border border-slate-200 bg-white p-6 dark:border-slate-800 dark:bg-slate-900">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-slate-900 dark:text-slate-100">
            Partner &amp; Admin Feedback Queue
          </h2>
          <p className="mt-1 text-sm text-slate-600 dark:text-slate-300">
            Inspect thumbs-down analyst answers and promote regression cases to golden evaluation candidates.
          </p>
        </div>
        <Button size="sm" variant="outline" onClick={() => void loadFeedback()} disabled={loading}>
          {loading ? 'Refreshing...' : 'Refresh'}
        </Button>
      </div>

      {loading && items.length === 0 ? (
        <p className="text-sm text-slate-600 dark:text-slate-300">
          Loading thumbs-down feedback queue...
        </p>
      ) : errorStatus === 403 ? (
        <div
          role="alert"
          className="rounded-md border border-amber-300 bg-amber-50 p-4 text-sm text-amber-900 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-200"
        >
          Partner or admin access required to view and triage feedback.
        </div>
      ) : errorStatus === 401 ? (
        <div
          role="alert"
          className="rounded-md border border-slate-300 bg-slate-50 p-4 text-sm text-slate-800 dark:border-slate-700 dark:bg-slate-950/40 dark:text-slate-200"
        >
          Sign in with a partner or admin account to inspect flagged answers.
        </div>
      ) : errorDetail ? (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-rose-300 bg-rose-50 p-4 text-sm text-rose-900 dark:border-rose-800 dark:bg-rose-950/40 dark:text-rose-200"
        >
          <span>{errorDetail}</span>
          <Button size="sm" variant="outline" onClick={() => void loadFeedback()}>
            Retry
          </Button>
        </div>
      ) : (
        <>
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 pb-3 dark:border-slate-800">
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant="neutral">Total (-1): {total}</Badge>
              <Badge variant="amber">Needs review: {Math.max(0, total - promotedCount)}</Badge>
              <Badge variant="emerald">Promoted: {promotedCount}</Badge>
            </div>
            <div className="flex items-center gap-1.5" role="group" aria-label="Filter feedback status">
              {(['all', 'pending', 'promoted'] as const).map((mode) => (
                <Button
                  key={mode}
                  size="sm"
                  variant={filterMode === mode ? 'default' : 'outline'}
                  onClick={() => setFilterMode(mode)}
                >
                  {mode === 'all' ? 'All' : mode === 'pending' ? 'Needs review' : 'Promoted'}
                </Button>
              ))}
            </div>
          </div>

          {filteredItems.length === 0 ? (
            <p className="py-6 text-center text-sm text-slate-600 dark:text-slate-400">
              {total === 0
                ? 'No thumbs-down feedback awaiting review.'
                : 'No feedback items match this filter.'}
            </p>
          ) : (
            <div className="space-y-4">
              <FeedbackTable
                items={filteredItems}
                selectedId={selectedItem?.feedback_id ?? null}
                onSelect={(fid) => {
                  setSelectedId(fid);
                  setPromoteError(null);
                }}
              />
              {selectedItem && (
                <AnswerDetail
                  item={selectedItem}
                  promotionPreview={previewsById[selectedItem.feedback_id] ?? null}
                  promoting={promotingId === selectedItem.feedback_id}
                  promoteError={promoteError}
                  onPromote={(fid) => void handlePromote(fid)}
                />
              )}
            </div>
          )}
        </>
      )}
    </section>
  );
}
