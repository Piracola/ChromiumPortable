#!/usr/bin/env python3
"""站点部署在 GitHub Pages（Deploy from a branch，目录 /docs），没有服务端构建步骤，
因此生成结果必须提交进仓库。
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import html
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

DOCS = Path(__file__).resolve().parent.parent
DATA = DOCS / "data"
SITE_JSON = DATA / "site.json"
I18N_DIR = DATA / "i18n"
RELEASES_JSON = DATA / "releases.json"
LASTMOD_JSON = DATA / "lastmod.json"

# 页脚那行「版本数据更新于 X」在 footer_html 里生成，比对内容变化时要先抹掉里面的日期。
FOOTER_STAMP_RE = re.compile(r'(<p class="site-footer__stamp">)(.*?)(</p>)')
STAMP_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
LASTMOD_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

GITHUB_RELEASES_API = "https://api.github.com/repos/{owner}/{repo}/releases?per_page=10"

GUIDES_SUBDIR = "guides/"
CHANGELOG_SLUG = "changelog"
HISTORY_LIMIT = 10

TITLE_LIMIT = 60
DESC_LIMIT = 160

# 生成器自己补的文案：(简体中文, 日本語, English)。ui 里没有这些键，改数据文件不会生效。
LOCAL_TEXT = {
    "guides": ("指南", "ガイド", "Guides"),
    "historyHeading": ("历史版本", "過去のバージョン", "Version history"),
    "publishedAt": ("发布日期", "公開日", "Published"),
    "download": ("下载", "ダウンロード", "Download"),
    # 子页专属 FAQ 的标题，必须和全站 FAQ 的 heading 区分开，否则同页出现两个同名 h2。
    "pageFaqHeading": ("本页常见问题", "このページについてよくある質問", "FAQ for this page"),
}


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def load_site() -> dict:
    """文案按语言拆成 data/i18n/<code>.json，避免三语同时改动时互相覆盖。"""
    site = load_json(SITE_JSON)
    site["i18n"] = {
        locale["code"]: load_json(I18N_DIR / f"{locale['code']}.json")
        for locale in site["meta"]["locales"]
    }
    return site


def human_size(num_bytes: int | None) -> str:
    if not num_bytes:
        return "—"
    mb = num_bytes / 1024 / 1024
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB"
    return f"{mb:.0f} MB"


def short_date(stamp: str | None) -> str:
    if not stamp:
        return "—"
    return stamp[:10]


def asset_version(name: str) -> str:
    """内容哈希做缓存键：发布站按文件缓存 10 分钟，改了样式必须让 URL 跟着变。"""
    return hashlib.sha1((DOCS / name).read_bytes()).hexdigest()[:8]


STYLE_VER = asset_version("styles.css")
SCRIPT_VER = asset_version("app.js")
FAVICON_VER = asset_version("assets/favicon.svg")


def indent(block: str, spaces: int) -> str:
    pad = " " * spaces
    return "\n".join(pad + line if line.strip() else line for line in block.splitlines())


def slot(block: str, spaces: int = 6) -> str:
    """可选区块的占位符：有内容就缩进并补一个空行，没内容完全不留痕迹。"""
    if not block or not block.strip():
        return ""
    # 不能再 .strip()：那会把 indent() 补好的首行缩进吃掉，<section> 就会顶到第 0 列。
    # rstrip 只清尾部空行，保证字段存在时不出现多余空行。
    return indent(block.strip("\n"), spaces) + "\n\n"




def locales(site: dict) -> list[dict]:
    return site["meta"]["locales"]


def locale_by_code(site: dict, code: str) -> dict:
    for loc in locales(site):
        if loc["code"] == code:
            return loc
    raise KeyError(f"unknown locale: {code}")


def default_locale(site: dict) -> dict:
    return locale_by_code(site, site["meta"]["defaultLocale"])


def t(site: dict, code: str) -> dict:
    return site["i18n"][code]


def page_dir(locale: dict, slug: str | None, subdir: str = "") -> str:
    """subdir 给 guides/ 这类多一层目录的页面用；默认空串，原有路径不变。"""
    prefix = locale["path"]
    return f"{prefix}{subdir}{slug}/" if slug else prefix


def depth_of(locale: dict, slug: str | None, subdir: str = "") -> int:
    parts = [p for p in page_dir(locale, slug, subdir).split("/") if p]
    return len(parts)


def rel_to_root(locale: dict, slug: str | None, subdir: str = "") -> str:
    d = depth_of(locale, slug, subdir)
    return "../" * d if d else ""


def rel_between(
    from_locale: dict,
    from_slug: str | None,
    to_locale: dict,
    to_slug: str | None,
    *,
    from_subdir: str = "",
    to_subdir: str = "",
) -> str:
    from_parts = [p for p in page_dir(from_locale, from_slug, from_subdir).split("/") if p]
    to_parts = [p for p in page_dir(to_locale, to_slug, to_subdir).split("/") if p]
    if from_parts == to_parts:
        return "./"
    up = "../" * len(from_parts)
    down = "/".join(to_parts)
    if down:
        return f"{up}{down}/"
    return up if up else "./"


def abs_url(site: dict, locale: dict, slug: str | None = None, subdir: str = "") -> str:
    return f"{site['meta']['siteUrl']}{page_dir(locale, slug, subdir)}"


def hreflang_links(site: dict, locale: dict, slug: str | None, subdir: str = "") -> str:
    """指南页只给真的写了这篇指南的语言出 alternate，免得指到不存在的目录。"""
    targets = guide_locales(site, slug) if (subdir and slug) else locales(site)
    default = default_locale(site)
    x_default = next((loc for loc in targets if loc["code"] == default["code"]), targets[0])
    lines = []
    for other in targets:
        lines.append(
            f'<link rel="alternate" hreflang="{esc(other["htmlLang"])}"'
            f' href="{esc(abs_url(site, other, slug, subdir))}" />'
        )
    lines.append(
        f'<link rel="alternate" hreflang="x-default"'
        f' href="{esc(abs_url(site, x_default, slug, subdir))}" />'
    )
    return "\n    ".join(lines)


def arch_label(ui: dict, architecture: str) -> str:
    return (ui.get("archLabels") or {}).get(architecture, architecture)


def merged_build(site: dict, build: dict, code: str) -> dict:
    copy = t(site, code)["builds"][build["id"]]
    return {**build, **copy}


def merged_repo(site: dict, repo: dict, code: str) -> dict:
    copy = t(site, code)["repos"][repo["id"]]
    return {**repo, **copy}


def merged_page(site: dict, page: dict, code: str) -> dict:
    copy = t(site, code)["pages"][page["slug"]]
    return {**page, **copy}


def all_builds(site: dict, code: str) -> list[dict]:
    return [merged_build(site, b, code) for b in site["builds"]]


def all_repos(site: dict, code: str) -> list[dict]:
    return [merged_repo(site, r, code) for r in site["repos"]]


def all_pages(site: dict, code: str) -> list[dict]:
    return [merged_page(site, p, code) for p in site["pages"]]


def all_guides(site: dict, code: str) -> list[dict]:
    """guides 是可选字段，某个语言没写就当这个语言没有指南页。"""
    return [guide for guide in (t(site, code).get("guides") or []) if guide.get("slug")]


def guide_locales(site: dict, slug: str) -> list[dict]:
    """只保留确实写了这篇指南的语言，顺序按站点语言顺序。"""
    found = [
        loc
        for loc in locales(site)
        if any(guide.get("slug") == slug for guide in all_guides(site, loc["code"]))
    ]
    return found or locales(site)


def anchor_label(page: dict, default: str) -> str:
    """指向浏览器子页的锚文本优先用带关键词的 anchorText，缺失时用原本文案。"""
    return page.get("anchorText") or default


def local_text(code: str, key: str) -> str:
    """生成器自用的补充文案。

    这些键在 data/i18n/<code>.json 的 ui 里并不存在，看起来「支持 i18n」其实永远走兜底，
    所以不再走 ui 查找，直接按语言写死，避免让人以为改数据文件能覆盖。
    """
    zh, ja, en = LOCAL_TEXT[key]
    primary = code.split("-")[0]
    if primary == "zh":
        return zh
    if primary == "ja":
        return ja
    return en


def guide_label(site: dict, code: str) -> str:
    return local_text(code, "guides")


def text_width(value: str) -> int:
    """搜索结果里的显示宽度：CJK 与全角符号算 2，其余算 1。"""
    return sum(
        2 if ("\u3000" <= ch <= "\u9fff" or "\uff00" <= ch <= "\uffef") else 1
        for ch in value
    )


def length_warnings(site: dict) -> list[str]:
    """title / description 的宽度告警；只打印提示，不改变 --check 的退出码。"""
    warnings = []
    for locale in locales(site):
        code = locale["code"]
        content = t(site, code)
        prefix = locale["path"]
        entries: list[tuple[str, dict]] = [(f"{prefix}index.html", content.get("home") or {})]
        for slug, page in (content.get("pages") or {}).items():
            entries.append((f"{prefix}{slug}/index.html", page or {}))
        for guide in all_guides(site, code):
            entries.append((f"{prefix}{GUIDES_SUBDIR}{guide['slug']}/index.html", guide))
        for out_path, data in entries:
            title_width = text_width(str(data.get("title") or ""))
            desc_width = text_width(str(data.get("description") or ""))
            if title_width > TITLE_LIMIT or desc_width > DESC_LIMIT:
                warnings.append(f"长度告警: {out_path} title={title_width} desc={desc_width}")
    return warnings




def fetch_releases(site: dict) -> dict:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "ChromiumPortable-docs-generator",
    }
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"

    repos: dict[str, dict] = {}
    history: dict[str, list[dict]] = {}
    latest_stamp = ""

    for repo in site["repos"]:
        url = GITHUB_RELEASES_API.format(owner=repo["owner"], repo=repo["name"])
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                payload = json.load(response)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            print(f"  ! {repo['name']}: 抓取失败（{exc}），保留旧数据", file=sys.stderr)
            continue

        releases = payload if isinstance(payload, list) else [payload]
        releases = [item for item in releases if isinstance(item, dict) and not item.get("draft")]
        if not releases:
            print(f"  ! {repo['name']}: 没有可用的 Release，保留旧数据", file=sys.stderr)
            continue
        # 对齐 GitHub /releases/latest 的原口径：它从不返回 prerelease。
        # 最近几条全是 prerelease 时不能退到 releases[0]，那等于把预发布当正式版；保留旧数据。
        latest = next((item for item in releases if not item.get("prerelease")), None)
        if latest is None:
            print(
                f"  ! {repo['name']}: 最近 {len(releases)} 条 Release 全是预发布，保留旧数据",
                file=sys.stderr,
            )
            continue

        published = latest.get("published_at") or ""
        latest_stamp = max(latest_stamp, published)
        repos[repo["id"]] = {
            "tag": latest.get("tag_name") or "",
            "publishedAt": published,
            "htmlUrl": latest.get("html_url") or repo["releasesUrl"],
            "assets": [
                {
                    "name": asset.get("name", ""),
                    "size": asset.get("size", 0),
                    "url": asset.get("browser_download_url", ""),
                    "digest": asset.get("digest") or "",
                }
                for asset in latest.get("assets", [])
            ],
        }
        print(f"  · {repo['name']}: {latest.get('tag_name')} ({len(repos[repo['id']]['assets'])} assets)")

        # 每个构建目标在列表里往上回溯，最多留 HISTORY_LIMIT 条，供 changelog 页使用。
        for build in site["builds"]:
            if build["repoId"] != repo["id"]:
                continue
            pattern = re.compile(build["assetPattern"])
            rows: list[dict] = []
            for item in releases:
                for asset in item.get("assets") or []:
                    match = pattern.match(asset.get("name") or "")
                    if not match:
                        continue
                    digest = asset.get("digest") or ""
                    rows.append(
                        {
                            "version": match.group("version"),
                            "publishedAt": item.get("published_at") or "",
                            "assetName": asset.get("name") or "",
                            "size": asset.get("size", 0),
                            "url": asset.get("browser_download_url") or "",
                            "sha256": digest.split(":", 1)[-1] if digest else "",
                        }
                    )
                    break
                if len(rows) >= HISTORY_LIMIT:
                    break
            if rows:
                history[build["id"]] = rows

    previous = load_json(RELEASES_JSON) if RELEASES_JSON.exists() else {}
    for repo_id, old in (previous.get("repos") or {}).items():
        repos.setdefault(repo_id, old)
    for build_id, old in (previous.get("history") or {}).items():
        history.setdefault(build_id, old)

    builds: dict[str, dict] = {}
    for build in site["builds"]:
        repo_data = repos.get(build["repoId"])
        if not repo_data:
            continue
        pattern = re.compile(build["assetPattern"])
        for asset in repo_data["assets"]:
            match = pattern.match(asset["name"])
            if not match:
                continue
            digest = asset["digest"]
            builds[build["id"]] = {
                "version": match.group("version"),
                "assetName": asset["name"],
                "size": asset["size"],
                "url": asset["url"],
                "sha256": digest.split(":", 1)[-1] if digest else "",
                "publishedAt": repo_data["publishedAt"],
            }
            break

    # latest_stamp 只在抓取成功的仓库里取 max；带最新时间戳的仓库可能正好失败，
    # 这时不能用更早的日期去覆盖页脚和 sitemap 的 lastmod，否则会出现日期倒退。
    previous_stamp = previous.get("fetchedAt") or ""
    if not latest_stamp or latest_stamp < previous_stamp:
        latest_stamp = previous_stamp or latest_stamp

    return {
        "fetchedAt": short_date(latest_stamp) or previous.get("fetchedAt", ""),
        "repos": repos,
        "builds": builds,
        "history": history,
    }




def nav_html(
    site: dict, locale: dict, code: str, slug: str | None, subdir: str = ""
) -> str:
    ui = t(site, code)["ui"]
    rel = rel_to_root(locale, slug, subdir)
    repo_icons = {repo["id"]: repo.get("icon") for repo in site["repos"]}
    items = []
    for index, page in enumerate(all_pages(site, code)):
        current = ' aria-current="page"' if slug == page["slug"] else ""
        href = rel_between(locale, slug, locale, page["slug"], from_subdir=subdir)
        icon = repo_icons.get(page.get("repoId"))
        mark = (
            f'<img class="menu__icon" src="{esc(rel + icon)}" alt="" width="18" height="18" loading="lazy" />'
            if icon
            else ""
        )
        items.append(
            f'<a class="menu__item" style="--i:{index}" href="{esc(href)}"{current}>'
            f'{mark}<span>{esc(page["navLabel"])}</span></a>'
        )
    current_page = next((p for p in all_pages(site, code) if slug == p["slug"]), None)
    browsers_label = esc(ui["browsers"])
    if current_page:
        browsers_label = esc(current_page["navLabel"])
    home_current = ' aria-current="page"' if slug is None else ""
    home_href = rel_between(locale, slug, locale, None, from_subdir=subdir)
    brand = t(site, code)["brand"]
    return f"""<a class="skip-link" href="#main">{esc(ui["skipToContent"])}</a>
