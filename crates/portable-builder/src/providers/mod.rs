pub mod direct;
pub mod github_release;
pub mod google_omaha;
pub mod microsoft_edge;
pub mod page_regex;
pub mod script;

use anyhow::{bail, Result};
use serde_json::Value;

pub fn get_package(provider_config: &Value) -> Result<Value> {
    let provider_type = provider_config
        .get("type")
        .and_then(Value::as_str)
        .unwrap_or("");
    match provider_type {
        "direct" => direct::get_package(provider_config),
        "github_release" => github_release::get_package(provider_config),
        "google_omaha" => google_omaha::get_package(provider_config),
        "microsoft_edge" => microsoft_edge::get_package(provider_config),
        "page_regex" => page_regex::get_package(provider_config),
        "script" => script::get_package(provider_config),
        other => bail!(
            "Unknown provider '{}'. Available providers: direct, github_release, google_omaha, microsoft_edge, page_regex, script",
            other
        ),
    }
}
