# 开发与协作规范

## 语言规范（Language Rules）
在本仓库中进行任何工作时，必须严格遵守：
- PR 标题（Pull Request Title）：必须使用简体中文，准确概括本次变更的核心内容，禁止使用英文。
- PR 描述（Pull Request Description）：必须使用简体中文。
- Commit 信息（Commit Message）：必须使用简体中文。
- 代码注释与文档：一律使用简体中文。

原因：GitHub 自动生成的 Release Notes 直接引用 PR 标题，因此 PR 标题必须为中文。

## 安全规范
- 严禁将任何凭据（BILI_COOKIE、BILI_REFRESH_TOKEN、CRED_KEY、WebDAV 账号密码等）明文写入仓库或打印到日志。
- 凭据一律通过 GitHub Secrets 注入，或经 Fernet 加密后存放于 WebDAV 的 `bilibili/_state/`。
- 本地生成的 `auth.toml`、`.env`、`*.enc` 均已在 `.gitignore` 中忽略，禁止提交。