<header class="site-header" data-header data-stuck="false">
  <div class="site-header__inner">
    <a class="brand" href="{home_href}"{home_current}>
      <img class="brand__mark" src="{rel}assets/chromium.svg" alt="" width="28" height="28" />
      <span class="brand__text">{esc(brand)}</span>
    </a>
    <nav class="nav" aria-label="{esc(ui["mainNav"])}">
      <div class="menu" data-menu data-open="false">
        <button class="menu__trigger" type="button" data-menu-trigger aria-expanded="false" aria-haspopup="true">
          <svg class="menu__mark" viewBox="0 0 24 24" aria-hidden="true" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="7" height="7" x="3" y="3" rx="1"/><rect width="7" height="7" x="14" y="3" rx="1"/><rect width="7" height="7" x="14" y="14" rx="1"/><rect width="7" height="7" x="3" y="14" rx="1"/></svg>
          <span class="menu__text">{browsers_label}</span>
          <svg class="menu__chevron" viewBox="0 0 12 12" aria-hidden="true" width="12" height="12"><path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>
        </button>
        <div class="menu__panel">
      {chr(10).join('      ' + item for item in items).strip()}
        </div>
      </div>
      <div class="menu menu--end" data-menu data-open="false">
        <button class="menu__trigger" type="button" data-menu-trigger aria-expanded="false" aria-haspopup="true">
          <svg class="menu__mark" viewBox="0 0 24 24" aria-hidden="true" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m5 8 6 6"/><path d="m4 14 6-6 2-3"/><path d="M2 5h12"/><path d="M7 2h1"/><path d="m22 22-5-10-5 10"/><path d="M14 18h6"/></svg>
          <span class="menu__text">language</span>
          <svg class="menu__chevron" viewBox="0 0 12 12" aria-hidden="true" width="12" height="12"><path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>
        </button>
        <div class="menu__panel">
      {indent(lang_items_html(site, locale, slug, subdir), 8).strip()}
        </div>
      </div>
      <a class="nav__link nav__link--external" href="{esc(site["meta"]["builderRepo"])}" target="_blank" rel="noopener" aria-label="GitHub"><svg class="nav__mark" viewBox="0 0 24 24" aria-hidden="true" width="16" height="16" fill="currentColor"><path d="M12 .297c-6.63 0-12 5.373-12 12 0 5.303 3.438 9.8 8.205 11.385.6.113.82-.258.82-.577 0-.285-.01-1.04-.015-2.04-3.338.724-4.042-1.61-4.042-1.61C4.422 18.07 3.633 17.7 3.633 17.7c-1.087-.744.084-.729.084-.729 1.205.084 1.838 1.236 1.838 1.236 1.07 1.835 2.809 1.305 3.495.998.108-.776.417-1.305.76-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.31.465-2.38 1.235-3.22-.135-.303-.54-1.523.105-3.176 0 0 1.005-.322 3.3 1.23.96-.267 1.98-.399 3-.405 1.02.006 2.04.138 3 .405 2.28-1.552 3.285-1.23 3.285-1.23.645 1.653.24 2.873.12 3.176.765.84 1.23 1.91 1.23 3.22 0 4.61-2.805 5.625-5.475 5.92.42.36.81 1.096.81 2.22 0 1.606-.015 2.896-.015 3.286 0 .315.21.69.825.57C20.565 22.092 24 17.592 24 12.297c0-6.627-5.373-12-12-12"/></svg><span class="nav__text">GitHub</span><svg class="nav__external" viewBox="0 0 12 12" aria-hidden="true" width="11" height="11"><path d="M4 2.5h5.5V8M9.5 2.5 3 9" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg></a>
  </div>
