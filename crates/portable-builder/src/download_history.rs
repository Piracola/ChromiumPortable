use std::collections::BTreeMap;
use std::path::Path;

use anyhow::{bail, Context, Result};
use base64::Engine as _;
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::log_fmt::info;
use crate::release::{api_client, github_headers};

pub const DOWNLOAD_HISTORY_FILE: &str = "download-history.json";
const HISTORY_VERSION: u32 = 1;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ReplacedAsset {
    pub name: String,
    pub download_count: u64,
}

/// 被原地更新删掉的附件的下载量快照。GitHub 只按现存附件保存 download_count，
/// 所以删除前要先把这些附件 id 的最终计数落到仓库里；刷新总下载量时再和现存附件相加。
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DownloadHistory {
    #[serde(default = "history_version")]
    version: u32,
    #[serde(default)]
    assets: BTreeMap<String, ReplacedAsset>,
}

fn history_version() -> u32 {
    HISTORY_VERSION
}

impl Default for DownloadHistory {
    fn default() -> Self {
        Self {
            version: HISTORY_VERSION,
            assets: BTreeMap::new(),
        }
    }
}

impl DownloadHistory {
    pub fn load(workdir: &Path) -> Result<Self> {
        let path = workdir.join(DOWNLOAD_HISTORY_FILE);
        if !path.exists() {
            return Ok(Self::default());
        }
        let text = std::fs::read_to_string(&path)
            .with_context(|| format!("读取 {} 失败", path.display()))?;
        let history: Self =
            serde_json::from_str(&text).with_context(|| format!("解析 {} 失败", path.display()))?;
        history.validate()?;
        Ok(history)
    }

    pub fn record_asset(&mut self, asset: &Value) -> Result<()> {
        let id = asset
            .get("id")
            .and_then(Value::as_i64)
            .context("替换前的附件缺少 id，无法记录下载量")?;
        let name = asset
            .get("name")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string();
        let download_count = asset
            .get("download_count")
            .and_then(Value::as_u64)
            .unwrap_or(0);
        self.assets.insert(
            id.to_string(),
            ReplacedAsset {
                name,
                download_count,
            },
        );
        Ok(())
    }

    fn validate(&self) -> Result<()> {
        if self.version != HISTORY_VERSION {
            bail!(
                "不支持的 {} 版本 {}（只认识 {}）",
                DOWNLOAD_HISTORY_FILE,
                self.version,
                HISTORY_VERSION
            );
        }
        Ok(())
    }

    fn merge_newer(&mut self, other: &Self) -> bool {
        let mut changed = false;
        for (id, incoming) in &other.assets {
            let replace = match self.assets.get(id) {
                Some(current) => incoming.download_count > current.download_count,
                None => true,
            };
            if replace {
                self.assets.insert(id.clone(), incoming.clone());
                changed = true;
            }
        }
        changed
    }

    fn to_json(&self) -> Result<String> {
        let mut text = serde_json::to_string_pretty(self)?;
        text.push('\n');
        Ok(text)
    }

    fn write_local(&self, workdir: &Path) -> Result<()> {
        let path = workdir.join(DOWNLOAD_HISTORY_FILE);
        std::fs::write(&path, self.to_json()?)
            .with_context(|| format!("写入 {} 失败", path.display()))?;
        Ok(())
    }
}

