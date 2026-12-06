import { Channel, invoke } from "@tauri-apps/api/core";
import { clampRepeat, isFailure, parseRunParams, summarizeRepeats } from "./stats.js";
import {
  CHALLENGES,
  DEFAULT_SUBJECT,
  buildPrompt,
  extractSvg,
  svgDataUrl,
} from "./challenges.js";
import {
  facetValues,
  filterResults,
  groupByRun,
  nextSort,
  resultKey,
  sortResults,
  statusOf,
  toggleRating,
} from "./results-view.js";

// ---- state ----

// The DeepSeek Messages preset uses its native /v1/messages route.
const PRESETS = [
  { id: "openai", label: "OpenAI", baseUrl: "https://api.openai.com/v1" },
  { id: "openrouter", label: "OpenRouter", baseUrl: "https://openrouter.ai/api/v1" },
  // Anthropic's OpenAI compatibility layer, not the native /v1/messages API.
  { id: "anthropic", label: "Anthropic (OpenAI 相容層)", baseUrl: "https://api.anthropic.com/v1" },
  { id: "deepseek", label: "DeepSeek", baseUrl: "https://api.deepseek.com/v1" },
  { id: "deepseek-messages", label: "DeepSeek (Anthropic Messages)", baseUrl: "https://api.deepseek.com/anthropic" },
  { id: "qwen", label: "Qwen (DashScope)", baseUrl: "https://dashscope-intl.aliyuncs.com/compatible-mode/v1" },
  { id: "kimi", label: "Kimi (Moonshot)", baseUrl: "https://api.moonshot.ai/v1" },
  { id: "zhipu", label: "Zhipu GLM", baseUrl: "https://open.bigmodel.cn/api/paas/v4" },
  { id: "groq", label: "Groq", baseUrl: "https://api.groq.com/openai/v1" },
  { id: "mistral", label: "Mistral", baseUrl: "https://api.mistral.ai/v1" },
  { id: "xai", label: "xAI (Grok)", baseUrl: "https://api.x.ai/v1" },
];

const MAX_REPEAT = 20;

let providers = [];
let results = [];
let modelList = [];
let editingId = null;

// ---- helpers ----

const $ = (id) => document.getElementById(id);

const escapeHtml = (s) =>
  String(s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
  );

const fmtMs = (v) => (v == null ? "—" : `${Math.round(v)} ms`);
const fmtTok = (v, est) => (v == null ? "—" : `${v}${est ? "≈" : ""}`);
const fmtCost = (v) => (v == null ? "—" : `≈$${Number(v.toPrecision(4))}`);
// "~" marks a non-stream whole-call average, not comparable with streaming rates.
const fmtTps = (v, streamed) =>
  v == null ? "—" : `${streamed === false ? "~" : ""}${v.toFixed(1)}`;

const reportError = (e) => alert(String(e));

// ---- providers tab ----

function renderPresetOptions() {
  const select = $("preset");
  for (const preset of PRESETS) {
    const option = document.createElement("option");
    option.value = preset.id;
    option.textContent = preset.label;
    select.appendChild(option);
  }
}

function renderModelDropdown(filter) {
  const dd = $("model-dropdown");
  const f = (filter || "").toLowerCase();
  const items = modelList.filter(
    (m) =>
      m.id.toLowerCase().includes(f) ||
      (m.name || "").toLowerCase().includes(f)
  );
  dd.innerHTML = items.length
    ? items
        .slice(0, 300)
        .map(
          (m, i) =>
            `<div class="model-item" data-i="${i}"><span>${escapeHtml(m.id)}${
              m.name ? ` · ${escapeHtml(m.name)}` : ""
            }</span><span class="price">${
              m.price_input || m.price_output
                ? `$${m.price_input.toFixed(2)}/$${m.price_output.toFixed(2)}`
                : ""
            }</span></div>`
        )
        .join("")
    : `<div class="model-item">無結果</div>`;
  dd.querySelectorAll(".model-item[data-i]").forEach((el) => {
    el.onclick = () => selectModel(items[+el.dataset.i]);
  });
}

