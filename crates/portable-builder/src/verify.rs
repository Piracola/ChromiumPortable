use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{Duration, Instant};

use anyhow::{anyhow, bail, Result};
use serde_json::{json, Value};

use crate::config::get_target;
use crate::discovery::analyze_extracted_app;
use crate::github_env::write_env;
use crate::log_fmt::{info, warn};
use crate::multi::env_name;
use crate::pe::{assert_portable_version_import, read_pe_machine, PORTABLE_DLL_NAME};
use crate::tools::{
    assert_no_forbidden_files, assert_no_self_updaters, extract_with_7z, find_7z_tool,
    find_version_dir, remove_path, sha256_file, SevenZipDownload,
};

pub const DEFAULT_SMOKE_ARGS: [&str; 6] = [
    "--headless=new",
    "--disable-gpu",
    "--no-first-run",
    "--no-default-browser-check",
    "--dump-dom",
    "about:blank",
];

fn archive_name_regex(target: &Value) -> Result<regex::Regex> {
    let pattern = crate::release::archive_name_regex_text(target)?;
    Ok(regex::RegexBuilder::new(&pattern)
        .case_insensitive(true)
        .build()?)
}

pub fn find_target_archive(target: &Value, workdir: &Path) -> Result<PathBuf> {
    let assets_dir = workdir.join("build").join("assets");
    if !assets_dir.exists() {
        bail!("Assets directory not found: {}", assets_dir.display());
    }
    let regex = archive_name_regex(target)?;
    let mut matches: Vec<PathBuf> = Vec::new();
    for entry in std::fs::read_dir(&assets_dir)? {
        let entry = entry?;
        let path = entry.path();
        let is_7z = path
            .extension()
            .map(|ext| ext.to_string_lossy().eq_ignore_ascii_case("7z"))
            .unwrap_or(false);
        if !is_7z {
            continue;
        }
        let name = path
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default();
        if regex.is_match(&name) {
            matches.push(path);
        }
    }
    if matches.is_empty() {
        let mut available: Vec<String> = std::fs::read_dir(&assets_dir)?
            .filter_map(|entry| entry.ok())
            .map(|entry| entry.path())
            .filter(|path| {
                path.extension()
                    .map(|ext| ext.to_string_lossy().eq_ignore_ascii_case("7z"))
                    .unwrap_or(false)
            })
            .map(|path| {
                path.file_name()
                    .map(|n| n.to_string_lossy().into_owned())
                    .unwrap_or_default()
            })
            .collect();
        available.sort();
        let available = if available.is_empty() {
            "(none)".to_string()
        } else {
            available.join(", ")
        };
        bail!(
            "No archive matching {} in {}. Present: {}",
            target
                .get("archive_name")
                .and_then(Value::as_str)
                .unwrap_or(""),
            assets_dir.display(),
            available
        );
    }
    let newest = matches
        .into_iter()
        .max_by_key(|path| {
            std::fs::metadata(path)
                .and_then(|meta| meta.modified())
                .unwrap_or(std::time::SystemTime::UNIX_EPOCH)
        })
        .expect("non-empty matches");
    Ok(newest)
}

pub fn locate_executable(target: &Value, app_root: &Path) -> Result<PathBuf> {
    if target.get("layout").and_then(Value::as_str) == Some("auto") {
        let result = analyze_extracted_app(
            app_root,
            target
                .get("architecture")
                .and_then(Value::as_str)
                .unwrap_or("x64"),
        )?;
        info(format!(
            "Auto-detected archived browser executable: {}",
            result.executable.display()
        ));
        return Ok(result.executable);
    }
    let version_dir = find_version_dir(app_root, None)
        .ok_or_else(|| anyhow!("No version directory found under {}", app_root.display()))?;
    let exe_name = target
        .get("exe_name")
        .and_then(Value::as_str)
        .ok_or_else(|| anyhow!("Target config requires exe_name"))?;
    let executable = version_dir.join(exe_name);
    let executable = normalize_path(&executable);
    if !executable.exists() {
        bail!(
            "Browser executable not found in archive: {}",
            executable.display()
        );
    }
    Ok(executable)
}

