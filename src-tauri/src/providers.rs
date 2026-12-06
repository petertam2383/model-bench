use serde::{Deserialize, Serialize};
use std::time::{Duration, Instant};

const CONNECT_TIMEOUT: Duration = Duration::from_secs(15);
/// Upper bound for one whole call, body included. A hung provider must not
/// block a run forever; a run that hits this is recorded as a failure.
const REQUEST_TIMEOUT: Duration = Duration::from_secs(300);
const METADATA_TIMEOUT: Duration = Duration::from_secs(30);
const MAX_ERROR_BODY_CHARS: usize = 500;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Provider {
    pub id: String,
    pub name: String,
    pub base_url: String,
    pub api_key: String,
    pub model: String,
    /// USD per 1M input tokens (0 = unknown)
    #[serde(default)]
    pub price_input: f64,
    /// USD per 1M output tokens (0 = unknown)
    #[serde(default)]
    pub price_output: f64,
}

/// Optional request parameters. Unset values are left out of the request
/// body, so the provider's own defaults apply.
#[derive(Debug, Clone, Default, Deserialize)]
pub struct ChatParams {
    pub max_tokens: Option<u32>,
    pub temperature: Option<f64>,
    pub seed: Option<i64>,
}

/// Live output pushed to the frontend while a stream is running.
#[derive(Debug, Clone, PartialEq, Serialize)]
#[serde(tag = "kind", content = "text", rename_all = "snake_case")]
pub enum StreamEvent {
    Reasoning(String),
    Content(String),
}

#[derive(Debug, Serialize)]
pub struct ChatResult {
    pub content: String,
    pub model: String,
    pub finish_reason: Option<String>,
    /// time to the first output token of any kind, reasoning included (ms);
    /// None on non-stream fallback
    pub ttft_ms: Option<u128>,
    /// time to the first answer token, excluding reasoning (ms);
    /// None on non-stream fallback or when no answer text was produced
    pub first_content_ms: Option<u128>,
    /// total wall time (ms) of the request that produced this result
    pub latency_ms: u128,
    pub prompt_tokens: Option<u64>,
    pub completion_tokens: Option<u64>,
    /// true when token counts are estimated (provider didn't report usage)
    pub tokens_estimated: bool,
    /// output tokens/sec. Streaming: over the window from the first output
    /// token to the end. Non-stream: whole-call average, not comparable.
    /// None when the token count is only an estimate.
    pub tps: Option<f64>,
    /// USD cost when both price and reported token counts are known
    pub cost_usd: Option<f64>,
    /// false when the result came from the non-stream fallback
    pub streamed: bool,
}

fn http_client(timeout: Duration) -> Result<reqwest::Client, String> {
    reqwest::Client::builder()
        .connect_timeout(CONNECT_TIMEOUT)
        .redirect(reqwest::redirect::Policy::none())
        .timeout(timeout)
        .build()
        .map_err(|e| format!("client error: {e}"))
}

fn request_body(
    provider: &Provider,
    prompt: &str,
    params: &ChatParams,
    stream: bool,
) -> serde_json::Value {
    let mut body = serde_json::json!({
        "model": provider.model,
        "messages": [{"role": "user", "content": prompt}],
    });
    if stream {
        body["stream"] = true.into();
        body["stream_options"] = serde_json::json!({"include_usage": true});
    }
    if let Some(max_tokens) = params.max_tokens {
        body["max_tokens"] = max_tokens.into();
    }
    if let Some(temperature) = params.temperature {
        body["temperature"] = temperature.into();
    }
    if let Some(seed) = params.seed {
        body["seed"] = seed.into();
    }
    body
}

fn transport_error(e: reqwest::Error, timeout: Duration) -> String {
    if e.is_timeout() {
        format!("timeout: no result within {}s ({e})", timeout.as_secs())
    } else {
        format!("request failed: {e}")
    }
}

fn http_error(status: reqwest::StatusCode, body: &str) -> String {
    let body = body.trim();
    let shown: String = body.chars().take(MAX_ERROR_BODY_CHARS).collect();
    let ellipsis = if body.chars().count() > MAX_ERROR_BODY_CHARS {
        "…"
    } else {
        ""
    };
    format!("HTTP {status}: {shown}{ellipsis}")
}

/// Only these mean "the endpoint may not accept the stream parameters". Auth,
/// rate-limit and server errors would fail the same way (or cost a second
/// request) without streaming, so they are reported as they are.
fn may_be_stream_rejection(status: reqwest::StatusCode) -> bool {
    matches!(status.as_u16(), 400 | 422)
}

/// A rejected request may be down to an optional parameter the model refuses.
/// The request is not silently changed and resent, since that would alter what
/// is being measured; the user decides.
fn parameter_hint(status: reqwest::StatusCode, params: &ChatParams) -> String {
    if !may_be_stream_rejection(status) {
        return String::new();
    }
    let mut sent = Vec::new();
    if params.max_tokens.is_some() {
        sent.push("max_tokens");
    }
    if params.temperature.is_some() {
        sent.push("temperature");
    }
    if params.seed.is_some() {
        sent.push("seed");
    }
    if sent.is_empty() {
        return String::new();
    }
    format!(
        "\n（本次有送出 {}，部分模型不接受，可留空再試）",
        sent.join("、")
    )
}