function selectModel(m) {
  $("p-model").value = m.id;
  if (!$("p-name").value.trim()) $("p-name").value = m.name || m.id;
  $("p-price-in").value = m.price_input || "";
  $("p-price-out").value = m.price_output || "";
  $("model-dropdown").classList.remove("visible");
}

function clearProviderForm() {
  ["p-name", "p-key", "p-model", "p-price-in", "p-price-out"].forEach(
    (id) => ($(id).value = "")
  );
}

function resetEndpointPrices() {
  modelList = [];
  $("model-dropdown").classList.remove("visible");
  $("p-price-in").value = "";
  $("p-price-out").value = "";
}

function startEditing(p) {
  editingId = p.id;
  $("preset").value = "";
  $("p-name").value = p.name;
  $("p-base").value = p.base_url;
  $("p-key").value = "";
  $("p-key").placeholder = p.api_key ? `留空沿用已存的 key（${p.api_key}）` : "API Key";
  $("p-model").value = p.model;
  $("p-price-in").value = p.price_input || "";
  $("p-price-out").value = p.price_output || "";
  $("add-provider").textContent = "儲存修改";
  $("cancel-edit").classList.remove("hidden");
  $("p-model").focus();
}

function stopEditing() {
  editingId = null;
  clearProviderForm();
  $("p-key").placeholder = "API Key";
  $("add-provider").textContent = "新增 Provider";
  $("cancel-edit").classList.add("hidden");
}

function renderProviders() {
  const list = $("provider-list");
  list.innerHTML = "";
  for (const p of providers) {
    const li = document.createElement("li");
    const price =
      p.price_input || p.price_output
        ? ` · $${p.price_input}/$${p.price_output} per 1M`
        : "";
    li.innerHTML = `<b>${escapeHtml(p.name)}</b> <code>${escapeHtml(p.model)}</code> @ ${escapeHtml(p.base_url)}${price}`;

    const edit = document.createElement("button");
    edit.textContent = "編輯";
    edit.onclick = () => startEditing(p);

    const duplicate = document.createElement("button");
    duplicate.textContent = "複製";
    duplicate.onclick = async () => {
      try {
        const copy = await invoke("duplicate_provider", {
          id: p.id,
          newId: crypto.randomUUID(),
        });
        await refreshProviders();
        startEditing(copy);
      } catch (e) {
        reportError(e);
      }
    };

    const del = document.createElement("button");
    del.textContent = "刪除";
    del.className = "danger";
    del.onclick = async () => {
      try {
        await invoke("delete_provider", { id: p.id });
        if (editingId === p.id) stopEditing();
        await refreshProviders();
      } catch (e) {
        reportError(e);
      }
    };

    li.append(edit, duplicate, del);
    list.appendChild(li);
  }
}

// Keeps the ticked boxes when the provider list changes.
function renderRunProviders() {
  const box = $("run-providers");
  const ticked = new Set(
    [...box.querySelectorAll("input:checked")].map((i) => i.value)
  );
  box.innerHTML = "";
  for (const p of providers) {
    const label = document.createElement("label");
    label.innerHTML = `<input type="checkbox" value="${escapeHtml(p.id)}"> ${escapeHtml(p.name)}`;
    label.querySelector("input").checked = ticked.has(p.id);
    box.appendChild(label);
  }
  updateBatteryButton();
}

async function refreshProviders() {
  providers = await invoke("list_providers");
  renderProviders();
  renderRunProviders();
}

async function saveProvider() {
  const provider = {
    id: editingId ?? crypto.randomUUID(),
    name: $("p-name").value.trim(),
    base_url: $("p-base").value.trim(),
    api_key: $("p-key").value.trim(),
    model: $("p-model").value.trim(),
    price_input: parseFloat($("p-price-in").value) || 0,
    price_output: parseFloat($("p-price-out").value) || 0,
  };
  if (!provider.name || !provider.base_url || !provider.model) {
    return alert("名稱 / Base URL / Model ID 必填");
  }
  try {
    await invoke("save_provider", { provider });
    stopEditing();
    await refreshProviders();
  } catch (e) {
    reportError(e);
  }
}

