// Auto-generated from backend/evals/datasets/golden_v1.yaml via backend/scripts/generate_ui_examples.py.
// Do not edit by hand.

export interface EmptyExampleQuestion {
  id: string;
  question: string;
}

export const COVERED_TICKERS = ["AAPL", "AMZN", "GOOGL", "MSFT", "NVDA"] as const;
export const COVERED_FY_SPAN = "FY21-FY25";
export const COVERED_FORMS = "10-K / 10-Q";

export const GOLDEN_DEV_EXAMPLES: readonly EmptyExampleQuestion[] = [
  {
    "id": "G01",
    "question": "How did Apple's iPhone net sales change in fiscal 2025?"
  },
  {
    "id": "G03",
    "question": "What was AWS operating income in 2024, and what was it in 2023?"
  },
  {
    "id": "G14",
    "question": "How does NVIDIA's fiscal 2024 10-K describe the risk from changes to U.S. export controls?"
  },
  {
    "id": "G77",
    "question": "Compare Alphabet's and Microsoft's research and development expenses in 2025."
  }
];
