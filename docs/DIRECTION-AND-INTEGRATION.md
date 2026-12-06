# model-bench 定位 + 整合計劃

以下記錄 `4368e4f` 及之前的設計。新版五題決策評測、DeepSeek Messages 及實測限制見[評測規格](DECISION-BATTERY.md)和[本次稽核](../reports/2026-12-01/REPORT.md)。

> 狀態：**已決定方向 A（保持 bench），第 1–5 步已實作**；§5 列出未完成同未驗證嘅嘢。
> 優先次序：先確保量測可信，唔係先重排 code。

## 1. 定位：LLM benchmark harness

一個 prompt → N 個 provider 並行 → 指標表。

證據：
- `Cargo.toml` 描述係 "AI model benchmarking client"；輸入框寫「把 benchmark prompt 貼在這裡」
- `send_chat` 收單一 `prompt` 字串，`request_body`（`providers.rs`）固定送一條
  user message —— 冇多輪、冇歷史
- streaming 經 Tauri `Channel` 逐 delta 推前端顯示；計時仍喺後端做，唔受前端影響

### 方向決定

| 方向 | 決定 | 原因 |
|------|------|------|
| A. 保持 bench | **採用** | 同現有 code 同介面意圖一致 |
| B. 轉 chat app | 否 | 會失去現有用途 |
| C. 雙模式 | 暫緩 | 真係需要多輪對話先做；串流顯示同取消已有，仲欠 `messages[]` 同對話儲存 |

## 2. 架構現狀

行數唔計 `#[cfg(test)]`。

```
index.html (107)    3 tab 骨架
src/main.js (~760)  frontend，單檔按 state/helpers/各 tab/wiring 分段
src/results-view.js 純函式：篩選、排序、按 run 分組、評分切換
src/stats.js (45)   純函式：median、summarizeRepeats、clampRepeat、parseRunParams
src/challenges.js (~64) 內建題目（動圖 SVG prompt 模板）+ extractSvg/svgDataUrl
src/styles.css (135)
src-tauri/src/
  lib.rs             14 個 command（新增 cancel_chat、rate_result）
  providers.rs (571) OpenAI 兼容 chat（Bearer + /chat/completions）、SSE 解析、
                     非串流 fallback、fetch_models、fetch_openrouter_price
  storage.rs (415)   ProviderStore（key 喺 Windows Credential Manager）、
                     ResultLog（JSONL）、CSV/JSON 匯出
```

資料位置：`%APPDATA%/dev.modelbench.app/`（`providers.json` 冇 key、`results.jsonl`）。
匯出去 Downloads 資料夾。

只有一條 chat 路徑。冇原生 Anthropic / Gemini / Ollama adapter。
Anthropic preset 行官方 OpenAI 相容層（`POST /v1/chat/completions`，文檔：
<https://platform.claude.com/docs/en/cli-sdks-libraries/libraries/openai-sdk>），唔係 `/v1/messages`。
相容層定位係測試同比較模型，同呢個工具用途一致，所以暫時唔寫原生 adapter。

## 3. 已完成

### 3.1 量測正確性

| 問題 | 修法 |
|------|------|
| 任何非 2xx 都重送，計時包埋失敗嗰次，真實錯誤被丟棄 | 只有 400/422 先 fallback；fallback 重新計時；保留 provider 錯誤內容 |
| reasoning tokens 計入 `completion_tokens` 但時間窗唔包思考時間，tok/s 虛高 | `ttft_ms` = 首個任意輸出，新增 `first_content_ms` = 首個答案；tok/s 由首個輸出計起 |
| 中文字跨 chunk 變 `�` | `SseDecoder` 用 byte buffer，成行先解碼 |
| `chars/4` 估算嚴重低估中文 | 估算按 CJK 加權，只作顯示；估算值唔計 tok/s 同成本 |
| HTTP 200 串流中途出錯當成功 | 檢查 `error` 欄位；完全冇事件都算失敗 |
| 冇 timeout，一個 provider 卡死就阻住成個 run | 連線 15s、整個 call 300s；每次 call 完即刷新 Results；執行中停用按鈕 |

### 3.2 資料安全

- `providers.json` 解析失敗：唔再覆寫做 `[]`，拒絕一切寫入，介面顯示橫額
- 改用原子寫入（tmp + rename）
- 舊版明文 key 遷移失敗：留喺檔案，下次再試，唔會丟失
- `tauri.conf.json` 設定 CSP（`devCsp` 為 null）

### 3.3 紀錄同匯出

- 新欄位：`run_id`、`provider_id`、`repeat`、`repeat_total`、`status`、`error`、
  `streamed`、`first_content_ms`、`max_tokens`、`temperature`
- 失敗都入紀錄，Results 以紅色標示；非串流 tok/s 加 `~`
- 舊紀錄照常顯示，當成功處理
- CSV（UTF-8 BOM、防公式注入）同 JSON 匯出

### 3.4 易用性同範圍

- Provider 編輯（key 留空沿用）同複製（後端複製 key，前端拿唔到真 key）
- 已存 key 只會送去原本嘅 base URL：編輯時「列出模型」唔會帶去新網址，失敗時會講明；
  改 base URL 又唔填新 key，儲存會被拒
- `max_tokens` / `temperature` 被拒（400/422）時，錯誤會保留 provider 原文並提示可留空；
  唔會自動改參數重送，因為咁會改變量度緊嘅嘢
