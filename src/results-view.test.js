import test from "node:test";
import assert from "node:assert/strict";
import {
  facetValues,
  filterResults,
  groupByRun,
  nextSort,
  resultKey,
  sortResults,
  toggleRating,
} from "./results-view.js";
import { isFailure } from "./stats.js";

const rows = [
  { ts: 1, run_id: "r1", provider: "A", provider_id: "a", model: "gpt", challenge: "anim-walk", status: "ok", latency_ms: 300, rating: 4, prompt: "walk" },
  { ts: 2, run_id: "r1", provider: "B", provider_id: "b", model: "claude", challenge: "anim-walk", status: "error", error: "HTTP 429", prompt: "walk" },
  { ts: 3, run_id: "r2", provider: "A", provider_id: "a", model: "gpt", status: "cancelled", latency_ms: null, prompt: "hello" },
  { ts: 0, provider: "Old", latency_ms: 100, prompt: "legacy" },
];

test("cancelled counts as a failure, records without status as success", () => {
  assert.equal(isFailure({ status: "cancelled" }), true);
  assert.equal(isFailure({ status: "error" }), true);
  assert.equal(isFailure({ status: "ok" }), false);
  assert.equal(isFailure({}), false);
});

test("filters combine and blank filters match everything", () => {
  assert.equal(filterResults(rows).length, 4);
  assert.deepEqual(filterResults(rows, { provider: "A" }).map((r) => r.ts), [1, 3]);
  assert.deepEqual(filterResults(rows, { challenge: "custom" }).map((r) => r.ts), [3, 0]);
  assert.deepEqual(filterResults(rows, { status: "ok" }).map((r) => r.ts), [1, 0]);
  assert.deepEqual(filterResults(rows, { status: "failed" }).map((r) => r.ts), [2, 3]);
  assert.deepEqual(filterResults(rows, { status: "rated" }).map((r) => r.ts), [1]);
  assert.deepEqual(filterResults(rows, { provider: "A", status: "ok" }).map((r) => r.ts), [1]);
  assert.deepEqual(filterResults(rows, { text: "CLAUDE" }).map((r) => r.ts), [2]);
});

test("sorting puts missing values last in both directions", () => {
  assert.deepEqual(sortResults(rows, { key: "latency_ms", dir: "asc" }).map((r) => r.ts), [0, 1, 2, 3]);
  assert.deepEqual(sortResults(rows, { key: "latency_ms", dir: "desc" }).map((r) => r.ts).slice(0, 2), [1, 0]);
  assert.deepEqual(sortResults(rows, { key: "provider", dir: "asc" }).map((r) => r.provider), ["A", "A", "B", "Old"]);
  assert.deepEqual(sortResults(rows).map((r) => r.ts), [3, 2, 1, 0]);
});

test("sorting does not mutate its input", () => {
  const copy = [...rows];
  sortResults(rows, { key: "ts", dir: "asc" });
  assert.deepEqual(rows, copy);
});

test("nextSort flips the active column and resets a new one", () => {
  assert.deepEqual(nextSort({ key: "ts", dir: "desc" }, "ts"), { key: "ts", dir: "asc" });
  assert.deepEqual(nextSort({ key: "ts", dir: "asc" }, "tps"), { key: "tps", dir: "desc" });
});

test("groups by run, newest first, legacy records alone", () => {
  const groups = groupByRun(rows);
  assert.deepEqual(groups.map((g) => g.run_id), ["r2", "r1", null]);
  assert.deepEqual(groups[1].records.map((r) => r.provider), ["A", "B"]);
  assert.equal(groups[1].challenge, "anim-walk");
});

test("facets list providers and challenges, with custom for none", () => {
  assert.deepEqual(facetValues(rows), {
    providers: ["A", "B", "Old"],
    challenges: ["anim-walk", "custom"],
  });
});

test("result key falls back to the name for old records", () => {
  assert.deepEqual(resultKey(rows[3]), { ts: 0, provider_id: null, provider: "Old" });
});

test("clicking the same star clears the rating", () => {
  assert.equal(toggleRating(3, 3), null);
  assert.equal(toggleRating(null, 5), 5);
  assert.equal(toggleRating(2, 4), 4);
});
