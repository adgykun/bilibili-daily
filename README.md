# B 站 UP 主投稿定时云端备份

> 再也不怕喜欢的 UP 主删稿、下架、退网。把你的宝藏投稿自动搬到自己的 WebDAV 网盘，
> 每天定时巡检，全程云端托管，还能在飞书群里收到运行战报。

本项目是 `douyin-daily` 的姊妹项目，**全新编写**，面向 B 站：使用 B 站空间动态接口
拉取投稿列表、用 `yutto` 下载、WebDAV 存盘、飞书推送。只借鉴了参考仓库中通用的
WebDAV / 飞书 / history / Actions 设计，**不包含**任何抖音特有逻辑
（Playwright、画质探测、图集 / Live Photo 等）。

## 功能亮点

- **空间动态接口拉取投稿**：用 `x/polymer/web-dynamic/v1/feed/space`（含 WBI 签名），
  比空间投稿接口风控更宽松。
- **yt-dlp 下载**：子进程调用 `yt-dlp`（锁定版本），`bestvideo+bestaudio/best` 合并为 mp4，跟随账号实际可访问画质；运行时生成 Netscape cookies（含 buvid3/buvid4，权限 0600，用完即删）；弹幕单独抓 `comment.bilibili.com/{cid}.xml`。**遇 `403/567` 首选加 `--http-chunk-size 10M`（B 站视频 CDN 要求分块 Range 请求，不加会被 403）；仍失败再升级 yt-dlp**。
- **画质标注**：文件名/战报里的 `[画质]` 前缀取**实际下载分辨率**（按短边判定：竖屏 `1080×1920` 记为 `1080P`），**不使用 playurl 的“期望最高档”**，避免把仅会员可用的 4K/高码率误标成已下载。
- **增量去重**：`history.json` 记录已备份 BV，只下载新增投稿，幂等运行不重复下载、不重复推送。
- **合集备份**：默认自动枚举 UP 的全部合集并备份其中视频；也可在 `BILI_URL` 直接贴合集链接（`.../lists/{season_id}`）只备份指定合集。合集视频经 `history.json` 去重、按轮次逐步补齐（`FETCH_SEASONS` 可关闭）。
- **凭据自动续期（与抖音版最大差异）**：B 站 Cookie 可通过官方 refresh 流程续期，
  `refresh_token` 每次刷新都会轮换，新值随加密状态文件持久化到 WebDAV。
- **凭据加密存储**：凭据 JSON 用 Fernet 加密后上传 `bilibili/_state/credentials.enc`，
  绝不明文进仓库、进日志；每轮优先从 WebDAV 读取，Secrets 仅首次引导。
- **失效检测**：每轮抽查 history 中已备份视频状态，发现被删 / 失效时飞书通知。
- **智能推送**：仅有变化 / 失败 / 失效时推送；推送失败重试 2 次；异常提醒同一自然日最多一次。
- **错峰定时 + SCF 兜底**：GitHub Actions 错峰 cron（cron 使用 UTC，已换算为北京时间
  06:17 / 10:23 / 18:37，即 UTC 22:17 / 02:23 / 10:37），SCF 定时触发器兜底 GitHub schedule 丢跑。
- **多运行形态**：GitHub Actions / 命令行 `cli.py` / 本地 Web 面板 `panel.py`。

## 五种运行形态

| 形态 | 入口 | 适合谁 | 说明 |
|---|---|---|---|
| GitHub Actions | 原有 workflow | 大多数人 | 云端零成本挂机，定时自动备份 |
| 命令行版 | `python cli.py` | 极客 / 脚本党 | 支持 `--dry-run` / `--json` / 参数覆盖 |
| Web 面板版 | `python panel.py` | 想可视化操作 | 浏览器打开 `127.0.0.1:8765`，填配置 / 一键运行 / 看日志 |
| 云函数兜底 | `cloud/` | 云端定时 | SCF 只当定时器触发 Actions，解决 schedule 丢跑 |
| 本地直跑 | `python main.py` | 本地 / NAS | 直接读环境变量执行一次备份 |

## 它是怎么工作的

