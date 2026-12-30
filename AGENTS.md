# AGENTS.md

ChromiumPortable：Chromium 系浏览器便携构建核心（解包 → Chrome++ 注入 → 打包/验证/发版）。不发布浏览器成品。

## 怎么跑

```powershell
cargo test --workspace                       # 引擎 + GUI 后端测试
cargo clippy --workspace -- -D warnings      # CI 门禁之一
cargo run -p builder-app                     # 图形界面（开发模式）
cargo build -p portable-builder --release    # 引擎 CLI
target\release\portable-builder.exe --workdir . build-package <安装包> --archive
```

产品渠道 CI 入口是 reusable workflow（v2：子仓库从本仓库 Release 下载预编译引擎包），子仓库自身只剩
push / PR / 手动三个触发；每 8 小时一次的上游版本检查在本仓库的 `watch-upstream.yml`，判定需要更新才向子仓库
派发构建。单浏览器按需构建用 `build-browser.yml`。下载站生成不变：`cd docs; python tools/generate.py`。

## 技术栈

Rust（引擎 `crates/portable-builder`：clap / reqwest / pelite，**纯同步、无 async runtime**；
GUI `crates/builder-app`：Tauri 2 + WebView2）、7-Zip/`7zr.exe`（外部工具，发现顺序见
`src/tools.rs`）、GitHub Actions。站点为 `docs/` 静态页（`tools/generate.py` 由
`data/site.json` 渲染，这部分保持 Python）。

## 图形界面

- 2026-10 重写版：**GUI 逻辑全部在 `crates/builder-app`**（`src/main.rs` 命令面 + `ui/` 静态渲染层）；引擎 crate 是纯 CLI，不含任何 GUI 代码
- `ui/` 无构建步骤、无 CDN、无外部字体；文案集中在 `app.js` 的 STR 表（zh/en），HTML 的 `data-i18n` 键与之对应
- 视觉系统 v4（2026-10 柔化版）：浅灰纸 + 白卡片 + 软灰线，圆角 6/10/14 + 胶囊，投影只给卡片与按钮。**灰底（`--sunken`）只用于「容纳物」——输入框、段控轨道、清单、日志；白面 + 投影只用于「承载体」——卡片、按钮**。区块标题在卡片**上方**（`<legend>` 只当分组名，卡片是里面的 `<div class="sect-box">`），15px 全黑。悬停只加深材质，不做整块黑白翻转；纯黑只留给文字与主按钮，**绝不做容器描边**。蓝色（`--select`）只许表示四件事：选中 / 聚焦 / 进行中 / 主按钮（「开始构建」），不做装饰。**说明文案（`.hint` / `.page-desc` / `.tool-desc`）统一为最浅一档灰、不带底、不响应悬停；凡是能点的都带底（`.btn` / `.btn-mini`），只有「标题本身就是开关」时例外（日志标题只带箭头 + hover）**。页眉 48（「就绪」是页眉里的一枚状态胶囊）；**日志是流程里的一行标题**（与「1 · 来源」同级同字号），展开时在全部选项的**下方**把页面顶长（`.body` 是唯一的滚动容器，`scrollbar-gutter: stable`），选项原地不动、不被切也不被盖。垂直空间优先给内容，不给框。全部值都在 `styles.css` 顶部 token，暗色模式只换 token
- 不引入 React/Tailwind 组件库（HeroUI/NextUI 这类要 React 19 + Tailwind v4 + 打包器，CSP 也只允许 `'self'`）：`ui/` 的门槛就是「改完刷新即生效」，任何要求预编译的前端栈都会把这条毁掉
- Rust 侧只有 7 个命令：snapshot / workdir / plan / start / cancel / open / save_log；所有引擎工作 = 子进程调同目录 `portable-builder.exe`，命令序列与手敲 CLI 完全一致（`--workdir` 在前）
- 计划只有一个事实来源：`build_plan()` 同时服务「计划预览」与「实际执行」，预览即真实命令
- 事件泵：子进程 stdout/stderr → mpsc → 80ms 批量 emit `app-event`（节流保留——逐行推会把 IPC 打满）
- 跨步骤事实：引擎把 `KEY=value`（`BUILT_VERSION`、`ASSET_PATH` 等）打到 stdout，GUI 捕获后喂给后续步骤——CI 里这一步由 `GITHUB_ENV` 承担，漏了它 `archive` 会压出没有版本号的包名（`Chrome++_stable__日期.7z`），`verify` 跟着匹配不上
- 引擎的目录表探测（§6.5）猜不到开发态布局（exe 在 `target\debug`、catalog 在仓库根），所以 GUI 每一步都显式带 `--builder-dir <仓库根>`
- 窗口无边框（`decorations: false`）：标题栏自绘，拖动靠 `data-drag`，最小化/最大化/关闭走 `core:window:allow-*`；关窗请求仍由 Rust 侧拦截确认
- Tauri 2 capabilities 在 `crates/builder-app/capabilities/main.json`；对话框/剪贴板/事件/窗口权限都在这里声明
- 验证 GUI 真能开：看**主窗口标题**（含 ChromiumPortable），别看进程还在不在

