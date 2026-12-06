import test from "node:test";
import assert from "node:assert/strict";
import { clampRepeat, median, parseRunParams, summarizeRepeats } from "./stats.js";

test("median handles odd, even, empty and missing values", () => {
  assert.equal(median([3, 1, 2]), 2);
  assert.equal(median([4, 1, 2, 3]), 2.5);
  assert.equal(median([]), null);
  assert.equal(median([null, undefined, 5]), 5);
});

test("summary leaves failures out of the medians but counts them", () => {
  const s = summarizeRepeats([
    { status: "ok", ttft_ms: 100, latency_ms: 1000, tps: 50, streamed: true },
    { status: "error", error: "HTTP 429" },
    { status: "ok", ttft_ms: 300, latency_ms: 3000, tps: 70, streamed: true },
  ]);
  assert.deepEqual(s, { total: 3, succeeded: 2, ttft_ms: 200, latency_ms: 2000, tps: 60 });
});

test("non-stream TPS stays out of the median, but its latency counts", () => {
  const s = summarizeRepeats([
    { status: "ok", ttft_ms: null, latency_ms: 2000, tps: 999, streamed: false },
    { status: "ok", ttft_ms: 100, latency_ms: 1000, tps: 50, streamed: true },
  ]);
  assert.equal(s.tps, 50);
  assert.equal(s.latency_ms, 1500);
});

test("records without a status count as successes", () => {
  assert.equal(summarizeRepeats([{ latency_ms: 10 }]).succeeded, 1);
});

test("repeat count is clamped to a safe range", () => {
  assert.equal(clampRepeat("3", 20), 3);
  assert.equal(clampRepeat("999", 20), 20);
  assert.equal(clampRepeat("0", 20), 1);
  assert.equal(clampRepeat("", 20), 1);
  assert.equal(clampRepeat("abc", 20), 1);
  assert.equal(clampRepeat("2.9", 20), 2);
});

test("blank parameters stay unset, including a real zero temperature", () => {
  assert.deepEqual(parseRunParams("", " "), { max_tokens: null, temperature: null });
  assert.deepEqual(parseRunParams("256", "0"), { max_tokens: 256, temperature: 0 });
});

test("invalid parameters are rejected", () => {
  assert.throws(() => parseRunParams("0", ""));
  assert.throws(() => parseRunParams("1.5", ""));
  assert.throws(() => parseRunParams("", "-1"));
  assert.throws(() => parseRunParams("", "hot"));
});

test("seed zero is preserved and unsafe or fractional seeds are rejected", () => {
  assert.deepEqual(parseRunParams("", "", "0"), { max_tokens: null, temperature: null, seed: 0 });
  assert.throws(() => parseRunParams("", "", "1.25"));
  assert.throws(() => parseRunParams("", "", "9007199254740993"));
});