</header>"""


WHEEL_SKIP = {"cse360"}


def wheel_html(site: dict, locale: dict, code: str, rel: str) -> str:
    repo_icons = {repo["id"]: repo.get("icon") for repo in site["repos"]}
    items = []
    for page in all_pages(site, code):
        if page["slug"] in WHEEL_SKIP:
            continue
        icon = repo_icons.get(page.get("repoId"))
        if not icon:
            continue
        href = rel_between(locale, None, locale, page["slug"])
        items.append(
            f'<a class="wheel__item" href="{esc(href)}">'
            f'<img src="{esc(rel + icon)}" alt="" width="44" height="44" loading="lazy" />'
            f'<span class="wheel__label">{esc(anchor_label(page, page["navLabel"]))}</span></a>'
        )
    return "\n".join(items)


def lang_items_html(
    site: dict, locale: dict, slug: str | None, subdir: str = ""
) -> str:
    """语言切换停在当前页；指南页只列真的写了这篇指南的语言。"""
    targets = guide_locales(site, slug) if (subdir and slug) else locales(site)
    items = []
    for index, other in enumerate(targets):
        href = rel_between(
            locale, slug, other, slug, from_subdir=subdir, to_subdir=subdir
        )
        current = ' aria-current="true"' if other["code"] == locale["code"] else ""
        flag = other.get("flag")
        mark = (
            f'<img class="menu__icon menu__icon--flag" src="{esc(rel_to_root(locale, slug, subdir) + flag)}" alt=""'
            ' width="20" height="15" loading="lazy" />'
            if flag
            else ""
        )
        items.append(
            f'<a class="menu__item" style="--i:{index}" href="{esc(href)}"'
            f' lang="{esc(other["htmlLang"])}" hreflang="{esc(other["htmlLang"])}"{current}>'
            f'{mark}<span>{esc(other["label"])}</span></a>'
        )
    return "\n".join(items)


def build_row_html(build: dict, repo: dict, release: dict | None, ui: dict) -> str:
    version = release["version"] if release else None
    size = human_size(release["size"]) if release else "—"
    updated = short_date(release["publishedAt"]) if release else "—"
    download_url = release["url"] if release else repo["releasesUrl"]
    download_label = ui["download7z"] if release else ui["goReleases"]
    arch = arch_label(ui, build["architecture"])
    arm = build["architecture"] != "x64"
    arch_html = (
        f'<span class="dl-table__arch dl-table__arch--arm">{esc(arch)}</span>'
        if arm
        else f'<span class="dl-table__arch">{esc(arch)}</span>'
    )

    return f"""<tr data-channel="{esc(build["channel"].lower())}">
  <th scope="row" data-label="{esc(ui["channel"])}">
    <span class="dl-table__channel"><span class="dl-table__dot" aria-hidden="true"></span>{esc(build["channel"])}</span>
    <span class="dl-table__note">{esc(build["highlight"])}</span>
  </th>
  <td data-label="{esc(ui["platform"])}">Windows {arch_html}</td>
  <td data-label="{esc(ui["version"])}" class="dl-table__mono">{esc(version) if version else "—"}</td>
  <td data-label="{esc(ui["size"])}" class="dl-table__mono">{esc(size)}</td>
  <td data-label="{esc(ui["updated"])}" class="dl-table__mono">{esc(updated)}</td>
  <td class="dl-table__action">
    <a class="btn btn--primary btn--sm" href="{esc(download_url)}" target="_blank" rel="noopener">{esc(download_label)}</a>
    <a class="btn btn--quiet btn--sm" href="{esc(repo["workflowUrl"])}" target="_blank" rel="noopener">{esc(ui["buildLog"])}</a>
  </td>
