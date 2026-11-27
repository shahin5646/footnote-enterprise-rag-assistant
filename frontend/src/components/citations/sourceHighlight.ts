export interface TableMatchResult {
  matchedRowIndices: Set<number>;
  matchedCellCoords: Set<string>;
}

export interface ParsedSourceTable {
  headers: string[] | undefined;
  bodyRows: string[][];
}

export interface InlineMatchSlices {
  before: string;
  match: string;
  after: string;
}

export function normalizeForMatch(value: string): string {
  return value.replace(/\s+/g, ' ').trim().toLowerCase();
}

export function doesTextMatchSpan(candidate: string, quoteSpan: string): boolean {
  const normSpan = normalizeForMatch(quoteSpan);
  if (!normSpan) return false;
  return normalizeForMatch(candidate).includes(normSpan);
}

export function parseMarkdownTable(text: string): ParsedSourceTable | null {
  const rows = text
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean);
  if (!rows.some((row) => row.includes('|'))) return null;

  const parsed = rows
    .filter((row) => !/^\|?[\s:-]+\|?$/.test(row))
    .map((row) =>
      row
        .split('|')
        .map((cell) => cell.trim())
        .filter(
          (_, idx, arr) =>
            !(idx === 0 && row.startsWith('|')) && !(idx === arr.length - 1 && row.endsWith('|')),
        ),
    );
  return { headers: parsed[0], bodyRows: parsed.slice(1) };
}

export function findTableMatches(parsedRows: string[][], quoteSpan: string): TableMatchResult {
  const matchedRowIndices = new Set<number>();
  const matchedCellCoords = new Set<string>();
  const normSpan = normalizeForMatch(quoteSpan);
  if (!normSpan) return { matchedRowIndices, matchedCellCoords };

  parsedRows.forEach((row, ri) => {
    let rowHasCellMatch = false;
    row.forEach((cell, ci) => {
      if (doesTextMatchSpan(cell, quoteSpan)) {
        rowHasCellMatch = true;
        matchedRowIndices.add(ri);
        matchedCellCoords.add(`${ri}:${ci}`);
      }
    });
    if (!rowHasCellMatch && doesTextMatchSpan(row.join(' '), quoteSpan)) {
      matchedRowIndices.add(ri);
    }
  });
  return { matchedRowIndices, matchedCellCoords };
}

export function splitInlineHighlight(text: string, quoteSpan: string): InlineMatchSlices | null {
  const cleanSpan = quoteSpan.trim();
  if (!cleanSpan) return null;

  const escaped = cleanSpan.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/\s+/g, '\\s+');
  const match = new RegExp(escaped, 'i').exec(text);
  if (!match || match.index === undefined) return null;

  const start = match.index;
  const end = start + match[0].length;
  return {
    before: text.slice(0, start),
    match: text.slice(start, end),
    after: text.slice(end),
  };
}
