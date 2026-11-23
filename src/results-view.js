import { isFailure } from "./stats.js";

// What the backend needs to find one logged call again (see storage.rs ResultKey).
export const resultKey = (r) => ({
  ts: r.ts,
  provider_id: r.provider_id ?? null,
  provider: r.provider,
});

export const statusOf = (r) => r.status ?? "ok";

export const EMPTY_FILTERS = { provider: "", challenge: "", status: "", text: "" };

// "" means "any". challenge "custom" matches runs without a built-in challenge.
export function filterResults(results, filters = EMPTY_FILTERS) {
  const text = (filters.text ?? "").trim().toLowerCase();
  return results.filter((r) => {
    if (filters.provider && r.provider !== filters.provider) return false;
    if (filters.challenge) {
      const c = r.challenge ?? "custom";
      if (c !== filters.challenge) return false;
    }
    if (filters.status === "ok" && isFailure(r)) return false;
    if (filters.status === "failed" && !isFailure(r)) return false;
    if (filters.status === "rated" && r.rating == null) return false;
    if (filters.status === "unrated" && r.rating != null) return false;
    if (text) {
      const hay = `${r.provider ?? ""} ${r.model ?? ""} ${r.prompt ?? ""}`.toLowerCase();
      if (!hay.includes(text)) return false;
    }
    return true;
  });
}

// Missing values always sink to the bottom, whichever way the sort goes.
export function sortResults(results, { key = "ts", dir = "desc" } = {}) {
  const sign = dir === "asc" ? 1 : -1;
  return [...results].sort((a, b) => {
    const x = a[key];
    const y = b[key];
    const xMissing = x == null || x === "";
    const yMissing = y == null || y === "";
    if (xMissing || yMissing) return xMissing === yMissing ? 0 : xMissing ? 1 : -1;
    const cmp =
      typeof x === "number" && typeof y === "number"
        ? x - y
        : String(x).localeCompare(String(y));
    return cmp * sign;
  });
}

// Clicking the active column flips it; a new column starts descending.
export const nextSort = (current, key) =>
  current.key === key
    ? { key, dir: current.dir === "desc" ? "asc" : "desc" }
    : { key, dir: "desc" };

// One group per run, newest run first; within a run, provider then repeat.
// Records from before run ids existed each form their own group.
export function groupByRun(results) {
  const groups = new Map();
  for (const r of results) {
    const id = r.run_id ?? `single:${r.ts}:${r.provider_id ?? r.provider}`;
    if (!groups.has(id)) {
      groups.set(id, { run_id: r.run_id ?? null, ts: r.ts, prompt: r.prompt, challenge: r.challenge ?? null, records: [] });
    }
    const g = groups.get(id);
    g.ts = Math.min(g.ts, r.ts);
    g.records.push(r);
  }
  return [...groups.values()]
    .map((g) => ({
      ...g,
      records: g.records.sort(
        (a, b) =>
          String(a.provider).localeCompare(String(b.provider)) || (a.repeat ?? 0) - (b.repeat ?? 0)
      ),
    }))
    .sort((a, b) => b.ts - a.ts);
}

export function facetValues(results) {
  const providers = new Set();
  const challenges = new Set();
  for (const r of results) {
    if (r.provider) providers.add(r.provider);
    challenges.add(r.challenge ?? "custom");
  }
  return { providers: [...providers].sort(), challenges: [...challenges].sort() };
}

// Clicking the current rating again clears it.
export const toggleRating = (current, clicked) => (current === clicked ? null : clicked);
