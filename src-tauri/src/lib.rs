mod providers;
mod storage;

use providers::{ChatParams, Provider, StreamEvent};
use std::collections::HashMap;
use std::sync::Mutex;
use storage::{ProviderStore, ResultKey, ResultLog};
use tauri::ipc::Channel;
use tauri::Manager;
use tokio::sync::oneshot;

pub struct AppState {
    pub store: Mutex<ProviderStore>,
    pub results: ResultLog,
    /// In-flight calls by frontend-chosen id, so they can be cancelled.
    pub calls: Mutex<HashMap<String, oneshot::Sender<()>>>,
}

#[tauri::command]
fn list_providers(state: tauri::State<AppState>) -> Vec<Provider> {
    state.store.lock().unwrap().list_masked()
}

#[tauri::command]
fn save_provider(state: tauri::State<AppState>, provider: Provider) -> Result<(), String> {
    state.store.lock().unwrap().upsert(provider)
}

#[tauri::command]
fn delete_provider(state: tauri::State<AppState>, id: String) -> Result<(), String> {
    state.store.lock().unwrap().remove(&id)
}

#[tauri::command]
fn duplicate_provider(
    state: tauri::State<AppState>,
    id: String,
    new_id: String,
) -> Result<Provider, String> {
    state.store.lock().unwrap().duplicate(&id, new_id)
}

#[tauri::command]
fn provider_store_error(state: tauri::State<AppState>) -> Option<String> {
    state.store.lock().unwrap().load_error()
}

#[tauri::command]
async fn send_chat(
    state: tauri::State<'_, AppState>,
    call_id: String,
    provider_id: String,
    prompt: String,
    params: Option<ChatParams>,
    on_event: Channel<StreamEvent>,
) -> Result<providers::ChatResult, String> {
    let provider = {
        let store = state.store.lock().unwrap();
        store.get(&provider_id).ok_or("provider not found")?
    };
    let (cancel_tx, cancel_rx) = oneshot::channel();
    state
        .calls
        .lock()
        .unwrap()
        .insert(call_id.clone(), cancel_tx);
    // A closed channel (window reloaded) only loses the live view, not the result.
    let push = |event| {
        let _ = on_event.send(event);
    };
    let result = providers::chat_completion(
        &provider,
        &prompt,
        &params.unwrap_or_default(),
        &push,
        cancel_rx,
    )
    .await;
    state.calls.lock().unwrap().remove(&call_id);
    result
}

#[tauri::command]
fn cancel_chat(state: tauri::State<AppState>, call_id: String) {
    if let Some(tx) = state.calls.lock().unwrap().remove(&call_id) {
        let _ = tx.send(());
    }
}

#[tauri::command]
fn rate_result(
    state: tauri::State<AppState>,
    key: ResultKey,
    rating: Option<u8>,
) -> Result<(), String> {
    state.results.set_rating(&key, rating)
}

#[tauri::command]
fn append_result(state: tauri::State<AppState>, result: serde_json::Value) -> Result<(), String> {
    state.results.append(&result)
}

#[tauri::command]
fn list_results(state: tauri::State<AppState>) -> Vec<serde_json::Value> {
    state.results.list()
}

#[tauri::command]
fn clear_results(state: tauri::State<AppState>) -> Result<(), String> {
    state.results.clear()
}

#[tauri::command]
fn export_results(state: tauri::State<AppState>, format: String) -> Result<String, String> {
    state.results.export(&format)
}

#[tauri::command]
async fn fetch_price(model: String) -> Result<(f64, f64), String> {
    providers::fetch_openrouter_price(&model).await
}

#[tauri::command]
async fn fetch_models(
    state: tauri::State<'_, AppState>,
    base_url: String,
    api_key: String,
    provider_id: Option<String>,
) -> Result<Vec<providers::ModelInfo>, String> {
    // While editing, a blank key field means "use the saved key".
    let editing = provider_id.filter(|_| api_key.is_empty());
    let stored = editing
        .as_deref()
        .and_then(|id| state.store.lock().unwrap().key_for_endpoint(id, &base_url));
    let key_withheld = editing.is_some() && stored.is_none();
    providers::fetch_models(&base_url, stored.as_deref().unwrap_or(&api_key))
        .await
        .map_err(|e| explain_withheld_key(e, key_withheld))
}

fn explain_withheld_key(error: String, key_withheld: bool) -> String {
    if key_withheld {
        format!("{error}\n（這次沒有送出 API Key：已存的 key 只會送去原本的 Base URL。改了 Base URL 請重新輸入。）")
    } else {
        error
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .setup(|app| {
            let store = ProviderStore::load(app.handle());
            let results = ResultLog::new(app.handle()).unwrap_or_default();
            app.manage(AppState {
                store: Mutex::new(store),
                results,
                calls: Mutex::new(HashMap::new()),
            });
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            list_providers,
            save_provider,
            delete_provider,
            duplicate_provider,
            provider_store_error,
            send_chat,
            cancel_chat,
            rate_result,
            append_result,
            list_results,
            clear_results,
            export_results,
            fetch_price,
            fetch_models
        ])
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}

#[cfg(test)]
mod tests {
    use super::explain_withheld_key;

    #[test]
    fn listing_error_explains_a_withheld_key() {
        let explained = explain_withheld_key("HTTP 401".to_string(), true);
        assert!(explained.starts_with("HTTP 401"));
        assert!(explained.contains("重新輸入"));
        assert_eq!(
            explain_withheld_key("HTTP 401".to_string(), false),
            "HTTP 401"
        );
    }
}
