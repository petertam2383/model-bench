# Choosing a model for desk work

Use **Providers** in the desktop app to enter the endpoint, model ID and API key. The desktop backend manages the credential in Windows Credential Manager. The battery reads only the credentials for the selected saved providers. Its reports, pricing policies and command line use no keys.

In **Run**, tick the models and choose **執行三輪評測**. This runs five fixtures with three repetitions each. A model marked text-only uses 12 calls. The button uses a fixed temperature of 0, an output cap of 1,024 and no seed. The custom prompt and its controls apply to the adjacent free-form run. The decision battery requires Python 3.10+ on PATH and a model-bench source checkout. The script uses the standard library. The source checkout owns the dated reports.

The same runner is available from the project root.

```powershell
npm run bench -- plan
npm run bench -- run --provider SAVED_ID_A --provider SAVED_ID_B
npm run bench -- report reports/YYYY-MM-DD/RUN_ID
npm run test:bench
```

`plan` reads the saved model metadata and prints the call budget offline. With no selection, the CLI includes all saved profiles. `run` creates a new directory for each invocation. `report` reads an existing run and updates the report after blind scoring. A rerun of `report` never sends requests. Calling `run` again begins a fresh, billable run.

## Fixtures and scoring

The battery contains one fixed case per task. The rubric totals 100 automated points for each response. For the four JSON tasks, malformed JSON, duplicate keys and surrounding prose score zero. The long packet has 180 entries and 43,874 Unicode characters including the instructions. The PNG is a 1,000 × 470 synthetic operations dashboard. The same image bytes go to each eligible model. The vision task reads the image and returns text.

| Task | Automated points | Blind reviewer examines |
|---|---|---|
| Code audit | Three defective lines × 10 for localisation and × 20 for a repair that passes boundary cases. Finding precision contributes 10. A restricted AST interpreter checks proposed fixes. | Contract diagnosis, compatibility of the three fixes, concrete impacts |
| Long-context synthesis | Six final values × 10. Their controlling source IDs share the remaining 40, conditional on the corresponding value being correct. | Supersession, field-by-field evidence, actionable release gate |
| Vision triage | Blocker 35, stage 15, failed-check count 15, last-good time 15, still-retrying run 20 | Exhausted retries, row attribution, distinction between blocking and watching |
| Hong Kong Cantonese / mixed writing | Requested literals 21, dry-run completion 14, approval wording 20, owner and destination 15, deadline 15, format 10, register markers 5 | Idiomatic Cantonese, approval meaning, instructions the recipient can act on |
| Structured extraction | Four fields × four records × 5, ID precision 10, import schema 10 | Importability, corrections and cancellations, nulls and minor currency units |

The code-repair checker accepts simple Python expressions and exercises fixed cases. Wording and lexical checks recognise a bounded vocabulary. A semantically sound answer can miss these checks, and fluent-sounding text can pass them with errors. The blind review captures these differences, especially for writing.

## Manual scoring sheet

Read `blind-answers.json` alongside the archived prompt or screenshot. It contains randomly ordered answer IDs, the response and three task-specific criteria. Edit the matching IDs in `manual-scores.json`. Give each criterion an integer from 0 to 4. Record a phrase, missing detail or concrete error in the note.

| Score | Anchor |
|---:|---|
| 0 | Wrong or unusable |
| 1 | Major errors prevent use |
| 2 | Requires material edits |
| 3 | Usable with a minor edit |
| 4 | Ready to use |

```json
{
  "example-blind-id": {
    "scores": [null, null, null],
    "note": ""
  }
}
```

Each run pre-populates the actual IDs. Manual quality equals 100 × sum of the three scores / 12. When every successful response in a task has been rated, its headline uses 70% automated quality and 30% manual quality for all models. Until then, the table labels the basis as automated. The writing recommendation waits for completed blind ratings.

## Cost and quota decisions

