<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/opl-release-logo-dark.webp" />
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/opl-release-logo.webp" />
    <img src="assets/branding/opl-release-logo.webp" alt="OPL Release logo" width="132" decoding="async" />
  </picture>
</p>

<p align="center"><a href="./README.md">English</a> | <strong>简体中文</strong></p>

<h1 align="center">OPL Release</h1>

<p align="center"><strong>面向 One Person Lab 产品家族的横向发布控制面、不可变渠道快照与门禁晋升基础设施。</strong></p>

OPL Release（`1.0.0` 版本纪元）是 One Person Lab 体系的横向发布编排与渠道治理平台，统一提供可复用 GitHub Actions 工作流、基于声明式协议的版本观测与分发调度、内容寻址不可变渠道快照（Canary / Stable）、绑定完整验收凭证的同摘要晋升与回滚、统一发布说明生成器以及公开仓库零隐私泄露静态扫描脚本。

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/opl-release-overview-dark.webp" />
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/opl-release-overview.webp" />
    <img src="assets/branding/opl-release-overview.webp" alt="OPL Release 横向发布控制面总览图" width="100%" decoding="async" loading="lazy" />
  </picture>
</p>

## 职责边界划分

| 仓库 | 核心职责 | 权威归属 |
| --- | --- | --- |
| `one-person-lab` | OPL Framework v2 运行时 | 本地 `opld`、`opl.db`、Pack/Workspace/Connect/Runway/Ledger 及框架发布工作流 |
| `opl-catalog` | 只读软件目录索引 | 静态软件包索引（`catalog-index.json`）、负载白名单、签名公钥与 SLSA 溯源证明 |
| `opl-release` | 横向发布控制面 | `.opl-release.json` 协议、`opl.release-receipt.v1`、可复用工作流、渠道快照与舰队只读看板 |
| 各产品归属仓库 | 产品构建与产物签发 | 产品源码、发行构件、产品专项验收测试与归属方发布主权 |

OPL Release 仅对产品仓库进行协议化观测与协同调度，不越界接管产品实现、软件包信任锚点或产品自身的签发权限。

## 核心工程原则

- **零产品硬编码**：渠道探针与流水线汇总严格按声明协议（`oci`, `github_release`, `github_prerelease`, `sparkle_appcast`）和标准回执分派，绝不按 `product_id` 编写特判分支。
- **单一每日控制器与前向兼容**：`control-daily-releases.yml` 统一管理定时预备与分发调度；标记为 `observe_only` 的条目仅参与状态观测而不触发构建或写操作。
- **边界只用已发布工具链**：`opl.package.v2` 发布直接调用正式发行的 `opl` CLI，不检出框架内部源码。
- **同字节不可变晋升**：Canary 验收与 Stable 晋升均指向 `channels/snapshots/` 下的不可变内容寻址快照；晋升仅原子移动渠道指针，绝不重新打包或替换摘要。

## 渠道生命周期

`publish-channel-snapshot` 在 `channels/snapshots/` 下记录内容寻址快照并更新 Canary 指针；`emit-channel-qualification` 将验收结果绑定至该精确摘要。晋升至 Stable 必须同时通过三项质量门禁（`clean_vm_install_login`、`ui_all_pages_walkthrough`、`ux_cognitive_review`），随后由 `promote-channel` 原子推进指针；异常时可通过 `rollback-channel` 秒级回退至历史快照。

## 共享发布说明与零隐私泄露门禁

- **`scripts/release-note-writer/`**：基于同一份产品发布上下文，同时生成详尽的 GitHub Release 说明与精炼的 macOS Sparkle 2 应用内更新说明（`--release-notes-file`）。
- **`scripts/public-disclosure-check.mjs`**：零外部依赖的通用静态门禁脚本，自动拦截本机个人路径、凭据字面量与指定私有标识，保障公开仓库零隐私泄露。

## 常用本地命令

```bash
PYTHONPATH=src python3 -m opl_release validate --fleet fleet.json
PYTHONPATH=src python3 -m opl_release observe --fleet fleet.json --output fleet-report.json
node scripts/public-disclosure-check.mjs --root .
```

详细设计请参阅[架构说明](docs/architecture.md)、[命名与版本规范](docs/naming-and-versioning.md)、[迁移与切换指南](docs/migration-cutover.md)及[发布说明生成器文档](scripts/release-note-writer/README.md).
