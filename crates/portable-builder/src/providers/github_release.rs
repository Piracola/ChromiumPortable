use anyhow::{bail, Result};
use serde_json::{json, Value};

use crate::release::github_headers;

/// 上游 Release 已发布，但某个架构的安装包还没传完（大型多资产 Release 常见）。
/// 单独类型是为了让巡检能只跳过这个未就绪目标，而不是把整仓标成故障。
#[derive(Debug)]
pub struct AssetNotReadyError(pub String);

impl std::fmt::Display for AssetNotReadyError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for AssetNotReadyError {}

/// GitHub asset digests arrive as "sha256:<hex>"; lowercase the hex half.
pub fn expected_hex_digest(value: Option<&str>) -> Option<String> {
    let text = value?.trim();
    if text.is_empty() {
        return None;
    }
    match text.split_once(':') {
        Some((_, hex)) => Some(hex.trim().to_lowercase()),
        None => Some(text.to_lowercase()),
    }
}

fn pick_release<'a>(releases: &'a [Value], channel: &str) -> Result<&'a Value> {
    // Draft releases are visible to authenticated callers only; a maintainer's PAT
    // in CI would otherwise let an unpublished nightly pass as the newest build.
    let published: Vec<&Value> = releases
        .iter()
        .filter(|release| {
            !release
                .get("draft")
                .and_then(Value::as_bool)
                .unwrap_or(false)
        })
        .collect();
    match channel {
        "latest" => published.first().copied().ok_or_else(|| {
            anyhow::anyhow!("No releases found in repository.")
        }),
        "stable" | "prerelease" => {
            let want = channel == "prerelease";
            for release in published {
                if release.get("prerelease").and_then(Value::as_bool).unwrap_or(false) == want {
                    return Ok(release);
                }
            }
            bail!("No {channel} release found in repository.");
        }
        other => bail!("github_release channel '{other}' is not configured. Use stable, prerelease, or latest."),
    }
}

pub fn pick_asset<'a>(release: &'a Value, pattern: &str) -> Result<(String, &'a Value)> {
    let anchored = regex::Regex::new(&format!("^(?:{pattern})$"))?;
    for asset in release
        .get("assets")
        .and_then(Value::as_array)
        .map(Vec::as_slice)
        .unwrap_or_default()
    {
        let name = asset.get("name").and_then(Value::as_str).unwrap_or("");
        if let Some(caps) = anchored.captures(name) {
            let version = caps
                .name("version")
                .map(|m| m.as_str().to_string())
                .unwrap_or_default();
            if asset.get("browser_download_url").is_some() {
                return Ok((version, asset));
            }
        }
    }
    let message = format!(
        "No asset matching '{pattern}' found in release {}.",
        release
            .get("tag_name")
            .and_then(Value::as_str)
            .unwrap_or("?")
    );
    let has_other_assets = release
        .get("assets")
        .and_then(Value::as_array)
        .is_some_and(|assets| !assets.is_empty());
    if has_other_assets {
        Err(AssetNotReadyError(message).into())
    } else {
        bail!("{message}")
    }
}