## 目录与约定

- `crates/portable-builder/` — 构建引擎（CLI 面沿袭旧 `python -m portable_builder`，`*-targets` 的目标列表是位置参数）；`layout: auto` 静态识别主程序，绝不运行安装包/浏览器。提供器六种：`direct` / `google_omaha` / `microsoft_edge` / `github_release` / `page_regex` / `script`——八条产品线全部走内置通道（Vivaldi、Opera、360 用 `page_regex` 抓页面取版本），`script` 仅留给 catalog 非官方 target；`repack_layout: version_root` 负责平铺 zip 的重排（Helium）
- `crates/builder-app/` — Tauri 2 图形构建器；`ui/` 静态资产 + `src/main.rs` 命令面 + `capabilities/`
- `scripts/` — `update_chrome_plus.py`（维护者 CI 专用）、`dispatch_child_builds.py`、
  `stage-dist.ps1`（发行包暂存清单，build.ps1 与 release-engine.yml 共用）、
  `update_readme_releases.py`（用 `docs/data/releases.json` 回填 README 的发布日期，docs-site.yml 每天跑）、
  `update_download_counts.py`（累计下载量 = 现存附件 + 被替换附件的快照，产出 shields 端点 JSON）
- `catalog/browser_catalog.json` — 在线 target；非产品必须 `Unofficial` + Disclaimer
- `installers/` — 用户投放安装包（已 ignore）；`bin/` — 回归样本（已 ignore，勿提交）
- `docs/` — GitHub Pages 下载站；HTML 是生成产物，改 `data/site.json` 后重跑生成器
- README 仅中英双语；下载站 `docs/` 三语（zh-CN / en / ja），中文只有简体
- 徽标用 shields `flat-square`，表内数字只出现在徽标里；发布日期与 `docs/data/releases.json` 对齐
- 删除旧附件前必须先写 `download-history.json`（`release.rs` 的 `snapshot_target_download_counts` →
  `download_history::persist`，写失败必须中止，不能先删）；刷新时对仍在仓库里的附件 id 只算实时值，
  否则会重复加。总下载量徽标是 shields endpoint，数据在 `docs/data/downloads/<repo id>.json`
- 独立更新器**在构建期物理删除**（`tools::SELF_UPDATER_FILE_NAMES` / `SELF_UPDATER_DIR_NAMES`，
  `strip_self_updaters`）：它们是独立进程，不读 `chrome++.ini`，参数屏蔽管不住，跑起来就会替换注入目标或
  重建程序目录，所以不能像 `forbidden_file_names` 那样只断言（名单重叠时，构建期那条断言已失效，只剩验包期）。
  目录是整棵删的、里面的 DLL 会连坐，所以目录清单只收产品专属名，不收 `updates` / `updater` 这类泛名——漏删会
  让断言红，误删没人发现。文件名清单里刻意没有 DLL：内置更新库被主程序静态导入（Helium 的 `WinSparkle.dll`），
  删了启动崩溃，那类只能继续用 `chrome++.override.ini` 屏蔽
- chrome++ 每日自动更新带 canary 测试构建门禁（`update-chrome-plus.yml`）：先用候选 `setdll/` 跑 Chrome x64 与 Edge x64 的真实构建、打包、冒烟验证，以及 Chrome ARM64 的静态/导入断言；运行组件（含 `chrome++.ini`）变动须全过才提交并强推 `v2`，canary 失败只开 Issue 不动生产；仅文档类文件变动直接提交不重切 `v2`
- 删更新器不改变浏览器版本号，`watch-upstream.yml` 不会因此派发构建：这类引擎级加固要落地到已发布的包，
  得手动触发一次全量重建

## 当前状态与下一步

Rust + Tauri 2 迁移完成（M0–M6，见 `docs/MIGRATION_RUST_TAURI.md`）：引擎 17 子命令、GUI 后端、
CI（engine-ci.yml / release-engine.yml）与 v2 引擎包下载全部就位。产品面八个仓库
（Chrome / Edge / Helium / Brave / Vivaldi / Thorium / Opera / 360 极速浏览器 X），子仓库已切 `@v2`
（v2 为滚动 tag：重切到 main 即触发引擎包重发）并全部使用内置提供器，
子仓库的 Python 脚本已退役。语言策略：README 双语、下载站三语。新浏览器优先 `layout: auto`
+ `page_regex`；涉及注入/验证的改动需用八个渠道的实际配置回归。
