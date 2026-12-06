export function median(values) {
  const sorted = values
    .filter((v) => v != null && Number.isFinite(v))
    .sort((a, b) => a - b);
  if (!sorted.length) return null;
  const mid = sorted.length >> 1;
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

// Older records have no status field; they only ever logged successes.
// "cancelled" keeps partial output but must stay out of the medians.
export const isFailure = (record) => record.status != null && record.status !== "ok";

// Non-stream TPS is a whole-call average, so it stays out of the streaming median.
export function summarizeRepeats(records) {
  const ok = records.filter((r) => !isFailure(r));
  return {
    total: records.length,
    succeeded: ok.length,
    ttft_ms: median(ok.map((r) => r.ttft_ms)),
    latency_ms: median(ok.map((r) => r.latency_ms)),
    tps: median(ok.filter((r) => r.streamed !== false).map((r) => r.tps)),
  };
}

export function clampRepeat(value, max) {
  const n = Math.trunc(Number(value));
  if (!Number.isFinite(n) || n < 1) return 1;
  return Math.min(n, max);
}

// Blank means "don't send it", so the provider's own default applies.
export function parseRunParams(maxTokensText, temperatureText, seedText = "") {
  const maxText = String(maxTokensText).trim();
  const tempText = String(temperatureText).trim();
  const max_tokens = maxText === "" ? null : Number(maxText);
  const temperature = tempText === "" ? null : Number(tempText);
  if (max_tokens !== null && (!Number.isInteger(max_tokens) || max_tokens < 1)) {
    throw new Error("max_tokens 必須是正整數");
  }
  if (temperature !== null && (!Number.isFinite(temperature) || temperature < 0)) {
    throw new Error("temperature 必須是不小於 0 的數字");
  }
  const seed = String(seedText).trim();
  if (seed && !Number.isSafeInteger(Number(seed))) {
    throw new Error("seed 必須是安全範圍內的整數");
  }
  return seed ? { max_tokens, temperature, seed: Number(seed) } : { max_tokens, temperature };
}