async function listModels() {
  const baseUrl = $("p-base").value.trim();
  const apiKey = $("p-key").value.trim();
  if (!baseUrl) return alert("先填 Base URL");
  try {
    modelList = await invoke("fetch_models", {
      baseUrl,
      apiKey,
      providerId: editingId,
    });
    renderModelDropdown($("p-model").value);
    $("model-dropdown").classList.add("visible");
  } catch (e) {
    reportError(e);
  }
}

async function fetchPrice() {
  const model = $("p-model").value.trim();
  const base = $("p-base").value.trim().replace(/\/+$/, "");
  if (base !== "https://openrouter.ai/api/v1") return alert("OpenRouter 價格只適用於 OpenRouter 端點。");
  if (!model) return alert("先填 Model ID（OpenRouter 格式，例如 openai/gpt-4o）");
  try {
    const [pin, pout] = await invoke("fetch_price", { model });
    if (model !== $("p-model").value.trim() || base !== $("p-base").value.trim().replace(/\/+$/, "")) return;
    $("p-price-in").value = pin;
    $("p-price-out").value = pout;
  } catch (e) {
    reportError(e);
  }
}

// ---- run tab ----

function renderChallengeOptions() {
  const select = $("challenge");
  for (const c of CHALLENGES) {
    const option = document.createElement("option");
    option.value = c.id;
    option.textContent = c.label;
    select.appendChild(option);
  }
}

const challengeLabel = (id) =>
  !id || id === "custom"
    ? "自訂 prompt"
    : CHALLENGES.find((c) => c.id === id)?.label ?? id;

// Picking a built-in challenge (or editing the subject) rewrites the
// prompt box; "自訂 prompt" leaves whatever is there untouched.
function applyChallenge() {
  const prompt = buildPrompt($("challenge").value, $("subject").value);
  if (prompt !== null) $("prompt").value = prompt;
}

function metricsLine(r) {
  return `TTFT ${fmtMs(r.ttft_ms)} · 首內容 ${fmtMs(r.first_content_ms)} · 總計 ${fmtMs(r.latency_ms)} ·
    ${fmtTok(r.prompt_tokens)}→${fmtTok(r.completion_tokens, r.tokens_estimated)} tok ·
    ${fmtTps(r.tps, r.streamed)} tok/s · ${fmtCost(r.cost_usd)}${
      r.streamed === false ? " · 非串流" : ""
    }`;
}

// Cards currently running, so "全部停止" can reach them.
const runningCards = new Set();

function createRunCard(provider, repeat) {
  const div = document.createElement("div");
  div.className = "card";
  div.innerHTML = `<div class="card-head"><h3>${escapeHtml(provider.name)}</h3>
      <button class="ghost small" data-action="stop">停止</button></div>
    <p class="muted live-status"></p>
    <div class="lines"></div>
    <img class="artifact hidden" alt="SVG 預覽">
    <details class="raw" open><summary>原文</summary><pre></pre></details>`;
  const card = {
    div,
    provider,
    repeat,
    records: [],
    logErrors: [],
    live: null,
    callId: null,
    stopped: false,
    frame: 0,
  };
  div.querySelector('[data-action="stop"]').onclick = () => stopCard(card);
  return card;
}

function stopCard(card) {
  card.stopped = true;
  if (card.callId) invoke("cancel_chat", { callId: card.callId }).catch(reportError);
}

// Partial output from a cancelled call is still worth looking at.
const hasOutput = (r) => !isFailure(r) || (["cancelled", "incomplete"].includes(r.status) && r.content);

