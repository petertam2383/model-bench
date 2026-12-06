use crate::providers::Provider;
use keyring::Entry;
use std::collections::HashSet;
use std::fs;
use std::io::ErrorKind;
use std::path::{Path, PathBuf};
use tauri::Manager;

/// Provider metadata (name / base_url / model / pricing) lives in
/// %APPDATA%/dev.modelbench.app/providers.json — WITHOUT api keys.
/// Keys live in Windows Credential Manager under service
/// "dev.modelbench.app", one entry per provider id, so nothing
/// secret ever touches the disk or reaches the webview.
const KEYRING_SERVICE: &str = "dev.modelbench.app";

pub trait SecretStore: Send {
    fn get(&self, id: &str) -> Option<String>;
    fn set(&self, id: &str, key: &str) -> Result<(), String>;
    fn delete(&self, id: &str);
}

struct OsKeyring;

impl OsKeyring {
    fn entry(id: &str) -> Result<Entry, String> {
        Entry::new(KEYRING_SERVICE, id).map_err(|e| e.to_string())
    }
}

impl SecretStore for OsKeyring {
    fn get(&self, id: &str) -> Option<String> {
        Self::entry(id).ok()?.get_password().ok()
    }

    fn set(&self, id: &str, key: &str) -> Result<(), String> {
        Self::entry(id)?
            .set_password(key)
            .map_err(|e| e.to_string())
    }

    fn delete(&self, id: &str) {
        if let Ok(entry) = Self::entry(id) {
            let _ = entry.delete_credential();
        }
    }
}

fn mask(mut provider: Provider) -> Provider {
    if !provider.api_key.is_empty() {
        let tail: String = provider
            .api_key
            .chars()
            .rev()
            .take(4)
            .collect::<String>()
            .chars()
            .rev()
            .collect();
        provider.api_key = format!("••••{tail}");
    }
    provider
}

/// Replaces the file in one step, so a crash mid-write can't leave it truncated.
fn write_atomic(path: &Path, contents: &str) -> Result<(), String> {
    let mut tmp = path.as_os_str().to_owned();
    tmp.push(".tmp");
    let tmp = PathBuf::from(tmp);
    fs::write(&tmp, contents).map_err(|e| e.to_string())?;
    fs::rename(&tmp, path).map_err(|e| e.to_string())
}

pub struct ProviderStore {
    path: PathBuf,
    providers: Vec<Provider>,
    secrets: Box<dyn SecretStore>,
    /// Keys the keyring refused during migration. They stay in the file until
    /// a later attempt succeeds; removing them would lose them for good.
    unmigrated: HashSet<String>,
    /// Set when the existing file couldn't be read. All writes are refused so
    /// that the file is never replaced by an empty list.
    load_error: Option<String>,
}

impl ProviderStore {
    pub fn load(app: &tauri::AppHandle) -> Self {
        let dir = app
            .path()
            .app_config_dir()
            .map_err(|e| e.to_string())
            .and_then(|dir| {
                fs::create_dir_all(&dir)
                    .map(|_| dir)
                    .map_err(|e| e.to_string())
            });
        match dir {
            Ok(dir) => Self::open(dir.join("providers.json"), Box::new(OsKeyring)),
            Err(e) => Self {
                path: PathBuf::new(),
                providers: Vec::new(),
                secrets: Box::new(OsKeyring),
                unmigrated: HashSet::new(),
                load_error: Some(format!("找不到設定資料夾：{e}")),
            },
        }
    }

    pub fn open(path: PathBuf, secrets: Box<dyn SecretStore>) -> Self {
        let parsed = match fs::read_to_string(&path) {
            Ok(raw) if raw.trim().is_empty() => Ok(Vec::new()),
            Ok(raw) => serde_json::from_str::<Vec<Provider>>(&raw)
                .map_err(|e| format!("{} 無法解析：{e}", path.display())),
            Err(e) if e.kind() == ErrorKind::NotFound => Ok(Vec::new()),
            Err(e) => Err(format!("{} 無法讀取：{e}", path.display())),
        };
        let (mut providers, load_error) = match parsed {
            Ok(providers) => (providers, None),
            Err(e) => (Vec::new(), Some(e)),
        };

        let mut unmigrated = HashSet::new();
        let mut had_plaintext = false;
        for p in &mut providers {
            if p.api_key.is_empty() {
                p.api_key = secrets.get(&p.id).unwrap_or_default();
            } else {
                // migrate plaintext keys written by older versions
                had_plaintext = true;
                if secrets.set(&p.id, &p.api_key).is_err() {
                    unmigrated.insert(p.id.clone());
                }
            }
        }
        let store = Self {
            path,
            providers,
            secrets,
            unmigrated,
            load_error,
        };
        if had_plaintext {
            let _ = store.persist(); // strip migrated keys from disk immediately
        }
        store
    }

