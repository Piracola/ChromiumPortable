use anyhow::{bail, Result};
use serde_json::{json, Value};

/// Config keys consumed:
/// url (required), version_regex (required, one capture group), package_url_template (required),
/// sha256_url_template (optional), sha256_regex (optional), file_name_template (optional),
/// verify_ssl (default true).
///
/// The page is fetched once, every `version_regex` capture is collected and the highest
/// dotted-numeric version wins — download pages routinely list legacy builds next to the
/// current one (Vivaldi still advertises its Windows 7 build).
pub fn get_package(config: &Value) -> Result<Value> {
    let url = required(config, "url")?;
    let version_regex = required(config, "version_regex")?;
    let package_template = required(config, "package_url_template")?;
    let verify_ssl = config
        .get("verify_ssl")
        .and_then(Value::as_bool)
        .unwrap_or(true);

    let page = fetch_text(&url, verify_ssl, config)?;
    let regex = regex::Regex::new(&version_regex)?;
    let versions: Vec<String> = regex
        .captures_iter(&page)
        .filter_map(|caps| caps.get(1).map(|m| m.as_str().to_string()))
        .collect();
    let Some(version) = highest_version(&versions) else {
        bail!("page_regex found no version in {url} (pattern: {version_regex})");
    };

    let package_url = render(&package_template, &version);
    let file_name = match config.get("file_name_template").and_then(Value::as_str) {
        Some(template) => render(template, &version),
        None => url_tail(&package_url),
    };

    let sha256 = match config.get("sha256_url_template").and_then(Value::as_str) {
        Some(template) => {
            let sha_page = fetch_text(&render(template, &version), verify_ssl, config)?;
            let pattern = config
                .get("sha256_regex")
                .and_then(Value::as_str)
                .unwrap_or("[0-9a-fA-F]{64}");
            let re = regex::Regex::new(pattern)?;
            let Some(found) = re.find(&sha_page) else {
                bail!("page_regex found no digest at {pattern} in sha256 source for {version}");
            };
            Some(found.as_str().to_lowercase())
        }
        None => None,
    };

    Ok(json!({
        "version": version,
        "url": package_url,
        "file_name": file_name,
        "sha256": sha256,
        "verify_ssl": verify_ssl,
    }))
}

fn required(config: &Value, key: &str) -> Result<String> {
    match config.get(key).and_then(Value::as_str) {
        Some(value) if !value.is_empty() => Ok(value.to_string()),
        _ => bail!("page_regex provider requires '{key}'"),
    }
}

fn fetch_text(url: &str, verify_ssl: bool, config: &Value) -> Result<String> {
    let client = reqwest::blocking::Client::builder()
        .user_agent(crate::release::DEFAULT_USER_AGENT)
        .danger_accept_invalid_certs(!verify_ssl)
        .timeout(std::time::Duration::from_secs(60))
        .build()?;
    let mut request = client.get(url);
    let config_headers: Vec<(String, String)> = config
        .get("headers")
        .and_then(Value::as_object)
        .map(|headers| {
            headers
                .iter()
                .filter_map(|(name, value)| {
                    value.as_str().map(|text| (name.clone(), text.to_string()))
                })
                .collect()
        })
        .unwrap_or_default();
    // GitHub's contents API answers 403 once the anonymous 60/hour quota is gone,
    // and a shared CI egress IP burns through it quickly.
    let config_sets_auth = config_headers
        .iter()
        .any(|(name, _)| name.eq_ignore_ascii_case("authorization"));
    if !config_sets_auth && url.starts_with("https://api.github.com/") {
        for (name, value) in crate::release::github_headers() {
            request = request.header(name, value);
        }
    }
    for (name, value) in config_headers {
        request = request.header(name, value);
    }
    Ok(super::send_with_retry(request, url)?
        .error_for_status()?
        .text()?)
}

pub fn render(template: &str, version: &str) -> String {
    template.replace("{version}", version)
}

fn url_tail(url: &str) -> String {
    url.split(['?', '#'])
        .next()
        .unwrap_or(url)
        .trim_end_matches('/')
        .rsplit('/')
        .next()
        .unwrap_or("browser-installer.exe")
        .to_string()
}

pub fn highest_version(candidates: &[String]) -> Option<String> {
    candidates
        .iter()
        .filter(|candidate| numeric_key(candidate).is_some())
        .max_by_key(|candidate| numeric_key(candidate).unwrap_or_default())
        .cloned()
}

fn numeric_key(version: &str) -> Option<Vec<u64>> {
    if version.is_empty() {
        return None;
    }
    version
        .split('.')
        .map(|part| part.parse::<u64>().ok())
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn highest_version_beats_the_legacy_entry() {
        let found = vec![
            "8.3.4191.47".to_string(),
            "5.6.2867.62".to_string(),
            "7.10.4029.3".to_string(),
        ];
        assert_eq!(highest_version(&found), Some("8.3.4191.47".to_string()));
    }

    #[test]
    fn numeric_compare_not_lexicographic() {
        let found = vec!["141.0.6089.33".to_string(), "99.0.4788.9".to_string()];
        assert_eq!(highest_version(&found), Some("141.0.6089.33".to_string()));
    }

    #[test]
    fn non_numeric_candidates_are_ignored() {
        let found = vec!["snapshot".to_string(), "".to_string()];
        assert_eq!(highest_version(&found), None);
    }

    #[test]
    fn template_renders_every_placeholder() {
        assert_eq!(
            render(
                "https://ftp.opera.com/pub/opera/desktop/{version}/win/Opera_{version}_Setup.exe",
                "141.0.6089.33"
            ),
            "https://ftp.opera.com/pub/opera/desktop/141.0.6089.33/win/Opera_141.0.6089.33_Setup.exe"
        );
    }

    #[test]
    fn file_name_falls_back_to_url_tail() {
        assert_eq!(
            url_tail("https://downloads.vivaldi.com/stable/Vivaldi.8.3.4191.47.x64.exe"),
            "Vivaldi.8.3.4191.47.x64.exe"
        );
        assert_eq!(url_tail("https://example.invalid/a/b.exe?token=1"), "b.exe");
    }

    #[test]
    fn missing_config_keys_are_named() {
        let err = get_package(&json!({})).unwrap_err();
        assert_eq!(err.to_string(), "page_regex provider requires 'url'");
        let err = get_package(&json!({ "url": "https://example.invalid/" })).unwrap_err();
        assert_eq!(
            err.to_string(),
            "page_regex provider requires 'version_regex'"
        );
        let err = get_package(&json!({
            "url": "https://example.invalid/",
            "version_regex": "v(\\d+)",
        }))
        .unwrap_err();
        assert_eq!(
            err.to_string(),
            "page_regex provider requires 'package_url_template'"
        );
    }
}