function renderCardRecords(card) {
  const { div, records, repeat } = card;
  const parts = [];
  if (repeat > 1 && records.length) {
    const s = summarizeRepeats(records);
    parts.push(
      `<p class="muted">成功 ${s.succeeded}/${s.total} · 中位 TTFT ${fmtMs(s.ttft_ms)} ·
      總計 ${fmtMs(s.latency_ms)} · ${fmtTps(s.tps)} tok/s</p>`
    );
  }
  for (const r of records) {
    const prefix = repeat > 1 ? `#${r.repeat} ` : "";
    parts.push(
      isFailure(r)
        ? `<p class="error">${prefix}${escapeHtml(r.error)}</p>`
        : `<p class="muted">${prefix}${metricsLine(r)}</p>`
    );
  }
  for (const e of card.logErrors) {
    parts.push(`<p class="error">寫入紀錄失敗：${escapeHtml(e)}</p>`);
  }
  div.querySelector(".lines").innerHTML = parts.join("");

  const latest = [...records].reverse().find(hasOutput);
  const svg = latest ? extractSvg(latest.content) : null;
  const img = div.querySelector(".artifact");
  img.classList.toggle("hidden", !svg);
  if (svg) img.src = svgDataUrl(svg);
  if (!card.live) {
    div.querySelector("pre").textContent = latest?.content ?? "";
    // With a preview to look at, the source can fold away.
    div.querySelector(".raw").open = !svg;
  }
}

function renderLive(card) {
  card.frame = 0;
  const status = card.div.querySelector(".live-status");
  const pre = card.div.querySelector("pre");
  const { live } = card;
  if (!live) return;
  const secs = ((performance.now() - live.started) / 1000).toFixed(1);
  const step = card.repeat > 1 ? `${card.records.length + 1}/${card.repeat} · ` : "";
  status.textContent = live.content
    ? `${step}生成中… ${live.content.length} 字 · ${secs}s`
    : live.reasoning
      ? `${step}思考中… ${live.reasoning} 字 · ${secs}s`
      : `${step}等待回應… ${secs}s`;
  const atBottom = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 40;
  pre.textContent = live.content;
  if (atBottom) pre.scrollTop = pre.scrollHeight;
}

const scheduleLive = (card) => {
  if (!card.frame) card.frame = requestAnimationFrame(() => renderLive(card));
};

async function runOnce(card, run, base) {
  const { provider } = card;
  const record = {
    ...base,
    ts: Date.now(),
    provider_id: provider.id,
    provider: provider.name,
    prompt: run.prompt.slice(0, 120),
  };
  const live = { started: performance.now(), reasoning: 0, content: "" };
  const onEvent = new Channel();
  onEvent.onmessage = (e) => {
    if (e.kind === "reasoning") live.reasoning += e.text.length;
    else live.content += e.text;
    scheduleLive(card);
  };
  // Keeps the elapsed time ticking while nothing arrives.
  const ticker = setInterval(() => scheduleLive(card), 500);
  card.callId = crypto.randomUUID();
  card.live = live;
  card.div.querySelector(".raw").open = true;
  scheduleLive(card);
  try {
    const r = await invoke("send_chat", {
      callId: card.callId,
      providerId: provider.id,
      prompt: run.prompt,
      params: run.params,
      onEvent,
    });
    const incomplete = r.finish_reason != null && !["stop", "end_turn", "stop_sequence"].includes(r.finish_reason);
    return { ...record, ...r, status: incomplete ? "incomplete" : "ok",
      ...(incomplete ? { error: `回答未完成（${r.finish_reason}）` } : {}) };
  } catch (e) {
    const error = String(e);
    return error === "cancelled"
      ? { ...record, status: "cancelled", error: "已取消", content: live.content, model: provider.model }
      : { ...record, status: "error", error, model: provider.model };
  } finally {
    clearInterval(ticker);
    card.callId = null;
    card.live = null;
  }
}

// Repeats run one at a time per provider, so they don't compete with each other.
async function runProvider(card, run) {
  runningCards.add(card);
  try {
    for (let i = 1; i <= run.repeat && !card.stopped; i++) {
      const record = await runOnce(card, run, {
        run_id: run.id,
        repeat: i,
        repeat_total: run.repeat,
        challenge: run.challenge,
        max_tokens: run.params.max_tokens,
        temperature: run.params.temperature,
        seed: run.params.seed ?? null,
        requested_model: card.provider.model,
      });
      card.records.push(record);
      results.push(record);
      try {
        await invoke("append_result", { result: record });
      } catch (e) {
        card.logErrors.push(String(e));
      }
      renderCardRecords(card);
      renderResults();
    }
  } finally {
    runningCards.delete(card);
    card.div.querySelector('[data-action="stop"]').classList.add("hidden");
    card.div.querySelector(".live-status").textContent = card.stopped ? "已停止" : "完成";
  }
}

