import type { CitationPayload, ResolvedPlanScope } from '@/lib/sse';

const KNOWN_TICKERS = ['AAPL', 'AMZN', 'GOOGL', 'MSFT', 'NVDA'] as const;

const COMPANY_TO_TICKER: ReadonlyArray<[RegExp, string]> = [
  [/\bapple\b/i, 'AAPL'],
  [/\bamazon\b|\baws\b/i, 'AMZN'],
  [/\balphabet\b|\bgoogle\b/i, 'GOOGL'],
  [/\bmicrosoft\b|\bazure\b/i, 'MSFT'],
  [/\bnvidia\b/i, 'NVDA'],
];

export interface NormalizedScope {
  tickers: string[];
  fiscal_years: number[];
  forms: string[];
}

export function extractScopeFromStatusAndCitations(
  steps: string[],
  explicitScope?: ResolvedPlanScope | null,
  citations: readonly CitationPayload[] = [],
): NormalizedScope {
  const tickerSet = new Set<string>(
    (explicitScope?.tickers ?? []).map((t) => t.trim().toUpperCase()).filter(Boolean),
  );
  const fySet = new Set<number>(
    (explicitScope?.fiscal_years ?? []).filter((y) => Number.isFinite(y)),
  );
  const formSet = new Set<string>(
    (explicitScope?.forms ?? []).map((f) => f.trim().toUpperCase()).filter(Boolean),
  );

  for (const cit of citations) {
    if (cit.company) tickerSet.add(cit.company.trim().toUpperCase());
    if (Number.isFinite(cit.fiscal_year) && cit.fiscal_year > 0) fySet.add(cit.fiscal_year);
    if (cit.form) formSet.add(cit.form.trim().toUpperCase());
  }

  for (const step of steps) {
    for (const ticker of KNOWN_TICKERS) {
      if (new RegExp(`\\b${ticker}\\b`, 'i').test(step)) {
        tickerSet.add(ticker);
      }
    }
    for (const [pat, ticker] of COMPANY_TO_TICKER) {
      if (pat.test(step)) {
        tickerSet.add(ticker);
      }
    }
    const fyMatches = step.match(/\b(?:FY\s*)?(20\d{2})\b/gi) ?? [];
    for (const rawFy of fyMatches) {
      const year = Number.parseInt(rawFy.replace(/\D/g, ''), 10);
      if (year >= 2000 && year <= 2040) {
        fySet.add(year);
      }
    }
    const formMatches = step.match(/\b10-[KQ](?:\/A)?\b/gi) ?? [];
    for (const rawForm of formMatches) {
      formSet.add(rawForm.toUpperCase());
    }
  }

  return {
    tickers: Array.from(tickerSet).sort(),
    fiscal_years: Array.from(fySet).sort((a, b) => a - b),
    forms: Array.from(formSet).sort(),
  };
}

export function formatScopeThreadTitle(
  scope: NormalizedScope,
  fallbackTitle: string,
): string {
  const parts: string[] = [];
  if (scope.tickers.length > 0) {
    parts.push(scope.tickers.join(', '));
  }
  if (scope.fiscal_years.length === 1) {
    parts.push(`FY${scope.fiscal_years[0]}`);
  } else if (scope.fiscal_years.length > 1) {
    const first = scope.fiscal_years[0];
    const last = scope.fiscal_years[scope.fiscal_years.length - 1];
    parts.push(`FY${first}–FY${last}`);
  }
  if (scope.forms.length > 0) {
    parts.push(scope.forms.join('/'));
  }
  return parts.length > 0 ? parts.join(' · ') : fallbackTitle;
}

export function isThreadVisibleInSidebar(thread: {
  title: string;
  has_answered_turn?: boolean;
}): boolean {
  if (thread.has_answered_turn === false) return false;
  if (thread.title.trim().toLowerCase() === 'new conversation') return false;
  return true;
}

export type ThreadRecencyBucket = 'Today' | 'Yesterday' | 'Older';

export interface GroupedThreads<T extends { updated_at: string }> {
  label: ThreadRecencyBucket;
  items: T[];
}

export function groupThreadsByRecency<T extends { updated_at: string }>(
  threads: readonly T[],
  now: Date = new Date(),
): GroupedThreads<T>[] {
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const startOfYesterday = startOfToday - 86_400_000;

  const buckets: Record<ThreadRecencyBucket, T[]> = {
    Today: [],
    Yesterday: [],
    Older: [],
  };

  for (const thread of threads) {
    const parsed = Date.parse(thread.updated_at);
    if (!Number.isFinite(parsed) || parsed < startOfYesterday) {
      buckets.Older.push(thread);
    } else if (parsed >= startOfToday) {
      buckets.Today.push(thread);
    } else {
      buckets.Yesterday.push(thread);
    }
  }

  return (['Today', 'Yesterday', 'Older'] as const)
    .filter((label) => buckets[label].length > 0)
    .map((label) => ({ label, items: buckets[label] }));
}