</tr>"""


def build_group_html(
    builds: list[dict],
    page: dict,
    repo: dict,
    release_map: dict,
    rel: str,
    ui: dict,
    *,
    guide_href: str | None,
) -> str:
    if not builds:
        return ""
    rows = indent(
        "\n".join(
            build_row_html(build, repo, release_map.get(build["id"]), ui)
            for build in builds
        ),
        10,
    )
    if guide_href is not None:
        action = (
            f'<a class="btn btn--soft btn--sm" href="{esc(guide_href)}">'
            f'{esc(anchor_label(page, ui["usageGuide"]))}</a>'
        )
    else:
        action = f'<a class="btn btn--soft btn--sm" href="{esc(repo["url"])}" target="_blank" rel="noopener">{esc(ui["projectRepo"])}</a>'

    summary = repo.get("summary")
    summary_html = f'<p>{esc(summary)}</p>' if summary else ""
    return f"""<section class="build-group" data-family="{esc(page["family"])}" style="--accent: {esc(builds[0]["accent"])}">
  <header class="build-group__head">
    <img class="build-group__icon" src="{rel}{esc(builds[0]["icon"])}" alt="" width="36" height="36" loading="lazy" />
    <div class="build-group__title">
      <h3>{esc(page["family"])}</h3>
      {summary_html}
    </div>
    {action}
  </header>
  <div class="dl-table__scroll">
    <table class="dl-table">
      <thead>
        <tr>
          <th scope="col">{esc(ui["channel"])}</th>
          <th scope="col">{esc(ui["platform"])}</th>
          <th scope="col">{esc(ui["version"])}</th>
          <th scope="col">{esc(ui["size"])}</th>
          <th scope="col">{esc(ui["updated"])}</th>
          <th scope="col" class="dl-table__action"><span class="visually-hidden">{esc(ui["download7z"])}</span></th>
        </tr>
      </thead>
      <tbody>
{rows}
      </tbody>
    </table>
  </div>
</section>"""


def faq_html(site: dict, code: str, *, open_first: bool) -> str:
    faq = t(site, code)["faq"]
    items = []
    for index, item in enumerate(faq["shared"]):
        is_open = " open" if (open_first and index == 0) else ""
        items.append(
            f"""<details class="faq__item"{is_open}>
  <summary>{esc(item["q"])}</summary>
  <div class="faq__answer"><p>{esc(item["a"])}</p></div>
</details>"""
        )
    return f"""<section class="section" id="faq">
  <div class="section__head">
    <h2>{esc(faq["heading"])}</h2>
  </div>
  <div class="faq">
{indent(chr(10).join(items), 4)}
  </div>
</section>"""


def features_html(site: dict, code: str) -> str:
    features = t(site, code)["features"]
    items = "\n".join(f"    <li>{esc(text)}</li>" for text in features["items"])
    return f"""<section class="section" id="features">
  <div class="section__head">
    <h2>{esc(features["heading"])}</h2>
    <p>{esc(features["description"])}</p>
  </div>
  <ul class="feature-list">
{items}
  </ul>
</section>"""


def verify_html(site: dict, code: str, asset_hints: list[str]) -> str:
    verify = t(site, code)["verify"]
    command = "\n".join(
        verify["command"].replace("{asset}", hint) for hint in asset_hints
    )
    return f"""<section class="section" id="verify">
  <div class="section__head">
    <h2>{esc(verify["heading"])}</h2>
    <p>{esc(verify["description"])}</p>
  </div>
  <pre class="code"><code>{esc(command)}</code></pre>
  <p class="note">{esc(verify["note"])}</p>
</section>"""


def footer_html(
    site: dict,
    locale: dict,
    code: str,
    slug: str | None,
    updated: str,
    subdir: str = "",
) -> str:
    footer = t(site, code)["footer"]
    ui = t(site, code)["ui"]
    pages = all_pages(site, code)
    credits = "\n".join(
        f'          <li><span>{esc(credit["label"])}</span>'
        f'<a href="{esc(credit["url"])}" target="_blank" rel="noopener">{esc(credit["name"])}</a></li>'
        for credit in footer["credits"]
    )
    page_links = "\n".join(
        f'          <li><a href="{esc(rel_between(locale, slug, locale, page["slug"], from_subdir=subdir))}">'
        f'{esc(anchor_label(page, page["h1"]))}</a></li>'
        for page in pages
    )
    guides = all_guides(site, code)
    guide_links = "\n".join(
        f'          <li><a href="{esc(rel_between(locale, slug, locale, guide["slug"], from_subdir=subdir, to_subdir=GUIDES_SUBDIR))}">'
        f'{esc(guide.get("navLabel") or guide.get("h1") or guide["slug"])}</a></li>'
        for guide in guides
    )
    stamp = (
        f'<p class="site-footer__stamp">{esc(ui["footerStamp"].format(date=esc(updated)))}</p>'
        if updated
        else ""
    )
    note = f'<p class="footer__note">{esc(footer["note"])}</p>' if footer.get("note") else ""
    guides_col_trim = (
        f"""      <div>
        <h2>{esc(guide_label(site, code))}</h2>
        <ul>
{guide_links}
        </ul>
      </div>
"""
        if guides
        else ""
    )
    return f"""<footer class="site-footer">
  <div class="site-footer__inner">
    <div class="site-footer__about">
      <p class="site-footer__tagline">{esc(footer["tagline"])}</p>
      {stamp}
      {note}
    </div>
    <div class="site-footer__cols">
      <div>
        <h2>{esc(ui["browsers"])}</h2>
        <ul>
{page_links}
        </ul>
      </div>
      <div>
        <h2>{esc(ui["upstreamCredits"])}</h2>
        <ul class="site-footer__credits">
{credits}
        </ul>
      </div>
{guides_col_trim}    </div>
  </div>
</footer>"""


def table_html(table: dict) -> str:
    """section 的可选表格；外层 .table-wrap 供窄屏横向滚动，没行列时整块跳过。"""
    headers = [cell for cell in (table.get("headers") or [])]
    rows = [row for row in (table.get("rows") or []) if row]
    if not headers and not rows:
        return ""
    thead = ""
    if headers:
        cells = "\n".join(f'          <th scope="col">{esc(cell)}</th>' for cell in headers)
        thead = f"""
      <thead>
        <tr>
{cells}
        </tr>
      </thead>"""
    tbody = ""
    if rows:
        body = "\n".join(
            "        <tr>\n"
            + "\n".join(f"          <td>{esc(cell)}</td>" for cell in row)
            + "\n        </tr>"
            for row in rows
        )
        tbody = f"""
      <tbody>
{body}
      </tbody>"""
    return f"""  <div class="table-wrap">
    <table class="prose__table">{thead}{tbody}
    </table>
  </div>"""


def sections_html(page: dict, key: str = "sections") -> str:
    """sections 与首页 seoSections 共用；heading 必填，其余字段缺了就跳过。"""
    blocks = []
    for section in page.get(key) or []:
        parts = [f'  <h2>{esc(section.get("heading") or "")}</h2>']
        for paragraph in section.get("paragraphs") or []:
            parts.append(f"  <p>{esc(paragraph)}</p>")
        if section.get("list"):
            items = "\n".join(f"    <li>{esc(item)}</li>" for item in section["list"])
            parts.append(f'  <ul class="prose__list">\n{items}\n  </ul>')
        if section.get("steps"):
            items = "\n".join(f"    <li>{esc(item)}</li>" for item in section["steps"])
            parts.append(f'  <ol class="prose__steps">\n{items}\n  </ol>')
        if section.get("table"):
            table = table_html(section["table"])
            if table:
                parts.append(table)
        blocks.append("<section class=\"prose\">\n" + "\n".join(parts) + "\n</section>")
    return "\n\n".join(blocks)


def faq_block_html(heading: str, items: list, *, section_id: str) -> str:
    """子页 / 指南页的专属 FAQ；没有条目就不渲染。"""
    blocks = []
    for item in items or []:
        blocks.append(
            f"""<details class="faq__item">
  <summary>{esc(item.get("q") or "")}</summary>
  <div class="faq__answer"><p>{esc(item.get("a") or "")}</p></div>