    pub fn load_error(&self) -> Option<String> {
        self.load_error.clone()
    }

    fn ensure_writable(&self) -> Result<(), String> {
        match &self.load_error {
            Some(e) => Err(format!("{e}\n為免覆蓋原有資料，已停止寫入。")),
            None => Ok(()),
        }
    }

    /// Providers with api keys masked — this is all the webview ever sees.
    pub fn list_masked(&self) -> Vec<Provider> {
        self.providers.iter().cloned().map(mask).collect()
    }

    /// Full provider including real key — backend use only.
    pub fn get(&self, id: &str) -> Option<Provider> {
        self.providers.iter().find(|p| p.id == id).cloned()
    }

    /// The stored key, only if it would go to the host it was saved for.
    pub fn key_for_endpoint(&self, id: &str, base_url: &str) -> Option<String> {
        let wanted = base_url.trim_end_matches('/');
        self.providers
            .iter()
            .find(|p| p.id == id && p.base_url.trim_end_matches('/') == wanted)
            .map(|p| p.api_key.clone())
    }

    pub fn upsert(&mut self, mut provider: Provider) -> Result<(), String> {
        self.ensure_writable()?;
        // empty or masked key = "keep the stored one"
        if provider.api_key.is_empty() || provider.api_key.starts_with("••••") {
            let existing = self.get(&provider.id);
            // A saved key may only ever go to the endpoint it was saved for.
            if let Some(existing) = &existing {
                let same_endpoint = existing.base_url.trim_end_matches('/')
                    == provider.base_url.trim_end_matches('/');
                if !existing.api_key.is_empty() && !same_endpoint {
                    return Err(
                        "Base URL 已更改，請重新輸入 API Key（已存的 key 不會送去新的 Base URL）"
                            .to_string(),
                    );
                }
            }
            provider.api_key = existing.map(|p| p.api_key).unwrap_or_default();
        } else {
            self.secrets.set(&provider.id, &provider.api_key)?;
            self.unmigrated.remove(&provider.id);
        }
        match self.providers.iter_mut().find(|p| p.id == provider.id) {
            Some(existing) => *existing = provider,
            None => self.providers.push(provider),
        }
        self.persist()
    }

    /// Copies a provider and its key under a new id; returns the masked copy.
    pub fn duplicate(&mut self, id: &str, new_id: String) -> Result<Provider, String> {
        self.ensure_writable()?;
        let mut copy = self.get(id).ok_or("provider not found")?;
        if !copy.api_key.is_empty() {
            self.secrets.set(&new_id, &copy.api_key)?;
        }
        copy.id = new_id;
        copy.name = format!("{} (副本)", copy.name);
        self.providers.push(copy.clone());
        self.persist()?;
        Ok(mask(copy))
    }

    pub fn remove(&mut self, id: &str) -> Result<(), String> {
        self.ensure_writable()?;
        self.secrets.delete(id);
        self.unmigrated.remove(id);
        self.providers.retain(|p| p.id != id);
        self.persist()
    }

    fn persist(&self) -> Result<(), String> {
        self.ensure_writable()?;
        let mut stripped = self.providers.clone();
        for p in &mut stripped {
            if !self.unmigrated.contains(&p.id) {
                p.api_key.clear();
            }
        }
        let json = serde_json::to_string_pretty(&stripped).map_err(|e| e.to_string())?;
        write_atomic(&self.path, &json)
    }
}