/// Splits a byte stream into SSE `data:` payloads. Lines are decoded only once
/// complete, so a multi-byte character split across chunks stays intact.
#[derive(Default)]
struct SseDecoder {
    buffer: Vec<u8>,
}

impl SseDecoder {
    fn feed(&mut self, chunk: &[u8]) -> Vec<String> {
        self.buffer.extend_from_slice(chunk);
        let mut payloads = Vec::new();
        while let Some(pos) = self.buffer.iter().position(|b| *b == b'\n') {
            let line: Vec<u8> = self.buffer.drain(..=pos).collect();
            payloads.extend(sse_payload(&line));
        }
        payloads
    }

    /// The last line, for a stream that ends without a trailing newline.
    fn finish(&mut self) -> Option<String> {
        let line = std::mem::take(&mut self.buffer);
        sse_payload(&line)
    }
}

fn sse_payload(line: &[u8]) -> Option<String> {
    let line = String::from_utf8_lossy(line);
    let data = line.trim().strip_prefix("data:")?.trim();
    (!data.is_empty()).then(|| data.to_string())
}

/// Collects one streamed response from its decoded events.
#[derive(Default)]
struct StreamAccumulator {
    content: String,
    reasoning: String,
    model: Option<String>,
    ttft_ms: Option<u128>,
    first_content_ms: Option<u128>,
    prompt_tokens: Option<u64>,
    completion_tokens: Option<u64>,
    saw_event: bool,
    done: bool,
    finish_reason: Option<String>,
}

impl StreamAccumulator {
    fn apply(&mut self, data: &str, elapsed_ms: u128) -> Result<(), String> {
        if data == "[DONE]" {
            self.done = true;
            return Ok(());
        }
        let json = serde_json::from_str::<serde_json::Value>(data)
            .map_err(|_| "invalid JSON in stream data".to_string())?;
        self.saw_event = true;
        // Providers can report a failure inside an HTTP 200 stream.
        if !json["error"].is_null() {
            let error = &json["error"];
            let message = error["message"]
                .as_str()
                .or_else(|| error.as_str())
                .map(str::to_string)
                .unwrap_or_else(|| error.to_string());
            return Err(format!("stream error: {message}"));
        }
        if let Some(model) = json["model"].as_str() {
            self.model = Some(model.to_string());
        }
        if json["usage"].is_object() {
            self.prompt_tokens = json["usage"]["prompt_tokens"]
                .as_u64()
                .or(self.prompt_tokens);
            self.completion_tokens = json["usage"]["completion_tokens"]
                .as_u64()
                .or(self.completion_tokens);
        }
        let delta = &json["choices"][0]["delta"];
        if let Some(reason) = json["choices"][0]["finish_reason"].as_str() {
            self.finish_reason = Some(reason.to_owned());
        }
        // Field name varies by provider; reasoning tokens count towards
        // completion_tokens, so they must count towards the timing window too.
        let reasoning = ["reasoning_content", "reasoning"]
            .iter()
            .find_map(|field| delta[*field].as_str().filter(|s| !s.is_empty()));
        let answer = delta["content"].as_str().filter(|s| !s.is_empty());
        if let Some(reasoning) = reasoning {
            self.reasoning.push_str(reasoning);
        }
        if (reasoning.is_some() || answer.is_some()) && self.ttft_ms.is_none() {
            self.ttft_ms = Some(elapsed_ms);
        }
        if let Some(answer) = answer {
            if self.first_content_ms.is_none() {
                self.first_content_ms = Some(elapsed_ms);
            }
            self.content.push_str(answer);
        }
        Ok(())
    }
}

/// Streaming OpenAI-compatible call — measures TTFT + generation window so
/// TPS is real, not guessed. Falls back to non-streaming if the endpoint
/// rejects the stream parameters.
/// Resolving `cancel` drops the request mid-flight; the caller already holds
/// whatever partial output was streamed.
pub async fn chat_completion(
    provider: &Provider,
    prompt: &str,
    params: &ChatParams,
    on_event: &(dyn Fn(StreamEvent) + Sync),
    cancel: tokio::sync::oneshot::Receiver<()>,
) -> Result<ChatResult, String> {
    tokio::select! {
        result = run_chat(provider, prompt, params, REQUEST_TIMEOUT, on_event) => result,
        Ok(()) = cancel => Err(CANCELLED.to_string()),
    }
}

/// Error text for a user-cancelled call; the frontend matches on it.
pub const CANCELLED: &str = "cancelled";

fn messages_base(base: &str) -> bool {
    let base = base.trim_end_matches('/');
    base.ends_with("/anthropic") || base.ends_with("/anthropic/v1")
}

