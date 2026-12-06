# Model Bench

一個用來**橫向評測不同 AI 模型**的 Windows 桌面 app：同一個 prompt 並行打給多個 provider，並排比較回答、速度（TTFT / tok/s）、token 用量與成本。每次呼叫只送一條 user message，沒有多輪對話。

**中文版** | [English](#english)

要決定配額點分，可在 **Run → 執行三輪評測** 使用同一組五題比較模型。先在 Providers 手動輸入密鑰。報告存入專案的 `reports/YYYY-MM-DD/<run>/REPORT.md`，列出每個品質分的美元成本、樣本波動、盲評分數及各題建議。任務評測需要 Python 3.10+ 及原始碼目錄。[評測規格與操作](docs/DECISION-BATTERY.md) · [2026-12-01 稽核及驗證結果](reports/2026-12-01/REPORT.md)

---

## 功能

### Providers

- 一般端點使用 OpenAI 相容的 `/chat/completions`。DeepSeek 另有 Anthropic Messages preset，使用非串流 `/anthropic/v1/messages`。
- 11 個 preset 涵蓋 OpenAI、OpenRouter、Anthropic（OpenAI 相容層）、DeepSeek（兩種協定）、Qwen、Kimi、Zhipu GLM、Groq、Mistral、xAI。其他相容端點可選 Custom。
- **新增 / 編輯 / 複製 / 刪除**：編輯時 key 留空即沿用；複製會連 key 一起複製
- **列出模型**：拉 `{base_url}/models`，可過濾、點選帶入；回應含價格（如 OpenRouter）時一併填入
- **抓 OpenRouter 價格**：以 OpenRouter 格式的 Model ID 查價，也可手動填每 1M token 的輸入 / 輸出價

### Run

- **並行執行**：勾選多個 provider，同一 prompt 同時送出，各自一張卡片
- **即時串流**：卡片顯示「等待回應 / 思考中 / 生成中」、字數與秒數，原文邊收邊顯示
- **取消**：每張卡可「停止」，也可「全部停止」。會中斷進行中的請求、不再跑剩餘重複次數；已收到的回答會保留，記為「已取消」，不計入中位數
- **重複 1–20 次**：同一 provider 逐次跑，並顯示成功次數與 TTFT / 總耗時 / tok/s 中位數
- 自訂 Run 可填 `max_tokens`、`temperature` 及 `seed`。Messages 的輸出上限預設為 1024，seed 請留空。
- **自訂 prompt 或內建動圖題目**：踩單車、走路、單車⇄走路切換，主角可自訂（預設「一個機械人」）
- **SVG 預覽**：回答含完整 `<svg>` 時直接播放；以 `<img>` 載入，SVG 內的 script 不會執行

### Results

- **表格 / 畫廊**：表格可撳欄頭排序，點列看輸出；畫廊按 run 分組並排播放 SVG，點圖看原文
- 畫廊沿用人手 1–5 星。任務評測另提供自動得分和盲評表。
- **篩選**：Provider、題目、狀態（成功 / 失敗或已取消 / 已評分 / 未評分）、文字搜尋（provider / model / prompt）
- **匯出**：CSV（UTF-8 BOM、防公式注入，不含回答內容）或 JSON（完整紀錄），存到「下載」資料夾；匯出的是全部紀錄，不受篩選影響
- **清除紀錄**：一次清除全部歷史

## 指標怎樣計

| 指標 | 定義 |
|---|---|
| TTFT | 首個輸出的時間，**包括 reasoning** |
| 首內容 | 首個答案文字的時間，不包括 reasoning |
| 總耗時 | 產生結果的那次請求的總時間 |
| tok/s | 輸出 token ÷（首個輸出 → 結束）。非串流時是整次呼叫的平均，前面加 `~`，不可與串流值直接比較，也不計入中位數 |
| in / out tok | provider 回報的 usage。out 沒有回報時以 **CJK 加權**估算並標 `≈`：每個 CJK 字（漢字、假名、諺文）算 1 token，其他每 4 字元算 1 token；in 不估算，顯示 `—` |
| 自訂 Run 成本 | `≈$` 表示按兩項手填單價估算。任何一邊缺價、用量未回報或只屬估算時顯示 `—`。 |

- **估算的 token 只供顯示**，不用來計 tok/s 或成本。
- 端點以 400 / 422 拒絕串流請求時，自動改用非串流重送並重新計時；其他錯誤（401、429、5xx…）不重試。
- 每次請求：連線上限 15 秒，總時間上限 300 秒，超過記為失敗。

已知限制（例如 Anthropic 相容層的 tok/s 可能偏高、尚未用真實 provider 驗證）見 [docs/DIRECTION-AND-INTEGRATION.md](docs/DIRECTION-AND-INTEGRATION.md) §5。

## 使用方式

### 建置環境需求（只需裝一次）

只支援 Windows（key 儲存只啟用了 Windows Credential Manager）。

| 依賴 | 安裝 |
|---|---|
| Node.js 22 或以上（CI 用 24） | `winget install OpenJS.NodeJS.LTS` |
| Rust（stable，1.90 或以上） | `winget install Rustlang.Rustup` |
| MSVC Build Tools | 管理員 PowerShell：`winget install Microsoft.VisualStudio.2022.BuildTools --override "--quiet --wait --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"` |
| WebView2 | Win11 內建；Win10 缺了去微軟官網抓 Evergreen Bootstrapper |

### 開發模式

```powershell
npm ci             # 第一次
npm run tauri dev  # 已包含 vite dev server，改碼自動重編
```

### 打包 exe / 安裝檔

```powershell
npm run tauri build
# exe    → src-tauri\target\release\model-bench.exe（可直接雙擊，無 cmd 視窗）
# 安裝檔 → src-tauri\target\release\bundle\
```

`src-tauri\target\` 是建置產物，`cargo clean` 會全部刪除，不要把要保留的檔案放在裡面。

### 測試

```powershell
npm test           # 前端純函式
npm run test:bench # 評分、計價及本機端到端檢查
npm run build      # cargo test 編譯時需要 dist/
cd src-tauri
cargo test --locked
```

## 資料存放位置

| 資料 | 位置 | 內容 |
|---|---|---|
| `providers.json` | `%APPDATA%\dev.modelbench.app\` | 名稱 / URL / model / 價格，不含 key（見下方例外） |
| `results.jsonl` | `%APPDATA%\dev.modelbench.app\` | 每次呼叫的指標、狀態、評分與輸出；prompt 只存前 120 字 |
| API keys | Windows Credential Manager | 一 provider 一條目，service 名 `dev.modelbench.app` |

- 舊版的明文 key 會自動遷移到 Credential Manager；遷移失敗時會留在 `providers.json`，下次啟動再試。
- `providers.json` 無法讀取或解析時，app 會顯示橫額並拒絕寫入，不會覆蓋原檔。

## Key 安全

- 已存的 key 回到前端時只有遮蔽版 `••••xxxx`。呼叫時前端傳 `provider_id`，由後端取用真 key，直接送往你填的 Base URL。
- 輸入新 key 時，表單內容會經前端傳給後端儲存，或用於「列出模型」。
- 已存的 key 只會送去原本的 Base URL：改了 Base URL 就必須重新輸入 key。

## 疑難排解

| 症狀 | 原因 | 解法 |
|---|---|---|
| 視窗顯示「無法連線到此頁面 / ERR_CONNECTION_REFUSED」 | 雙擊了 `tauri dev` 產生的 debug exe，但 vite 沒在跑 | 開發用 `npm run tauri dev`；日常用 release exe |
| 開 exe 彈出黑色 cmd 視窗 | debug build 保留 console（正常） | 用 release exe；關掉黑窗 = 關 app |
| `cargo: command not found` | 裝完 rustup 後 terminal 沒重開 | 開新的 terminal 視窗 |
| 連結錯誤 `link.exe not found` / `cannot open` | 缺 MSVC Build Tools | 用上方管理員指令安裝 |
| `Couldn't find a .ico icon` | `src-tauri/icons` 缺 icon | `npx tauri icon app-icon.png` |
| API 回 401 / 403 | key 錯或權限不足 | 編輯 provider，重新填 key |
| 400 / 422 並提示 `max_tokens` / `temperature` | 部分模型不接受這些參數 | 留空再試 |
| `timeout: no result within 300s` | 超過單次請求上限 | 改短輸出，或換較快的模型 |
| out tok 帶 `≈` | 端點不回報 usage | 屬估算值，tok/s 與成本會顯示 `—` |
| TTFT 顯示 `—`、tok/s 帶 `~` | 用了非串流 fallback | 正常降級 |
| 成本顯示 `—` | 沒填價格，或沒有真實 token 數 | 填價格或按「抓 OpenRouter 價格」 |
| 朋友開 exe 跳 SmartScreen | 未簽章（正常） | 「其他資訊」→「仍要執行」 |

## 架構

```
model-bench/
├── index.html                # 3 個 tab 的骨架
├── src/                      # 前端（vanilla JS + Vite）
│   ├── main.js               # UI 與事件
│   ├── challenges.js         # 內建動圖題目、SVG 抽取
│   ├── results-view.js       # 篩選、排序、分組、評分切換
│   ├── stats.js              # 中位數、重複摘要、參數解析
│   └── styles.css
├── src-tauri/
│   ├── tauri.conf.json
│   └── src/
│       ├── main.rs           # 進入點（release 隱藏 console）
│       ├── lib.rs            # Tauri commands
│       ├── providers.rs      # OpenAI 相容呼叫、SSE、取消、指標、模型與價格查詢
│       └── storage.rs        # providers.json、results.jsonl、評分、匯出、Credential Manager
├── docs/                     # 定位、設計決定、未驗證事項
└── .github/workflows/ci.yml  # Windows CI
```

---

<a id="english"></a>

# Model Bench (English)

For quota decisions, enter credentials in **Providers**, select models in **Run** and click **執行三輪評測**. Five matched tasks produce a dated report with USD per quality point, sample variance and a blind scoring sheet. The battery uses Python 3.10+ and the source checkout. [Battery protocol and CLI](docs/DECISION-BATTERY.md) · [December 1 audit and live evidence](reports/2026-12-01/REPORT.md)

A Windows desktop app for **benchmarking AI models side-by-side**: send one prompt to multiple providers in parallel and compare answers, speed (TTFT / tok/s), token usage, and cost. Each call sends a single user message; there is no multi-turn chat. The UI is in Chinese.

## Features

### Providers

- Most endpoints use OpenAI-compatible Chat Completions. The DeepSeek Anthropic preset calls the non-streaming Messages endpoint.
- Eleven presets cover OpenAI, OpenRouter, Anthropic's OpenAI compatibility layer, DeepSeek (two protocols), Qwen, Kimi, Zhipu GLM, Groq, Mistral and xAI. Custom accepts another compatible base URL.
- **Add / edit / duplicate / delete**: a blank key keeps the stored one when editing; duplicating copies the key too
- **List models**: pulls `{base_url}/models` into a filterable dropdown, and fills in pricing when the response carries it (e.g. OpenRouter)
- **Fetch OpenRouter price**: looks up an OpenRouter-style model ID; you can also enter input / output prices per 1M tokens by hand

### Run

- **Parallel runs**: tick several providers and the same prompt is sent to all of them at once, one card each
- **Live streaming**: cards show waiting / thinking / generating with character count and elapsed time, and the answer as it arrives
- **Cancel**: stop one card or all of them. The in-flight request is dropped and remaining repeats are skipped; the answer received so far is kept, logged as cancelled, and left out of medians
- **Repeat 1–20 times**: one at a time per provider, with success count and median TTFT / total time / tok/s
- Custom runs accept optional `max_tokens`, `temperature` and `seed`. Messages uses an output limit of 1024 when blank and requires an omitted seed.
- **Custom prompt or built-in animated-SVG challenges**: bicycle, walking, bicycle⇄walking, with a configurable subject (a robot by default)
- **SVG preview**: a complete `<svg>` in the answer plays in place; it is loaded through `<img>`, so scripts inside it do not run

### Results

- **Table / gallery**: sort the table by column header and click a row for its output; the gallery groups by run and plays SVGs side by side, click one for its source
- Gallery tiles use manual 1–5 star ratings. The decision battery provides automated checks and a separate blind review.
- **Filters**: provider, challenge, status (succeeded / failed or cancelled / rated / unrated), and text search over provider / model / prompt
- **Export**: CSV (UTF-8 BOM, formula-injection safe, without answer text) or JSON (full records) to the Downloads folder; always exports everything, regardless of filters
- **Clear**: wipes the whole history

## How metrics are computed

| Metric | Definition |
|---|---|
| TTFT | Time to the first output of any kind, **reasoning included** |
| First content (首內容) | Time to the first answer text, reasoning excluded |
| Total time | Wall time of the request that produced the result |
| tok/s | Output tokens ÷ (first output → end). Non-stream results are a whole-call average, marked `~`, not comparable with streaming values and left out of medians |
| in / out tok | Usage as reported by the provider. Missing output counts are estimated with **CJK weighting** and marked `≈`: one token per CJK character (Han, kana, Hangul) and one per four other characters. Missing input counts are not estimated and show `—` |
| Custom run cost | `≈$` uses the two configured flat rates. An unknown rate or unreported/estimated token count gives `—`. |

- **Estimated token counts are display-only** and never feed into tok/s or cost.
- If an endpoint rejects the streaming request with 400 / 422, it is resent without streaming and timed afresh. Other errors (401, 429, 5xx…) are not retried.
- Each request is limited to 15 s to connect and 300 s overall; going over is recorded as a failure.

For known limitations (such as possibly inflated tok/s through Anthropic's compatibility layer, and no verification against real providers yet), see §5 of [docs/DIRECTION-AND-INTEGRATION.md](docs/DIRECTION-AND-INTEGRATION.md) (in Chinese).

## Usage

### Build prerequisites (one-time)

Windows only: key storage is built with the Windows Credential Manager backend alone.

| Dependency | Install |
|---|---|
| Node.js 22 or later (CI uses 24) | `winget install OpenJS.NodeJS.LTS` |
| Rust (stable, 1.90 or later) | `winget install Rustlang.Rustup` |
| MSVC Build Tools | admin PowerShell: `winget install Microsoft.VisualStudio.2022.BuildTools --override "--quiet --wait --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"` |
| WebView2 | built into Win11; grab the Evergreen Bootstrapper if missing on Win10 |

### Development

```powershell
npm ci             # first time
npm run tauri dev  # includes the vite dev server, auto-rebuilds on change
```

### Build distributables

```powershell
npm run tauri build
# exe        → src-tauri\target\release\model-bench.exe (double-click, no console window)
# installers → src-tauri\target\release\bundle\
```

`src-tauri\target\` is build output and `cargo clean` deletes all of it, so don't keep files there.

### Tests

```powershell
npm test           # frontend pure functions
npm run test:bench # scoring, pricing and loopback end-to-end checks
npm run build      # cargo test needs dist/ at compile time
cd src-tauri
cargo test --locked
```

## Data locations

| Data | Location | Contents |
|---|---|---|
| `providers.json` | `%APPDATA%\dev.modelbench.app\` | name / URL / model / prices, no keys (exception below) |
| `results.jsonl` | `%APPDATA%\dev.modelbench.app\` | metrics, status, rating and output of every call; only the first 120 characters of the prompt |
| API keys | Windows Credential Manager | one entry per provider, service `dev.modelbench.app` |

- Plaintext keys from older versions are migrated to Credential Manager. A key that fails to migrate stays in `providers.json` and is retried on the next start.
- If `providers.json` cannot be read or parsed, the app shows a banner and refuses to write, so the original file is never overwritten.

## Key safety

- Stored keys only return to the frontend masked as `••••xxxx`. For a call, the frontend passes a `provider_id`; the backend reads the real key and sends it straight to the Base URL you entered.
- A newly typed key passes from the form through the frontend to the backend, to be saved or used for listing models.
- A stored key is only ever sent to the Base URL it was saved for: changing the Base URL requires entering the key again.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| "ERR_CONNECTION_REFUSED" in the window | a debug exe from `tauri dev` was launched without vite running | use `npm run tauri dev` or the release exe |
| Black cmd window beside the app | debug builds keep a console (normal) | use the release exe; closing the console kills the app |
| `cargo: command not found` | terminal opened before rustup finished | open a new terminal |
| `link.exe` / linker errors | missing MSVC Build Tools | admin command above |
| `Couldn't find a .ico icon` | missing `src-tauri/icons` | `npx tauri icon app-icon.png` |
| HTTP 401 / 403 | bad or unauthorized key | edit the provider and re-enter the key |
| 400 / 422 with a hint about `max_tokens` / `temperature` | some models refuse these parameters | leave them blank |
| `timeout: no result within 300s` | over the per-request limit | ask for shorter output or use a faster model |
| out tok marked `≈` | endpoint doesn't report usage | it is an estimate; tok/s and cost show `—` |
| TTFT `—` and tok/s marked `~` | non-stream fallback was used | expected degradation |
| Cost shows `—` | no price set, or no reported token counts | fill in prices or use "抓 OpenRouter 價格" |
| Friend sees SmartScreen | unsigned binary (normal) | "More info" → "Run anyway" |

## Architecture

```
model-bench/
├── index.html                # skeleton of the 3 tabs
├── src/                      # frontend (vanilla JS + Vite)
│   ├── main.js               # UI and events
│   ├── challenges.js         # built-in animated-SVG challenges, SVG extraction
│   ├── results-view.js       # filtering, sorting, grouping, rating toggle
│   ├── stats.js              # medians, repeat summary, parameter parsing
│   └── styles.css
├── src-tauri/
│   ├── tauri.conf.json
│   └── src/
│       ├── main.rs           # entry (hides console in release)
│       ├── lib.rs            # Tauri commands
│       ├── providers.rs      # OpenAI-compatible calls, SSE, cancel, metrics, model and price lookup
│       └── storage.rs        # providers.json, results.jsonl, ratings, export, Credential Manager
├── docs/                     # positioning, design decisions, unverified items
└── .github/workflows/ci.yml  # Windows CI
```