```text
读凭据(WebDAV 加密文件优先, Secrets 引导)
  → 检查/刷新 Cookie（cookie/info → correspond → refresh → confirm）
  → 逐个 UP：WBI 签名 + 空间动态 API 分页
       → 筛视频投稿 → 与 history.json 做增量 diff
  → 对新 BV：生成 auth.toml → yutto 下载(最高可用画质+弹幕+ffmpeg 合并)
       → 上传 WebDAV → 遇 -352 风控则中止本轮
  → 失效抽查 → 原子保存 history.json → 飞书战报
  → Actions：有变更才 commit history.json
```

## 零基础部署教程（GitHub Actions）

### 第一步：Fork 仓库

登录 GitHub，打开本项目页面，点击右上角 **Fork** → **Create fork**，把代码复制到你的账号下。

### 第二步：准备 6+1 个参数

| 参数 | 类型 | 作用 | 示例 |
|---|---|---|---|
| `BILI_COOKIE` | Secret | B 站登录 Cookie | `SESSDATA=...; bili_jct=...; DedeUserID=...; buvid3=...` |
| `BILI_REFRESH_TOKEN` | Secret | 持久化刷新口令 | `ac_time_value` 的值 |
| `CRED_KEY` | Secret | 凭据加密密钥 | `Fernet.generate_key()` 生成的字符串 |
| `WEBDAV_URL` | Secret | 网盘地址 | `https://dav.jianguoyun.com/dav` |
| `WEBDAV_USER` | Secret | 网盘账号 | `you@example.com` |
| `WEBDAV_PASS` | Secret | 网盘应用密码 | `xxxxxx` |
| `FEISHU_WEBHOOK` | Secret | 飞书机器人 | `https://open.feishu.cn/open-apis/bot/v2/hook/...` |
| `BILI_URL` | Variable | UP 主空间链接 | `https://space.bilibili.com/123456` |
| `MAX_PER_RUN` | Variable | 每轮最多处理数 | `30` |

#### 1）获取 WebDAV 参数（以坚果云为例）

坚果云 → 账户信息 → 安全选项 → 第三方应用管理 → 添加应用，得到应用专属密码。
- `WEBDAV_URL` = `https://dav.jianguoyun.com/dav`
- `WEBDAV_USER` = 你的坚果云注册邮箱
- `WEBDAV_PASS` = 刚才生成的应用专属密码（不是登录密码）

#### 2）获取飞书 Webhook

飞书群 → 群设置 → 群机器人 → 添加机器人 → 自定义机器人，复制 Webhook 地址。

#### 3）获取 B 站 Cookie 与 refresh_token