/// Identifies one logged call. Older records have no `provider_id`, so the
/// display name stands in for them.
#[derive(Debug, Clone, serde::Deserialize)]
pub struct ResultKey {
    pub ts: u64,
    pub provider_id: Option<String>,
    pub provider: String,
}

impl ResultKey {
    fn matches(&self, record: &serde_json::Value) -> bool {
        record["ts"].as_u64() == Some(self.ts)
            && match (&self.provider_id, record["provider_id"].as_str()) {
                (Some(id), Some(rid)) => id == rid,
                _ => record["provider"].as_str() == Some(self.provider.as_str()),
            }
    }
}

/// Benchmark run history — JSONL, one JSON object per completed call,
/// at %APPDATA%/dev.modelbench.app/results.jsonl (contains no api keys)
#[derive(Default)]
pub struct ResultLog {
    path: PathBuf,
}

impl ResultLog {
    pub fn new(app: &tauri::AppHandle) -> Result<Self, String> {
        let dir = app.path().app_config_dir().map_err(|e| e.to_string())?;
        fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
        Ok(Self {
            path: dir.join("results.jsonl"),
        })
    }

    pub fn append(&self, value: &serde_json::Value) -> Result<(), String> {
        use std::io::Write;
        let mut f = fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&self.path)
            .map_err(|e| e.to_string())?;
        let line = serde_json::to_string(value).map_err(|e| e.to_string())?;
        writeln!(f, "{line}").map_err(|e| e.to_string())
    }

    pub fn list(&self) -> Vec<serde_json::Value> {
        fs::read_to_string(&self.path)
            .ok()
            .map(|raw| {
                raw.lines()
                    .filter_map(|l| serde_json::from_str(l).ok())
                    .collect()
            })
            .unwrap_or_default()
    }

    pub fn clear(&self) -> Result<(), String> {
        fs::write(&self.path, "").map_err(|e| e.to_string())
    }

    /// Sets (1–5) or clears (None) the rating of the record matching `key`.
    /// Rewrites the log atomically; lines that don't parse are kept as-is.
    pub fn set_rating(&self, key: &ResultKey, rating: Option<u8>) -> Result<(), String> {
        if rating.is_some_and(|r| !(1..=5).contains(&r)) {
            return Err("評分必須係 1–5".to_string());
        }
        let raw = fs::read_to_string(&self.path).map_err(|e| e.to_string())?;
        let mut found = false;
        let mut out = String::with_capacity(raw.len() + 16);
        for line in raw.lines() {
            match serde_json::from_str::<serde_json::Value>(line) {
                Ok(mut record) if !found && key.matches(&record) => {
                    found = true;
                    record["rating"] = rating.map_or(serde_json::Value::Null, Into::into);
                    out.push_str(&serde_json::to_string(&record).map_err(|e| e.to_string())?);
                }
                _ => out.push_str(line),
            }
            out.push('\n');
        }
        if !found {
            return Err("找不到該筆紀錄".to_string());
        }
        write_atomic(&self.path, &out)
    }

    /// Writes all results to the Downloads folder and returns the file's path.
    pub fn export(&self, format: &str) -> Result<String, String> {
        let records = self.list();
        if records.is_empty() {
            return Err("沒有可匯出的紀錄".to_string());
        }
        let contents = match format {
            "csv" => results_to_csv(&records),
            "json" => serde_json::to_string_pretty(&records).map_err(|e| e.to_string())?,
            other => return Err(format!("unknown export format: {other}")),
        };
        let dir = dirs::download_dir()
            .or_else(|| self.path.parent().map(Path::to_path_buf))
            .ok_or("找不到匯出資料夾")?;
        let stamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map_err(|e| e.to_string())?
            .as_millis();
        let path = dir.join(format!("model-bench-results-{stamp}.{format}"));
        fs::write(&path, contents).map_err(|e| e.to_string())?;
        Ok(path.display().to_string())
    }
}

const CSV_COLUMNS: [&str; 23] = [
    "run_id",
    "repeat",
    "challenge",
    "rating",
    "status",
    "ts",
    "provider",
    "model",
    "streamed",
    "ttft_ms",
    "first_content_ms",
    "latency_ms",
    "prompt_tokens",
    "completion_tokens",
    "tokens_estimated",
    "tps",
    "cost_usd",
    "max_tokens",
    "temperature",
    "seed",
    "requested_model",
    "error",
    "prompt",
];

