# 便携版下载站（GitHub Pages）

`https://piracola.github.io/ChromiumPortable/` 的源文件。静态站点，不依赖服务器或前端构建工具链。

## 部署

1. 把 `ChromiumPortable/docs/` 提交到仓库默认分支。
2. 仓库设置 → `Pages` → Source 选 `Deploy from a branch`。
3. Branch 选默认分支，目录选 `/docs`，保存后等待 GitHub 生成站点。

## 结构

```
docs/
├── data/site.json        # 技术字段：站点元信息、仓库、构建目标、页面清单
├── data/i18n/*.json      # 文案，按语言拆开（zh-CN / en / ja），三语可各自独立修改
├── data/releases.json    # 由脚本抓取的各仓库最新 Release（版本 / 体积 / 日期 / SHA256）
├── data/downloads/*.json # shields 端点徽标用的累计下载量（脚本刷新）
├── data/lastmod.json     # 每个页面自己的 lastmod，由生成器按产物实际变化维护，不要手改
├── tools/generate.py     # 渲染器：产出下面所有 HTML 与 sitemap.xml
├── tools/make_og.py      # 生成 assets/og.png 社交预览图（本地手动跑）
├── index.html            # ← 生成产物（中文首页），不要手改
├── chrome|edge|…         # ← 生成产物（各浏览器的中文落地页，共八个）
├── en/                   # ← 生成产物（英文整站）
├── sitemap.xml           # ← 生成产物（含 hreflang 交替）
├── styles.css            # 手写
└── app.js                # 手写，菜单、筛选、图标轮播与 ASCII 动效
```

中文在站点根路径，英文在 `/en/`，日语在 `/ja/`。语言切换按钮在页头，切换时保持当前页面。
`hreflang` 在页面 head 与 sitemap 中都有声明。新增语言：在 `meta.locales` 加一项，
再新建 `data/i18n/<code>.json`，写一份与现有语言同构的文案块，然后跑生成器即可。

**`index.html`、八个落地页和 `guides/` 下的指南页都是生成产物。**改文案请改
`data/i18n/<code>.json`，改仓库或构建目标请改 `data/site.json`，然后重新生成：

```powershell
cd docs
python tools/generate.py            # 重新生成全部页面
python tools/generate.py --check    # 只校验产物是否与数据源同步（CI 用）
```

`--check` 由 `.github/workflows/docs-site.yml` 在每次改动 `docs/` 时执行，手改产物会导致 CI 失败。

`data/lastmod.json` 记的是每个页面自己「上次重大更新」的日期，sitemap 的 `<lastmod>` 从它取值。
生成器的做法是拿渲染结果和磁盘上已提交的 HTML 比对：内容变了就记今天，没变就沿用旧日期。
比对前会先抹掉页脚的「版本数据更新于 X」——那行跟着上游发版天天变，但和版权日期同理，不算重大更新；
不抹掉的话上游一发版，45 个页面会全被判定为已更新。
别把 lastmod 改回全局一个日期（比如上游最新发版日）——Google 只在 lastmod「持续且可验证地准确」时才采用它，
指南页这类内容没变的页面一旦跟着上游发版天天跳，这个信号就废了。
内容没变又没有任何历史记录的页面不写日期，sitemap 里也就不出 `<lastmod>`。
页面内容全部预渲染成静态 HTML，`app.js` 只负责交互，禁用 JavaScript 时页面依然完整可读。

## 版本号从哪来

页面上的版本、体积、更新日期和下载直链来自 `data/releases.json`，由生成器按各构建目标的
`assetPattern` 从 GitHub Releases API 匹配得到：

```powershell
$env:GITHUB_TOKEN="<token>"          # 可选，避开未认证的 60 次/小时限额
python tools/generate.py --fetch-releases
```

同一个工作流每天定时跑一次并自动提交，所以页面版本号会自己跟上。抓取失败时保留上一次的结果，
不会把页面清空。

## 累计下载量

GitHub 的 `download_count` 只挂在现存附件上：原地更新删掉旧附件，那部分下载数就没了。
引擎在删除前把即将消失的附件快照写进子仓库根目录的 `download-history.json`（以附件 id 为键），
`scripts/update_download_counts.py` 再把「现存附件的实时计数 + 已被删除附件的快照」写成
`data/downloads/<repo id>.json`，供 README 的 shields 端点徽标读取。仍存活的附件 id 只用实时计数，
不会拿旧快照重复加；某个仓库抓取失败时保留它上一次的 JSON。这个机制从部署那次删除起才开始记账，
之前已经丢掉的下载数 GitHub 已经不提供，补不回来。

## 新增一个浏览器

1. 在 `data/site.json` 的 `repos`、`builds`、`pages` 三处各加一项（`assetPattern` 必须含
   `(?P<version>...)` 分组，且不能和已有目标交叉命中）。
2. 把图标放进 `assets/`（SVG 或 PNG，方形，至少 32×32；用厂商官方 Logo，来源记到下面的图标来源）。
3. 首页按 `pages` 分组渲染，每组的行数自适应；新增构建目标只要挂到已有 `pageSlug` 上，不挤也不换版式。
4. 三份 `data/i18n/<code>.json` 都要补齐同一批键，少一个键生成器直接抛 `KeyError`。
5. `python tools/generate.py --fetch-releases` 重新生成，落地页、结构化数据、导航和 sitemap 会自动跟上。

## 一次性的收录工作（需要人工操作）

站点是 `github.io` 项目页，没有外链就不会被抓取。以下几步只做一次：

- [ ] 八个仓库的 About → Website 字段填站点地址（Chrome-Portable / Edge_Portable / Helium_Portable /
      Brave_Portable / Vivaldi_Portable / Thorium_Portable / Opera_Portable / CSE360_Portable / ChromiumPortable）
- [x] 站长验证文件已放入 `docs/`（Pages 部署后即可在控制台点验证）：
  - Google：`google6cf1285c9ac9b8d4.html`
  - Bing：`BingSiteAuth.xml`
- [ ] [Google Search Console](https://search.google.com/search-console) 验证通过后，提交 `sitemap.xml`
- [ ] [Bing 站长工具](https://www.bing.com/webmasters) 验证通过后提交 sitemap（DuckDuckGo 与多个 AI 搜索取用 Bing 索引）

关于百度：`github.io` 长期不被百度有效收录，中文流量基本进不来。要覆盖百度只能绑定自定义域名，
当前没有这个计划，故不做百度站长验证。

## 图标来源

- `assets/chromium.svg`: Wikimedia Commons, `Chromium_Logo.svg`（The Chromium Authors，BSD / CC BY 2.5），
  站点头部的品牌标志
- `assets/chrome.svg`: Wikimedia Commons, Google Chrome icon (February 2022)
- `assets/edge.svg`: Wikimedia Commons, Microsoft Edge logo (2019)
- `assets/helium.svg`: `imputnet/helium` 上游仓库的 `product_logo.svg`
- `assets/brave.svg` / `vivaldi.svg` / `opera.svg`: `alrra/browser-logos`（MIT）整理的官方 Logo
- `assets/thorium.svg`: `Alex313031/thorium` 上游仓库的 `logos/NEW/product_logo.svg`
- `assets/cse360.png`: 从 360 极速浏览器 X 主程序 `360chromex.exe` 提取的内嵌图标（32×32）
- `assets/flags/*.svg`: `lipis/flag-icons`（MIT）的 4×3 国旗，语言下拉用