</details>"""
        )
    if not blocks:
        return ""
    return f"""<section class="section" id="{esc(section_id)}">
  <div class="section__head">
    <h2>{esc(heading)}</h2>
  </div>
  <div class="faq">
{indent(chr(10).join(blocks), 4)}
  </div>
</section>"""


def history_html(site: dict, code: str, releases: dict) -> str:
    """changelog 页的历史版本表，数据来自 releases.json 的 history；缺失就返回空串。"""
    history = releases.get("history") or {}
    if not history:
        return ""
    ui = t(site, code)["ui"]
    build_map = {build["id"]: build for build in all_builds(site, code)}
    groups = []
    for build_id, rows in history.items():
        build = build_map.get(build_id)
        if not build or not rows:
            continue
        ordered = sorted(
            [row for row in rows if isinstance(row, dict)],
            key=lambda row: row.get("publishedAt") or "",
            reverse=True,
        )[:HISTORY_LIMIT]
        body = "\n".join(
            f"""        <tr>
          <td class="dl-table__mono">{esc(row.get("version") or "—")}</td>
          <td class="dl-table__mono">{esc(short_date(row.get("publishedAt")))}</td>
          <td class="dl-table__mono">{esc(human_size(row.get("size")))}</td>
          <td><a href="{esc(row.get("url") or "#")}" target="_blank" rel="noopener">{esc(ui["download7z"])}</a></td>
        </tr>"""
            for row in ordered
        )
        groups.append(
            f"""      <tbody>
        <tr>
          <th scope="rowgroup" colspan="4">{esc(build["title"])}</th>
        </tr>
{body}
      </tbody>"""
        )
    if not groups:
        return ""
    return f"""<section class="prose">
  <h2>{esc(local_text(code, "historyHeading"))}</h2>
  <div class="table-wrap">
    <table class="prose__table">
      <thead>
        <tr>
          <th scope="col">{esc(ui["version"])}</th>
          <th scope="col">{esc(local_text(code, "publishedAt"))}</th>
          <th scope="col">{esc(ui["size"])}</th>
          <th scope="col">{esc(local_text(code, "download"))}</th>
        </tr>
      </thead>
{chr(10).join(groups)}
    </table>
  </div>
</section>"""




def software_application(
    build: dict,
    repo: dict,
    release: dict | None,
    page_url: str,
    currency: str,
    ui: dict,
) -> dict:
    node = {
        "@type": "SoftwareApplication",
        "name": build["title"],
        "applicationCategory": "BrowserApplication",
        "operatingSystem": "Windows 10, Windows 11",
        "processorRequirements": arch_label(ui, build["architecture"]),
        "url": page_url,
        "downloadUrl": release["url"] if release else repo["releasesUrl"],
        "softwareHelp": page_url,
        "isAccessibleForFree": True,
        "offers": {"@type": "Offer", "price": "0", "priceCurrency": currency},
        "author": {"@type": "Person", "name": repo["owner"]},
        "license": "https://opensource.org/licenses/MIT",
    }
    if release:
        node["softwareVersion"] = release["version"]
        node["datePublished"] = short_date(release["publishedAt"])
        node["fileSize"] = f"{release['size']}"
    return node


def home_jsonld(site: dict, locale: dict, code: str, releases: dict) -> dict:
    content = t(site, code)
    site_url = abs_url(site, locale, None)
    currency = "CNY" if code.startswith("zh") else "USD"
    ui = t(site, code)["ui"]
    repo_map = {repo["id"]: repo for repo in all_repos(site, code)}
    items = []
    for position, build in enumerate(all_builds(site, code), start=1):
        repo = repo_map[build["repoId"]]
        release = (releases.get("builds") or {}).get(build["id"])
        page_url = abs_url(site, locale, build["pageSlug"])
        items.append(
            {
                "@type": "ListItem",
                "position": position,
                "item": software_application(build, repo, release, page_url, currency, ui),
            }
        )

    return {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "WebSite",
                "@id": f"{site['meta']['siteUrl']}#website",
                "name": content["siteName"],
                "url": site["meta"]["siteUrl"],
                "inLanguage": locale["htmlLang"],
                "publisher": {"@type": "Person", "name": site["meta"]["author"]},
            },
            {
                "@type": "CollectionPage",
                "@id": f"{site_url}#webpage",
                "url": site_url,
                "name": content["home"]["title"],
                "description": content["home"]["description"],
                "isPartOf": {"@id": f"{site['meta']['siteUrl']}#website"},
                "inLanguage": locale["htmlLang"],
            },
            {"@type": "ItemList", "name": content["jsonld"]["itemListName"], "itemListElement": items},
            {
                "@type": "FAQPage",
                "@id": f"{site_url}#faq",
                "mainEntity": [
                    {
                        "@type": "Question",
                        "name": item["q"],
                        "acceptedAnswer": {"@type": "Answer", "text": item["a"]},
                    }
                    for item in content["faq"]["shared"]
                ],
            },
        ],
    }


def page_jsonld(site: dict, locale: dict, code: str, page: dict, builds: list[dict], releases: dict) -> dict:
    content = t(site, code)
    currency = "CNY" if code.startswith("zh") else "USD"
    site_root = site["meta"]["siteUrl"]
    page_url = abs_url(site, locale, page["slug"])
    repo_map = {repo["id"]: repo for repo in all_repos(site, code)}
    repo = repo_map[page["repoId"]]
    ui = content["ui"]

    apps = [
        software_application(
            build,
            repo,
            (releases.get("builds") or {}).get(build["id"]),
            page_url,
            currency,
            ui,
        )
        for build in builds
    ]

    return {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "WebPage",
                "@id": f"{page_url}#webpage",
                "url": page_url,
                "name": page["title"],
                "description": page["description"],
                "inLanguage": locale["htmlLang"],
                "isPartOf": {"@id": f"{site_root}#website"},
            },
            {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {
                        "@type": "ListItem",
                        "position": 1,
                        "name": content["ui"]["home"],
                        "item": abs_url(site, locale, None),
                    },
                    {"@type": "ListItem", "position": 2, "name": page["h1"], "item": page_url},
                ],
            },
            *apps,
            *([faq_jsonld(page_url, page["faq"])] if page.get("faq") else []),
        ],
    }




def faq_jsonld(page_url: str, items: list) -> dict:
    """子页 / 指南页的 FAQPage 节点，@id 用 {page_url}#faq。"""
    return {
        "@type": "FAQPage",
        "@id": f"{page_url}#faq",
        "mainEntity": [
            {
                "@type": "Question",
                "name": item.get("q") or "",
                "acceptedAnswer": {"@type": "Answer", "text": item.get("a") or ""},
            }
            for item in items or []
            if isinstance(item, dict)
        ],
    }