async fn run_chat(
    provider: &Provider,
    prompt: &str,
    params: &ChatParams,
    timeout: Duration,
    on_event: &(dyn Fn(StreamEvent) + Sync),
) -> Result<ChatResult, String> {
    let url = format!(
        "{}/chat/completions",
        provider.base_url.trim_end_matches('/')
    );
    let client = http_client(timeout)?;
    if messages_base(&provider.base_url) {
        if params.seed.is_some() {
            return Err("Anthropic Messages 不支援 seed，請留空。".into());
        }
        let base = provider.base_url.trim_end_matches('/');
        let suffix = if base.ends_with("/v1") {
            "/messages"
        } else {
            "/v1/messages"
        };
        return chat_nonstream(
            provider,
            prompt,
            params,
            &client,
            &format!("{base}{suffix}"),
            timeout,
        )
        .await;
    }
    let started = Instant::now();

    let mut resp = client
        .post(&url)
        .bearer_auth(&provider.api_key)
        .json(&request_body(provider, prompt, params, true))
        .send()
        .await
        .map_err(|e| transport_error(e, timeout))?;

    let status = resp.status();
    if !status.is_success() {
        let body = resp.text().await.unwrap_or_default();
        if may_be_stream_rejection(status) {
            return chat_nonstream(provider, prompt, params, &client, &url, timeout).await;
        }
        return Err(http_error(status, &body));
    }

    let mut decoder = SseDecoder::default();
    let mut stream = StreamAccumulator::default();

    while let Some(chunk) = resp
        .chunk()
        .await
        .map_err(|e| transport_error(e, timeout))?
    {
        for data in decoder.feed(&chunk) {
            apply_and_emit(&mut stream, &data, started.elapsed().as_millis(), on_event)?;
        }
    }
    if let Some(data) = decoder.finish() {
        apply_and_emit(&mut stream, &data, started.elapsed().as_millis(), on_event)?;
    }
    if !stream.saw_event {
        return Err("empty response: no stream events received".to_string());
    }
    if stream.content.trim().is_empty() {
        return Err("empty response: no answer text".to_string());
    }

    let latency_ms = started.elapsed().as_millis();
    let model = stream.model.unwrap_or_else(|| provider.model.clone());
    Ok(build_result(
        provider,
        Measured {
            content: stream.content,
            model,
            finish_reason: stream
                .finish_reason
                .or_else(|| (!stream.done).then(|| "interrupted".into())),
            streamed: true,
            ttft_ms: stream.ttft_ms,
            first_content_ms: stream.first_content_ms,
            latency_ms,
            prompt_tokens: stream.prompt_tokens,
            completion_tokens: stream.completion_tokens,
        },
    ))
}

fn apply_and_emit(
    stream: &mut StreamAccumulator,
    data: &str,
    elapsed_ms: u128,
    on_event: &(dyn Fn(StreamEvent) + Sync),
) -> Result<(), String> {
    let (reasoning_len, content_len) = (stream.reasoning.len(), stream.content.len());
    stream.apply(data, elapsed_ms)?;
    if stream.reasoning.len() > reasoning_len {
        on_event(StreamEvent::Reasoning(
            stream.reasoning[reasoning_len..].to_string(),
        ));
    }
    if stream.content.len() > content_len {
        on_event(StreamEvent::Content(
            stream.content[content_len..].to_string(),
        ));
    }
    Ok(())
}

/// Non-streaming fallback for endpoints that don't accept the stream
/// parameters. Timed on its own, so the rejected attempt doesn't count.
/// No TTFT; TPS is approximate (whole-call average).
async fn chat_nonstream(
    provider: &Provider,
    prompt: &str,
    params: &ChatParams,
    client: &reqwest::Client,
    url: &str,
    timeout: Duration,
) -> Result<ChatResult, String> {
    let started = Instant::now();
    let native = messages_base(&provider.base_url);
    let mut payload = request_body(provider, prompt, params, false);
    let mut request = client.post(url).bearer_auth(&provider.api_key);
    if native {
        request = request.header("anthropic-version", "2023-06-01");
        payload["max_tokens"] = params.max_tokens.unwrap_or(1024).into();
    }
    let resp = request
        .json(&payload)
        .send()
        .await
        .map_err(|e| transport_error(e, timeout))?;
    let status = resp.status();
    let text = resp.text().await.map_err(|e| transport_error(e, timeout))?;
    if !status.is_success() {
        return Err(format!(
            "{}{}",
            http_error(status, &text),
            parameter_hint(status, params)
        ));
    }
    let body: serde_json::Value =
        serde_json::from_str(&text).map_err(|e| format!("bad json: {e}"))?;
    let latency_ms = started.elapsed().as_millis();
    if !body["error"].is_null() {
        return Err("provider returned an error envelope".into());
    }
    let usage = &body["usage"];
    let (content, finish_reason, prompt_tokens, completion_tokens) = if native {
        let text: String = body["content"]
            .as_array()
            .into_iter()
            .flatten()
            .filter(|block| block["type"] == "text")
            .filter_map(|block| block["text"].as_str())
            .collect();
        let input = usage["input_tokens"]
            .as_u64()
            .and_then(|n| n.checked_add(usage["cache_read_input_tokens"].as_u64().unwrap_or(0)))
            .and_then(|n| {
                n.checked_add(usage["cache_creation_input_tokens"].as_u64().unwrap_or(0))
            });
        (
            text,
            body["stop_reason"].as_str(),
            input,
            usage["output_tokens"].as_u64(),
        )
    } else {
        let choice = &body["choices"][0];
        (
            choice["message"]["content"]
                .as_str()
                .unwrap_or_default()
                .to_owned(),
            choice["finish_reason"].as_str(),
            usage["prompt_tokens"].as_u64(),
            usage["completion_tokens"].as_u64(),
        )
    };
    if content.trim().is_empty() {
        return Err("empty response: no answer text".into());
    }
    let model = body["model"]
        .as_str()
        .unwrap_or(&provider.model)
        .to_string();
    Ok(build_result(
        provider,
        Measured {
            content,
            model,
            finish_reason: finish_reason.map(str::to_owned),
            streamed: false,
            ttft_ms: None,
            first_content_ms: None,
            latency_ms,
            prompt_tokens,
            completion_tokens,
        },
    ))
}