fn normalize_path(path: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    for component in path.components() {
        match component {
            std::path::Component::CurDir => {}
            other => out.push(other.as_os_str()),
        }
    }
    out
}

pub fn wait_for_directory(path: &Path, timeout: Duration, interval: Duration) -> bool {
    let deadline = Instant::now() + timeout;
    loop {
        if path.is_dir() {
            return true;
        }
        if Instant::now() >= deadline {
            return false;
        }
        std::thread::sleep(interval);
    }
}

pub fn describe_tree(root: &Path, depth: usize) -> String {
    let mut entries: Vec<String> = Vec::new();
    let mut all: Vec<PathBuf> = Vec::new();
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let Ok(read_dir) = std::fs::read_dir(&dir) else {
            continue;
        };
        let mut items: Vec<PathBuf> = read_dir.filter_map(|e| e.ok()).map(|e| e.path()).collect();
        items.sort();
        for item in items {
            if item.is_dir() {
                stack.push(item.clone());
            }
            all.push(item);
        }
    }
    all.sort();
    for path in all {
        let Ok(relative) = path.strip_prefix(root) else {
            continue;
        };
        if relative.components().count() <= depth {
            let suffix = if path.is_dir() { "/" } else { "" };
            entries.push(format!(
                "{}{}",
                relative.to_string_lossy().replace('\\', "/"),
                suffix
            ));
        }
    }
    if entries.is_empty() {
        "(empty)".to_string()
    } else {
        entries.join(", ")
    }
}

pub fn run_browser(
    executable: &Path,
    args: &[String],
    timeout: Duration,
    cwd: &Path,
) -> Result<()> {
    let mut command_text = executable.to_string_lossy().into_owned();
    for arg in args {
        command_text.push(' ');
        command_text.push_str(arg);
    }
    info(format!("Running {command_text}"));
    let start = Instant::now();
    let mut guard = BrowserGuard {
        child: Command::new(executable)
            .args(args)
            .current_dir(cwd)
            .spawn()
            .map_err(|exc| anyhow!("Browser failed to start: {exc}"))?,
        finished: false,
    };
    loop {
        match guard.child.try_wait() {
            Ok(Some(status)) => {
                guard.finished = true;
                let code = status.code().unwrap_or(-1);
                if code != 0 {
                    bail!("Browser exited with code {code}: {command_text}");
                }
                return Ok(());
            }
            Ok(None) => {
                if start.elapsed() >= timeout {
                    bail!(
                        "Browser did not exit within {}s: {command_text}",
                        timeout.as_secs()
                    );
                }
                std::thread::sleep(Duration::from_millis(200));
            }
            Err(exc) => return Err(exc.into()),
        }
    }
}

struct BrowserGuard {
    child: std::process::Child,
    finished: bool,
}

impl Drop for BrowserGuard {
    fn drop(&mut self) {
        if !self.finished {
            terminate_browser(&mut self.child);
        }
    }
}

pub fn assert_no_setdll_backup(extracted_root: &Path, executable: &Path) -> Result<()> {
    let exe_name = executable
        .file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_default();
    let backup = executable
        .parent()
        .unwrap_or(Path::new("."))
        .join(format!("{exe_name}~"));
    if backup.exists() {
        let relative = backup
            .strip_prefix(extracted_root)
            .map(|rel| rel.to_string_lossy().replace('\\', "/"))
            .unwrap_or_else(|_| backup.to_string_lossy().into_owned());
        bail!("Archive still contains the setdll backup {relative}; it is an un-injected copy of the browser and must not ship.");
    }
    Ok(())
}