def guide_jsonld(site: dict, locale: dict, code: str, guide: dict) -> dict:
    content = t(site, code)
    ui = content["ui"]
    site_root = site["meta"]["siteUrl"]
    page_url = abs_url(site, locale, guide["slug"], GUIDES_SUBDIR)
    graph = [
        {
            "@type": "WebPage",
            "@id": f"{page_url}#webpage",
            "url": page_url,
            "name": guide.get("title") or guide.get("h1") or "",
            "description": guide.get("description") or "",
            "inLanguage": locale["htmlLang"],
            "isPartOf": {"@id": f"{site_root}#website"},
        },
        {
            "@type": "BreadcrumbList",
            "itemListElement": [
                {
                    "@type": "ListItem",
                    "position": 1,
                    "name": ui["home"],
                    "item": abs_url(site, locale, None),
                },
                {
                    # 站点没有 /guides/ 索引页，这一级在页面上也是不可点的文本，
                    # 所以不给 item，免得和 position 1 指向同一个 URL。
                    "@type": "ListItem",
                    "position": 2,
                    "name": guide_label(site, code),
                },
                {
                    "@type": "ListItem",
                    "position": 3,
                    "name": guide.get("h1") or "",
                    "item": page_url,
                },
            ],
        },
    ]
    if guide.get("faq"):
        graph.append(faq_jsonld(page_url, guide["faq"]))
    return {"@context": "https://schema.org", "@graph": graph}


def render_guide(site: dict, locale: dict, code: str, guide: dict, releases: dict) -> str:
    """指南页：结构对齐 render_page，但没有下载表与仓库相关内容。"""
    content = t(site, code)
    ui = content["ui"]
    slug = guide["slug"]
    subdir = GUIDES_SUBDIR
    rel = rel_to_root(locale, slug, subdir)
    guide_home = rel_between(locale, slug, locale, None, from_subdir=subdir)

    head = head_html(
        site,
        locale,
        code,
        rel=rel,
        slug=slug,
        title=guide.get("title") or guide.get("h1") or "",
        description=guide.get("description") or "",
        canonical=abs_url(site, locale, slug, subdir),
        jsonld=guide_jsonld(site, locale, code, guide),
        subdir=subdir,
    )

    faq = faq_block_html(
        (content.get("faq") or {}).get("heading") or "",
        guide.get("faq") or [],
        section_id="faq",
    )
    history = history_html(site, code, releases) if slug == CHANGELOG_SLUG else ""
    lede = guide.get("lede") or ""
    lede_html = f'<p class="hero__lede">{esc(lede)}</p>' if lede else ""

    return f"""<!doctype html>
<html lang="{esc(locale["htmlLang"])}">
  <head>
    {head}
  </head>
  <body>
    {indent(nav_html(site, locale, code, slug, subdir), 4).strip()}
    <main id="main">
      <nav class="breadcrumb" aria-label="{esc(ui["breadcrumb"])}">
        <a href="{guide_home}">{esc(ui["home"])}</a>
        <span aria-hidden="true">/</span>
        <span>{esc(guide_label(site, code))}</span>
        <span aria-hidden="true">/</span>
        <span>{esc(guide.get("h1") or "")}</span>
      </nav>

      <section class="hero hero--page">
        <div class="hero__top">
          <div class="hero__copy">
            <h1>{esc(guide.get("h1") or "")}</h1>
            {lede_html}
          </div>
        </div>
      </section>

      {indent(sections_html(guide), 6).strip()}

{slot(history)}{slot(faq)}    </main>
    {indent(footer_html(site, locale, code, slug, releases.get("fetchedAt", ""), subdir), 4).strip()}
    <script src="{rel}app.js?v={SCRIPT_VER}" defer></script>
  </body>
</html>
"""


def head_html(
    site: dict,
    locale: dict,
    code: str,
    *,
    rel: str,
    slug: str | None,
    title: str,
    description: str,
    canonical: str,
    jsonld: dict,
    subdir: str = "",
) -> str:
    og_image = site["meta"]["siteUrl"] + site["meta"]["ogImage"]
    payload = json.dumps(jsonld, ensure_ascii=False, indent=2)
    alternates = hreflang_links(site, locale, slug, subdir)
    site_name = t(site, code)["siteName"]
    return f"""<meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>{esc(title)}</title>
    <meta name="description" content="{esc(description)}" />
    <meta name="author" content="{esc(site["meta"]["author"])}" />
    <meta name="robots" content="index, follow, max-image-preview:large" />
    <meta name="color-scheme" content="light dark" />
    <meta name="theme-color" content="#ffffff" media="(prefers-color-scheme: light)" />
    <meta name="theme-color" content="#0c0d11" media="(prefers-color-scheme: dark)" />
    <link rel="canonical" href="{esc(canonical)}" />
    {alternates}
    <link rel="icon" type="image/svg+xml" href="{rel}assets/favicon.svg?v={FAVICON_VER}" />
    <link rel="manifest" href="{rel}site.webmanifest" />
    <meta property="og:type" content="website" />
    <meta property="og:locale" content="{esc(locale["ogLocale"])}" />
    <meta property="og:site_name" content="{esc(site_name)}" />
    <meta property="og:title" content="{esc(title)}" />
    <meta property="og:description" content="{esc(description)}" />
    <meta property="og:url" content="{esc(canonical)}" />
    <meta property="og:image" content="{esc(og_image)}" />
    <meta property="og:image:width" content="1200" />
    <meta property="og:image:height" content="630" />
    <meta name="twitter:card" content="summary_large_image" />
    <meta name="twitter:title" content="{esc(title)}" />
    <meta name="twitter:description" content="{esc(description)}" />
    <meta name="twitter:image" content="{esc(og_image)}" />
    <link rel="stylesheet" href="{rel}styles.css?v={STYLE_VER}" />
    <script>
      (function () {{
        try {{
          var stored = localStorage.getItem("cp-theme");
          if (stored === "dark" || stored === "light") {{
            document.documentElement.dataset.theme = stored;
          }}
        }} catch (error) {{}}
      }})();
    </script>
    <script type="application/ld+json">
{indent(payload, 6)}
    </script>"""


