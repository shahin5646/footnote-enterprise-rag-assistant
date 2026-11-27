import React, { useEffect, useRef, useState } from 'react';
import { Plus, RotateCcw, Search, Trash2 } from 'lucide-react';
import { Button } from '@/components/ui/button';
import type { ThreadSummary } from '@/lib/api';
import { groupThreadsByRecency, isThreadVisibleInSidebar } from '@/lib/scopeUtils';

export interface ThreadSidebarProps {
  threads: ThreadSummary[];
  activeThreadId: string | null;
  onSelectThread: (threadId: string) => void;
  onNewThread: () => void;
  onDeleteThread: (threadId: string) => Promise<void> | void;
}

const UNDO_DELETE_DELAY_MS = 5000;

interface PendingUndoState {
  thread: ThreadSummary;
  timer: ReturnType<typeof setTimeout>;
}

export function ThreadSidebar({
  threads,
  activeThreadId,
  onSelectThread,
  onNewThread,
  onDeleteThread,
}: ThreadSidebarProps): React.ReactElement {
  const [searchQuery, setSearchQuery] = useState('');
  const [pendingUndo, setPendingUndo] = useState<PendingUndoState | null>(null);
  const onDeleteRef = useRef(onDeleteThread);
  onDeleteRef.current = onDeleteThread;

  useEffect(() => {
    return () => {
      if (pendingUndo) {
        clearTimeout(pendingUndo.timer);
      }
    };
  }, [pendingUndo]);

  const scheduleDelete = (thread: ThreadSummary): void => {
    if (pendingUndo) {
      clearTimeout(pendingUndo.timer);
      void onDeleteRef.current(pendingUndo.thread.id);
    }
    const timer = setTimeout(() => {
      setPendingUndo((current) => (current?.thread.id === thread.id ? null : current));
      void onDeleteRef.current(thread.id);
    }, UNDO_DELETE_DELAY_MS);
    setPendingUndo({ thread, timer });
  };

  const handleUndo = (): void => {
    if (!pendingUndo) return;
    clearTimeout(pendingUndo.timer);
    setPendingUndo(null);
  };

  const normalizedSearch = searchQuery.trim().toLowerCase();
  const visibleThreads = threads.filter(
    (t) =>
      isThreadVisibleInSidebar(t) &&
      pendingUndo?.thread.id !== t.id &&
      (!normalizedSearch || t.title.toLowerCase().includes(normalizedSearch)),
  );
  const grouped = groupThreadsByRecency(visibleThreads);

  return (
    <aside
      aria-label="Conversation threads"
      className="relative flex w-full shrink-0 flex-col border-b border-[#dce0dd] bg-[#ebedeb] p-3 dark:border-[#2b3531] dark:bg-[#151b18] md:h-full md:w-64 md:border-b-0 md:border-r"
    >
      <div className="space-y-2.5 pb-3">
        <Button
          size="default"
          variant="default"
          onClick={onNewThread}
          className="w-full justify-center gap-1.5 rounded-lg bg-[#161b18] text-xs font-medium text-white hover:bg-[#26302a] dark:bg-[#e8ecea] dark:text-[#0e1311] dark:hover:bg-white"
        >
          <Plus className="h-3.5 w-3.5" aria-hidden="true" />
          <span>New conversation</span>
        </Button>

        <div className="relative">
          <Search
            className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#5b6560] dark:text-[#94a09a]"
            aria-hidden="true"
          />
          <input
            type="search"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Search conversations"
            aria-label="Search conversations"
            className="w-full rounded-lg border border-[#dce0dd] bg-white py-1.5 pl-8 pr-2.5 text-xs text-[#161b18] placeholder:text-[#727c77] focus:border-slate-400 focus:outline-none dark:border-[#2b3531] dark:bg-[#18201d] dark:text-[#e8ecea] dark:placeholder:text-[#7f8c86]"
          />
        </div>
      </div>

      <div className="flex-1 space-y-4 overflow-y-auto pr-0.5">
        {grouped.map((group) => (
          <section key={group.label} aria-label={group.label}>
            <h3 className="px-2 pb-1 text-[11px] font-medium text-[#5b6560] dark:text-[#94a09a]">
              {group.label}
            </h3>
            <ul className="space-y-0.5">
              {group.items.map((thread) => {
                const isActive = thread.id === activeThreadId;
                return (
                  <li
                    key={thread.id}
                    className={`group flex items-center justify-between gap-1 rounded-lg px-2 py-0.5 text-xs transition-colors ${
                      isActive
                        ? 'bg-white font-medium text-[#161b18] shadow-sm dark:bg-[#1f2924] dark:text-[#e8ecea]'
                        : 'text-[#2c332f] hover:bg-black/5 dark:text-[#cbd3cf] dark:hover:bg-white/5'
                    }`}
                  >
                    <button
                      type="button"
                      onClick={() => onSelectThread(thread.id)}
                      className="flex min-h-[44px] min-w-0 flex-1 items-center text-left leading-snug focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-slate-500"
                    >
                      <span className="line-clamp-2">{thread.title}</span>
                    </button>
                    <Button
                      size="icon"
                      variant="ghost"
                      aria-label={`Delete thread ${thread.title}`}
                      className="h-11 w-11 min-h-[44px] min-w-[44px] shrink-0 opacity-75 transition-opacity group-hover:opacity-100 focus-visible:opacity-100"
                      onClick={() => scheduleDelete(thread)}
                    >
                      <Trash2 className="h-4 w-4 text-[#5b6560] hover:text-rose-600 dark:text-[#94a09a]" />
                    </Button>
                  </li>
                );
              })}
            </ul>
          </section>
        ))}
      </div>

      {pendingUndo && (
        <div
          role="status"
          aria-live="polite"
          data-testid="undo-delete-toast"
          className="mt-3 flex items-center justify-between gap-2 rounded-lg border border-slate-700 bg-[#161b18] px-3 py-2 text-xs text-white shadow-lg dark:border-[#2b3531] dark:bg-[#e8ecea] dark:text-[#0e1311]"
        >
          <span className="truncate">Deleted “{pendingUndo.thread.title}”</span>
          <button
            type="button"
            onClick={handleUndo}
            className="inline-flex shrink-0 items-center gap-1 rounded bg-white/15 px-2 py-1 font-semibold text-white hover:bg-white/25 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-white dark:bg-black/15 dark:text-[#0e1311] dark:hover:bg-black/25"
          >
            <RotateCcw className="h-3 w-3" aria-hidden="true" />
            <span>Undo</span>
          </button>
        </div>
      )}

      <p className="mt-3 border-t border-[#dce0dd] pt-2.5 text-[11px] leading-snug text-[#5b6560] dark:border-[#2b3531] dark:text-[#94a09a]">
        Conversations retained 90 days. Unanswered turns are omitted here.
      </p>
    </aside>
  );
}