pub fn smoke_test(
    target: &Value,
    extracted_root: &Path,
    app_root: &Path,
    executable: &Path,
) -> Result<()> {
    let data_dir_name = target
        .get("smoke_data_dir")
        .and_then(Value::as_str)
        .unwrap_or("Data");
    let data_dir = extracted_root.join(data_dir_name);
    if data_dir.exists() {
        bail!(
            "Archive already ships a '{data_dir_name}' directory: {}",
            data_dir.display()
        );
    }

    let version_file = app_root.join("version.txt");
    if version_file.exists() {
        // Not asserted against the browser's own reported version: Helium's
        // package version and its bundled Chromium version differ by design.
        let text = std::fs::read_to_string(&version_file)?;
        info(format!("version.txt records: {}", text.trim()));
    }

    let smoke_timeout = target
        .get("smoke_timeout")
        .and_then(Value::as_u64)
        .unwrap_or(120);

    run_browser(
        executable,
        &["--version".to_string()],
        Duration::from_secs(smoke_timeout),
        app_root,
    )?;

    let smoke_args: Vec<String> = target
        .get("smoke_args")
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter_map(Value::as_str)
                .map(str::to_string)
                .collect()
        })
        .unwrap_or_else(|| DEFAULT_SMOKE_ARGS.iter().map(|s| s.to_string()).collect());
    let data_timeout = target
        .get("smoke_data_timeout")
        .and_then(Value::as_u64)
        .unwrap_or(60);
    let mut command_text = executable.to_string_lossy().into_owned();
    for arg in &smoke_args {
        command_text.push(' ');
        command_text.push_str(arg);
    }
    info(format!("Running {command_text}"));
    let mut guard = BrowserGuard {
        child: Command::new(executable)
            .args(&smoke_args)
            .current_dir(app_root)
            .spawn()
            .map_err(|exc| anyhow!("Browser failed to start: {exc}"))?,
        finished: false,
    };
    let deadline = Instant::now() + Duration::from_secs(data_timeout);
    let mut data_ready = false;
    let mut exited_ok = false;
    loop {
        if !exited_ok {
            let status = guard.child.try_wait()?;
            if let Some(status) = status {
                guard.finished = true;
                let code = status.code().unwrap_or(-1);
                if code != 0 {
                    bail!("Browser exited with code {code}: {command_text}");
                }
                exited_ok = true;
            }
        }
        if data_dir.is_dir() {
            data_ready = true;
            break;
        }
        if Instant::now() >= deadline {
            break;
        }
        std::thread::sleep(Duration::from_millis(500));
    }
    guard.finished = exited_ok;
    drop(guard);
    if !data_ready {
        bail!("Chrome++ did not create the portable data directory '{data_dir_name}', so the profile went to the user profile instead. Extracted tree: {}", describe_tree(extracted_root, 2));
    }
    info(format!(
        "Portable data directory created inside the archive: {}",
        data_dir.display()
    ));
    Ok(())
}

fn terminate_browser(child: &mut std::process::Child) {
    #[cfg(windows)]
    {
        let killed = Command::new("taskkill")
            .args(["/PID", &child.id().to_string(), "/T", "/F"])
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null())
            .status()
            .map(|status| status.success())
            .unwrap_or(false);
        if !killed {
            let _ = child.kill();
        }
    }
    #[cfg(not(windows))]
    {
        let _ = child.kill();
    }
    let deadline = Instant::now() + Duration::from_secs(5);
    while Instant::now() < deadline {
        match child.try_wait() {
            Ok(Some(_)) | Err(_) => return,
            Ok(None) => std::thread::sleep(Duration::from_millis(100)),
        }
    }
}

pub fn cleanup(extracted_root: &Path, attempts: u32, delay: Duration) -> bool {
    for attempt in 0..attempts {
        let result = if extracted_root.is_dir() {
            std::fs::remove_dir_all(extracted_root)
        } else if extracted_root.exists() {
            std::fs::remove_file(extracted_root)
        } else {
            return true;
        };
        match result {
            Ok(()) => return true,
            Err(exc) => {
                if attempt == attempts - 1 {
                    warn(format!(
                        "Could not clean up {}: {exc}",
                        extracted_root.display()
                    ));
                    return false;
                }
                std::thread::sleep(delay);
            }
        }
    }
    false
}

