#!/usr/bin/env python3
"""站点部署在 GitHub Pages（Deploy from a branch，目录 /docs），没有服务端构建步骤，
因此生成结果必须提交进仓库。
"""

from __future__ import annotations

import argparse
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
RELEASES_JSON = DATA / "releases.json"

GITHUB_API = "https://api.github.com/repos/{owner}/{repo}/releases/latest"


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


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


def page_dir(locale: dict, slug: str | None) -> str:
    prefix = locale["path"]
    return f"{prefix}{slug}/" if slug else prefix


def depth_of(locale: dict, slug: str | None) -> int:
    parts = [p for p in page_dir(locale, slug).split("/") if p]
    return len(parts)


def rel_to_root(locale: dict, slug: str | None) -> str:
    d = depth_of(locale, slug)
    return "../" * d if d else ""


def rel_between(from_locale: dict, from_slug: str | None, to_locale: dict, to_slug: str | None) -> str:
    from_parts = [p for p in page_dir(from_locale, from_slug).split("/") if p]
    to_parts = [p for p in page_dir(to_locale, to_slug).split("/") if p]
    if from_parts == to_parts:
        return "./"
    up = "../" * len(from_parts)
    down = "/".join(to_parts)
    if down:
        return f"{up}{down}/"
    return up if up else "./"


def abs_url(site: dict, locale: dict, slug: str | None = None) -> str:
    return f"{site['meta']['siteUrl']}{page_dir(locale, slug)}"


def hreflang_links(site: dict, locale: dict, slug: str | None) -> str:
    lines = []
    for other in locales(site):
        lines.append(
            f'<link rel="alternate" hreflang="{esc(other["htmlLang"])}"'
            f' href="{esc(abs_url(site, other, slug))}" />'
        )
    default = default_locale(site)
    lines.append(
        f'<link rel="alternate" hreflang="x-default"'
        f' href="{esc(abs_url(site, default, slug))}" />'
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




def fetch_releases(site: dict) -> dict:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "ChromiumPortable-docs-generator",
    }
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"

    repos: dict[str, dict] = {}
    latest_stamp = ""

    for repo in site["repos"]:
        url = GITHUB_API.format(owner=repo["owner"], repo=repo["name"])
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                payload = json.load(response)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            print(f"  ! {repo['name']}: 抓取失败（{exc}），保留旧数据", file=sys.stderr)
            continue

        published = payload.get("published_at") or ""
        latest_stamp = max(latest_stamp, published)
        repos[repo["id"]] = {
            "tag": payload.get("tag_name") or "",
            "publishedAt": published,
            "htmlUrl": payload.get("html_url") or repo["releasesUrl"],
            "assets": [
                {
                    "name": asset.get("name", ""),
                    "size": asset.get("size", 0),
                    "url": asset.get("browser_download_url", ""),
                    "digest": asset.get("digest") or "",
                }
                for asset in payload.get("assets", [])
            ],
        }
        print(f"  · {repo['name']}: {payload.get('tag_name')} ({len(repos[repo['id']]['assets'])} assets)")

    previous = load_json(RELEASES_JSON) if RELEASES_JSON.exists() else {}
    for repo_id, old in (previous.get("repos") or {}).items():
        repos.setdefault(repo_id, old)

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

    if not latest_stamp:
        latest_stamp = previous.get("fetchedAt") or ""

    return {
        "fetchedAt": short_date(latest_stamp) or previous.get("fetchedAt", ""),
        "repos": repos,
        "builds": builds,
    }




def nav_html(site: dict, locale: dict, code: str, slug: str | None) -> str:
    ui = t(site, code)["ui"]
    rel = rel_to_root(locale, slug)
    repo_icons = {repo["id"]: repo.get("icon") for repo in site["repos"]}
    items = []
    for index, page in enumerate(all_pages(site, code)):
        current = ' aria-current="page"' if slug == page["slug"] else ""
        href = rel_between(locale, slug, locale, page["slug"])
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
    home_href = rel_between(locale, slug, locale, None)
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
      {indent(lang_items_html(site, locale, slug), 8).strip()}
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
            f'<span class="wheel__label">{esc(page["navLabel"])}</span></a>'
        )
    return "\n".join(items)