def render_home(site: dict, locale: dict, code: str, releases: dict) -> str:
    content = t(site, code)
    ui = content["ui"]
    slug = None
    rel = rel_to_root(locale, slug)
    repo_map = {repo["id"]: repo for repo in all_repos(site, code)}
    release_map = releases.get("builds") or {}
    builds = all_builds(site, code)
    pages = all_pages(site, code)

    lede = content["home"]["lede"].format(
        browsers=len(site["repos"]),
        archives=len(site["builds"]),
    )

    families: list[str] = []
    for page in pages:
        if page["family"] not in families:
            families.append(page["family"])
    filters = indent(
        "\n".join(
            f'<button class="filter{" is-active" if index == 0 else ""}" type="button"'
            f' data-filter="{esc("all" if index == 0 else family)}"'
            f' aria-pressed="{"true" if index == 0 else "false"}">{esc(family)}</button>'
            for index, family in enumerate([ui["filterAll"]] + families)
        ),
        10,
    )

    groups = indent(
        "\n".join(
            build_group_html(
                [build for build in builds if build["pageSlug"] == page["slug"]],
                page,
                repo_map[page["repoId"]],
                release_map,
                rel,
                ui,
                guide_href=rel_between(locale, slug, locale, page["slug"]),
            )
            for page in pages
        ),
        10,
    )

    trust = indent(
        "\n".join(
            f"""<article class="trust-card">
  <h3>{esc(item["title"])}</h3>
  <p>{esc(item["body"])}</p>
</article>"""
            for item in content["trust"]["items"]
        ),
        10,
    )

    repos = indent(
        "\n".join(
            f"""<article class="repo-card">
  <div class="repo-card__head">
    <img src="{esc(repo["icon"])}" alt="" width="32" height="32" loading="lazy" />
    <div>
      <h3>{esc(repo["name"])}</h3>
      <p>{esc(repo["owner"])}</p>
    </div>
  </div>
  <div class="repo-card__links">
    <a href="{esc(repo["url"])}" target="_blank" rel="noopener">{esc(ui["repoLink"])}</a>
    <a href="{esc(repo["releasesUrl"])}" target="_blank" rel="noopener">Releases</a>
    <a href="{esc(repo["workflowUrl"])}" target="_blank" rel="noopener">Actions</a>
  </div>
</article>"""
            for repo in all_repos(site, code)
        ),
        10,
    )

    seo_sections = sections_html(
        {"seoSections": (content.get("home") or {}).get("seoSections") or []}, "seoSections"
    )
    head = head_html(
        site,
        locale,
        code,
        rel=rel,
        slug=slug,
        title=content["home"]["title"],
        description=content["home"]["description"],
        canonical=abs_url(site, locale, slug),
        jsonld=home_jsonld(site, locale, code, releases),
    )

    stats = indent(
        "\n".join(
            f"""<div class="stat">
  <span class="stat__value">{esc(stat["value"])}</span>
  <span class="stat__label">{esc(stat["label"])}</span>
  <span class="stat__detail">{esc(stat["detail"])}</span>
</div>"""
            for stat in content["home"]["stats"]
        ),
        8,
    )

    return f"""<!doctype html>
<html lang="{esc(locale["htmlLang"])}">
  <head>
    {head}
  </head>
  <body>
    {indent(nav_html(site, locale, code, slug), 4).strip()}
    <main id="main">
      <section class="hero">
        <div class="hero__top">
          <div class="hero__copy">
            <h1>{esc(content["home"]["h1"])}</h1>
            <p class="hero__lede">{esc(lede)}</p>
            <div class="hero__actions">
              <a class="btn btn--primary btn--lg" href="#downloads">{esc(ui["viewDownloads"])}</a>
              <a class="btn btn--soft btn--lg" href="{esc(site["meta"]["builderRepo"])}" target="_blank" rel="noopener">{esc(ui["builderSource"])}</a>
            </div>
          </div>
          <div class="hero__ascii" data-ascii data-icon="{esc(rel)}assets/chromium.svg" aria-hidden="true"></div>
        </div>
        <div class="hero__wheel" data-wheel>
          <div class="wheel__track" data-wheel-track>
{indent(wheel_html(site, locale, code, rel), 12).strip()}
          </div>
        </div>
        <div class="stats">
{stats}
        </div>
      </section>

      <section class="section" id="downloads">
        <div class="section__head">
          <h2>{esc(content["downloads"]["heading"])}</h2>
          <p>{esc(content["downloads"]["description"])}</p>
        </div>
        <div class="filters" role="group" aria-label="{esc(ui["filterByBrowser"])}">
{filters}
        </div>
        <div class="build-grid" id="buildGrid">
{groups}
        </div>
      </section>

{slot(seo_sections)}      <section class="section" id="why">
        <div class="section__head">
          <h2>{esc(content["trust"]["heading"])}</h2>
          <p>{esc(content["trust"]["description"])}</p>
        </div>
        <div class="trust-grid">
{trust}
        </div>
      </section>

      {indent(features_html(site, code), 6).strip()}

      <section class="section" id="repos">
        <div class="section__head">
          <h2>{esc(content["reposSection"]["heading"])}</h2>
          <p>{esc(content["reposSection"]["description"])}</p>
        </div>
        <div class="repo-grid">
{repos}
        </div>
      </section>

      {indent(faq_html(site, code, open_first=True), 6).strip()}
    </main>
    {indent(footer_html(site, locale, code, slug, releases.get("fetchedAt", "")), 4).strip()}
    <script src="{rel}app.js?v={SCRIPT_VER}" defer></script>
  </body>
</html>
"""


def render_page(site: dict, locale: dict, code: str, page: dict, releases: dict) -> str:
    content = t(site, code)
    ui = content["ui"]
    slug = page["slug"]
    rel = rel_to_root(locale, slug)
    repo_map = {repo["id"]: repo for repo in all_repos(site, code)}
    repo = repo_map[page["repoId"]]
    release_map = releases.get("builds") or {}
    builds = [b for b in all_builds(site, code) if b["pageSlug"] == slug]

    asset_hints = [b["assetHint"].replace("…", ui["assetHintSuffix"]) for b in builds]

    group = indent(
        build_group_html(
            builds,
            page,
            repo,
            release_map,
            rel,
            ui,
            guide_href=None,
        ),
        10,
    )

    head = head_html(
        site,
        locale,
        code,
        rel=rel,
        slug=slug,
        title=page["title"],
        description=page["description"],
        canonical=abs_url(site, locale, slug),
        jsonld=page_jsonld(site, locale, code, page, builds, releases),
    )

    downloads_note = content["pageChrome"]["downloadsNote"].format(repo=repo["name"])
    # 全站 FAQ 已占用 id="faq"，子页专属的那张用 page-faq 区分；
    # 标题也不能复用全站 FAQ 的 heading，否则同页会出现两个同名 h2。
    page_faq = faq_block_html(
        local_text(code, "pageFaqHeading"),
        page.get("faq") or [],
        section_id="page-faq",
    )

    return f"""<!doctype html>
<html lang="{esc(locale["htmlLang"])}">
  <head>
    {head}
  </head>
  <body>
    {indent(nav_html(site, locale, code, slug), 4).strip()}
    <main id="main">
      <nav class="breadcrumb" aria-label="{esc(ui["breadcrumb"])}">
        <a href="{rel_between(locale, slug, locale, None)}">{esc(ui["home"])}</a>
        <span aria-hidden="true">/</span>
        <span>{esc(page["h1"])}</span>
      </nav>

      <section class="hero hero--page">
        <div class="hero__top">
          <div class="hero__copy">
            <h1>{esc(page["h1"])}</h1>
            <p class="hero__lede">{esc(page["lede"])}</p>
            <p class="hero__note">{esc(page["upstreamNote"])}</p>
          </div>
          <div class="hero__ascii" data-ascii data-icon="{esc(rel + repo["icon"])}" aria-hidden="true"></div>
        </div>
      </section>

      <section class="section" id="downloads">
        <div class="section__head">
          <h2>{esc(content["downloads"]["heading"])}</h2>
          <p>{esc(downloads_note)}</p>
        </div>
        <div class="build-grid">
{group}
        </div>
      </section>

      {indent(sections_html(page), 6).strip()}

{slot(page_faq)}{indent(verify_html(site, code, asset_hints), 6)}

      {indent(features_html(site, code), 6).strip()}

      {indent(faq_html(site, code, open_first=False), 6).strip()}
    </main>
    {indent(footer_html(site, locale, code, slug, releases.get("fetchedAt", "")), 4).strip()}
    <script src="{rel}app.js?v={SCRIPT_VER}" defer></script>
  </body>
</html>
"""