pub fn verify_target(
    target: &Value,
    workdir: &Path,
    archive: Option<&Path>,
    smoke: bool,
) -> Result<Value> {
    let target_id = target.get("target").and_then(Value::as_str).unwrap_or("");
    let archive = match archive {
        Some(path) => path.to_path_buf(),
        None => find_target_archive(target, workdir)?,
    };
    info(format!(
        "Verifying archive: {} ({} bytes)",
        archive
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default(),
        std::fs::metadata(&archive)?.len()
    ));
    info(format!("Archive SHA256: {}", sha256_file(&archive)?));

    let extracted_root = workdir.join("build").join("verify").join(target_id);
    remove_path(&extracted_root);
    std::fs::create_dir_all(&extracted_root)?;
    let auto_layout = target.get("layout").and_then(Value::as_str) == Some("auto");
    let allow_download = target
        .get("allow_7z_download")
        .and_then(Value::as_bool)
        .unwrap_or(!auto_layout);
    let seven_zip = find_7z_tool(
        workdir,
        if allow_download {
            SevenZipDownload::Allowed
        } else {
            SevenZipDownload::Never
        },
        target
            .get("allow_7z_system_install")
            .and_then(Value::as_bool)
            .unwrap_or(!auto_layout),
    )?;
    extract_with_7z(&archive, &extracted_root, &seven_zip)?;

    let output_dir_name = target
        .get("output_dir")
        .or_else(|| target.get("name"))
        .and_then(Value::as_str)
        .unwrap_or("Browser");
    let app_root = crate::builder::output_dir_path(&extracted_root, target);
    if !app_root.is_dir() {
        let mut present: Vec<String> = std::fs::read_dir(&extracted_root)?
            .filter_map(|entry| entry.ok())
            .map(|entry| entry.file_name().to_string_lossy().into_owned())
            .collect();
        present.sort();
        let present = if present.is_empty() {
            "(empty)".to_string()
        } else {
            present.join(", ")
        };
        bail!("Archive does not contain '{output_dir_name}'. Root contains: {present}");
    }

    let executable = locate_executable(target, &app_root)?;
    let injected = crate::builder::inject_module_path(target, &app_root, &executable)?;
    assert_portable_version_import(&injected)?;
    assert_no_setdll_backup(&extracted_root, &injected)?;
    let forbidden = target
        .get("forbidden_file_names")
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter_map(Value::as_str)
                .map(str::to_string)
                .collect::<Vec<_>>()
        })
        .unwrap_or_default();
    assert_no_forbidden_files(&extracted_root, &forbidden)?;
    // 验包是最后一道门：解压树里还有更新器，说明构建期漏删或产物被换过。
    assert_no_self_updaters(&extracted_root)?;
    assert_target_architecture(target, &app_root, &executable, &injected)?;

    let arch = target
        .get("architecture")
        .and_then(Value::as_str)
        .unwrap_or("x64");
    if smoke_should_run(smoke, arch) {
        smoke_test(target, &extracted_root, &app_root, &executable)?;
    } else if smoke {
        info(format!(
            "{target_id}: {arch} payload on this host - smoke launch skipped, PE checks still run."
        ));
    } else {
        info("Smoke launch disabled; import table check only.");
    }

    cleanup(&extracted_root, 4, Duration::from_secs(3));

    info(format!(
        "Verification passed: {}",
        archive
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default()
    ));
    Ok(json!({
        "archive": archive.to_string_lossy(),
        "executable": executable.to_string_lossy(),
    }))
}