/// 把本次要删的附件快照推给子仓库的 download-history.json。
///
/// 必须在删除附件之前成功返回：写不进去就中止更新，旧附件还留着，计数不会丢。
/// 远端已有记录时按附件 id 合并，只让计数更高的快照覆盖旧快照。
pub fn persist(workdir: &Path, history: &DownloadHistory) -> Result<()> {
    history.validate()?;
    let repo = std::env::var("GITHUB_REPOSITORY").unwrap_or_default();
    let has_token = std::env::var("GITHUB_TOKEN")
        .map(|value| !value.is_empty())
        .unwrap_or(false);
    if repo.is_empty() || !has_token {
        bail!(
            "写入 {} 需要 GITHUB_REPOSITORY 和 GITHUB_TOKEN；未删除任何附件",
            DOWNLOAD_HISTORY_FILE
        );
    }

    let client = api_client()?;
    let url = format!("https://api.github.com/repos/{repo}/contents/{DOWNLOAD_HISTORY_FILE}");
    let mut last_failure = String::new();
    for _ in 0..3 {
        let response = apply_github_headers(client.get(&url)).send()?;
        let status = response.status();
        let (mut remote, sha) = if status.as_u16() == 404 {
            (DownloadHistory::default(), None)
        } else if status.is_success() {
            let payload: Value = response.json().context("读取远端下载量记录失败")?;
            let sha = payload
                .get("sha")
                .and_then(Value::as_str)
                .map(str::to_string);
            (decode_remote(&payload, &client)?, sha)
        } else {
            bail!(
                "读取远端 {} 失败：{} {}",
                DOWNLOAD_HISTORY_FILE,
                status.as_u16(),
                response.text().unwrap_or_default()
            );
        };

        let changed = remote.merge_newer(history);
        if !changed {
            remote.write_local(workdir)?;
            return Ok(());
        }
        remote.validate()?;

        let content =
            base64::engine::general_purpose::STANDARD.encode(remote.to_json()?.as_bytes());
        let mut payload = serde_json::json!({
            "message": "chore: 记录被替换附件的下载量",
            "content": content,
        });
        if let Some(sha) = sha {
            payload["sha"] = Value::String(sha);
        }

        let response = apply_github_headers(client.put(&url))
            .json(&payload)
            .send()?;
        let status = response.status();
        if status.is_success() {
            remote.write_local(workdir)?;
            info(format!(
                "已把 {} 条被替换附件的下载量快照写入 {}。",
                remote.assets.len(),
                DOWNLOAD_HISTORY_FILE
            ));
            return Ok(());
        }
        last_failure = format!(
            "{} {}",
            status.as_u16(),
            response.text().unwrap_or_default()
        );
        let retryable = status.as_u16() == 409 || status.as_u16() == 422;
        if !retryable {
            break;
        }
    }
    bail!(
        "写入远端 {} 失败（未删除任何附件）：{}",
        DOWNLOAD_HISTORY_FILE,
        last_failure
    );
}

fn apply_github_headers(
    request: reqwest::blocking::RequestBuilder,
) -> reqwest::blocking::RequestBuilder {
    let mut request = request;
    for (name, value) in github_headers() {
        request = request.header(name, value);
    }
    request
}

fn decode_remote(payload: &Value, client: &reqwest::blocking::Client) -> Result<DownloadHistory> {
    let content = payload
        .get("content")
        .and_then(Value::as_str)
        .unwrap_or_default();
    let text = if content.trim().is_empty() {
        let url = payload
            .get("download_url")
            .and_then(Value::as_str)
            .context("远端下载量记录既没有 content 也没有 download_url")?;
        apply_github_headers(client.get(url))
            .send()?
            .error_for_status()?
            .text()?
    } else {
        let cleaned: String = content.chars().filter(|ch| !ch.is_whitespace()).collect();
        let bytes = base64::engine::general_purpose::STANDARD.decode(cleaned)?;
        String::from_utf8(bytes)?
    };
    let history: DownloadHistory = serde_json::from_str(&text)
        .with_context(|| format!("解析远端 {DOWNLOAD_HISTORY_FILE} 失败"))?;
    history.validate()?;
    Ok(history)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn record_asset_keeps_one_snapshot_per_id() {
        let mut history = DownloadHistory::default();
        history
            .record_asset(&json!({"id": 7, "name": "a.7z", "download_count": 12}))
            .unwrap();
        history
            .record_asset(&json!({"id": 7, "name": "a.7z", "download_count": 20}))
            .unwrap();
        assert_eq!(history.assets.len(), 1);
        assert_eq!(history.assets["7"].download_count, 20);
    }

    #[test]
    fn merge_keeps_the_higher_snapshot_and_adds_new_ids() {
        let mut history = DownloadHistory::default();
        history
            .record_asset(&json!({"id": 1, "name": "a.7z", "download_count": 9}))
            .unwrap();
        let mut incoming = DownloadHistory::default();
        incoming
            .record_asset(&json!({"id": 1, "name": "a.7z", "download_count": 5}))
            .unwrap();
        incoming
            .record_asset(&json!({"id": 2, "name": "b.7z", "download_count": 3}))
            .unwrap();
        assert!(history.merge_newer(&incoming));
        assert_eq!(history.assets["1"].download_count, 9);
        assert_eq!(history.assets["2"].download_count, 3);
        assert!(!history.merge_newer(&incoming));
    }

    #[test]
    fn json_round_trip_and_missing_file_use_default() {
        let dir = std::env::temp_dir().join(format!("dl-history-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        assert!(DownloadHistory::load(&dir).unwrap().assets.is_empty());

        let mut history = DownloadHistory::default();
        history
            .record_asset(&json!({"id": 99, "name": "x.7z", "download_count": 4}))
            .unwrap();
        history.write_local(&dir).unwrap();
        let loaded = DownloadHistory::load(&dir).unwrap();
        assert_eq!(loaded.assets.len(), 1);
        assert_eq!(loaded.assets["99"].name, "x.7z");
        assert_eq!(loaded.assets["99"].download_count, 4);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn unknown_version_is_rejected() {
        let history = DownloadHistory {
            version: 2,
            ..Default::default()
        };
        assert!(history.validate().is_err());
    }
}