async function startRun() {
  const prompt = $("prompt").value;
  const selected = [...document.querySelectorAll("#run-providers input:checked")].map(
    (i) => i.value
  );
  const targets = providers.filter((p) => selected.includes(p.id));
  if (!targets.length || !prompt.trim()) return alert("勾選至少一個模型並填 prompt");

  let params;
  try {
    params = parseRunParams($("run-max-tokens").value, $("run-temperature").value, $("run-seed").value);
  } catch (e) {
    return alert(e.message);
  }
  const repeat = clampRepeat($("run-repeat").value, MAX_REPEAT);
  $("run-repeat").value = repeat;
  const run = {
    id: crypto.randomUUID(),
    prompt,
    params,
    repeat,
    challenge: $("challenge").value || null,
  };

  const out = $("run-output");
  out.innerHTML = "";
  $("run-btn").disabled = true;
  $("stop-all").classList.remove("hidden");
  try {
    await Promise.all(
      targets.map((p) => {
        const card = createRunCard(p, repeat);
        out.appendChild(card.div);
        return runProvider(card, run);
      })
    );
  } finally {
    $("run-btn").disabled = false;
    $("stop-all").classList.add("hidden");
  }
}

const stopAll = () => runningCards.forEach(stopCard);

let batteryRunning = false;

function updateBatteryButton() {
  $("battery-run").disabled = batteryRunning || !$("run-providers").querySelector("input:checked");
}

async function runBattery() {
  const ids = [...$("run-providers").querySelectorAll("input:checked")].map(el => el.value);
  if (!ids.length || batteryRunning) return;
  batteryRunning = true;
  updateBatteryButton();
  const status = $("battery-status");
  status.textContent = "評測中。每次請求結束後會保存紀錄。";
  try {
    status.textContent = await invoke("decision_battery", { ids });
  } catch (error) {
    status.textContent = String(error);
  } finally {
    batteryRunning = false;
    updateBatteryButton();
  }
}

// ---- results tab ----

let resultsView = "table";
let resultsSort = { key: "ts", dir: "desc" };

const STATUS_TEXT = { ok: "成功", error: "失敗", cancelled: "已取消", incomplete: "未完成" };
const stars = (n) => (n ? "★".repeat(n) + "☆".repeat(5 - n) : "—");

function readFilters() {
  return {
    provider: $("f-provider").value,
    challenge: $("f-challenge").value,
    status: $("f-status").value,
    text: $("f-text").value,
  };
}

// Rebuilds the options from the data but keeps the current choice.
function fillSelect(select, values, label) {
  const current = select.value;
  const first = select.options[0];
  select.replaceChildren(first);
  for (const v of values) {
    const option = document.createElement("option");
    option.value = v;
    option.textContent = label(v);
    select.appendChild(option);
  }
  select.value = values.includes(current) ? current : "";
}

function renderResults() {
  const facets = facetValues(results);
  fillSelect($("f-provider"), facets.providers, (v) => v);
  fillSelect($("f-challenge"), facets.challenges, challengeLabel);

  const shown = filterResults(results, readFilters());
  $("f-count").textContent =
    shown.length === results.length ? `${results.length} 筆` : `${shown.length} / ${results.length} 筆`;

  $("results-table").classList.toggle("hidden", resultsView !== "table");
  $("results-gallery").classList.toggle("hidden", resultsView !== "gallery");
  document
    .querySelectorAll("#view-toggle button")
    .forEach((b) => b.classList.toggle("active", b.dataset.view === resultsView));

  if (resultsView === "table") renderTable(shown);
  else renderGallery(shown);
}

