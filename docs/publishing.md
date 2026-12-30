# GitHub 发布与洁净快照打包指南

[项目首页](../README.md) · [构建指南](../START-HERE.md) · [第三方依赖](../THIRD_PARTY.md) · [发布脚本](../tools/dev/release.py)

本指南说明如何从本地开发工作区生成一份**干净、可审计、零本地隐私残留**的独立 Git 快照，并安全地推送到 GitHub。

> **设计原则**：首次导入只包含发布白名单内的源码与文档，并生成单个干净的 `main` 根提交，不继承本地实验历史、个人邮箱或远端配置。首次发布完成后，建议将 GitHub 远端克隆到长期开发目录，在其 `main` 分支上继续增量提交，不再反复生成新的根提交。

---

## 1. 核对清单并生成发布快照

在仓库根目录执行（将 `<输出目录名>` 替换为 `build/` 下尚未使用的简单目录名，例如 `github-release-20261229`）：

```bat
rem 1. 核对工作区非忽略文件与白名单是否一致
git -c core.quotepath=false ls-files -co --exclude-standard

rem 2. 校验所有白名单文件的格式、隐私规则与相对 Markdown 链接
python -B tools\dev\release.py --check

rem 3. 生成洁净独立仓库、离线备份与校验和
python -B tools\dev\release.py --output github-release-20261229
```

### 清单与自动检查说明

- **显式白名单**：输入文件由 [release-files.txt](../tools/dev/release-files.txt) 逐项声明（按字典序去重排列）。新增源码、测试或文档后，必须先人工审阅再加入清单。本机生成的上游定位表 `reports/source-*.csv` 已刻意排除。
- **自动校验范围**：`release.py` 会自动检查文件路径白名单、UTF-8 编码与统一换行符（`.cmd` 为 CRLF，其余为 LF）、常见密钥/Token 及本机用户目录特征、SVG 安全内容、Markdown 相对链接有效性，以及生成后的 Git 树与 ZIP 一致性。
- **人工复核底线**：自动检查不能替代人工审阅。严禁上传整个开发目录、`build/`、`runs/`、离线迁移包、游戏 ROM、存档或游戏截图。

### 输出产物一览

生成成功后，`build/<输出目录名>/` 下包含：

| 产物 | 用途 |
| --- | --- |
| `sm64rt-mgpu/` | 可直接推送到 GitHub 的独立 Git 工作树（单提交 `main` 分支） |
| `sm64rt-mgpu.bundle` | 与上述提交完全一致的离线 Git 备份（可用 `git clone -b main sm64rt-mgpu.bundle review` 还原验证） |
| `sm64rt-mgpu-source.zip` | 纯源码与文档压缩包 |
| `manifest.json` | 提交 ID 及每个交付文件的 SHA-256 哈希 |
| `SHA256SUMS.txt` | 上述三份交付文件（ZIP、bundle、manifest）的 SHA-256 校验表 |

在 PowerShell 中可使用 `Get-FileHash -Algorithm SHA256` 逐项核对 `SHA256SUMS.txt`。

---

## 2. 推送前检查（公开 vs 私有）

在 GitHub 新建一个**空仓库**（不要勾选初始化 README、`.gitignore` 或 License），确认所有者与可见性（Private 或 Public）：

- **公开仓库就绪检查**：
  1. 根目录已包含 [LICENSE](../LICENSE)（GNU GPL v3.0 许可证）及双语 [README.md](../README.md) / [README_CN.md](../README_CN.md)，第三方边界见 [THIRD_PARTY.md](../THIRD_PARTY.md)；
  2. 内部协作提示词与模型分工记录已从 [release-files.txt](../tools/dev/release-files.txt) 排除；
  3. 如希望以个人 GitHub 身份署名，可在下方推送前通过 `git commit --amend` 修改默认快照署名。

---

## 3. 核验独立仓库并推送

仅在生成的独立工作树内操作，先确认分支、状态、远端与提交记录符合预期：

```bat
cd build\github-release-20261229\sm64rt-mgpu
git status --short --branch
git remote -v
git log --oneline --all
git -c core.quotepath=false ls-tree -r --name-only HEAD
```

确认无误后（若需使用个人 GitHub 署名，可先执行可选的 `commit --amend`），把 `OWNER` 替换为你的 GitHub 用户名或组织名再手动推送。请使用本机已配置的 Git 凭据管理器认证，**切勿在 URL 中明文填写令牌**：

```bat
rem （可选）将提交者修改为你的 GitHub 身份
git commit --amend --no-edit --author="Your Name <you@example.com>"

rem 绑定远端并首次推送
git remote add origin https://github.com/OWNER/sm64rt-mgpu.git
git remote -v
git push -u origin main
```

推送完成后，在 GitHub 页面核对仓库可见性、默认分支（`main`）与最新提交 ID。后续请将该远端克隆到独立目录开展增量开发，避免清理 `build/` 目录时误删本地工作副本。