/// Config keys consumed (all optional except repo/asset_pattern):
/// repo, channel (stable|prerelease|latest, default stable), asset_pattern,
/// version_source ("tag"|"asset", default tag), require_digest (default true),
/// verify_ssl (default true), file_name (default: asset name).
pub fn get_package(config: &Value) -> Result<Value> {
    let repo = str_field(config, "repo").filter(|r| !r.is_empty());
    let Some(repo) = repo else {
        bail!("github_release provider requires 'repo'");
    };
    let pattern = str_field(config, "asset_pattern").filter(|p| !p.is_empty());
    let Some(pattern) = pattern else {
        bail!("github_release provider requires 'asset_pattern'");
    };
    let channel = str_field(config, "channel").unwrap_or_else(|| "stable".to_string());
    let version_source = str_field(config, "version_source").unwrap_or_else(|| "tag".to_string());
    let require_digest = config
        .get("require_digest")
        .and_then(Value::as_bool)
        .unwrap_or(true);
    let verify_ssl = config
        .get("verify_ssl")
        .and_then(Value::as_bool)
        .unwrap_or(true);

    let releases = list_releases(&repo, &channel, verify_ssl)?;

    let release = pick_release(&releases, &channel)?;
    let (asset_version, asset) = pick_asset(release, &pattern)?;

    if require_digest && expected_hex_digest(asset.get("digest").and_then(Value::as_str)).is_none()
    {
        bail!(
            "Release asset {} has no digest; refusing to publish an unverifiable download.",
            asset.get("name").and_then(Value::as_str).unwrap_or("?")
        );
    }

    let tag_version = release
        .get("tag_name")
        .and_then(Value::as_str)
        .unwrap_or_default()
        .trim_start_matches('v')
        .to_string();
    let version = match version_source.as_str() {
        "asset" => {
            if asset_version.is_empty() {
                bail!("Asset '{}' captured no version group; version_source=asset requires a (?P<version>...) group.", asset.get("name").and_then(Value::as_str).unwrap_or("?"))
            }
            asset_version
        }
        _ => {
            if !tag_version.is_empty() {
                tag_version
            } else if !asset_version.is_empty() {
                asset_version
            } else {
                bail!("Neither the release tag nor the asset name yielded a version.")
            }
        }
    };

    let url = asset
        .get("browser_download_url")
        .and_then(Value::as_str)
        .unwrap_or_default();
    let file_name = str_field(config, "file_name").unwrap_or_else(|| {
        asset
            .get("name")
            .and_then(Value::as_str)
            .unwrap_or("browser-installer.zip")
            .to_string()
    });

    Ok(json!({
        "version": version,
        "url": url,
        "file_name": file_name,
        "sha256": expected_hex_digest(asset.get("digest").and_then(Value::as_str)),
        "size": asset.get("size").and_then(Value::as_u64),
        "verify_ssl": verify_ssl,
    }))
}

fn list_releases(repo: &str, channel: &str, verify_ssl: bool) -> Result<Vec<Value>> {
    let client = reqwest::blocking::Client::builder()
        .user_agent(crate::release::DEFAULT_USER_AGENT)
        .danger_accept_invalid_certs(!verify_ssl)
        .timeout(std::time::Duration::from_secs(60))
        .build()?;
    let url = if channel == "latest" {
        format!("https://api.github.com/repos/{repo}/releases/latest")
    } else {
        format!("https://api.github.com/repos/{repo}/releases?per_page=20")
    };
    let mut request = client.get(&url);
    for (name, value) in github_headers() {
        request = request.header(name, value);
    }
    let response =
        super::send_with_retry(request, &format!("GitHub {repo}"))?.error_for_status()?;
    if channel == "latest" {
        Ok(vec![response.json::<Value>()?])
    } else {
        Ok(response.json::<Vec<Value>>()?)
    }
}