fn assert_target_architecture(
    target: &Value,
    app_root: &Path,
    executable: &Path,
    injected: &Path,
) -> Result<()> {
    let expected = target
        .get("architecture")
        .and_then(Value::as_str)
        .unwrap_or("x64")
        .to_ascii_lowercase();
    let mut binaries = vec![executable.to_path_buf()];
    if injected != executable {
        binaries.push(injected.to_path_buf());
    }
    let base_len = binaries.len();
    let exe_dir = executable.parent().unwrap_or(Path::new("."));
    if !exe_dir.join(PORTABLE_DLL_NAME).is_file() {
        bail!(
            "{PORTABLE_DLL_NAME} not found next to {}",
            executable.display()
        );
    }
    let mut dirs = vec![app_root.to_path_buf()];
    if let Some(parent) = executable.parent() {
        dirs.push(parent.to_path_buf());
    }
    if let Some(version_dir) = find_version_dir(app_root, None) {
        dirs.push(version_dir);
    }
    let mut seen: Vec<PathBuf> = Vec::new();
    for dir in dirs {
        let dll = dir.join(PORTABLE_DLL_NAME);
        if !dll.is_file() {
            continue;
        }
        let key = std::fs::canonicalize(&dll).unwrap_or_else(|_| dll.clone());
        if seen.contains(&key) {
            continue;
        }
        seen.push(key);
        binaries.push(dll);
    }
    if binaries.len() == base_len {
        bail!(
            "{PORTABLE_DLL_NAME} not found next to {} or in {}",
            executable.display(),
            app_root.display()
        );
    }
    for binary in binaries {
        let actual = read_pe_machine(&binary)?;
        if actual != expected {
            bail!(
                "Architecture mismatch: expected {expected}, found {actual}: {}",
                binary.display()
            );
        }
        info(format!(
            "{expected} PE verified: {}",
            binary
                .file_name()
                .map(|name| name.to_string_lossy().into_owned())
                .unwrap_or_default()
        ));
    }
    Ok(())
}

pub fn smoke_should_run(smoke: bool, arch: &str) -> bool {
    smoke && host_can_run(arch)
}

fn host_can_run(arch: &str) -> bool {
    !arch.eq_ignore_ascii_case("arm64") || cfg!(target_arch = "aarch64")
}