struct Measured {
    content: String,
    model: String,
    finish_reason: Option<String>,
    streamed: bool,
    ttft_ms: Option<u128>,
    first_content_ms: Option<u128>,
    latency_ms: u128,
    prompt_tokens: Option<u64>,
    completion_tokens: Option<u64>,
}

fn is_cjk(c: char) -> bool {
    matches!(
        c as u32,
        0x3040..=0x30FF
            | 0x3400..=0x4DBF
            | 0x4E00..=0x9FFF
            | 0xAC00..=0xD7AF
            | 0xF900..=0xFAFF
            | 0x20000..=0x2FFFF
    )
}

/// Rough count for display only: about one token per CJK character and one
/// per four other characters.
fn estimate_tokens(text: &str) -> u64 {
    let cjk = text.chars().filter(|c| is_cjk(*c)).count();
    let other = text.chars().count() - cjk;
    (cjk + other / 4).max(1) as u64
}

fn build_result(provider: &Provider, measured: Measured) -> ChatResult {
    let Measured {
        content,
        model,
        finish_reason,
        streamed,
        ttft_ms,
        first_content_ms,
        latency_ms,
        prompt_tokens,
        mut completion_tokens,
    } = measured;

    let mut tokens_estimated = false;
    if completion_tokens.is_none() && !content.is_empty() {
        completion_tokens = Some(estimate_tokens(&content));
        tokens_estimated = true;
    }

    // Window from the first output token when known, else whole-call average.
    // An estimated count is too rough to publish as a rate.
    let gen_ms = ttft_ms
        .map(|t| latency_ms.saturating_sub(t))
        .unwrap_or(latency_ms);
    let tps = completion_tokens
        .filter(|_| gen_ms > 0 && !tokens_estimated)
        .map(|t| t as f64 / (gen_ms as f64 / 1000.0));

    let cost_usd = match (prompt_tokens, completion_tokens) {
        (Some(pin), Some(pout))
            if !tokens_estimated && provider.price_input > 0.0 && provider.price_output > 0.0 =>
        {
            Some(
                pin as f64 * provider.price_input / 1e6 + pout as f64 * provider.price_output / 1e6,
            )
        }
        _ => None,
    };

    ChatResult {
        content,
        model,
        finish_reason,
        ttft_ms,
        first_content_ms,
        latency_ms,
        prompt_tokens,
        completion_tokens,
        tokens_estimated,
        tps,
        cost_usd,
        streamed,
    }
}

#[derive(Debug, Serialize)]
pub struct ModelInfo {
    pub id: String,
    pub name: Option<String>,
    pub price_input: f64,
    pub price_output: f64,
}

/// GET {base_url}/models — OpenAI-compatible model listing.
/// Sends both `Authorization: Bearer` (OpenAI style) and `x-api-key`
/// (Anthropic style) so Anthropic's endpoint works too.
/// OpenRouter entries also carry official pricing → auto-filled.
pub async fn fetch_models(base_url: &str, api_key: &str) -> Result<Vec<ModelInfo>, String> {
    let base = base_url.trim_end_matches('/');
    let url = match base {
        "https://api.deepseek.com/anthropic" | "https://api.deepseek.com/anthropic/v1" => {
            "https://api.deepseek.com/models".to_owned()
        }
        _ => format!("{base}/models"),
    };
    let resp = http_client(METADATA_TIMEOUT)?
        .get(&url)
        .bearer_auth(api_key)
        .header("x-api-key", api_key)
        .header("anthropic-version", "2023-06-01")
        .send()
        .await
        .map_err(|e| format!("request failed: {e}"))?;
    let status = resp.status();
    let body: serde_json::Value = resp.json().await.map_err(|e| format!("bad json: {e}"))?;
    if !status.is_success() {
        return Err(format!("HTTP {status}: {body}"));
    }
    let entries = body["data"]
        .as_array()
        .or_else(|| body["models"].as_array())
        .ok_or("unexpected /models response shape")?;
    let mut models: Vec<ModelInfo> = entries
        .iter()
        .filter_map(|m| {
            let id = m["id"].as_str()?.to_string();
            let price = |k: &str| {
                m["pricing"][k]
                    .as_str()
                    .and_then(|s| s.parse::<f64>().ok())
                    .unwrap_or(0.0)
                    * 1e6
            };
            Some(ModelInfo {
                id,
                name: m["name"]
                    .as_str()
                    .or_else(|| m["display_name"].as_str())
                    .map(str::to_string),
                price_input: price("prompt"),
                price_output: price("completion"),
            })
        })
        .collect();
    models.sort_by(|a, b| a.id.cmp(&b.id));
    Ok(models)
}

