pub mod direct;
pub mod github_release;
pub mod google_omaha;
pub mod microsoft_edge;
pub mod page_regex;
pub mod script;

use anyhow::{bail, Result};
use serde_json::Value;

use crate::log_fmt::warn;

/// 对临时性网络故障和 429/5xx 做有限重试。返回未调用 error_for_status 的响应，
/// 让调用方保留原有的状态码处理语义（例如 404 视为 None、403 不重试）。
pub fn send_with_retry(
    request: reqwest::blocking::RequestBuilder,
    label: &str,
) -> reqwest::Result<reqwest::blocking::Response> {
    const MAX_ATTEMPTS: u32 = 3;
    let mut attempt = 1;
    loop {
        let result = match request.try_clone() {
            Some(cloned) => cloned.send(),
            None => return request.send(),
        };
        let retryable = match &result {
            Ok(response) => {
                let code = response.status().as_u16();
                code == 429 || (500..600).contains(&code)
            }
            Err(err) => err.is_timeout() || err.is_connect(),
        };
        if !retryable || attempt >= MAX_ATTEMPTS {
            return result;
        }
        warn(format!(
            "{label}: transient network/HTTP error (attempt {attempt}/{MAX_ATTEMPTS}), retrying"
        ));
        std::thread::sleep(std::time::Duration::from_millis(500 * u64::from(attempt)));
        attempt += 1;
    }
}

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

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};
    use std::net::TcpListener;

    #[test]
    fn retries_503_then_succeeds() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}/ping", listener.local_addr().unwrap());
        let server = std::thread::spawn(move || {
            for status in [
                "503 Service Unavailable",
                "503 Service Unavailable",
                "200 OK",
            ] {
                let (mut stream, _) = listener.accept().unwrap();
                let mut buf = [0u8; 512];
                let _ = stream.read(&mut buf);
                let body = if status.starts_with("200") { "ok" } else { "" };
                write!(
                    stream,
                    "HTTP/1.1 {status}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                )
                .unwrap();
            }
        });
        let client = reqwest::blocking::Client::new();
        let response = send_with_retry(client.get(&url), "test").unwrap();
        assert_eq!(response.status().as_u16(), 200);
        assert_eq!(response.text().unwrap(), "ok");
        server.join().unwrap();
    }

    #[test]
    fn does_not_retry_4xx_client_errors() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}/forbidden", listener.local_addr().unwrap());
        let server = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut buf = [0u8; 512];
            let _ = stream.read(&mut buf);
            write!(
                stream,
                "HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            )
            .unwrap();
        });
        let client = reqwest::blocking::Client::new();
        let response = send_with_retry(client.get(&url), "test").unwrap();
        assert_eq!(response.status().as_u16(), 403);
        server.join().unwrap();
    }
}