def lang_items_html(site: dict, locale: dict, slug: str | None) -> str:
    items = []
    for index, other in enumerate(locales(site)):
        href = rel_between(locale, slug, other, slug)
        current = ' aria-current="true"' if other["code"] == locale["code"] else ""
        flag = other.get("flag")
        mark = (
            f'<img class="menu__icon menu__icon--flag" src="{esc(rel_to_root(locale, slug) + flag)}" alt=""'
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
        action = f'<a class="btn btn--soft btn--sm" href="{esc(guide_href)}">{esc(ui["usageGuide"])}</a>'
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


def footer_html(site: dict, locale: dict, code: str, slug: str | None, updated: str) -> str:
    footer = t(site, code)["footer"]
    ui = t(site, code)["ui"]
    pages = all_pages(site, code)
    credits = "\n".join(
        f'          <li><span>{esc(credit["label"])}</span>'
        f'<a href="{esc(credit["url"])}" target="_blank" rel="noopener">{esc(credit["name"])}</a></li>'
        for credit in footer["credits"]
    )
    page_links = "\n".join(
        f'          <li><a href="{rel_between(locale, slug, locale, page["slug"])}">{esc(page["h1"])}</a></li>'
        for page in pages
    )
    stamp = (
        f'<p class="site-footer__stamp">{esc(ui["footerStamp"].format(date=esc(updated)))}</p>'
        if updated
        else ""
    )
    note = f'<p class="footer__note">{esc(footer["note"])}</p>' if footer.get("note") else ""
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
    </div>
  </div>
</footer>"""


def sections_html(page: dict) -> str:
    blocks = []
    for section in page["sections"]:
        parts = [f'  <h2>{esc(section["heading"])}</h2>']
        for paragraph in section.get("paragraphs", []):
            parts.append(f"  <p>{esc(paragraph)}</p>")
        if section.get("list"):
            items = "\n".join(f"    <li>{esc(item)}</li>" for item in section["list"])
            parts.append(f'  <ul class="prose__list">\n{items}\n  </ul>')
        if section.get("steps"):
            items = "\n".join(f"    <li>{esc(item)}</li>" for item in section["steps"])
            parts.append(f'  <ol class="prose__steps">\n{items}\n  </ol>')
        blocks.append("<section class=\"prose\">\n" + "\n".join(parts) + "\n</section>")
    return "\n\n".join(blocks)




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
        ],
    }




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
) -> str:
    og_image = site["meta"]["siteUrl"] + site["meta"]["ogImage"]
    payload = json.dumps(jsonld, ensure_ascii=False, indent=2)
    alternates = hreflang_links(site, locale, slug)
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

      <section class="section" id="why">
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

      {indent(verify_html(site, code, asset_hints), 6).strip()}

      {indent(features_html(site, code), 6).strip()}

      {indent(faq_html(site, code, open_first=False), 6).strip()}
    </main>
    {indent(footer_html(site, locale, code, slug, releases.get("fetchedAt", "")), 4).strip()}
    <script src="{rel}app.js?v={SCRIPT_VER}" defer></script>
  </body>
</html>
"""


def render_sitemap(site: dict, releases: dict) -> str:
    lastmod = releases.get("fetchedAt") or ""
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'
        ' xmlns:xhtml="http://www.w3.org/1999/xhtml">',
    ]

    entries: list[tuple[str, float, str | None]] = []
    for locale in locales(site):
        prefix = locale["path"]
        entries.append((f"{site['meta']['siteUrl']}{prefix}", 1.0, None))
        for page in site["pages"]:
            entries.append(
                (f"{site['meta']['siteUrl']}{prefix}{page['slug']}/", 0.9, page["slug"])
            )

    for url, priority, slug in entries:
        lines.append("  <url>")
        lines.append(f"    <loc>{url}</loc>")
        for other in locales(site):
            alt = abs_url(site, other, slug)
            lines.append(
                f'    <xhtml:link rel="alternate" hreflang="{other["htmlLang"]}" href="{alt}" />'
            )
        default = default_locale(site)
        lines.append(
            f'    <xhtml:link rel="alternate" hreflang="x-default" href="{abs_url(site, default, slug)}" />'
        )
        if lastmod:
            lines.append(f"    <lastmod>{lastmod}</lastmod>")
        lines.append("    <changefreq>daily</changefreq>")
        lines.append(f"    <priority>{priority}</priority>")
        lines.append("  </url>")
    lines.append("</urlset>")
    return "\n".join(lines) + "\n"




def build_outputs(site: dict, releases: dict) -> dict[Path, str]:
    outputs: dict[Path, str] = {
        DOCS / "sitemap.xml": render_sitemap(site, releases),
    }
    for locale in locales(site):
        code = locale["code"]
        prefix = locale["path"]
        outputs[DOCS / prefix / "index.html" if prefix else DOCS / "index.html"] = render_home(
            site, locale, code, releases
        )
        for page in all_pages(site, code):
            out = DOCS / prefix / page["slug"] / "index.html" if prefix else DOCS / page["slug"] / "index.html"
            outputs[out] = render_page(site, locale, code, page, releases)
    return outputs


def main() -> int:
    parser = argparse.ArgumentParser(description="生成 GitHub Pages 静态站点")
    parser.add_argument("--check", action="store_true", help="只校验产物是否与数据源一致，不写文件")
    parser.add_argument("--fetch-releases", action="store_true", help="抓取各仓库最新 Release 并写入 data/releases.json")
    args = parser.parse_args()

    site = load_json(SITE_JSON)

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

    outputs = build_outputs(site, releases)

    if args.check:
        stale = []
        for path, content in outputs.items():
            if not path.exists() or path.read_text(encoding="utf-8") != content:
                stale.append(path.relative_to(DOCS).as_posix())
        if stale:
            print("以下文件与 data/site.json 不同步，请运行 python tools/generate.py：", file=sys.stderr)
            for name in stale:
                print(f"  - {name}", file=sys.stderr)
            return 1
        print(f"检查通过，{len(outputs)} 个产物均与数据源一致。")
        return 0

    for path, content in outputs.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        print(f"已生成 {path.relative_to(DOCS).as_posix()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