function renderTable(rows) {
  document.querySelectorAll("#results-table th[data-sort]").forEach((th) => {
    const active = th.dataset.sort === resultsSort.key;
    th.classList.toggle("sorted", active);
    th.dataset.dir = active ? resultsSort.dir : "";
  });
  const tbody = document.querySelector("#results-table tbody");
  tbody.innerHTML = "";
  for (const r of sortResults(rows, resultsSort)) {
    const tr = document.createElement("tr");
    if (isFailure(r)) tr.className = "failed";
    const time = new Date(r.ts).toLocaleString();
    const run = r.run_id ? r.run_id.slice(0, 8) : "—";
    const repeat = r.repeat ? `${r.repeat}/${r.repeat_total ?? "?"}` : "—";
    tr.innerHTML = `<td>${time}</td><td>${escapeHtml(run)}</td><td>${escapeHtml(repeat)}</td>
      <td>${STATUS_TEXT[statusOf(r)] ?? escapeHtml(statusOf(r))}</td><td>${escapeHtml(r.provider)}</td>
      <td>${escapeHtml(r.model ?? "")}</td>
      <td>${fmtMs(r.ttft_ms)}</td><td>${fmtMs(r.first_content_ms)}</td><td>${fmtMs(r.latency_ms)}</td>
      <td>${fmtTok(r.prompt_tokens)}</td>
      <td>${fmtTok(r.completion_tokens, r.tokens_estimated)}</td>
      <td>${fmtTps(r.tps, r.streamed)}</td><td>${fmtCost(r.cost_usd)}</td>
      <td class="stars-text">${stars(r.rating)}</td>
      <td>${escapeHtml((r.prompt ?? "").slice(0, 40))}</td>`;
    tr.onclick = () => showDetail(r);
    tbody.appendChild(tr);
  }
}

function renderGallery(rows) {
  const box = $("results-gallery");
  box.innerHTML = "";
  if (!rows.length) {
    box.innerHTML = `<p class="muted">冇符合篩選條件嘅紀錄</p>`;
    return;
  }
  for (const group of groupByRun(rows)) {
    const section = document.createElement("section");
    section.className = "run-group";
    section.innerHTML = `<h3>${new Date(group.ts).toLocaleString()} · ${escapeHtml(
      challengeLabel(group.challenge)
    )} <span class="muted">· ${group.records.length} 個結果</span></h3>
      <p class="muted prompt-line">${escapeHtml((group.prompt ?? "").slice(0, 120))}</p>
      <div class="tiles"></div>`;
    const tiles = section.querySelector(".tiles");
    for (const r of group.records) tiles.appendChild(renderTile(r));
    box.appendChild(section);
  }
}

function renderTile(r) {
  const tile = document.createElement("div");
  tile.className = `tile${isFailure(r) ? " failed" : ""}`;
  const svg = hasOutput(r) ? extractSvg(r.content) : null;
  const repeat = r.repeat_total > 1 ? ` <span class="muted">#${r.repeat}</span>` : "";
  tile.innerHTML = `<div class="tile-head"><b>${escapeHtml(r.provider)}</b>${repeat}
      <span class="muted model">${escapeHtml(r.model ?? "")}</span></div>
    ${
      svg
        ? `<img class="artifact" alt="${escapeHtml(r.provider)} 產出嘅動圖" src="${svgDataUrl(svg)}">`
        : `<div class="no-svg ${isFailure(r) ? "error" : "muted"}">${escapeHtml(
            isFailure(r) ? r.error ?? "失敗" : "回覆入面冇完整 SVG"
          )}</div>`
    }
    <p class="muted">${fmtMs(r.latency_ms)} · ${fmtTps(r.tps, r.streamed)} tok/s · ${fmtCost(r.cost_usd)}</p>
    <div class="stars"></div>`;
  tile.querySelector(".artifact, .no-svg").onclick = () => showDetail(r);
  const starBox = tile.querySelector(".stars");
  for (let n = 1; n <= 5; n++) {
    const b = document.createElement("button");
    b.className = `star${r.rating >= n ? " on" : ""}`;
    b.textContent = "★";
    b.title = `${n} 分（再撳一次清除）`;
    b.onclick = () => rate(r, toggleRating(r.rating ?? null, n));
    starBox.appendChild(b);
  }
  return tile;
}

async function rate(r, rating) {
  try {
    await invoke("rate_result", { key: resultKey(r), rating });
    r.rating = rating;
    renderResults();
  } catch (e) {
    reportError(e);
  }
}

