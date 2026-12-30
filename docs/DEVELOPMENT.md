# 开发与接入文档

本文面向 ChromiumPortable 的维护者和希望接入新浏览器的开发者。普通用户请阅读仓库根目录的 [README](../README.md) 或访问 [下载页面](https://piracola.github.io/ChromiumPortable/)。

## 项目职责

ChromiumPortable 统一处理上游版本检查、安装包下载、解压、Chrome++ 配置合并、DLL 注入、打包、成品验证和 GitHub Release 更新。

### 产品面 / 产物面政策（必读）

- **产品面**（README「当前项目」、下载站产品页、品牌化措辞）覆盖 **Chrome、Edge、Helium、Brave、Vivaldi、Thorium、Opera、360 极速浏览器 X** 八个发布仓库。
- **产物面**（GitHub Actions → Release 资产）可以覆盖一切能构建的 Chromium 系浏览器：能取到最新安装包、auto 解析成功，就可以出包并挂 Release。
- 只存在于 `catalog/browser_catalog.json` 的浏览器不属于产品面，其 Release **必须**使用 `Unofficial` 标题前缀与免责声明正文，**不得**在下载站做成产品卡片或使用商标 logo。
- 根因是降低「产品化 / 商标观感」风险，而不是宣称再分发已被上游许可允许。再分发判断见 [NOTICE](../NOTICE)。

浏览器成品由独立子仓库维护。每个子仓库主要保存 `browser.json`、Chrome++ 覆盖配置和启动脚本，并通过 reusable workflow 调用本仓库。

当前生产项目：

- [Chrome-Portable](https://github.com/Piracola/Chrome-Portable)
- [Edge_Portable](https://github.com/Piracola/Edge_Portable)
- [Helium_Portable](https://github.com/Piracola/Helium_Portable)

## 接入子仓库

子仓库只声明触发条件和目标列表，流水线本体复用本仓库的 workflow：

```yaml
jobs:
  build:
    permissions:
      contents: write
    uses: Piracola/ChromiumPortable/.github/workflows/portable-browser.yml@main
    with:
      builder-repository: Piracola/ChromiumPortable
      builder-ref: v2
      config: browser.json
      targets: chrome_stable,chrome_beta,chrome_stable_arm64,chrome_beta_arm64
      artifact-name: Chrome-Portable-Builds
```

建议固定使用正式 tag，确认兼容后再升级 core 版本，避免主分支上的改动直接影响生产构建（`uses:` 指向 workflow 文件，`builder-ref` 指向引擎包，两者可以分开升级）。

workflow 的版本检查运行在 Linux，只有需要重新构建时才启动 Windows runner。Windows job 会依次执行构建、打包、成品验证和 Release 更新。

`targets` 是逗号分隔的列表：多架构（x64 + ARM64）、多渠道（Stable + Beta）都放进同一份配置、走同一条 Ring Release，架构靠 `archive_name`（`…_arm64_…`）区分，每个 target 的 `env_prefix` 决定它自己的 `*_UPDATE` 开关。加一个架构或渠道就是改这一行列表，不用动流水线。要跑子仓库自己的额外检查（例如 Chrome 的 `node scripts/test-config.cjs`），用 `pre-check-command`，它在 check job 里 checkout 之后执行。

## browser.json

配置支持 JSON、TOML 和 YAML。常用字段可参考 [examples](../examples/)：

字段是**严格校验**的：每个 target 会按引擎的 schema 反序列化一次，写错的键（`archtecture`、`output_dirs`）会直接报错并指出 target 名，而不是悄悄退回 x64 / `Browser` 默认值。新增字段要同时加进 `crates/portable-builder/src/config.rs` 的 `Target`。

- `name`、`display_name`、`output_dir`：项目及产物名称。`output_dir` 可以是相对路径：Edge 设为 `Microsoft\Edge\Application`，因为 Edge 按主程序路径识别渠道，只有官方形态才会被认作 Stable。
- `architecture`：目标架构，`x64`（默认）或 `arm64`，决定注入哪个 Chrome++ DLL。两种架构的组件都由引擎包提供（`lz32-x64.dll` / `lz32-arm64.dll`，上游 1.21.0 起注入名是 `lz32.dll`），不需要子仓库自己下载。`arm64` 包在 x64 runner 上构建并静态校验：`verify` 会断言主程序与 `lz32.dll` 的 PE 机器类型，并在这个主机跑不动该架构时自动跳过启动测试（真正的启动测试只有 ARM64 真机能做）。
- `provider`：上游版本和安装包来源。
- `version_root`、`inner_archive`、`layout`：安装包解压结构。
- `exe_name`：相对于版本目录的浏览器主程序路径，也可以包含 `..`。
- `ini_location`、`version_dll_location`：Chrome++ 配置和 DLL 的放置位置。上游 setdll 1.21+ 会把带路径的 `/d:` 解析成绝对路径，构建时 `lz32.dll` 最终会放到主程序同目录并用纯文件名注入。
- `inject_target`：要被 setdll 改写导入表的模块，省略时是主程序本身。Edge 设成 `msedge_elf.dll`，这样 `msedge.exe` 的数字签名保持有效（主程序文件一个字节都不动），`verify` 也改为断言这个模块的导入表。
- `archive_name`：最终压缩包名称。
- `release`：Release 标题、正文、版本提取和资产匹配规则。

已有 Chrome、Edge、Helium 等 target 继续使用显式结构，行为不会改变。新浏览器可把 `layout` 设为 `auto`，省略 `version_root`、`inner_archive` 和 `exe_name`。自动模式会递归检查解包内容，结合文件位置、版本信息、架构、Chromium 核心文件和导入项选择主程序；遇到多个接近的候选会直接失败，不会猜测。

自动模式支持主程序位于版本目录外层、位于版本目录内、或所有文件平铺在同一层的情况。它会排除安装器、更新器、崩溃报告、辅助程序、驱动和代理程序，也不会按 EXE 文件大小选择。`direct` provider 的 `path` 可以指向本地安装包，也可以指向已解压的目录。

最小配置示例：

```json
{
  "targets": {
    "browser_stable": {
      "name": "Browser",
      "output_dir": "Browser",
      "architecture": "x64",
      "layout": "auto",
      "provider": {
        "type": "script",
        "command": "python scripts/get_browser_package.py"
      }
    }
  }
}
```

## Provider

核心内置六种 provider：

| 类型 | 取包方式 | 用于 |
| --- | --- | --- |
| `google_omaha` | Google Omaha 更新 API | Chrome（Stable / Beta，x64 / ARM64） |
| `microsoft_edge` | 微软 CDP 接口，`app_id` 决定渠道 | Edge（Stable / Beta / Dev） |
| `github_release` | 上游仓库 Release 资产，按 `asset_pattern` 选包并读资产 digest | Helium、Brave、Thorium |
| `page_regex` | 抓一个页面（HTML、目录列表或 GitHub API 列表），正则出全部版本号取最大的那个，再按模板拼下载地址 | Vivaldi、Opera、360 极速浏览器 X |
| `direct` | 固定 `url`，或本地 `path` / 已解压目录 | 手动投放安装包 |
| `script` | 子仓库脚本返回 JSON | 需要自定义逻辑的临时 target |

上游（如 Thorium）发布 GitHub Release 后，各架构压缩包可能晚几小时到几天分批上传。在该目标已有已发布旧版本可保留、且上游 Release 内已有其他资产（排除整页配置异常）时，若 `github_release` 匹配不到该目标的资产，检查会打印警告并暂时跳过这一个目标（`<PREFIX>_UPDATE=false`、版本保持当前已发布版本、构建与验证阶段也会跳过该目标，并通过 `SKIPPED_TARGETS` 写入 Summary 与 Actions 警告注解），不再连坐同仓库其他已就绪目标，下一班检查会自动补上晚到的架构。目标从未发布过、Release 内没有任何资产或遇到配置/网络权限错误时仍立即报错，不静默降级。

`page_regex` 最少三个键：`url`、`version_regex`（一个捕获组）、`package_url_template`。可选的 `sha256_url_template` 会再抓一次页面取 64 位十六进制摘要：

```json
{
  "type": "page_regex",
  "url": "https://ftp.opera.com/pub/opera/desktop/",
  "version_regex": "(\\d+\\.\\d+\\.\\d+\\.\\d+)/",
  "package_url_template": "https://ftp.opera.com/pub/opera/desktop/{version}/win/Opera_{version}_Setup_x64.exe",
  "sha256_url_template": "https://ftp.opera.com/pub/opera/desktop/{version}/win/Opera_{version}_Setup_x64.exe.sha256sum"
}
```

版本按点分段转数字比较，不按字典序：`141.0.6089.33` 大于 `99.0.4788.9`；页面里同时挂着旧版（Vivaldi 还留着 Windows 7 的 5.6）时取最大值正好是对的。没写 `sha256_url_template` 就不核对上游哈希，发布时只给本仓库产物的 SHA256——Vivaldi 与 360 属于这种情况。

`script` provider 的脚本向标准输出返回 JSON：

```json
{
  "version": "123.0.0.0",
  "url": "https://example.com/browser.exe",
  "file_name": "browser.exe",
  "sha256": "...",
  "size": 123456789,
  "verify_ssl": true
}
```

脚本也可以自行下载文件，然后返回 `installer_path` 或 `path`。建议始终提供 SHA256 和文件大小，构建器会在使用前校验。`layout: "auto"` 时，`path` 也可以是已经解压的目录。

## 单浏览器 GitHub Actions

本仓库自带 [`.github/workflows/build-browser.yml`](../.github/workflows/build-browser.yml)：

- `workflow_dispatch` 选择 `catalog/browser_catalog.json` 中的一个 target；
- 自动从上游取最新安装包（或用 `package_url` / `package_path` 覆盖）；
- `layout: auto` 解包、定位主程序、注入 Chrome++；
- 可选发布到本仓库 GitHub Release（默认开）；`verify_smoke` 默认关，只做静态 PE 校验。

```text
Actions → Build single browser → Run workflow
  browser = brave_stable
  publish_release = true
```

fork 用户无需额外 secret 即可对公开上游使用；请自行评估再分发责任（见 NOTICE）。

### 在线 target（catalog）

catalog 里的 target 都自己解析上游，不需要提前准备安装包，`check` 直接问上游最新版本：

| target | 浏览器 | provider |
| --- | --- | --- |
| `chrome_stable` / `chrome_beta`（含 arm64） | Chrome | `google_omaha` |
| `edge_stable` / `edge_beta` / `edge_dev` | Edge | `microsoft_edge`（按 `app_id` 分渠道） |
| `helium_stable` | Helium | `github_release`（`imputnet/helium-windows`） |
| `brave_stable` | Brave | `github_release`（`brave/brave-browser`） |
| `thorium_stable` | Thorium | `github_release`（`gz83/thorium`） |
| `vivaldi_stable` | Vivaldi | `page_regex`（`vivaldi.com/download`） |
| `opera_stable` | Opera | `page_regex`（`ftp.opera.com`，注入目标是 `opera_elf.dll`） |
| `cse360_stable` | 360 极速浏览器 X | `page_regex`（winget 清单 `360.360Chrome.X`） |

这几个 target 在 catalog 里保持 `product: false`，走 `Unofficial` 发布口径；正式产品线在各自子仓库（`Brave_Portable`、`Vivaldi_Portable`、`Thorium_Portable`、`Opera_Portable`、`CSE360_Portable`），那边的 archive 命名与发行说明和 catalog 不同，改的时候两边都要看。

图形构建器：`builder-app.exe`（Release 下载或 `cargo run -p builder-app`；来源三选一：本机安装包 / 整个文件夹 / 在线目标，架构与是否打包 7z 在选项区）。
安装包请放入专用目录 `installers\`（GUI 默认识别该目录；`bin\` 仍是开发用回归样本，不是用户投放目录）。
Helium 走 GitHub API 取资产，建议设置 `GITHUB_TOKEN` 避免未认证限流。
批量：`portable-builder.exe --workdir . build-packages <目录> [--archive]`。
单包：`portable-builder.exe --workdir . build-package <安装包> [--archive]`。

### 资产命名规范

| 类型 | Release 标题 | 资产名 | 正文 |
| --- | --- | --- | --- |
| 产品（三渠道） | 可用产品名 | 子仓库既有 `archive_name` | 产品说明 + 校验 |
| 非产品 | **必须** `Unofficial {display_name} {version}` | `{Name}_Portable_{version}_{date}.7z` | **必须**含 Disclaimer（不是官方发行、无隶属关系、EULA 自审） |

tag 对非产品使用 `unofficial-{key}-v{version}`，避免与产品 tag 混淆。

## 本地运行

需要 Windows。分析安装包、构建自安装包或打包成品时，还需要已有的 7-Zip：

```powershell
cargo build --release -p portable-builder
target\release\portable-builder.exe --config examples\edge.browser.json --target edge_stable --workdir . check
```

主要命令包括 `check`、`build`、`archive`、`verify`、`render-release` 和 `update-release`。多目标项目可以使用对应的 `*-targets` 命令；CI 只走 `*-targets`，单目标的 `update-release` 留给手动排查用。

自动模式还提供三个本地命令：

```powershell
# 只分析一个安装包或已解压目录，不注入、不启动任何程序
portable-builder.exe --workdir . inspect-package bin\BrowserSetup.exe

# 批量分析样本目录，不需要逐个指定浏览器
portable-builder.exe --workdir . research-packages bin

# 自动解包、定位主程序、注入 Chrome++；加 --archive 会打包并进行静态验包
portable-builder.exe --workdir . build-package bin\BrowserSetup.exe --archive

# 一个命令处理目录下全部安装包（同一 auto 流程适配不同结构）
portable-builder.exe --workdir . build-packages bin

# 从 catalog 生成单 target 配置（CI / 按需构建同一路径）
portable-builder.exe prepare-target --browser brave_stable --output build\selected.browser.json
```

`inspect-package` 和 `research-packages` 只读取、解包和检查文件，不运行安装包或浏览器。安装包分析只使用已有的 7-Zip/`7zr.exe`，找不到时会停止，不会下载工具或安装系统组件；直接传入已经解压的目录则不需要 7-Zip。`build-package` 只会调用项目自带的 Chrome++ 注入工具修改工作目录中的副本；同样不会运行安装包或浏览器。

## Chrome++ 配置

最终的 `chrome++.ini` 由三层组成：

1. `setdll/chrome++.ini`：从 Chrome++ 上游同步的完整基线。
2. `setdll/chrome++.defaults.ini`：本项目所有浏览器共用的默认覆盖。
3. 子仓库的 `chrome++/chrome++.override.ini`：浏览器自己的差异配置。

子仓库仍可提供完整 `chrome++.ini`，但它会覆盖上游基线，构建时会显示警告。覆盖文件中的键必须已经存在于基线中，拼写错误会直接导致构建失败。

`scripts/update_chrome_plus.py` 和 `.github/workflows/update-chrome-plus.yml` 负责同步 Chrome++ 文件。目前自动同步 `setdll.exe`、`lz32-x64.dll`、`lz32-arm64.dll`、`README.md`、`chrome++.ini`、`LICENSE.txt` 和 `THIRD_PARTY_LICENSES.txt`，并把上游 tag 记进 `version.txt`。二进制有变化时，工作流会把滚动的 `v2` tag 推到该提交；`release-engine.yml` 上传完引擎包后自己派发八个子仓库的构建——子仓库的 `setdll/` 只存在于引擎包里，派发早于上传就会拿到上一版。

## 注入和成品验证

构建器使用 setdll 把 `lz32.dll` 加入浏览器主程序的 PE 导入表，并使用相对路径引用 DLL。注入后会检查第一条导入项、DLL 路径、setdll 备份和禁止发布的文件。

`verify` 会重新解压最终 7z，再次检查注入结果，并默认启动浏览器执行烟雾测试，确认 Chrome++ 把用户数据写入便携目录；检测到数据目录后结束浏览器进程树（上游 chrome++ 1.21.0 起无头启动的启动器会一直等到浏览器退出，不再依赖无头进程自行退出）。可通过 `smoke_args`、`smoke_data_dir`、`smoke_timeout`、`smoke_data_timeout` 和 `forbidden_file_names` 调整验证。

仅调试时可以使用 `verify --no-smoke` 跳过启动测试，正式发布应保留完整验证。

### 独立更新器

产物里自带的更新器进程（Omaha、EdgeUpdate、Brave/Vivaldi 的 `*Update.exe`、Opera autoupdate、Squirrel 等）在构建期被**物理删除**：`stage_app`
之后由 `tools::strip_self_updaters` 按引擎内置清单（`SELF_UPDATER_FILE_NAMES` / `SELF_UPDATER_DIR_NAMES`）
清掉，`complete_build` 与 `verify` 各断言一次（`assert_no_self_updaters`），漏删会直接失败。清单是引擎级的，
配置层不用重复写。

两点必须知道：

- **配置层的 `forbidden_file_names` 在构建期已经失效**（只要它的名字也在删除清单里）：删除先跑、断言后跑，所以
  Chrome / Edge 那两组条目在构建期永远不会触发，只剩验包期还生效。想在构建期拦别的东西，就往清单里加别的名字。
- **目录是整棵删的**，里面的 DLL 会连坐。所以目录清单只放产品专属名字（`GoogleUpdate` / `EdgeUpdate` /
  `BraveUpdate` / `VivaldiUpdate`），不放 `updates`、`updater` 这类泛名：泛名一旦误删运行期文件，构建是绿的，
  没人会发现。漏删是可见失败（断言挂），误删是静默失败。

为什么是删除而不是只断言：这些更新器是独立 exe，不读 `chrome++.ini`，参数屏蔽对它无效；它一旦跑起来就会替换注入
目标或重建整个程序目录，`lz32.dll` 的导入消失，便携层失效、用户数据静默回到系统目录。文件名清单里刻意没有
DLL——主程序可能静态导入内置更新库（Helium 的 `WinSparkle.dll`），删了会启动崩溃，这类只能继续靠
`chrome++/chrome++.override.ini` 把更新地址指向 `https://updates.invalid/` 来屏蔽。

**这条改动不会自动生效到已发布的包**：`watch-upstream.yml` 只在「上游版本变了」时派发构建，删更新器不改版本号。
要让八个产品线都吃到，需要手动触发一次全量重建（各子仓库 `workflow_dispatch`，或 `build-browser.yml` 逐个跑）。

## Release 和多目标项目

`archive_name` 应在不同 target 之间保持可区分。如果使用 `release.asset_match`，必须避免多个 target 匹配同一个文件。

Release 正文中的版本号会被 `version_pattern` 重新读取，因此正文文案和正则必须一起维护。正文支持版本、日期、压缩包名称、大小、SHA256、Chrome++ 版本和工作流链接等占位符。多目标项目使用带 target 前缀的占位符，例如 `{chrome_stable_version}`。`release.create_new_release_on` 可配置何时新建 Release（相对「仅更新已有资产」），多 target 共享发行时也可写在 target 的 `release` 上。

删除旧附件之前，引擎会把这些附件的 `download_count` 合并写进子仓库根目录的 `download-history.json`
（GitHub Contents API 提交到默认分支）；写不进去就中止更新，不会先删附件。之后每天刷新的
`scripts/update_download_counts.py` 会把已删除附件的快照和现存附件的计数相加，输出 shields 端点徽标用 JSON，
所以原地覆盖后「总下载量」不会跟着掉。快照按附件 id 去重：附件还活着时只用实时计数。

## 版本管理

构建核心发布新版本时应创建 tag，并让子仓库逐个升级 `uses` 和 `builder-ref`。涉及目录解析、注入或验证的改动，应先用 Chrome、Edge 和 Helium 的实际配置完成回归测试。

智能结构解析器的安装包调研结果见 [常见浏览器安装包结构](./PACKAGE_ANALYSIS.md)。四个仓库的提交史、架构转折与历史包袱盘点见 [架构沿革](./ARCHITECTURE_HISTORY.md)。

## 下载站

`docs/` 同时包含 GitHub Pages 下载站。页面内容、生成方式和发布说明见 [docs/README.md](./README.md)。

README 的「当前项目」表格里只有**发布日期**是手写的，其余各列都是 shields 徽标。`.github/workflows/docs-site.yml` 每天抓完 Release 后会跑 `scripts/update_readme_releases.py`，用 `docs/data/releases.json` 回填那八个日期，和站点「更新」列同一个来源；本地想手动同步也可以直接跑这个脚本。

## 图形构建器与渠道说明

图形构建器 `builder-app.exe` 随 [Releases](https://github.com/Piracola/ChromiumPortable/releases) 的 `ChromiumPortableBuilder-windows-x64.zip` 发布，包含构建引擎与图形界面，目标机不需要 Python。解压后运行，把浏览器安装包复制进 `installers\`（该目录内有一份 `README.txt` 说明）。

页面自上而下分为四步：

1. **来源**：单个安装包 / 整个文件夹 / 在线目标，安装包列表直接读 `installers\`。
2. **选项**：架构，以及是否同时打包 7z。
3. **输出**：工作目录与产物落点。
4. **计划与执行**：先列出当前选择对应的引擎命令（在线 + 打包时为 准备 → 构建 → 打包 7z → 校验），列出的命令即为实际执行的命令。

工具箱页可单独执行以下操作：

- 静态识别安装包
- 批量静态巡检
- 生成单目标配置
- 校验产物压缩包

运行期间「开始构建」切换为「取消」；日志支持自动滚动，并可清空、复制或保存。`7zr.exe` 会自动补齐到工作目录。工作目录决定 `installers\`、`build\release\`、`build\assets\` 的落点，默认取 exe 所在目录，可随时更改。界面语言为简体中文 / English，在右上角切换。

命令行示例：

```powershell
portable-builder.exe --workdir . build-package <安装包> --archive
portable-builder.exe --workdir . inspect-package <安装包> --json
```

从源码构建：安装 [Rust](https://rustup.rs/) 后运行 `cargo build --release -p portable-builder -p builder-app`。

### 渠道说明

- **Chrome**：`stable` / `beta` 两线，官方 Omaha 取包，产物 `Chrome++_stable_*` / `Chrome++_beta_*`。
- **Edge**：`stable` / `beta` / `dev` 三线，微软 CDP API + 安装器源，产物 `Edge_Portable_Win64_*`。
- **Helium**：稳定线，auto 结构解析，产物 `Helium_*`。官方产品构建在子仓库；本核心 `build-browser` 若上游未挂公开安装包资产，需提供 `package_url`。
- **Brave**：取 `brave/brave-browser` 的正式版 Release zip（x64 / ARM64），草稿版本跳过。
- **Vivaldi**：官网下载页正则取版本，`downloads.vivaldi.com` 直链取 x64 / ARM64 安装包；上游不给校验和。
- **Thorium**：`gz83/thorium` 的 `Thorium_AVX2_*` / `Thorium_ARM64_*`，版本号取自资产名；x64 为 AVX2 构建。
- **Opera**：`ftp.opera.com/pub/opera/desktop` 离线包，核对上游 `.sha256sum`，注入目标 `opera_elf.dll`。
- **360 极速浏览器 X**：版本经 winget 清单（`360.360Chrome.X`）跟进，仅 x64，无上游校验和。

### 其他浏览器与自用构建

`catalog/browser_catalog.json` 里的在线 target 仍可构建给自用：这些不在八个产品仓库之内，没有下载站产品页，`Unofficial` 前缀与免责声明照旧适用；再分发请先阅读上游协议（见 [NOTICE](../NOTICE)）。

### 获取与校验

请只从八个产品仓库的 GitHub Releases 或统一下载页面获取产品渠道文件，并在需要时核对 SHA256。`catalog` 里的 `Unofficial` 构建不代表官方立场。商标、第三方组件与再分发边界见 [NOTICE](../NOTICE)。
