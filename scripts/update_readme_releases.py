"""把 README 里「当前项目」表格的发布时间同步成各仓库最新 Release 的日期。

数据源是 docs/data/releases.json —— 站点「更新」列用的同一份，两边不会各说一套。
发布日期是唯一需要手写的列，其余各列都是 shields 徽标，会自动跟。

用法（在仓库根）：python scripts/update_readme_releases.py
"""

from __future__ import annotations

import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
RELEASES = ROOT / "docs" / "data" / "releases.json"
READMES = [ROOT / "README.md", ROOT / "README.en.md"]

# releases.json 的 key 与 README 表格里的链接引用名一致：link-<key>
ROW = re.compile(
    r"^(?P<pre>\|.*?\[link-(?P<key>[a-z0-9]+)\].*?\| )"
    r"(?P<date>\d{4}-\d{2}-\d{2}|待发布|Pending)"
    r"(?P<post> \|.*)$",
    re.MULTILINE,
)


def published_dates() -> dict[str, str]:
    data = json.loads(RELEASES.read_text(encoding="utf-8"))
    dates: dict[str, str] = {}
    for key, entry in (data.get("repos") or {}).items():
        stamp = entry.get("publishedAt")
        if stamp:
            dates[key] = stamp[:10]
    return dates


def main() -> int:
    if not RELEASES.exists():
        print(f"missing {RELEASES}", file=sys.stderr)
        return 1

    dates = published_dates()
    changed_files = 0
    touched_rows = 0

    for path in READMES:
        text = path.read_text(encoding="utf-8")
        hits = 0

        def replace(match: re.Match[str]) -> str:
            nonlocal hits
            key = match.group("key")
            date = dates.get(key)
            if not date or date == match.group("date"):
                return match.group(0)
            hits += 1
            return f"{match.group('pre')}{date}{match.group('post')}"

        updated = ROW.sub(replace, text)
        if hits:
            path.write_text(updated, encoding="utf-8", newline="\n")
            print(f"{path.name}: {hits} row(s) updated")
            changed_files += 1
            touched_rows += hits
        else:
            print(f"{path.name}: up to date")

    if not touched_rows:
        print("nothing to commit")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
