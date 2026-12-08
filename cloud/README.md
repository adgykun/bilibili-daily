# SCF 定时触发器（兜底 GitHub Actions 丢跑）

GitHub Actions 的 `schedule` 并不保证准点，偶尔会延迟甚至整日不跑。本目录提供
一个腾讯云 SCF（Serverless 云函数）定时触发器作为兜底：它本身不做备份，只负责在
准点调用 GitHub Actions 的 `workflow_dispatch`，把“定时”这件事变可靠。

## 部署步骤

1. 新建一个 SCF 函数（Python 3.9+，运行环境需能访问公网）。
2. 把 `scf_trigger.py` 作为函数代码上传，入口设为 `scf_trigger.main_handler`。
3. 在函数「环境变量」中配置：
   - `GH_TOKEN`：GitHub 个人访问令牌（Fine-grained 或 classic，需 `repo` + `workflow` 权限）。
   - `GH_REPO`：你的仓库全名，例如 `adgykun/bilibili-daily`。
   - `GH_WORKFLOW`：工作流文件名，默认 `bilibili-daily.yml`。
4. 在「触发器」中添加定时触发器（Cron），例如每天三次，与 workflow 的 cron 错开几分钟：
   - `0 17 22 * * * *` 之类（SCF 使用 7 段 Cron，秒级在前，时区注意为 UTC+8）。
5. 保存并测试，返回 `{"ok": true, "status": 204}` 即表示成功派发。

> 说明：`workflow_dispatch` 成功时 GitHub 返回 HTTP 204，因此看到 204 属于正常。