- 10 個 OpenAI 兼容 preset，集中喺 `main.js` 一個表
- 重複 N 次（上限 20，同一 provider 逐次跑）+ 中位數摘要
- 可選 `max_tokens`、`temperature`，留空就唔送
- 內建動圖題目（踩單車／走路／單車⇄走路切換，主角欄代入 `{subject}`，預設「一個機械人」）：
  同一套固定 prompt 跨 model 對比；Run card 同 Results 詳情會抽出 `<svg>` 用
  `<img>` data URL 即場播（img 內 SVG 唔行 script，CSP `img-src` 加咗 `data:`）；
  紀錄多咗個 `challenge` 欄

### 3.5 串流、畫廊、篩選

- **即時串流**：`send_chat` 收 `callId` + `Channel<StreamEvent>`（`reasoning` / `content`），
  card 用 rAF 節流顯示「等待回應 / 思考中 / 生成中 N 字 · 秒數」，原文自動捲到底
- **取消**：每張 card 有「停止」，Run 有「全部停止」。`cancel_chat` 經 oneshot 令
  `tokio::select!` drop 掉 request（即刻斷線）；剩餘 repeat 唔再跑。
  紀錄 `status: "cancelled"`、保留部分輸出，唔計入中位數（`isFailure` 改為「有 status 且唔係 ok」）
- **畫廊**：Results「表格 / 畫廊」切換；畫廊按 run 分組並排播放 SVG，撳圖睇原文
- **評分**：畫廊每格 1–5 星（再撳同一粒清除）。`rate_result` 以 `ts` + `provider_id`
  （舊紀錄用 provider 名）搵紀錄，原子重寫 JSONL；表格同 CSV 多咗 `rating` 欄
- **篩選 / 排序**：Provider、題目、狀態（成功 / 失敗 / 已評分 / 未評分）、文字搜尋；
  表格撳欄頭排序，冇值嘅永遠排最尾

### 3.6 決定唔做

- **拆檔 `main.js`：** 單檔分段已夠，加 Chat tab 先值得拆
- **拆 Provider schema（endpoint / model）：** 編輯 + 複製已解決重複輸入 key
- **model list cache：** 收益低，仲會有過期價格
- **Gemini / Ollama preset：** 需要唔同 base URL 或 adapter，solyn-pet 嘅設定唔可以照搬

## 4. 驗證

```
cd src-tauri && cargo test    # SSE、重試、timeout、儲存、CSV（含 mock HTTP server）
npm test                      # 24 個：stats / challenges / results-view
npm run tauri dev             # 已包 vite，唔使另外跑 npm run dev
```

另外跑過一次真實 app 嘅端到端檢查（45 項全過）：debug build（內嵌打包前端，CSP 生效）+
獨立 identifier + 本機 mock provider，用 CDP 操作 WebView2，涵蓋 CSP、Windows Credential Manager、
跨 chunk 中文、401 唔重試、fallback、匯出、損壞檔案。呢個腳本冇入 repo。

## 5. 未完成 / 未驗證

- **未用真實 provider 成功跑過**：所有驗證都係 mock。Anthropic 路由只用無效 key 探測過
  （回 OpenAI 格式嘅 401），其他 preset 嘅 base URL 未實測
- **Claude 嘅 tok/s 可能虛高**：Claude 5 模型預設開思考，但相容層唔回傳思考內容，
  所以 TTFT 包埋思考時間。如果 `completion_tokens` 計埋思考 token（未驗證），
  時間窗就短過實際，tok/s 會偏高；reasoning 修正喺呢條路徑幫唔到手。要準確數字就要原生 adapter
- **Claude `temperature`**：文檔寫明 Claude 4.7 之後低於 1 會回 400，要留空
- **Anthropic workspace key**：未綁 workspace 嘅個人或服務帳戶 key 要送 `anthropic-workspace-id`，
  呢度冇得設，要用綁定 workspace 嘅 key
- **`max_completion_tokens`**：部分模型可能只接受呢個名，目前只提示留空，未提供呢個欄位
- **`ttft_ms` 定義已變**：舊紀錄係首個答案時間，新紀錄係首個任意輸出，跨版本比較有 reasoning 嘅模型時要留意
- **緩衝式 proxy**：所有內容一次過到時，時間窗極短，tok/s 會失真或顯示 `—`
- **成本顯示**：`toFixed(4)`，好短嘅 prompt 會顯示 `$0.0000`
- **串流 / 取消 / 畫廊未做真 app 端到端測試**：Rust 有 mock HTTP 測試（事件順序、取消卡死串流、評分），
  前端純函式有單元測試，但 WebView 入面嘅 Channel 顯示同按鈕未用 CDP 驗過
- **評分寫入係整檔重寫**：紀錄好多時會慢；同 `append_result` 都係同步 command，喺主執行緒順序執行
- **timeout 固定 300s**：更長嘅生成會被記為失敗；卡住嘅串流要等滿 300s
- **平台**：`keyring` 只啟用 `windows-native`，目前只支援 Windows

## 6. 唔喺範圍

- Rust → 其他框架遷移；UI 框架換 React/Vue
- 自動評分：動圖題目嘅 prompt set 已實作，但畫得好唔好仍靠人手喺 preview 對比