pub fn verify_targets(
    config: &Value,
    target_names: &[String],
    workdir: &Path,
    smoke: bool,
) -> Result<Vec<String>> {
    let mut verified: Vec<String> = Vec::new();
    for target_name in target_names {
        let target = get_target(config, target_name)?;
        let prefix = target
            .get("env_prefix")
            .and_then(Value::as_str)
            .map(str::to_string)
            .unwrap_or_else(|| env_name(target_name));
        let update_flag = format!("{prefix}_UPDATE");
        let updated = std::env::var(&update_flag)
            .map(|value| value.to_lowercase() == "true")
            .unwrap_or(false);
        if std::env::var(&update_flag).is_ok() && !updated {
            info(format!(
                "Skipping {target_name}; it was not rebuilt in this run."
            ));
            continue;
        }
        verify_target(&target, workdir, None, smoke)?;
        verified.push(target_name.clone());
    }

    if !verified.is_empty() {
        let mut sorted = verified.clone();
        sorted.sort();
        write_env(&[("VERIFIED_TARGETS".to_string(), sorted.join(","))])?;
    }
    Ok(verified)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn smoke_gate_only_blocks_arm64_on_non_arm64_hosts() {
        assert!(smoke_should_run(true, "x64"));
        assert_eq!(
            smoke_should_run(true, "arm64"),
            cfg!(target_arch = "aarch64")
        );
        assert!(!smoke_should_run(false, "x64"));
        assert!(host_can_run("x64"));
        assert!(host_can_run("x86"));
        assert!(host_can_run("X64"));
        assert_eq!(host_can_run("arm64"), cfg!(target_arch = "aarch64"));
        assert_eq!(host_can_run("Arm64"), cfg!(target_arch = "aarch64"));
    }
    #[test]
    fn find_target_archive_fullmatch_and_mtime() {
        let dir = std::env::temp_dir().join(format!("pb-verify-locate-{}", std::process::id()));
        let assets = dir.join("build").join("assets");
        std::fs::create_dir_all(&assets).unwrap();
        let target = serde_json::json!({
            "name": "ProbeBrowser",
            "display_name": "ProbeBrowser",
            "archive_name": "ProbeBrowser_{version}_{date}.7z",
        });
        let a = assets.join("ProbeBrowser_1.0.0.0_2026-07-01.7z");
        let b = assets.join("ProbeBrowser_2.0.0.0_2026-07-02.7z");
        let c = assets.join("Other_1.0.0.0_2026-07-01.7z");
        for (path, age) in [(&a, 3), (&b, 1), (&c, 0)] {
            std::fs::write(path, b"x").unwrap();
            let stamp = std::time::SystemTime::now() - Duration::from_secs(age * 10);
            let file = std::fs::File::options().write(true).open(path).unwrap();
            file.set_modified(stamp).unwrap();
        }
        let selected = find_target_archive(&target, &dir).unwrap();
        assert_eq!(selected.file_name().unwrap(), b.file_name().unwrap());

        let mut no_match_target = target.clone();
        no_match_target["archive_name"] = serde_json::json!("ProbeBrowser_{version}_{date}_9x.7z");
        let err = find_target_archive(&no_match_target, &dir)
            .unwrap_err()
            .to_string();
        assert!(
            err.starts_with("No archive matching ProbeBrowser_{version}_{date}_9x.7z in "),
            "{err}"
        );
        assert!(err.contains("ProbeBrowser_1.0.0.0_2026-07-01.7z"), "{err}");
        assert!(err.contains("Other_1.0.0.0_2026-07-01.7z"), "{err}");

        let empty_dir =
            std::env::temp_dir().join(format!("pb-verify-locate-empty-{}", std::process::id()));
        let empty_assets = empty_dir.join("build").join("assets");
        std::fs::create_dir_all(&empty_assets).unwrap();
        let err = find_target_archive(&target, &empty_dir)
            .unwrap_err()
            .to_string();
        assert!(err.ends_with("Present: (none)"), "{err}");
        remove_path(&dir);
        remove_path(&empty_dir);
    }

    #[test]
    fn archive_regex_matches_golden_pattern() {
        let dir = std::env::temp_dir().join(format!("pb-verify-regex-{}", std::process::id()));
        let assets = dir.join("build").join("assets");
        std::fs::create_dir_all(&assets).unwrap();
        let target = serde_json::json!({
            "name": "ProbeBrowser",
            "archive_name": "ProbeBrowser_{version}_{date}.7z",
        });
        let pattern = crate::release::archive_name_regex_text(&target).unwrap();
        assert!(pattern.contains(r"\d+(?:\.\d+)+"), "{pattern}");
        assert!(pattern.contains(r"\d{4}-\d{2}-\d{2}"), "{pattern}");
        remove_path(&dir);
    }

    #[test]
    fn setdll_backup_checks_exact_path_only() {
        let dir = std::env::temp_dir().join(format!("pb-verify-backup-{}", std::process::id()));
        let root = dir.join("extracted");
        let app = root.join("Probe");
        std::fs::create_dir_all(&app).unwrap();
        std::fs::write(app.join("chrome.exe~"), b"x").unwrap();
        std::fs::write(root.join("unrelated~"), b"x").unwrap();
        let exe = app.join("chrome.exe");
        assert!(assert_no_setdll_backup(&root, &exe).is_err());
        std::fs::remove_file(app.join("chrome.exe~")).unwrap();
        assert!(assert_no_setdll_backup(&root, &exe).is_ok());
        remove_path(&dir);
    }

    #[test]
    fn describe_tree_shapes_like_python() {
        let dir = std::env::temp_dir().join(format!("pb-verify-tree-{}", std::process::id()));
        let root = dir.join("extracted");
        std::fs::create_dir_all(root.join("Probe").join("1.0.0.0")).unwrap();
        std::fs::write(root.join("Probe").join("chrome.exe"), b"x").unwrap();
        std::fs::write(root.join("Probe").join("1.0.0.0").join("deep.txt"), b"x").unwrap();
        let tree = describe_tree(&root, 2);
        assert!(tree.contains("Probe/"), "{tree}");
        assert!(tree.contains("Probe/chrome.exe"), "{tree}");
        assert!(tree.contains("Probe/1.0.0.0/"), "{tree}");
        assert!(!tree.contains("deep.txt"), "{tree}");
        remove_path(&dir);
    }

    #[test]
    fn wait_for_directory_polls_and_times_out() {
        let dir = std::env::temp_dir().join(format!("pb-verify-wait-{}", std::process::id()));
        let missing = dir.join("Data");
        remove_path(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        assert!(!wait_for_directory(
            &missing,
            Duration::from_millis(300),
            Duration::from_millis(50)
        ));
        std::fs::create_dir_all(&missing).unwrap();
        assert!(wait_for_directory(
            &missing,
            Duration::from_secs(2),
            Duration::from_millis(50)
        ));
        remove_path(&dir);
    }

    #[test]
    fn run_browser_enforces_timeout_and_terminates_process() {
        let (exe, args): (&str, Vec<String>) = if cfg!(windows) {
            (
                "cmd.exe",
                vec!["/C".into(), "ping -n 30 127.0.0.1 >nul".into()],
            )
        } else {
            ("sleep", vec!["30".into()])
        };
        let start = Instant::now();
        let err = run_browser(
            Path::new(exe),
            &args,
            Duration::from_secs(1),
            Path::new("."),
        )
        .expect_err("long-running browser must time out");
        assert!(err.to_string().contains("did not exit within"), "{err}");
        assert!(
            start.elapsed() < Duration::from_secs(12),
            "timeout was not enforced promptly: {:?}",
            start.elapsed()
        );
    }

    #[test]
    fn run_browser_reports_nonzero_exit() {
        let (exe, args): (&str, Vec<String>) = if cfg!(windows) {
            ("cmd.exe", vec!["/C".into(), "exit 7".into()])
        } else {
            ("sh", vec!["-c".into(), "exit 7".into()])
        };
        let err = run_browser(
            Path::new(exe),
            &args,
            Duration::from_secs(10),
            Path::new("."),
        )
        .expect_err("non-zero exit must fail");
        assert!(err.to_string().contains("code 7"), "{err}");
    }

    #[test]
    fn architecture_assertion_checks_the_executable_and_the_dll() {
        let repo = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let x64_dll = repo.join("setdll/lz32-x64.dll");
        let arm64_dll = repo.join("setdll/lz32-arm64.dll");
        for fixture in [&x64_dll, &arm64_dll] {
            assert!(fixture.is_file(), "missing {}", fixture.display());
        }

        let dir = std::env::temp_dir().join(format!("pb-verify-arch-{}", std::process::id()));
        remove_path(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let exe = dir.join("chrome.exe");
        let dll = dir.join("lz32.dll");
        std::fs::copy(&x64_dll, &exe).unwrap();

        std::fs::copy(&x64_dll, &dll).unwrap();
        assert_target_architecture(
            &serde_json::json!({"architecture": "x64"}),
            &dir,
            &exe,
            &exe,
        )
        .unwrap();

        std::fs::copy(&arm64_dll, &dll).unwrap();
        let err = assert_target_architecture(
            &serde_json::json!({"architecture": "x64"}),
            &dir,
            &exe,
            &exe,
        )
        .unwrap_err()
        .to_string();
        assert!(
            err.contains("Architecture mismatch: expected x64, found arm64"),
            "{err}"
        );

        let err = assert_target_architecture(
            &serde_json::json!({"architecture": "arm64"}),
            &dir,
            &exe,
            &exe,
        )
        .unwrap_err()
        .to_string();
        assert!(
            err.contains("Architecture mismatch: expected arm64, found x64"),
            "{err}"
        );

        std::fs::remove_file(&dll).unwrap();
        let err = assert_target_architecture(
            &serde_json::json!({"architecture": "x64"}),
            &dir,
            &exe,
            &exe,
        )
        .unwrap_err()
        .to_string();
        assert!(err.contains("lz32.dll not found"), "{err}");

        remove_path(&dir);
    }

    #[test]
    fn cleanup_retries_then_reports() {
        let dir = std::env::temp_dir().join(format!("pb-verify-clean-{}", std::process::id()));
        std::fs::create_dir_all(dir.join("sub")).unwrap();
        std::fs::write(dir.join("sub").join("f.txt"), b"x").unwrap();
        assert!(cleanup(&dir, 4, Duration::from_millis(10)));
        assert!(!dir.exists());
        assert!(cleanup(&dir, 4, Duration::from_millis(10)));
    }
}
