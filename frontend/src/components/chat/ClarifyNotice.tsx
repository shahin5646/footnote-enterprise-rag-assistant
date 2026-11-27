import React, { useState } from 'react';
import { HelpCircle } from 'lucide-react';
import { Button } from '@/components/ui/button';

export interface ClarifyNoticeProps {
  question: string;
  companies?: string[];
  fiscalYears?: number[];
  onSelectClarification?: (selection: string) => void;
}

const DEFAULT_FY_CHIPS = [2021, 2022, 2023, 2024, 2025];

export function ClarifyNotice({
  question,
  companies = [],
  fiscalYears = [],
  onSelectClarification,
}: ClarifyNoticeProps): React.ReactElement {
  const [selectedCompanies, setSelectedCompanies] = useState<string[]>([]);
  const [selectedYears, setSelectedYears] = useState<number[]>([]);

  const fyOptions = fiscalYears.length > 0 ? fiscalYears : DEFAULT_FY_CHIPS;
  const hasChipControls = companies.length > 0 || fyOptions.length > 0;

  const toggleCompany = (ticker: string): void => {
    setSelectedCompanies((prev) =>
      prev.includes(ticker) ? prev.filter((t) => t !== ticker) : [...prev, ticker],
    );
  };

  const toggleYear = (fy: number): void => {
    setSelectedYears((prev) =>
      prev.includes(fy) ? prev.filter((y) => y !== fy) : [...prev, fy],
    );
  };

  const handleApply = (): void => {
    if (!onSelectClarification) return;
    const parts: string[] = [];
    if (selectedCompanies.length > 0) parts.push(selectedCompanies.join(', '));
    if (selectedYears.length > 0) {
      parts.push(selectedYears.map((y) => `FY${y}`).join(', '));
    }
    if (parts.length > 0) {
      onSelectClarification(parts.join(' '));
    }
  };

  return (
    <div
      role="status"
      data-testid="clarify-notice"
      aria-label={question}
      className="flex items-start gap-2.5 rounded-lg border border-sky-300 bg-sky-50/90 px-3.5 py-2.5 text-sm text-sky-950 dark:border-sky-800 dark:bg-sky-950/40 dark:text-sky-100"
    >
      <HelpCircle className="mt-0.5 h-4 w-4 shrink-0 text-sky-700 dark:text-sky-300" aria-hidden="true" />
      <div className="flex-1 space-y-2">
        <p className="text-xs font-semibold uppercase tracking-wide text-sky-800 dark:text-sky-300">
          Clarification needed
        </p>

        {hasChipControls && (
          <div className="space-y-2 text-xs">
            {companies.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Select company">
                <span className="font-medium text-sky-900 dark:text-sky-200">Company:</span>
                {companies.map((ticker) => {
                  const active = selectedCompanies.includes(ticker);
                  return (
                    <button
                      key={ticker}
                      type="button"
                      aria-pressed={active}
                      onClick={() => toggleCompany(ticker)}
                      className={`rounded-full border px-2.5 py-0.5 font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600 ${
                        active
                          ? 'border-sky-700 bg-sky-700 text-white dark:border-sky-400 dark:bg-sky-400 dark:text-slate-950'
                          : 'border-sky-300 bg-white text-sky-900 hover:bg-sky-100 dark:border-sky-700 dark:bg-slate-900 dark:text-sky-100 dark:hover:bg-sky-900/50'
                      }`}
                    >
                      {ticker}
                    </button>
                  );
                })}
              </div>
            )}

            <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Select fiscal year">
              <span className="font-medium text-sky-900 dark:text-sky-200">Fiscal year:</span>
              {fyOptions.map((fy) => {
                const active = selectedYears.includes(fy);
                return (
                  <button
                    key={fy}
                    type="button"
                    aria-pressed={active}
                    onClick={() => toggleYear(fy)}
                    className={`rounded-full border px-2.5 py-0.5 font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-600 ${
                      active
                        ? 'border-sky-700 bg-sky-700 text-white dark:border-sky-400 dark:bg-sky-400 dark:text-slate-950'
                        : 'border-sky-300 bg-white text-sky-900 hover:bg-sky-100 dark:border-sky-700 dark:bg-slate-900 dark:text-sky-100 dark:hover:bg-sky-900/50'
                    }`}
                  >
                    FY{fy}
                  </button>
                );
              })}
            </div>

            {onSelectClarification && (selectedCompanies.length > 0 || selectedYears.length > 0) && (
              <div>
                <Button type="button" size="sm" variant="outline" onClick={handleApply}>
                  Apply selection
                </Button>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
