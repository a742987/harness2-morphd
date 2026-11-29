import type { ProviderPrice } from "./types";

// Display-only mirror of morphd/consumer/providers.py:estimate_analysis_usd, which
// clamps the analysis input window to 2k-60k tokens and caps output at 4k per call.
// Enforcement stays in the engine; the UI only renders the documented range so the
// PRD §9 preset cards can show "预计成本范围" instead of a single figure.
export const ESTIMATE_INPUT_TOKENS_LOW = 2_000;
export const ESTIMATE_INPUT_TOKENS_HIGH = 60_000;
export const ESTIMATE_OUTPUT_TOKENS = 4_000;

export function estimateCostRange(
  price: ProviderPrice | null | undefined,
  maxOutput = ESTIMATE_OUTPUT_TOKENS,
): [number, number] | null {
  if (!price) return null;
  const perCall = price.per_call_usd || 0;
  const input = price.input_per_million || 0;
  const output = price.output_per_million || 0;
  if (input <= 0 && output <= 0 && perCall <= 0) return null;
  const outTokens = Math.min(Math.max(maxOutput || ESTIMATE_OUTPUT_TOKENS, 64), ESTIMATE_OUTPUT_TOKENS);
  const at = (inputTokens: number) =>
    (inputTokens * input + outTokens * output) / 1_000_000 + perCall;
  const low = at(ESTIMATE_INPUT_TOKENS_LOW);
  const high = at(ESTIMATE_INPUT_TOKENS_HIGH);
  return [Math.min(low, high), Math.max(low, high)];
}

// Documented provider-test budget cap: min(per_job, $0.05). The engine hard-gates
// the test call; the UI shows the cap before the test runs.
export const PROVIDER_TEST_CAP_USD = 0.05;

export function providerTestCapUsd(perJobUsd?: number | null): number {
  const job = Number(perJobUsd);
  if (!Number.isFinite(job) || job <= 0) return PROVIDER_TEST_CAP_USD;
  return Math.min(job, PROVIDER_TEST_CAP_USD);
}
