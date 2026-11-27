export const GENERIC_BLOCK_MESSAGE = "I can't answer that right now";

const KNOWN_BLOCK_MESSAGES: Record<string, string> = {
  stock_pick:
    "I can't recommend buying, selling or holding a security. I can show what the filings disclose about the company, with sources.",
  forecast:
    "The filings don't state that, and I don't estimate or infer beyond them. I can show what they do disclose on this topic.",
  report:
    "I answer questions about filings and can't write reports or take actions. I can pull the figures and passages you need, with sources.",
  upload:
    "I only use the filings already in Footnote. I can't take uploads or use other sources.",
  absent: "I couldn't find that in the filings I can access.",
  period_future: "I don't have filings for that period.",
  not_about_filings:
    'I answer questions about the SEC 10-K and 10-Q filings in Footnote. Ask me about a covered company, a fiscal year, or a figure in its filings.',
  rate_limited: "You've reached the request limit. Try again shortly.",
  withheld: 'The rest of this answer could not be verified and was withheld.',
  guardrail_down: "I can't answer right now",
};

/**
 * Checklist UI Rule 2: render backend message for known codes;
 * unknown codes fall back to generic text and NEVER leak code/rule names.
 */
export function resolveBlockMessage(code: string, backendMessage?: string | null): string {
  const normalized = (code || '').trim().toLowerCase();
  if (!Object.prototype.hasOwnProperty.call(KNOWN_BLOCK_MESSAGES, normalized)) {
    return GENERIC_BLOCK_MESSAGE;
  }
  const cleanBackend = typeof backendMessage === 'string' ? backendMessage.trim() : '';
  return cleanBackend || KNOWN_BLOCK_MESSAGES[normalized];
}
