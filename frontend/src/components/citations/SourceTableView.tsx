import React from 'react';
import type { ParsedSourceTable, TableMatchResult } from './sourceHighlight';

export interface SourceTableViewProps {
  table: ParsedSourceTable;
  matches: TableMatchResult;
  highlightRef: React.RefObject<HTMLElement>;
}

export function SourceTableView({
  table,
  matches,
  highlightRef,
}: SourceTableViewProps): React.ReactElement {
  const { headers, bodyRows } = table;
  const { matchedRowIndices, matchedCellCoords } = matches;
  let refAssigned = false;

  return (
    <div className="w-full overflow-x-auto rounded border border-slate-200 dark:border-slate-700">
      <table className="min-w-max w-full border-collapse text-left text-xs">
        <thead className="bg-slate-100 dark:bg-slate-800">
          {headers && (
            <tr>
              {headers.map((cell, ci) => (
                <th
                  key={ci}
                  className={
                    ci === 0
                      ? 'sticky left-0 z-10 border-b border-r border-slate-200 bg-slate-100 px-2.5 py-2 font-semibold whitespace-nowrap dark:border-slate-700 dark:bg-slate-800'
                      : 'border-b border-slate-200 px-2.5 py-2 font-semibold whitespace-nowrap dark:border-slate-700'
                  }
                >
                  {cell}
                </th>
              ))}
            </tr>
          )}
        </thead>
        <tbody>
          {bodyRows.map((row, ri) => {
            const rowHighlighted = matchedRowIndices.has(ri);
            const attachRowRef = rowHighlighted && matchedCellCoords.size === 0 && !refAssigned;
            if (attachRowRef) refAssigned = true;

            return (
              <tr
                key={ri}
                ref={attachRowRef ? (highlightRef as React.RefObject<HTMLTableRowElement>) : undefined}
                data-testid={rowHighlighted ? 'cited-row-highlight' : undefined}
                className={
                  rowHighlighted
                    ? 'border-b border-amber-300 bg-amber-50/90 last:border-b-0 dark:border-amber-800/70 dark:bg-amber-950/35'
                    : 'border-b border-slate-100 last:border-b-0 dark:border-slate-800'
                }
              >
                {row.map((cell, ci) => {
                  const cellMatched = matchedCellCoords.has(`${ri}:${ci}`);
                  const attachCellRef = cellMatched && !refAssigned;
                  if (attachCellRef) refAssigned = true;
                  const stickyCls =
                    ci === 0
                      ? rowHighlighted
                        ? 'sticky left-0 z-10 border-r border-amber-200 bg-amber-50 dark:border-amber-800/70 dark:bg-amber-950/70'
                        : 'sticky left-0 z-10 border-r border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900'
                      : '';

                  return (
                    <td
                      key={ci}
                      ref={
                        attachCellRef
                          ? (highlightRef as React.RefObject<HTMLTableCellElement>)
                          : undefined
                      }
                      data-testid={cellMatched ? 'cited-cell-highlight' : undefined}
                      className={`px-2.5 py-1.5 font-mono text-[11px] whitespace-nowrap ${stickyCls} ${
                        cellMatched
                          ? 'bg-amber-200/90 font-semibold text-slate-950 ring-1 ring-inset ring-amber-500 dark:bg-amber-500/35 dark:text-amber-50 dark:ring-amber-400'
                          : ''
                      }`}
                    >
                      {cell}
                    </td>
                  );
                })}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