**USD per quality point = total USD for attempts / total quality points delivered.** The ratio uses sums. A zero-dollar provider charge is valid. An unknown charge, interrupted cohort or zero denominator leaves the ratio blank. A failed or cut-off request delivers zero points and retains any reported cost. Skipped calls have no quality observation. The table shows successes, attempts, planned repeats, sample SD, usage totals, latency and the cost denominator's quality basis.

The suggested model must complete all scheduled repeats, return a consistent model ID and reach a mean quality of 80/100. Among qualifying models with known costs, the lowest cost per point is selected. A missing qualifying price or incomplete matched cohort leaves the comparison open. One eligible model can establish feasibility only. Three repeats describe within-case variance. Generalising to a whole task family requires more independent cases.

- **OpenRouter** uses its reported `usage.cost` in USD credits. An explicitly BYOK response leaves total upstream cost unknown. [OpenRouter pricing](https://openrouter.ai/pricing/)
- **Direct DeepSeek** reads the public price table once per battery and archives the resulting tariff. The calculation distinguishes cache hits, misses, output tokens and UTC peak periods. For Flash image input it uses the token usage that the API returns. A same-date snapshot can cover a failed public lookup. An unknown tariff, price boundary or missing usage leaves cost blank. The checked-in public-holiday calendar covers 2026. A weekday peak window in a later year needs a verified calendar. [DeepSeek prices](https://api-docs.deepseek.com/quick_start/pricing/) · [Image usage](https://api-docs.deepseek.com/quick_start/token_usage/) · [Holiday calendar](https://www.beijing.gov.cn/cs/gncs/zcwj/202603/t20260327_4568275.html)
- **Other compatible providers** can use `--policy path/to/policy.json` for a flat USD tariff checked for the run date. Bind each card to the actual saved base URL and model ID. Use this only for a tariff that covers the entire request, including its context length and service tier. An image can be priced this way only when the source confirms its charge is included in prompt tokens. Subscription quota has no USD conversion without an applicable price.

An illustrative policy shape follows. Replace the illustrative prices, date, provider ID and source with verified values. `cached_input` and `cache_write` are per million tokens. Omitting `cached_input` asserts that the flat input price applies equally to cached input. Without a write rate, nonzero cache writes remain unpriced. An optional `returned_models` list identifies provider-returned version IDs covered by that same tariff.

```json
{
  "saved-provider-id": {
    "vision": false,
    "token_limit_field": "max_completion_tokens",
    "rates": {
      "base_url": "https://provider.example/v1",
      "model": "example-model",
      "verified_on": "2026-12-01",
      "source": "https://provider.example/pricing",
      "input": 1,
      "cached_input": 0.2,
      "output": 4
    }
  }
}
```

## Reproducing a run

The archive stores the full prompts, PNG, SHA-256 hashes, requested and returned models, reported fingerprint, controls, timestamps, finish reasons, responses, raw usage, cost basis and individual scoring checks. The exact JSON bodies live in `requests/<sha256>.json`. `manifest.json` pins the Python source hashes and price snapshot. The Python runner rotates task and model order between repeats and submits a single non-streaming request per slot. Its reported latency includes the whole call.

`--repeats 3` through `10` are available. `--seed 1729` requests the same sequence of seeds across compatible models, starting at 1729 and incrementing once per repeat. `--seed omit` and `--temperature omit` apply to the whole cohort. Native Messages and direct DeepSeek have no supported seed control. Direct DeepSeek uses non-thinking mode so temperature takes effect. Other endpoints can apply their own defaults and hidden settings. Fixed inputs reproduce the experiment. Repeated outputs may differ.

Each slot is saved before transmission and atomically updated after the response. If the process stops mid-call, its charge and quality remain unknown. Authentication, billing, rate-limit and transport failures stop further calls on the same saved endpoint and credential. The report preserves those skipped slots. A full sleep or process restart never replays a potentially billed call.