def render_sitemap(site: dict, lastmod: dict[str, str]) -> str:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'
        ' xmlns:xhtml="http://www.w3.org/1999/xhtml">',
    ]

    entries: list[tuple[str, float, str | None, str, dict]] = []
    for locale in locales(site):
        base = site["meta"]["siteUrl"]
        entries.append((f"{base}{page_dir(locale, None)}", 1.0, None, "", locale))
        for page in site["pages"]:
            entries.append(
                (
                    f"{base}{page_dir(locale, page['slug'])}",
                    0.9,
                    page["slug"],
                    "",
                    locale,
                )
            )
        for guide in all_guides(site, locale["code"]):
            entries.append(
                (
                    f"{base}{page_dir(locale, guide['slug'], GUIDES_SUBDIR)}",
                    0.8,
                    guide["slug"],
                    GUIDES_SUBDIR,
                    locale,
                )
            )

    for url, priority, slug, subdir, locale in entries:
        lines.append("  <url>")
        lines.append(f"    <loc>{url}</loc>")
        targets = guide_locales(site, slug) if (subdir and slug) else locales(site)
        for other in targets:
            alt = abs_url(site, other, slug, subdir)
            lines.append(
                f'    <xhtml:link rel="alternate" hreflang="{other["htmlLang"]}" href="{alt}" />'
            )
        default = default_locale(site)
        x_default = next((loc for loc in targets if loc["code"] == default["code"]), targets[0])
        lines.append(
            f'    <xhtml:link rel="alternate" hreflang="x-default" href="{abs_url(site, x_default, slug, subdir)}" />'
        )
        stamp = lastmod.get(page_dir(locale, slug, subdir))
        if stamp:
            lines.append(f"    <lastmod>{stamp}</lastmod>")
        lines.append("    <changefreq>daily</changefreq>")
        lines.append(f"    <priority>{priority}</priority>")
        lines.append("  </url>")
    lines.append("</urlset>")
    return "\n".join(lines) + "\n"




def build_pages(site: dict, releases: dict) -> dict[Path, str]:
    outputs: dict[Path, str] = {}
    for locale in locales(site):
        code = locale["code"]
        prefix = locale["path"]
        outputs[DOCS / prefix / "index.html" if prefix else DOCS / "index.html"] = render_home(
            site, locale, code, releases
        )
        for page in all_pages(site, code):
            out = DOCS / prefix / page["slug"] / "index.html" if prefix else DOCS / page["slug"] / "index.html"
            outputs[out] = render_page(site, locale, code, page, releases)
        for guide in all_guides(site, code):
            out = DOCS / prefix / GUIDES_SUBDIR / guide["slug"] / "index.html"
            outputs[out] = render_guide(site, locale, code, guide, releases)
    return outputs


def content_signature(html: str) -> str:
    """判断「内容有没有变」用的签名：把页脚那行里的日期抹掉，文案本身留着。

    页脚的「版本数据更新于 X」跟着上游发版天天变，但那只是数据抓取时间，
    和版权日期同理，不算 Google 说的重大更新。不抹掉的话，上游一发版，
    45 个页面会全被判定为已更新。留着文案是为了改页脚文案时仍然算更新。
    """
    return FOOTER_STAMP_RE.sub(
        lambda m: m.group(1) + STAMP_DATE_RE.sub("", m.group(2)) + m.group(3), html
    )


def load_lastmod() -> dict[str, str]:
    if not LASTMOD_JSON.exists():
        return {}
    try:
        data = load_json(LASTMOD_JSON)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise SystemExit(f"{LASTMOD_JSON.relative_to(DOCS)} 不是合法的 UTF-8 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit(f"{LASTMOD_JSON.relative_to(DOCS)} 必须是一个对象（页面路径 -> 日期）")
    for key, value in data.items():
        if not isinstance(value, str) or not LASTMOD_DATE_RE.fullmatch(value):
            raise SystemExit(
                f"{LASTMOD_JSON.relative_to(DOCS)} 的 {key!r} 不是 YYYY-MM-DD 格式的日期：{value!r}"
            )
        try:
            datetime.date.fromisoformat(value)
        except ValueError:
            raise SystemExit(
                f"{LASTMOD_JSON.relative_to(DOCS)} 的 {key!r} 不是真实存在的日期：{value!r}"
            ) from None
    return data


def page_lastmod(pages: dict[Path, str], previous: dict[str, str]) -> dict[str, str]:
    """每个页面自己的 lastmod：内容变了才记今天，没变就沿用上一次的日期。

    Google 只在 lastmod「持续且可验证地准确」时才采用它。给全部页面写同一个日期
    （比如上游最新发版日）会让指南页这类内容没变的页面谎报更新，信号就废了。
    内容没变又没有任何历史记录的页面不写日期，sitemap 里也就不出 <lastmod>：
    宁可不说，也不要谎报。
    """
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    result: dict[str, str] = {}
    for path, content in pages.items():
        if path.name != "index.html":
            continue
        parent = path.parent.relative_to(DOCS).as_posix()
        key = "" if parent == "." else f"{parent}/"
        unchanged = path.exists() and content_signature(
            path.read_text(encoding="utf-8")
        ) == content_signature(content)
        if unchanged:
            if key in previous:
                result[key] = previous[key]
        else:
            result[key] = today
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="生成 GitHub Pages 静态站点")
    parser.add_argument("--check", action="store_true", help="只校验产物是否与数据源一致，不写文件")
    parser.add_argument("--fetch-releases", action="store_true", help="抓取各仓库最新 Release 并写入 data/releases.json")
    args = parser.parse_args()

    site = load_site()

    if args.fetch_releases:
        print("抓取最新 Release：")
        releases = fetch_releases(site)
        RELEASES_JSON.parent.mkdir(parents=True, exist_ok=True)
        RELEASES_JSON.write_text(
            json.dumps(releases, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(f"已写入 {RELEASES_JSON.relative_to(DOCS)}（{len(releases['builds'])} 个构建目标）")
    else:
        releases = load_json(RELEASES_JSON) if RELEASES_JSON.exists() else {}

    pages = build_pages(site, releases)
    lastmod = page_lastmod(pages, load_lastmod())
    outputs = {DOCS / "sitemap.xml": render_sitemap(site, lastmod), **pages}
    lastmod_text = json.dumps(lastmod, ensure_ascii=False, indent=2) + "\n"

    if args.check:
        stale = []
        for path, content in outputs.items():
            if not path.exists() or path.read_text(encoding="utf-8") != content:
                stale.append(path.relative_to(DOCS).as_posix())
        if not LASTMOD_JSON.exists() or LASTMOD_JSON.read_text(encoding="utf-8") != lastmod_text:
            stale.append(LASTMOD_JSON.relative_to(DOCS).as_posix())
        if stale:
            print("以下文件与 data/site.json 不同步，请运行 python tools/generate.py：", file=sys.stderr)
            for name in stale:
                print(f"  - {name}", file=sys.stderr)
            return 1
        for warning in length_warnings(site):
            print(warning, file=sys.stderr)
        print(f"检查通过，{len(outputs)} 个产物均与数据源一致。")
        return 0

    for path, content in outputs.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        print(f"已生成 {path.relative_to(DOCS).as_posix()}")
    LASTMOD_JSON.write_text(lastmod_text, encoding="utf-8")
    print(f"已生成 {LASTMOD_JSON.relative_to(DOCS).as_posix()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