/// Look up per-1M-token USD pricing for an OpenRouter model id
/// (e.g. "openai/gpt-4o"). Public endpoint, no key needed.
pub async fn fetch_openrouter_price(model: &str) -> Result<(f64, f64), String> {
    let resp: serde_json::Value = http_client(METADATA_TIMEOUT)?
        .get("https://openrouter.ai/api/v1/models")
        .send()
        .await
        .map_err(|e| e.to_string())?
        .json()
        .await
        .map_err(|e| e.to_string())?;
    let entry = resp["data"]
        .as_array()
        .and_then(|a| a.iter().find(|m| m["id"].as_str() == Some(model)))
        .ok_or_else(|| format!("model '{model}' not found on OpenRouter"))?;
    let parse = |k: &str| {
        entry["pricing"][k]
            .as_str()
            .unwrap_or("0")
            .parse::<f64>()
            .unwrap_or(0.0)
    };
    // API reports per-token USD → convert to per-1M
    Ok((parse("prompt") * 1e6, parse("completion") * 1e6))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::{Arc, Mutex};
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio::net::{TcpListener, TcpStream};

    fn provider(base_url: &str) -> Provider {
        Provider {
            id: "p".into(),
            name: "mock".into(),
            base_url: base_url.into(),
            api_key: "test-key".into(),
            model: "mock-model".into(),
            price_input: 0.0,
            price_output: 0.0,
        }
    }

    fn measured() -> Measured {
        Measured {
            content: "answer".into(),
            model: "m".into(),
            finish_reason: Some("stop".into()),
            streamed: true,
            ttft_ms: Some(1000),
            first_content_ms: Some(3000),
            latency_ms: 5000,
            prompt_tokens: Some(10),
            completion_tokens: Some(400),
        }
    }

    #[test]
    fn decoder_keeps_a_cjk_character_split_across_chunks() {
        let line = "data: {\"t\":\"測試\"}\n".as_bytes();
        // Cut inside the three-byte encoding of 測
        let cut = line.iter().position(|b| *b == 0xE6).unwrap() + 1;
        let mut decoder = SseDecoder::default();
        assert!(decoder.feed(&line[..cut]).is_empty());
        assert_eq!(
            decoder.feed(&line[cut..]),
            vec!["{\"t\":\"測試\"}".to_string()]
        );
    }

    #[test]
    fn decoder_keeps_done_and_returns_unterminated_tail() {
        let mut decoder = SseDecoder::default();
        let payloads =
            decoder.feed(b": comment\r\nevent: x\r\ndata: [DONE]\r\n\r\ndata: {\"a\":1}");
        assert_eq!(payloads, vec!["[DONE]"]);
        assert_eq!(decoder.finish(), Some("{\"a\":1}".to_string()));
    }

    #[test]
    fn accumulator_times_reasoning_and_answer_separately() {
        let mut s = StreamAccumulator::default();
        s.apply(
            r#"{"choices":[{"delta":{"role":"assistant","content":""}}]}"#,
            5,
        )
        .unwrap();
        assert_eq!(s.ttft_ms, None);
        s.apply(
            r#"{"choices":[{"delta":{"reasoning_content":"hmm"}}]}"#,
            100,
        )
        .unwrap();
        s.apply(r#"{"choices":[{"delta":{"reasoning":"more"}}]}"#, 150)
            .unwrap();
        s.apply(r#"{"choices":[{"delta":{"content":"hi"}}]}"#, 900)
            .unwrap();
        s.apply(r#"{"choices":[{"delta":{"content":"!"}}]}"#, 950)
            .unwrap();
        assert_eq!(s.ttft_ms, Some(100));
        assert_eq!(s.first_content_ms, Some(900));
        assert_eq!(s.content, "hi!");
    }

    #[test]
    fn accumulator_reports_errors_inside_a_stream() {
        let mut s = StreamAccumulator::default();
        let err = s
            .apply(r#"{"error":{"message":"overloaded"}}"#, 1)
            .unwrap_err();
        assert!(err.contains("overloaded"), "{err}");
        let err = s.apply(r#"{"error":"plain text"}"#, 1).unwrap_err();
        assert!(err.contains("plain text"), "{err}");
        s.apply(
            r#"{"error":null,"choices":[{"delta":{"content":"ok"}}]}"#,
            1,
        )
        .unwrap();
        assert_eq!(s.content, "ok");
    }

    #[test]
    fn tps_window_includes_reasoning_time() {
        // 400 tokens from first output at 1s to end at 5s, not from answer at 3s
        let r = build_result(&provider("x"), measured());
        assert_eq!(r.tps, Some(100.0));
    }

    #[test]
    fn estimated_tokens_produce_no_rate_or_cost() {
        let mut p = provider("x");
        p.price_output = 10.0;
        let r = build_result(
            &p,
            Measured {
                completion_tokens: None,
                ..measured()
            },
        );
        assert!(r.tokens_estimated);
        assert_eq!(r.tps, None);
        assert_eq!(r.cost_usd, None);
    }

    #[test]
    fn a_missing_half_of_the_rate_card_cannot_be_treated_as_free() {
        let mut p = provider("x");
        p.price_input = 5.0;
        assert_eq!(build_result(&p, measured()).cost_usd, None);
        p.price_output = 2.0;
        let estimated = build_result(&p, measured()).cost_usd.unwrap();
        assert!((estimated - 0.00085).abs() < 1e-12);
        p.price_input = 0.0;
        assert_eq!(build_result(&p, measured()).cost_usd, None);
    }

    #[test]
    fn estimate_counts_cjk_characters_individually() {
        assert_eq!(estimate_tokens("這是十個中文字測試用"), 10);
        assert_eq!(estimate_tokens("abcdefgh"), 2);
        assert_eq!(estimate_tokens("a"), 1);
    }

    #[test]
    fn request_body_only_sends_parameters_that_are_set() {
        let p = provider("x");
        let unset = request_body(&p, "hi", &ChatParams::default(), false);
        assert!(unset.get("max_tokens").is_none());
        assert!(unset.get("temperature").is_none());
        assert!(unset.get("stream").is_none());
        let params = ChatParams {
            max_tokens: Some(64),
            temperature: Some(0.0),
            seed: Some(42),
        };
        let set = request_body(&p, "hi", &params, true);
        assert_eq!(set["max_tokens"], 64);
        assert_eq!(set["temperature"], 0.0);
        assert_eq!(set["seed"], 42);
        assert_eq!(set["stream"], true);
    }

    #[test]
    fn http_error_truncates_long_bodies() {
        let long = "x".repeat(MAX_ERROR_BODY_CHARS + 10);
        let msg = http_error(reqwest::StatusCode::BAD_GATEWAY, &long);
        assert!(msg.starts_with("HTTP 502"));
        assert!(msg.ends_with('…'));
        assert!(!msg.contains(&long));
    }

    // ---- mock HTTP server ----

    struct Reply {
        status: &'static str,
        chunks: Vec<Vec<u8>>,
        delay: Duration,
        hang: bool,
    }

    impl Reply {
        fn new(status: &'static str, body: &str) -> Self {
            Self {
                status,
                chunks: vec![body.as_bytes().to_vec()],
                delay: Duration::ZERO,
                hang: false,
            }
        }
    }

    async fn read_request(socket: &mut TcpStream) -> String {
        let mut raw = Vec::new();
        let mut buf = [0u8; 4096];
        loop {
            let n = socket.read(&mut buf).await.unwrap();
            if n == 0 {
                return String::new();
            }
            raw.extend_from_slice(&buf[..n]);
            let text = String::from_utf8_lossy(&raw);
            if let Some(end) = text.find("\r\n\r\n") {
                let length = text[..end]
                    .lines()
                    .find_map(|l| {
                        l.to_ascii_lowercase()
                            .strip_prefix("content-length:")
                            .map(|v| v.trim().parse::<usize>().unwrap())
                    })
                    .unwrap_or(0);
                if raw.len() >= end + 4 + length {
                    return String::from_utf8_lossy(&raw[end + 4..]).to_string();
                }
            }
        }
    }

    /// Serves the replies in order, one per connection, and records the
    /// request bodies it received.
    async fn serve(replies: Vec<Reply>) -> (String, Arc<Mutex<Vec<String>>>) {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        let bodies = Arc::new(Mutex::new(Vec::new()));
        let seen = bodies.clone();
        tokio::spawn(async move {
            for reply in replies {
                let (mut socket, _) = listener.accept().await.unwrap();
                socket.set_nodelay(true).unwrap();
                let body = read_request(&mut socket).await;
                seen.lock().unwrap().push(body);
                let head = format!(
                    "HTTP/1.1 {}\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n",
                    reply.status
                );
                socket.write_all(head.as_bytes()).await.unwrap();
                for chunk in &reply.chunks {
                    socket.write_all(chunk).await.unwrap();
                    socket.flush().await.unwrap();
                    tokio::time::sleep(reply.delay).await;
                }
                if reply.hang {
                    tokio::time::sleep(Duration::from_secs(30)).await;
                }
                let _ = socket.shutdown().await;
            }
        });
        (base, bodies)
    }

    async fn call(base: &str) -> Result<ChatResult, String> {
        run_chat(
            &provider(base),
            "hi",
            &ChatParams::default(),
            Duration::from_secs(10),
            &|_| {},
        )
        .await
    }

    #[tokio::test]
    async fn streams_a_split_cjk_response_with_usage() {
        let sse = concat!(
            "data: {\"model\":\"real-model\",\"choices\":[{\"delta\":{\"content\":\"你好\"}}]}\n\n",
            "data: {\"choices\":[],\"usage\":{\"prompt_tokens\":3,\"completion_tokens\":2}}\n\n",
            "data: [DONE]\n\n",
        )
        .as_bytes();
        let cut = sse.iter().position(|b| *b == 0xE4).unwrap() + 1; // inside 你
        let (base, _) = serve(vec![Reply {
            status: "200 OK",
            chunks: vec![sse[..cut].to_vec(), sse[cut..].to_vec()],
            delay: Duration::from_millis(30),
            hang: false,
        }])
        .await;
        let r = call(&base).await.unwrap();
        assert_eq!(r.content, "你好");
        assert_eq!(r.model, "real-model");
        assert!(r.streamed);
        assert_eq!(r.completion_tokens, Some(2));
        assert!(!r.tokens_estimated);
    }

    #[tokio::test]
    async fn auth_and_rate_limit_errors_are_reported_without_a_retry() {
        for status in [
            "401 Unauthorized",
            "429 Too Many Requests",
            "500 Internal Server Error",
        ] {
            let (base, bodies) = serve(vec![
                Reply::new(status, "{\"error\":\"real reason\"}"),
                Reply::new("200 OK", "must not be requested"),
            ])
            .await;
            let err = call(&base).await.unwrap_err();
            assert!(err.contains(&status[..3]), "{err}");
            assert!(err.contains("real reason"), "{err}");
            assert_eq!(bodies.lock().unwrap().len(), 1, "{status} was retried");
        }
    }

    #[tokio::test]
    async fn native_messages_uses_text_blocks_and_counts_cached_input_once() {
        let (base, sent) = serve(vec![Reply::new("200 OK", r#"{"model":"m","stop_reason":"end_turn","content":[{"type":"thinking","thinking":"hidden"},{"type":"text","text":"OK"}],"usage":{"input_tokens":3,"cache_read_input_tokens":7,"cache_creation_input_tokens":2,"output_tokens":4}}"#)]).await;
        let r = call(&format!("{base}/anthropic")).await.unwrap();
        assert_eq!(r.content, "OK");
        assert_eq!(r.prompt_tokens, Some(12));
        assert_eq!(r.completion_tokens, Some(4));
        assert!(!r.streamed);
        assert_eq!(r.finish_reason.as_deref(), Some("end_turn"));
        let payload: serde_json::Value = serde_json::from_str(&sent.lock().unwrap()[0]).unwrap();
        assert_eq!(payload["max_tokens"], 1024);
        assert!(payload.get("stream_options").is_none());
    }

    #[tokio::test]
    async fn eof_without_a_terminal_marker_keeps_the_answer_as_interrupted() {
        let (base, _) = serve(vec![Reply::new(
            "200 OK",
            "data: {\"choices\":[{\"delta\":{\"content\":\"half\"}}]}\n\n",
        )])
        .await;
        let r = call(&base).await.unwrap();
        assert_eq!(r.content, "half");
        assert_eq!(r.finish_reason.as_deref(), Some("interrupted"));
    }

    #[tokio::test]
    async fn rejected_stream_falls_back_and_times_only_the_second_request() {
        let (base, bodies) = serve(vec![
            Reply {
                status: "400 Bad Request",
                chunks: vec![b"{\"error\":\"unknown stream_options\"}".to_vec()],
                delay: Duration::from_millis(300),
                hang: false,
            },
            Reply::new(
                "200 OK",
                r#"{"model":"m","choices":[{"message":{"content":"ok"}}],"usage":{"prompt_tokens":1,"completion_tokens":1}}"#,
            ),
        ])
        .await;
        let r = call(&base).await.unwrap();
        assert_eq!(r.content, "ok");
        assert!(!r.streamed);
        assert_eq!(r.ttft_ms, None);
        assert!(
            r.latency_ms < 300,
            "latency {} includes the rejected attempt",
            r.latency_ms
        );
        let bodies = bodies.lock().unwrap();
        assert!(bodies[0].contains("stream_options"));
        assert!(!bodies[1].contains("stream"));
    }

    #[tokio::test]
    async fn failed_fallback_reports_the_providers_error() {
        let (base, _) = serve(vec![
            Reply::new("400 Bad Request", "first"),
            Reply::new("400 Bad Request", "{\"error\":\"model does not exist\"}"),
        ])
        .await;
        let err = call(&base).await.unwrap_err();
        assert!(err.contains("model does not exist"), "{err}");
    }

    #[tokio::test]
    async fn rejected_request_names_the_optional_parameters_that_were_sent() {
        let (base, _) = serve(vec![
            Reply::new("400 Bad Request", "first"),
            Reply::new("400 Bad Request", "{\"error\":\"unsupported value\"}"),
        ])
        .await;
        let params = ChatParams {
            max_tokens: Some(16),
            temperature: Some(0.0),
            seed: None,
        };
        let err = run_chat(
            &provider(&base),
            "hi",
            &params,
            Duration::from_secs(10),
            &|_| {},
        )
        .await
        .unwrap_err();
        assert!(err.contains("unsupported value"), "{err}");
        assert!(err.contains("max_tokens、temperature"), "{err}");
    }

    #[tokio::test]
    async fn no_parameter_hint_when_none_were_sent() {
        let (base, _) = serve(vec![
            Reply::new("400 Bad Request", "first"),
            Reply::new("400 Bad Request", "{\"error\":\"bad model\"}"),
        ])
        .await;
        let err = call(&base).await.unwrap_err();
        assert!(!err.contains("留空再試"), "{err}");
    }

    #[test]
    fn parameter_hint_is_only_for_rejections_of_the_request() {
        let params = ChatParams {
            max_tokens: Some(16),
            temperature: None,
            seed: None,
        };
        assert_eq!(
            parameter_hint(reqwest::StatusCode::UNAUTHORIZED, &params),
            ""
        );
        assert!(
            parameter_hint(reqwest::StatusCode::UNPROCESSABLE_ENTITY, &params)
                .contains("max_tokens")
        );
    }

    #[tokio::test]
    async fn error_inside_a_200_stream_fails_the_run() {
        let (base, _) = serve(vec![Reply::new(
            "200 OK",
            "data: {\"choices\":[{\"delta\":{\"content\":\"par\"}}]}\n\ndata: {\"error\":{\"message\":\"upstream died\"}}\n\n",
        )])
        .await;
        let err = call(&base).await.unwrap_err();
        assert!(err.contains("upstream died"), "{err}");
    }

    #[tokio::test]
    async fn a_200_with_no_events_fails_the_run() {
        let (base, _) = serve(vec![Reply::new("200 OK", "<html>not sse</html>")]).await;
        let err = call(&base).await.unwrap_err();
        assert!(err.contains("empty response"), "{err}");
    }

    #[tokio::test]
    async fn hung_stream_times_out() {
        let (base, _) = serve(vec![Reply {
            status: "200 OK",
            chunks: vec![b"data: {\"choices\":[{\"delta\":{\"content\":\"x\"}}]}\n\n".to_vec()],
            delay: Duration::ZERO,
            hang: true,
        }])
        .await;
        let err = run_chat(
            &provider(&base),
            "hi",
            &ChatParams::default(),
            Duration::from_millis(300),
            &|_| {},
        )
        .await
        .unwrap_err();
        assert!(err.contains("timeout"), "{err}");
    }

    #[tokio::test]
    async fn stream_events_are_pushed_in_order() {
        let (base, _) = serve(vec![Reply::new(
            "200 OK",
            concat!(
                "data: {\"choices\":[{\"delta\":{\"reasoning_content\":\"hmm\"}}]}\n\n",
                "data: {\"choices\":[{\"delta\":{\"content\":\"你\"}}]}\n\n",
                "data: {\"choices\":[{\"delta\":{\"content\":\"好\"}}]}\n\n",
            ),
        )])
        .await;
        let events = Mutex::new(Vec::new());
        let push = |e| events.lock().unwrap().push(e);
        run_chat(
            &provider(&base),
            "hi",
            &ChatParams::default(),
            Duration::from_secs(10),
            &push,
        )
        .await
        .unwrap();
        assert_eq!(
            *events.lock().unwrap(),
            vec![
                StreamEvent::Reasoning("hmm".into()),
                StreamEvent::Content("你".into()),
                StreamEvent::Content("好".into()),
            ]
        );
    }

    #[tokio::test]
    async fn cancelling_stops_a_hung_stream_at_once() {
        let (base, _) = serve(vec![Reply {
            status: "200 OK",
            chunks: vec![b"data: {\"choices\":[{\"delta\":{\"content\":\"x\"}}]}\n\n".to_vec()],
            delay: Duration::ZERO,
            hang: true,
        }])
        .await;
        let (tx, rx) = tokio::sync::oneshot::channel();
        tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(200)).await;
            let _ = tx.send(());
        });
        let started = Instant::now();
        let err = chat_completion(&provider(&base), "hi", &ChatParams::default(), &|_| {}, rx)
            .await
            .unwrap_err();
        assert_eq!(err, CANCELLED);
        assert!(started.elapsed() < Duration::from_secs(5));
    }

    #[tokio::test]
    async fn parameters_reach_the_provider() {
        let (base, bodies) = serve(vec![Reply::new(
            "200 OK",
            "data: {\"choices\":[{\"delta\":{\"content\":\"x\"}}]}\n\n",
        )])
        .await;
        let params = ChatParams {
            max_tokens: Some(16),
            temperature: Some(0.5),
            seed: None,
        };
        run_chat(
            &provider(&base),
            "hi",
            &params,
            Duration::from_secs(10),
            &|_| {},
        )
        .await
        .unwrap();
        let sent: serde_json::Value = serde_json::from_str(&bodies.lock().unwrap()[0]).unwrap();
        assert_eq!(sent["max_tokens"], 16);
        assert_eq!(sent["temperature"], 0.5);
    }
}