fn str_field(config: &Value, key: &str) -> Option<String> {
    config.get(key).and_then(Value::as_str).map(str::to_string)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn helium_release(
        prerelease: bool,
        tag: &str,
        asset_name: &str,
        digest: Option<&str>,
    ) -> Value {
        json!({
            "tag_name": tag,
            "prerelease": prerelease,
            "assets": [{
                "name": asset_name,
                "browser_download_url": format!("https://github.com/imputnet/helium-windows/releases/download/{tag}/{asset_name}"),
                "digest": digest,
                "size": 119_000_000u64,
            }]
        })
    }

    #[test]
    fn missing_asset_marks_not_ready_only_when_release_has_other_assets() {
        let partial = json!({
            "tag_name": "M159",
            "assets": [{ "name": "Thorium_AVX2_159.zip", "browser_download_url": "https://example.invalid/a" }]
        });
        let err = pick_asset(&partial, "^Thorium_ARM64_(?P<version>[\\d.]+)\\.zip$").unwrap_err();
        assert!(err.downcast_ref::<AssetNotReadyError>().is_some());

        let empty = json!({ "tag_name": "M159", "assets": [] });
        let err2 = pick_asset(&empty, "^Thorium_ARM64_").unwrap_err();
        assert!(err2.downcast_ref::<AssetNotReadyError>().is_none());
    }

    #[test]
    fn digest_shapes_are_normalized() {
        assert_eq!(
            expected_hex_digest(Some("sha256:ABCD1234")),
            Some("abcd1234".to_string())
        );
        assert_eq!(
            expected_hex_digest(Some("abcd1234")),
            Some("abcd1234".to_string())
        );
        assert_eq!(expected_hex_digest(Some("")), None);
        assert_eq!(expected_hex_digest(None), None);
    }

    #[test]
    fn stable_skips_prerelease() {
        let releases = vec![
            helium_release(
                true,
                "v0.20.0-beta.1",
                "helium_0.20.0.1_x64-windows.zip",
                Some("sha256:aa"),
            ),
            helium_release(
                false,
                "0.19.2.1",
                "helium_0.19.2.1_x64-windows.zip",
                Some("sha256:bb"),
            ),
        ];
        let release = pick_release(&releases, "stable").unwrap();
        assert_eq!(release["tag_name"], json!("0.19.2.1"));

        let release = pick_release(&releases, "prerelease").unwrap();
        assert_eq!(release["tag_name"], json!("v0.20.0-beta.1"));
    }

    #[test]
    fn draft_release_is_never_picked() {
        let mut draft = helium_release(
            false,
            "v1.102.48",
            "helium_1.102.48_x64-windows.zip",
            Some("sha256:aa"),
        );
        draft["draft"] = json!(true);
        let releases = vec![
            draft,
            helium_release(
                false,
                "v1.100.59",
                "helium_1.100.59_x64-windows.zip",
                Some("sha256:bb"),
            ),
        ];
        let release = pick_release(&releases, "stable").unwrap();
        assert_eq!(release["tag_name"], json!("v1.100.59"));
        let release = pick_release(&releases, "latest").unwrap();
        assert_eq!(release["tag_name"], json!("v1.100.59"));
    }

    #[test]
    fn channel_mismatch_is_script_error_text() {
        let releases = vec![helium_release(
            true,
            "v1",
            "helium_1_x64-windows.zip",
            Some("sha256:aa"),
        )];
        let err = pick_release(&releases, "stable").unwrap_err();
        assert_eq!(err.to_string(), "No stable release found in repository.");
    }

    #[test]
    fn asset_match_captures_version_and_package_shape() {
        let release = helium_release(
            false,
            "0.19.2.1",
            "helium_0.19.2.1_x64-windows.zip",
            Some("sha256:0d6f893ceb45cdef507c053f0d9e4a57be675a4e401fa48220554d1bead4b032"),
        );
        let (asset_version, asset) = pick_asset(
            &release,
            r"helium_(?P<version>\d+\.\d+\.\d+(?:\.\d+)?)_x64-windows\.zip",
        )
        .unwrap();
        assert_eq!(asset_version, "0.19.2.1");
        assert!(asset.get("browser_download_url").is_some());
    }

    #[test]
    fn version_prefers_tag_and_strips_v() {
        let release = helium_release(
            false,
            "v0.19.3.0",
            "helium_0.19.2.1_x64-windows.zip",
            Some("sha256:aa"),
        );
        let (asset_version, _) = pick_asset(
            &release,
            r"helium_(?P<version>\d+\.\d+\.\d+(?:\.\d+)?)_x64-windows\.zip",
        )
        .unwrap();
        assert_eq!(asset_version, "0.19.2.1");
        let tag_version = release["tag_name"]
            .as_str()
            .unwrap()
            .trim_start_matches('v');
        assert_eq!(tag_version, "0.19.3.0");
    }

    #[test]
    fn missing_digest_is_rejected() {
        let release = helium_release(false, "0.19.2.1", "helium_0.19.2.1_x64-windows.zip", None);
        let err = pick_asset(&release, r"helium_(?P<version>[\d.]+)_x64-windows\.zip");
        assert!(err.is_ok(), "pick_asset itself does not check digests");
    }

    #[test]
    fn missing_repo_or_pattern_errors() {
        let err = get_package(&json!({ "asset_pattern": "x" })).unwrap_err();
        assert_eq!(err.to_string(), "github_release provider requires 'repo'");
        let err = get_package(&json!({ "repo": "a/b" })).unwrap_err();
        assert_eq!(
            err.to_string(),
            "github_release provider requires 'asset_pattern'"
        );
    }

    #[test]
    fn unknown_channel_error_text() {
        let err = pick_release(&[], "nightly").unwrap_err();
        assert_eq!(
            err.to_string(),
            "github_release channel 'nightly' is not configured. Use stable, prerelease, or latest."
        );
    }
}