function showDetail(r) {
  const failed = isFailure(r);
  const detail = $("result-detail");
  detail.textContent = (failed && !r.content ? r.error : r.content) ?? "";
  detail.classList.add("visible");
  const artifact = $("result-artifact");
  const svg = hasOutput(r) ? extractSvg(r.content) : null;
  artifact.innerHTML = "";
  if (svg) {
    const img = document.createElement("img");
    img.className = "artifact";
    img.alt = `${r.provider} 產出嘅動圖`;
    img.src = svgDataUrl(svg);
    artifact.appendChild(img);
  }
  artifact.classList.toggle("visible", !!svg);
  (svg ? artifact : detail).scrollIntoView({ behavior: "smooth", block: "nearest" });
}

async function exportResults(format) {
  try {
    const path = await invoke("export_results", { format });
    alert(`已匯出到：\n${path}`);
  } catch (e) {
    reportError(e);
  }
}

async function clearResults() {
  if (!confirm("確定清除全部歷史紀錄？")) return;
  try {
    await invoke("clear_results");
    results = [];
    renderResults();
    $("result-detail").classList.remove("visible");
    $("result-artifact").classList.remove("visible");
  } catch (e) {
    reportError(e);
  }
}

// ---- wiring ----

function bindEvents() {
  document.querySelectorAll("nav button").forEach((btn) => {
    btn.addEventListener("click", () => {
      document
        .querySelectorAll("nav button")
        .forEach((b) => b.classList.toggle("active", b === btn));
      document
        .querySelectorAll(".tab")
        .forEach((t) => t.classList.toggle("active", t.id === `tab-${btn.dataset.tab}`));
    });
  });

  $("preset").addEventListener("change", () => {
    const preset = PRESETS.find((p) => p.id === $("preset").value);
    if (preset && $("p-base").value !== preset.baseUrl) {
      $("p-base").value = preset.baseUrl;
      resetEndpointPrices();
    }
  });
  $("p-base").addEventListener("input", resetEndpointPrices);
  $("fetch-price").addEventListener("click", fetchPrice);
  $("list-models").addEventListener("click", listModels);
  $("p-model").addEventListener("input", () => {
    $("p-price-in").value = "";
    $("p-price-out").value = "";
    if (modelList.length) renderModelDropdown($("p-model").value);
  });
  document.addEventListener("click", (e) => {
    if (
      !e.target.closest("#model-dropdown") &&
      !e.target.closest("#list-models") &&
      e.target.id !== "p-model"
    ) {
      $("model-dropdown").classList.remove("visible");
    }
  });
  $("add-provider").addEventListener("click", saveProvider);
  $("cancel-edit").addEventListener("click", stopEditing);

  $("challenge").addEventListener("change", applyChallenge);
  $("subject").addEventListener("input", applyChallenge);

  $("run-btn").addEventListener("click", startRun);
  $("run-providers").addEventListener("change", updateBatteryButton);
  $("battery-run").addEventListener("click", runBattery);
  $("stop-all").addEventListener("click", stopAll);

  document.querySelectorAll("#view-toggle button").forEach((b) => {
    b.addEventListener("click", () => {
      resultsView = b.dataset.view;
      renderResults();
    });
  });
  ["f-provider", "f-challenge", "f-status"].forEach((id) =>
    $(id).addEventListener("change", renderResults)
  );
  $("f-text").addEventListener("input", renderResults);
  document.querySelectorAll("#results-table th[data-sort]").forEach((th) => {
    th.addEventListener("click", () => {
      resultsSort = nextSort(resultsSort, th.dataset.sort);
      renderResults();
    });
  });

  $("export-csv").addEventListener("click", () => exportResults("csv"));
  $("export-json").addEventListener("click", () => exportResults("json"));
  $("clear-results").addEventListener("click", clearResults);
}

async function init() {
  renderPresetOptions();
  renderChallengeOptions();
  $("subject").value = DEFAULT_SUBJECT;
  bindEvents();
  results = await invoke("list_results");
  renderResults();
  await refreshProviders();
  const storeError = await invoke("provider_store_error");
  if (storeError) {
    const banner = $("store-error");
    banner.textContent = `Provider 設定無法載入，修復或移走該檔案後再重開 app：\n${storeError}`;
    banner.classList.remove("hidden");
  }
}

init().catch(reportError);