1. 电脑浏览器登录 [bilibili.com](https://www.bilibili.com)。
2. 按 F12 打开开发者工具 → Console，执行 `document.cookie` 可复制整段 Cookie
   （需含 `SESSDATA` / `bili_jct` / `DedeUserID` / `buvid3`），填入 `BILI_COOKIE`。
3. 在 Console 执行 `localStorage.getItem("ac_time_value")`，把结果填入 `BILI_REFRESH_TOKEN`。
   （这是 B 站 Web 端用于 Cookie 续期的持久化口令，务必保密。）

#### 4）生成 CRED_KEY

在任意装有 `cryptography` 的环境执行：

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

把输出整串填入 `CRED_KEY`。**请妥善保存，丢失后无法解密 WebDAV 里的凭据状态文件**
（届时在 Secrets 重新引导一次即可）。

### 第三步：填入 GitHub Secrets 与 Variables

仓库 → Settings → Secrets and variables → Actions：
- 在 **Secrets** 里依次新增：`BILI_COOKIE`、`BILI_REFRESH_TOKEN`、`CRED_KEY`、
  `WEBDAV_URL`、`WEBDAV_USER`、`WEBDAV_PASS`、`FEISHU_WEBHOOK`。
- 切到 **Variables** 里新增：`BILI_URL`（多个 UP 用空格 / 逗号 / 换行分隔；也可填合集链接 `.../lists/{season_id}`）、`MAX_PER_RUN`。
- 合集相关（可选）：`FETCH_SEASONS`（默认 `1`，是否自动抓该 UP 的全部合集）、`SEASON_MAX_PAGES`（默认 `20`）。在 `BILI_URL` 里贴合集链接即可只抓指定合集。

### 第四步：手动运行验证

仓库 → Actions → 选择 `bilibili-daily` → **Run workflow**。
运行成功后：

- 网盘出现 `bilibili/UP主昵称/` 目录，里面有视频、同名 `.xml` 弹幕、封面与头像；
- 飞书群收到一条战报。

**再点一次 Run workflow**：应全部跳过、不再下载、不再推送（幂等）。

## 首轮验收（限量试跑）

首次接入建议先做一次「限量试跑」：用小成本把 Cookie 续期、WebDAV 上传、yutto 下载、飞书推送整条链路验证一遍，再进行全量备份。

在仓库 **Variables**（Settings → Secrets and variables → Actions → Variables）里临时设置以下组合：

| 变量 | 试跑值 | 作用 |
|---|---|---|
| `FIRST_RUN_SEED_ONLY` | `0` | 关闭「首轮只建基线、不下载」，让首轮真正下载视频 |
| `MAX_PER_RUN` | `1` | 本轮最多只处理 1 个投稿 |
| `MAX_BYTES_PER_RUN` | `524288000` | 单轮下载上限 500MB，控制流量 |

保存后到 Actions → `bilibili-daily` → **Run workflow**，确认：

- 网盘出现 `bilibili/UP主昵称/` 目录与 1 个视频（含同名 `.xml` 弹幕，以及封面、头像）；
- 飞书收到战报；
- 紧接着再点一次 **Run workflow**：应全部跳过、不下载、不推送（幂等）。

验收通过后，把 `FIRST_RUN_SEED_ONLY` 改回 `1`（恢复「首轮只建基线」的正常策略），并将 `MAX_PER_RUN`、`MAX_BYTES_PER_RUN` 按需调大或删除（删除后即使用默认值 30 / 2GB）。

## 网盘目录结构

```text
bilibili/
└── UP主昵称/
    ├── avatar_2026-12-08.jpg          # UP 主最新头像
    ├── [1080P]_2026-12-08_标题.mp4     # 单 P 视频（前缀标注实际画质）
    ├── [1080P]_2026-12-08_标题.xml     # 同名弹幕
    ├── [1080P]_2026-12-08_标题_p2.mp4  # 分 P 加 _pN
    ├── [1080P]_2026-12-08_标题_p2.xml
    └── 封面/
        └── 2026-12-08_标题.jpg         # 视频封面
```

`bilibili/_state/credentials.enc` 是加密后的凭据状态文件（含轮换后的 refresh_token），
请勿手动删除；删了也不影响，下次会用 Secrets 重新引导。

## 本地运行

```bash
# 1. 安装依赖（含 ffmpeg 需自行安装：Ubuntu apt / macOS brew / Windows 官网）
pip install -r requirements.txt

# 2. 复制配置模板并填写
cp .env.example .env

# 3. 只做只读检查（不下载不上传）
python cli.py --config .env --dry-run

# 4. 真正运行一次
python cli.py --config .env

# 或者用 Web 面板
python panel.py        # 打开 http://127.0.0.1:8765
```

## 常见问题

**Q：Cookie 会不会像抖音那样失效要手动更新？**
A：不会。B 站 Web Cookie 支持官方 refresh 流程，本项目每轮自动检查并按需刷新，
`refresh_token` 轮换后自动加密持久化。只有在账号强制下线（如异地登录被踢、风控）时
才需要重新获取 `BILI_COOKIE` 与 `BILI_REFRESH_TOKEN` 更新到 Secrets。

**Q：`refresh_token` 怎么获取？**
A：登录 B 站网页后，在浏览器 Console 执行 `localStorage.getItem("ac_time_value")` 得到。

**Q：遇到 -352 风控怎么办？**
A：程序会自动中止本轮并飞书提醒，等下一轮自动恢复。请勿频繁手动触发。

**Q：为什么第二次运行什么都没发生？**
A：这是幂等设计：已备份的投稿会被 `history.json` 去重跳过，没有变化就不推送。

**Q：会下载大会员专享画质吗？**
A：跟随你账号的实际权限。程序请求最高清晰度，账号能看多高就下多高，否则自动降级，
并把实际拿到的画质（qn / 分辨率）记入 history 与文件名、战报。

## 免责声明

- 本项目仅供个人学习与备份用途，请遵守 B 站用户协议，勿用于商业或侵权用途。
- 因使用本项目产生的任何账号风险或法律纠纷，由使用者自行承担。
