import filecmp
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SETDLL_DIR = REPO_ROOT / "setdll"
UPSTREAM_API = "https://api.github.com/repos/Bush2021/chrome_plus/releases/latest"
SYNC_FILES = (
    ("setdll.exe", "setdll.exe"),
    ("x64/lz32.dll", "lz32-x64.dll"),
    ("arm64/lz32.dll", "lz32-arm64.dll"),
    ("README.md", "README.md"),
    ("chrome++.ini", "chrome++.ini"),
    ("LICENSE.txt", "LICENSE.txt"),
    ("THIRD_PARTY_LICENSES.txt", "THIRD_PARTY_LICENSES.txt"),
)
OBSOLETE_FILES = ("version-x64.dll", "version-arm64.dll", "setdll-x64.exe", "setdll-arm64.exe")
REBUILD_TRIGGER_FILES = {"setdll.exe", "lz32-x64.dll", "lz32-arm64.dll", "chrome++.ini"}


def is_rebuild_needed(changed_files):
    return any(name in REBUILD_TRIGGER_FILES for name in changed_files)


def github_headers():
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "ChromiumPortable chrome++ updater",
    }
    token = os.getenv("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def read_url_with_retry(request, timeout, label):
    attempts = 3
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            retryable = exc.code == 429 or exc.code >= 500
            if not retryable or attempt == attempts:
                raise
            reason = f"HTTP {exc.code}"
        except (urllib.error.URLError, TimeoutError, http.client.IncompleteRead, ConnectionError) as exc:
            if attempt == attempts:
                raise
            reason = str(exc)
        delay = attempt * 2
        print(f"[WARN] {label} failed ({reason}); retrying in {delay}s ({attempt}/{attempts})", flush=True)
        time.sleep(delay)


def request_json(url):
    request = urllib.request.Request(url, headers=github_headers())
    data = read_url_with_retry(request, 60, url)
    return json.loads(data.decode("utf-8"))


def download(url, destination):
    request = urllib.request.Request(url, headers=github_headers())
    data = read_url_with_retry(request, 120, url)
    partial = destination.with_name(destination.name + ".part")
    partial.write_bytes(data)
    partial.replace(destination)


def describe_archive_layout(extract_dir):
    found = sorted(
        str(path.relative_to(extract_dir)).replace("\\", "/")
        for path in extract_dir.rglob("*")
        if path.is_file() and path.suffix.lower() in {".exe", ".dll", ".7z", ".zip"}
    )
    if not found:
        return "(no exe/dll archives found in extracted archive)"
    return ", ".join(found[:30])


def find_7z():
    configured = os.getenv("SEVEN_ZIP")
    if configured:
        return configured

    local_7zr = REPO_ROOT / "7zr.exe"
    if local_7zr.exists():
        return str(local_7zr)

    for name in ("7z", "7zz", "7za"):
        found = shutil.which(name)
        if found:
            return found

    raise RuntimeError("7-Zip not found. Install p7zip-full or provide SEVEN_ZIP.")


def extract_archive(archive_path, output_dir):
    seven_zip = find_7z()
    command = [seven_zip, "x", str(archive_path), "-y", f"-o{output_dir}"]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        if result.stdout:
            print(result.stdout)
        if result.stderr:
            print(result.stderr, file=sys.stderr)
        raise RuntimeError(f"Failed to extract {archive_path}")


def set_output(name, value):
    output_path = os.getenv("GITHUB_OUTPUT")
    if output_path:
        with Path(output_path).open("a", encoding="utf-8") as file:
            file.write(f"{name}={value}\n")


def main():
    release = request_json(UPSTREAM_API)
    version = release.get("tag_name") or release.get("name") or ""
    assets = release.get("assets", [])
    asset = next((item for item in assets if item.get("name") == "setdll.7z"), None)
    if not asset:
        names = ", ".join(item.get("name", "") for item in assets)
        raise RuntimeError(f"setdll.7z was not found in chrome_plus {version}. Assets: {names}")

    SETDLL_DIR.mkdir(parents=True, exist_ok=True)
    changed_files = []

    with tempfile.TemporaryDirectory(prefix="chrome-plus-") as temp_name:
        temp_dir = Path(temp_name)
        archive_path = temp_dir / "setdll.7z"
        extract_dir = temp_dir / "extract"

        print(f"[INFO] Latest chrome++ release: {version}")
        print(f"[INFO] Downloading {asset['browser_download_url']}")
        download(asset["browser_download_url"], archive_path)
        extract_archive(archive_path, extract_dir)

        missing = [source_rel for source_rel, _ in SYNC_FILES if not (extract_dir / source_rel).is_file()]
        if missing:
            raise FileNotFoundError(
                f"{missing[0]} was not found in the upstream setdll archive. "
                f"Archive binaries: {describe_archive_layout(extract_dir)}"
            )

        for name in OBSOLETE_FILES:
            obsolete = SETDLL_DIR / name
            if obsolete.exists():
                obsolete.unlink()
                changed_files.append(name)
                print(f"[INFO] Removed obsolete {obsolete.relative_to(REPO_ROOT)}")

        for source_rel, dest_name in SYNC_FILES:
            source = extract_dir / source_rel
            destination = SETDLL_DIR / dest_name
            if not destination.exists() or not filecmp.cmp(source, destination, shallow=False):
                changed_files.append(dest_name)
                shutil.copy2(source, destination)
                print(f"[INFO] Updated {destination.relative_to(REPO_ROOT)}")
            else:
                print(f"[INFO] Unchanged {destination.relative_to(REPO_ROOT)}")

    version_path = SETDLL_DIR / "version.txt"
    previous_version = version_path.read_text(encoding="utf-8").strip() if version_path.exists() else ""
    if version and previous_version != version:
        version_path.write_text(f"{version}\n", encoding="utf-8")
        changed_files.append("version.txt")
        print(f"[INFO] Recorded chrome++ version: {previous_version or '(none)'} -> {version}")

    updated = bool(changed_files)
    rebuild_needed = is_rebuild_needed(changed_files)
    set_output("updated", str(updated).lower())
    set_output("rebuild_needed", str(rebuild_needed).lower())
    set_output("version", version)
    set_output("changed_files", ",".join(changed_files))

    if updated:
        print(f"[INFO] chrome++ files changed: {', '.join(changed_files)}")
        if rebuild_needed:
            print("[INFO] Rebuild is needed because chrome++ binary files changed.")
        else:
            print("[INFO] Rebuild is not needed; only non-runtime files changed.")
    else:
        print("[INFO] chrome++ files are already up to date.")


if __name__ == "__main__":
    main()
