#!/usr/bin/env python3
"""把各产品仓库的累计下载量写成 shields 端点徽标用的 JSON。

GitHub 只给现存附件记 download_count。原地更新会删掉旧附件，所以引擎在删除前把
即将消失的附件的最终计数记进该仓库的 download-history.json（按附件 id 存快照）。
这里把快照和现存附件相加：仍存活的附件用实时计数（快照作废），已被删掉的用快照。

输出 docs/data/downloads/<repo id>.json，供 README 的 shields 端点徽标读取。
用法：python scripts/update_download_counts.py
"""

from __future__ import annotations

import base64
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "docs" / "data" / "site.json"
OUT_DIR = ROOT / "docs" / "data" / "downloads"
HISTORY_FILE = "download-history.json"
API = "https://api.github.com"


def api_headers(token: str) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "ChromiumPortable-downloads-refresh",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def fetch_json(url: str, token: str, *, allow_404: bool = False):
    request = urllib.request.Request(url, headers=api_headers(token))
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        if allow_404 and exc.code == 404:
            return None
        raise


def fetch_releases(owner: str, repo: str, token: str) -> list[dict]:
    releases: list[dict] = []
    page = 1
    while True:
        batch = fetch_json(
            f"{API}/repos/{owner}/{repo}/releases?per_page=100&page={page}", token
        )
        if not isinstance(batch, list):
            raise ValueError("Release 列表不是数组")
        releases.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    return releases


def fetch_history(owner: str, repo: str, token: str) -> dict[str, dict]:
    payload = fetch_json(
        f"{API}/repos/{owner}/{repo}/contents/{HISTORY_FILE}", token, allow_404=True
    )
    if payload is None:
        return {}
    if not isinstance(payload, dict):
        raise ValueError(f"{HISTORY_FILE} 不是文件")
    content = payload.get("content") or ""
    if content.strip():
        text = base64.b64decode(content).decode("utf-8")
    else:
        link = payload.get("download_url")
        if not link:
            raise ValueError(f"{HISTORY_FILE} 没有可读取的内容")
        request = urllib.request.Request(link, headers=api_headers(token))
        with urllib.request.urlopen(request, timeout=30) as response:
            text = response.read().decode("utf-8")
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError(f"{HISTORY_FILE} 不是对象")
    assets = data.get("assets") or {}
    if not isinstance(assets, dict):
        raise ValueError(f"{HISTORY_FILE} 的 assets 不是对象")
    return assets


def total_downloads(
    releases: list[dict], history_assets: dict[str, dict]
) -> tuple[int, int, int, int]:
    """返回 (累计, 现存附件, 已删除附件快照, 已删除附件数)。"""
    live = 0
    live_ids: set[str] = set()
    for release in releases:
        if release.get("draft"):
            continue
        for asset in release.get("assets") or []:
            live += int(asset.get("download_count") or 0)
            if asset.get("id") is not None:
                live_ids.add(str(asset["id"]))

    retired = 0
    retired_count = 0
    for asset_id, snapshot in history_assets.items():
        if str(asset_id) in live_ids:
            continue
        if not isinstance(snapshot, dict):
            raise ValueError(f"{HISTORY_FILE} 的附件快照不是对象")
        count = snapshot.get("downloadCount", snapshot.get("download_count") or 0)
        retired += int(count or 0)
        retired_count += 1
    return live + retired, live, retired, retired_count


def main() -> int:
    site = json.loads(SITE.read_text(encoding="utf-8"))
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for repo in site["repos"]:
        owner, name, repo_id = repo["owner"], repo["name"], repo["id"]
        try:
            releases = fetch_releases(owner, name, token)
            history = fetch_history(owner, name, token)
            total, live, retired, retired_count = total_downloads(releases, history)
            badge = {
                "schemaVersion": 1,
                "label": "",
                "message": str(total),
                "color": "2ea043",
            }
            path = OUT_DIR / f"{repo_id}.json"
            path.write_text(
                json.dumps(badge, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print(
                f"  · {name}: {total}（现存 {live} + 已删除 {retired}，{retired_count} 个附件）"
            )
        except Exception as exc:  # 保留旧文件，别把徽标清空
            print(f"  ! {name}: 抓取失败（{exc}），保留旧数据", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