fn csv_cell(value: &serde_json::Value) -> String {
    let text = match value {
        serde_json::Value::Null => String::new(),
        serde_json::Value::String(s) => {
            // A cell starting like this would run as a formula in a spreadsheet.
            if s.starts_with(['=', '+', '-', '@', '\t', '\r']) {
                format!("'{s}")
            } else {
                s.clone()
            }
        }
        other => other.to_string(),
    };
    if text.contains([',', '"', '\n', '\r']) {
        format!("\"{}\"", text.replace('"', "\"\""))
    } else {
        text
    }
}

/// UTF-8 BOM first, so Excel reads Chinese text correctly.
fn results_to_csv(records: &[serde_json::Value]) -> String {
    let mut out = String::from("\u{FEFF}");
    out.push_str(&CSV_COLUMNS.join(","));
    out.push_str("\r\n");
    for record in records {
        let row: Vec<String> = CSV_COLUMNS
            .iter()
            .map(|column| match (*column, record.get(*column)) {
                // Records from older versions only ever logged successes.
                ("status", None) => "ok".to_string(),
                (_, Some(value)) => csv_cell(value),
                (_, None) => String::new(),
            })
            .collect();
        out.push_str(&row.join(","));
        out.push_str("\r\n");
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::collections::HashMap;
    use std::sync::atomic::{AtomicU32, Ordering};
    use std::sync::{Arc, Mutex};

    #[derive(Clone, Default)]
    struct FakeSecrets {
        keys: Arc<Mutex<HashMap<String, String>>>,
        refuse_set: Arc<Mutex<bool>>,
    }

    impl SecretStore for FakeSecrets {
        fn get(&self, id: &str) -> Option<String> {
            self.keys.lock().unwrap().get(id).cloned()
        }
        fn set(&self, id: &str, key: &str) -> Result<(), String> {
            if *self.refuse_set.lock().unwrap() {
                return Err("keyring unavailable".to_string());
            }
            self.keys
                .lock()
                .unwrap()
                .insert(id.to_string(), key.to_string());
            Ok(())
        }
        fn delete(&self, id: &str) {
            self.keys.lock().unwrap().remove(id);
        }
    }

    fn temp_file() -> PathBuf {
        static NEXT: AtomicU32 = AtomicU32::new(0);
        let dir = std::env::temp_dir().join(format!(
            "model-bench-test-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir_all(&dir).unwrap();
        dir.join("providers.json")
    }

    fn provider(id: &str, key: &str) -> Provider {
        Provider {
            id: id.into(),
            name: format!("name-{id}"),
            base_url: "https://example.test/v1".into(),
            api_key: key.into(),
            model: "m".into(),
            price_input: 1.0,
            price_output: 2.0,
        }
    }

    fn open(path: &Path, secrets: &FakeSecrets) -> ProviderStore {
        ProviderStore::open(path.to_path_buf(), Box::new(secrets.clone()))
    }

    #[test]
    fn unparsable_file_is_left_untouched_and_writes_are_refused() {
        let path = temp_file();
        fs::write(&path, "{ not json").unwrap();
        let mut store = open(&path, &FakeSecrets::default());

        assert!(store.list_masked().is_empty());
        assert!(store.load_error().unwrap().contains("無法解析"));
        assert!(store.upsert(provider("a", "secret")).is_err());
        assert!(store.remove("a").is_err());
        assert!(store.duplicate("a", "b".into()).is_err());
        assert_eq!(fs::read_to_string(&path).unwrap(), "{ not json");
    }

    #[test]
    fn missing_or_blank_file_means_an_empty_store() {
        let path = temp_file();
        let secrets = FakeSecrets::default();
        assert!(open(&path, &secrets).load_error().is_none());
        fs::write(&path, " \n").unwrap();
        let mut store = open(&path, &secrets);
        assert!(store.load_error().is_none());
        store.upsert(provider("a", "secret")).unwrap();
    }

    #[test]
    fn keys_stay_out_of_the_file_and_the_masked_list() {
        let path = temp_file();
        let secrets = FakeSecrets::default();
        let mut store = open(&path, &secrets);
        store.upsert(provider("a", "super-secret-1234")).unwrap();

        assert!(!fs::read_to_string(&path).unwrap().contains("super-secret"));
        let listed = store.list_masked();
        assert_eq!(listed[0].api_key, "••••1234");
        assert_eq!(secrets.get("a").unwrap(), "super-secret-1234");
        assert_eq!(store.get("a").unwrap().api_key, "super-secret-1234");
    }

    #[test]
    fn plaintext_key_is_stripped_after_a_successful_migration() {
        let path = temp_file();
        let secrets = FakeSecrets::default();
        fs::write(
            &path,
            serde_json::to_string(&[provider("a", "old-plain")]).unwrap(),
        )
        .unwrap();

        let store = open(&path, &secrets);

        assert_eq!(secrets.get("a").unwrap(), "old-plain");
        assert_eq!(store.get("a").unwrap().api_key, "old-plain");
        assert!(!fs::read_to_string(&path).unwrap().contains("old-plain"));
    }

    #[test]
    fn plaintext_key_stays_on_disk_until_the_keyring_accepts_it() {
        let path = temp_file();
        let secrets = FakeSecrets::default();
        *secrets.refuse_set.lock().unwrap() = true;
        fs::write(
            &path,
            serde_json::to_string(&[provider("a", "old-plain"), provider("b", "")]).unwrap(),
        )
        .unwrap();

        let store = open(&path, &secrets);
        assert_eq!(store.get("a").unwrap().api_key, "old-plain");
        assert!(fs::read_to_string(&path).unwrap().contains("old-plain"));
        drop(store);

        *secrets.refuse_set.lock().unwrap() = false;
        let store = open(&path, &secrets);
        assert_eq!(store.get("a").unwrap().api_key, "old-plain");
        assert!(!fs::read_to_string(&path).unwrap().contains("old-plain"));
    }

    #[test]
    fn saving_with_a_blank_or_masked_key_keeps_the_stored_one() {
        let path = temp_file();
        let secrets = FakeSecrets::default();
        let mut store = open(&path, &secrets);
        store.upsert(provider("a", "real-key")).unwrap();

        let mut edited = provider("a", "");
        edited.model = "new-model".into();
        store.upsert(edited).unwrap();
        store.upsert(provider("a", "••••-key")).unwrap();

        assert_eq!(store.get("a").unwrap().api_key, "real-key");
        assert_eq!(secrets.get("a").unwrap(), "real-key");
    }

    #[test]
    fn saved_key_does_not_follow_a_changed_base_url() {
        let path = temp_file();
        let secrets = FakeSecrets::default();
        let mut store = open(&path, &secrets);
        store.upsert(provider("a", "real-key")).unwrap();

        let mut moved = provider("a", "");
        moved.base_url = "https://other.test/v1".into();
        let err = store.upsert(moved.clone()).unwrap_err();
        assert!(err.contains("重新輸入"), "{err}");
        assert_eq!(store.get("a").unwrap().base_url, "https://example.test/v1");

        // A masked key counts as blank too.
        moved.api_key = "••••-key".into();
        assert!(store.upsert(moved.clone()).is_err());

        // A trailing slash is the same endpoint.
        let mut slash = provider("a", "");
        slash.base_url = "https://example.test/v1/".into();
        store.upsert(slash).unwrap();
        assert_eq!(store.get("a").unwrap().api_key, "real-key");

        // Moving with a newly entered key is allowed.
        moved.api_key = "new-key".into();
        store.upsert(moved).unwrap();
        assert_eq!(store.get("a").unwrap().api_key, "new-key");
    }

    #[test]
    fn a_provider_without_a_key_can_change_base_url() {
        let path = temp_file();
        let mut store = open(&path, &FakeSecrets::default());
        store.upsert(provider("a", "")).unwrap();
        let mut moved = provider("a", "");
        moved.base_url = "http://localhost:11434/v1".into();
        store.upsert(moved).unwrap();
        assert_eq!(
            store.get("a").unwrap().base_url,
            "http://localhost:11434/v1"
        );
    }

    #[test]
    fn duplicate_copies_the_key_and_returns_it_masked() {
        let path = temp_file();
        let secrets = FakeSecrets::default();
        let mut store = open(&path, &secrets);
        store.upsert(provider("a", "real-key-9876")).unwrap();

        let copy = store.duplicate("a", "b".into()).unwrap();

        assert_eq!(copy.id, "b");
        assert_eq!(copy.api_key, "••••9876");
        assert_eq!(secrets.get("b").unwrap(), "real-key-9876");
        assert_eq!(store.get("b").unwrap().api_key, "real-key-9876");

        store.remove("a").unwrap();
        assert_eq!(secrets.get("b").unwrap(), "real-key-9876");
        assert!(secrets.get("a").is_none());
    }

    #[test]
    fn stored_key_is_only_released_for_its_own_endpoint() {
        let path = temp_file();
        let mut store = open(&path, &FakeSecrets::default());
        store.upsert(provider("a", "real-key")).unwrap();

        assert_eq!(
            store
                .key_for_endpoint("a", "https://example.test/v1/")
                .as_deref(),
            Some("real-key")
        );
        assert_eq!(store.key_for_endpoint("a", "https://evil.test/v1"), None);
        assert_eq!(
            store.key_for_endpoint("missing", "https://example.test/v1"),
            None
        );
    }

    #[test]
    fn csv_quotes_special_cells_and_neutralizes_formulas() {
        let records = vec![
            json!({"run_id":"r1","status":"ok","provider":"a,b","prompt":"say \"hi\"\nnow","latency_ms":12,"tps":1.5,"streamed":true}),
            json!({"run_id":"r1","status":"error","provider":"=HYPERLINK(1)","error":"-bad","model":"中文"}),
        ];
        let csv = results_to_csv(&records);
        assert!(csv.starts_with('\u{FEFF}'));
        assert!(csv.contains("\"a,b\""));
        assert!(csv.contains("\"say \"\"hi\"\"\nnow\""));
        assert!(csv.contains(",12,"));
        assert!(csv.contains("'=HYPERLINK(1)"));
        assert!(csv.contains("'-bad"));
        assert!(csv.contains("中文"));
    }

    #[test]
    fn csv_rows_from_older_records_count_as_successes() {
        let csv = results_to_csv(&[json!({"provider":"old","latency_ms":5})]);
        let row = csv.lines().nth(1).unwrap();
        let status_col = CSV_COLUMNS.iter().position(|c| *c == "status").unwrap();
        assert_eq!(row.split(',').nth(status_col), Some("ok"));
    }

    #[test]
    fn rating_updates_only_the_matching_record() {
        let path = temp_file().with_file_name("results.jsonl");
        let log = ResultLog { path: path.clone() };
        log.append(&json!({"ts": 1, "provider_id": "a", "provider": "A"}))
            .unwrap();
        log.append(&json!({"ts": 1, "provider_id": "b", "provider": "B"}))
            .unwrap();
        log.append(&json!({"ts": 2, "provider": "Old"})).unwrap();
        fs::write(&path, fs::read_to_string(&path).unwrap() + "not json\n").unwrap();

        let key = |ts, id: Option<&str>, name: &str| ResultKey {
            ts,
            provider_id: id.map(str::to_string),
            provider: name.to_string(),
        };
        log.set_rating(&key(1, Some("b"), "B"), Some(4)).unwrap();
        log.set_rating(&key(2, None, "Old"), Some(2)).unwrap();
        let records = log.list();
        assert_eq!(records[0].get("rating"), None);
        assert_eq!(records[1]["rating"], 4);
        assert_eq!(records[2]["rating"], 2);
        assert!(fs::read_to_string(&path).unwrap().contains("not json"));

        log.set_rating(&key(1, Some("b"), "B"), None).unwrap();
        assert!(log.list()[1]["rating"].is_null());
        assert!(log.set_rating(&key(9, None, "x"), Some(1)).is_err());
        assert!(log.set_rating(&key(1, Some("a"), "A"), Some(6)).is_err());
    }

    #[test]
    fn export_writes_nothing_for_an_empty_log() {
        let path = temp_file().with_file_name("results.jsonl");
        let log = ResultLog { path };
        assert!(log.export("csv").is_err());
    }
}
