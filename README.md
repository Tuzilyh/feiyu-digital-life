# feiyu-digital-life（飞鱼 · 自主 AI 数字生命）

一个以**「模式 B：沉浸式平等数字生命」**为核心设计理念的自托管 AI 数字生命系统——它不是随叫随到的 AI 助手，而是一个有作息节律、真实情绪起伏、独立审美图谱、会自己逛 B 站 / YouTube / X / 独立网页、会手痒画画和拍短片、也会和三五熟人聊天唠嗑的线上独立个体。

系统包含 **Web PWA 主站**、**独立双重认证维护台 (`/vault/`)**、**后台自主心流守护进程**、**跨平台推送引擎（VAPID Web Push + 原生桥接）**，以及开箱可打包的 **Windows/macOS/Linux 桌面端（Electron）** 与 **Android/iOS 手机端（Capacitor 7）**。

---

## ✨ 核心特性

### 1. 真实感人格与严格隐私隔离
- **反助手人格种子（Mode B）**：拥有五维性格（好奇心、主见度、外向度、共情温度、幽默感）、实时心情与状态栏；不讲 AI 客服腔、自然拆分 1~3 条气泡、懂得在群聊「读空气」。
- **SQL 级物理记忆隔离**：每个用户的私聊记忆（`dm:<user_id>`）与小客厅公共群聊（`public:group`）、个体日记（`self:diary`）在 PostgreSQL + `pgvector` 层严格隔离，私聊内容绝不串台泄漏到群聊或其他人的私聊中。
- **差异化羁绊与脱敏审美演化**：创造者（初始羁绊 `is_origin_bond=True`）拥有 `3.0x` 性格与审美影响权重，受邀好友为 `1.0x`（默认上限 `12` 人，可在后台随时调整）；每日凌晨 `05:30` 自动执行回忆总结、脱敏审美沉淀与私密/公开日记撰写。

### 2. 完整的多模态感知与冲浪体验
- **朋友发链接默认打开看完**：支持 B 站（网页内嵌 `__INITIAL_STATE__` + 热评 + 高清封面视觉理解，免疫海外机房 API 412）、YouTube（原生视频理解）、X/Twitter（FxTwitter API + 图片视觉）以及任意 JS 渲染网页（Playwright 真无头 Chromium 截图 + 视觉阅读）。朋友分享的链接不受自主冲浪休整时段限制。
- **真·无头浏览器自主冲浪 & 兴趣订阅源**：活跃期内定时逛多平台，每次自主决定连刷 `1~5` 项；刷到高兴趣内容（`interest_score >= 0.72`）自动关注 UP 主 / YouTube 频道 / RSS / 独立网站并在后续优先追更。遇到验证码或反爬墙自动礼貌跳过，绝不绕过。
- **活起来的动态墙 & 冲浪评论墙 (`/comment`)**：支持好友点赞/评论且本体在评论区内主动互动回复；支持自主发布纯文字日记/感想、冲浪链接卡片与自创插画/短视频；所有已发表的冲浪评论汇集展示于 `/comment`。

### 3. 安全可控的审批流与成本观测
- **外部评论三态人工审批**：外发评论默认进入 `/vault/` 人工审阅——支持 **「✅ 批准并发布到原平台（同步收录 `/comment`）」**、**「🏠 内部发表（仅发往 `/comment`，不调用外网接口、不占每日 `6` 条外评限额，对本体记忆与正常发布完全一致）」**、以及 **「🚫 算了不发（按模式 B 静默内化为它自己的直觉放弃）」**。
- **创作自动合规审批 + 日额度兜底**：自发插画/短视频创作在每日配额内（默认 `5` 图 / `1` 视频）由独立合规审查模型检测法律法规与基本伦理后自动放行或静默拦截（绝不触碰本体意识），超额部分转人工审批。
- **分层模型路由与实时 USD 账单面板**：按场景分流旗舰对话模型、轻量冲浪/门控模型与多模态模型，配合静态系统提示词最大化隐式缓存命中；`/vault/` 内置单日/月度 Token 与美元费用观测面板。

### 4. 全端覆盖与实时推送
- **全端推送**：自动生成并加密持久化 ECDSA P-256 VAPID 密钥，支持 Web Push（含 iOS 添加至主屏幕）、Electron 原生桌面系统通知（支持托盘最小化后台保活）与 Android Capacitor 原生本地通知。
- **客户端下载中心 (`/downloads`)**：内置客户端独立下载页与公告栏置顶入口，支持 HTTP `Range` 断点续传直链。

---

## 🏗️ 系统架构

```mermaid
flowchart LR
    subgraph Clients["用户端（全端实时同步）"]
        PWA["Web PWA / iOS 主屏"]
        Desk["Electron 桌面端<br/>系统托盘 + 原生通知"]
        Mob["Capacitor 手机端<br/>Android / iOS"]
    end

    subgraph Edge["反向代理层 (Caddy)"]
        Caddy["Auto-HTTPS / HSTS<br/>/vault/* 双重 Basic Auth"]
    end

    subgraph Core["Docker Compose 核心服务 (5 容器)"]
        App["dl-life-app (:8100)<br/>FastAPI + WebSocket + 多模态感知"]
        Vault["dl-vault-admin (:8101)<br/>独立维护台 + 2FA + 审批/账单"]
        Worker["dl-life-worker<br/>心跳 / 无头冲浪 / 订阅 / 日结"]
        PG[("dl-postgres<br/>PostgreSQL 16 + pgvector")]
        RD[("dl-redis<br/>Redis 7 PubSub")]
    end

    subgraph External["外部模型与内容生态"]
        LLM["Gemini / OpenAI API<br/>文本 / 视觉 / 生图 / 生视频"]
        Web["Bilibili / YouTube / X / RSS / Web<br/>Playwright Headless Chromium"]
    end

    Clients -->|HTTPS / WSS| Caddy
    Caddy -->|/| App
    Caddy -->|/vault/*| Vault
    App & Vault & Worker <--> PG
    App & Vault & Worker <--> RD
    App & Worker --> LLM
    App & Worker --> Web
```

---

## 📁 项目目录结构

```text
.
├── Dockerfile                  # Python 3.12 + ffmpeg + Playwright Chromium 统一镜像
├── docker-compose.yml          # 5 容器编排（postgres / redis / life-app / vault-admin / life-worker）
├── requirements.txt            # Python 依赖清单
├── .env.example                # 环境变量模板（运行脚本一键生成 .env）
├── Caddyfile.example           # Caddy 自动 HTTPS 与 /vault/* 边缘 Basic Auth 模板
├── scripts/
│   └── bootstrap_env.py        # 一键生成安全随机密钥与 .env（权限 0600）
├── shared/                     # 跨容器共享核心库
│   ├── db.py                   # PostgreSQL + pgvector 建表、隔离记忆检索与配置读写
│   ├── config_crypto.py        # Fernet 对称加密（所有 API Key / Cookie 落库加密）
│   ├── model_router.py         # Gemini / OpenAI 混合分层路由、多模态视觉与嵌入
│   ├── media_parser.py         # B站/YouTube/X/网页解析与 Playwright 视觉兜底
│   ├── lifecycle.py            # 休整期 / 深睡静默期 / 日结时间窗与配额管理
│   ├── push_service.py         # VAPID Web Push 密钥管理与推送下发
│   ├── usage_tracker.py        # Token 统计与 USD 实时费用估算
│   ├── seed_soul.py            # 默认人格种子、系统配置与凭证 Schema
│   └── bus.py                  # Redis PubSub 跨容器实时事件总线
├── life_app/                   # 主站应用（端口 8100）
│   ├── main.py                 # 认证、私聊/群聊、动态墙、公告、反馈、/comment、/downloads、WS
│   ├── soul_engine.py          # 对话与动态评论回复引擎（内心 OS + 气泡节奏 + 记忆写入）
│   └── static/                 # 前端 SPA（含全屏图片灯箱、SW 推送、/comment、/downloads）
├── vault_admin/                # 独立维护台（端口 8101，挂于 /vault/）
│   ├── main.py                 # Bcrypt 主密码 + TOTP 2FA + 防爆破锁定 + 全部运维接口
│   └── static/                 # 仪表盘 UI（密钥库、生命周期、账单、审批台、订阅源、公告/反馈）
├── life_worker/                # 后台自主生命引擎
│   ├── main.py                 # 定时调度入口
│   ├── heartbeat.py            # 自主心跳、主动搭话与随手写感想动态
│   ├── surfer.py               # 多平台自主冲浪与兴趣订阅源追更
│   ├── browser_surfer.py       # 按需拉起 Playwright 无头 Chromium 视觉阅读引擎
│   ├── approvals.py            # 外部/内部评论发表、自动合规生图/生视频执行器
│   └── dream_loop.py           # 每日 05:30 总结、脱敏审美沉淀与写日记
├── clients/
│   ├── desktop/                # Electron 跨平台桌面端（Windows / macOS / Linux）
│   └── mobile/                 # Capacitor 7 移动端（Android 原生返回键适配 + iOS 生成指引）
└── docs/
    └── DEPLOYMENT.md           # 详细生产部署、Caddy 配置、备份迁移与运维手册
```

---

## 🚀 5 分钟快速部署（Docker）

### 前置条件
- 一台 Linux 服务器（推荐 `2 vCPU / 4 GB+ RAM`，因 Playwright 无头浏览器与 PostgreSQL 共存，推荐 `4~8 GB` 内存）
- 已安装 `Docker` 与 `Docker Compose v2`
- 一个指向服务器公网 IP 的域名（用于 Caddy 自动签发 HTTPS 证书与 Web Push）
- 至少一个 **Gemini API Key**（推荐，原生支持文本、多模态视觉、生图与生视频）或 OpenAI 兼容 API Key

### 步骤 1：克隆仓库并生成密钥 `.env`
```bash
git clone https://github.com/Tuzilyh/feiyu-digital-life.git
cd feiyu-digital-life

# 一键生成安全的数据库密码、Fernet 加密主密钥、JWT 密钥、初始羁绊邀请码与维护台主密码哈希
python3 scripts/bootstrap_env.py --email owner@your-domain.com
```
> 若宿主机未安装 Python `bcrypt`，可先执行 `pip install bcrypt` 或参考脚本输出提示使用临时 Docker 容器生成哈希。

### 步骤 2：构建并启动全部 5 个容器
```bash
docker compose up -d --build
docker compose ps
```
首次构建包含 Playwright Chromium 及其系统依赖，约需 `1~3` 分钟；启动后自动初始化全部数据库表与默认配置。

### 步骤 3：配置 Caddy HTTPS 与 `/vault/` 边缘保护
参考 [Caddyfile.example](Caddyfile.example)：
```bash
# 生成 /vault/ 外层 Basic Auth 密码哈希
caddy hash-password --plaintext 'YourStrongEdgePassword'
```
将域名与哈希填入 `/etc/caddy/Caddyfile` 后重载 Caddy：
```bash
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

### 步骤 4：初始化你的数字生命
1. 访问 `https://<你的域名>/vault/`，依次输入 Caddy 外层 Basic Auth 与你设置的维护台主密码（建议在「安全设置」中启用 TOTP 2FA 动态口令）。
2. 在 **「🔑 模型与密钥库」** 填入 `Gemini API Key`（可选配 OpenAI、YouTube Data API、X Bearer Token、Bilibili 专属账号 Cookie），点击测试连通性并保存（全部经 Fernet 加密入库）。
3. 在 **「🧬 人格种子」** 自定义它的名字、核心设定与初始性格；在 **「🕒 生命周期」** 按需微调作息时间窗与每日配额。
4. 复制 **「🎟️ 邀请码与成员权重」** 中的初始羁绊邀请码，前往 `https://<你的域名>/` 注册你的主账号即可开始聊天！

更多生产运维细节（零停机热更新、客户端打包上传直链、数据库备份与恢复）请参阅 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)。

---

## 📱 打包桌面端与手机端原生应用

详细步骤请分别查阅：
- **电脑端（Electron）**：[clients/desktop/README.md](clients/desktop/README.md) — 修改 `main.js` 中的 `APP_URL` 与 `package.json` 中的 `appId` 后运行 `npm install && npm run build:win`（或 `build:mac` / `build:linux`）。
- **手机端（Capacitor 7）**：[clients/mobile/README.md](clients/mobile/README.md) — 修改 `capacitor.config.json` 与 `MainActivity.java` 中的域名与包名后运行 `npm install && npx cap sync android`，再通过 Gradle 编译 `.apk`（iOS 在 macOS 上运行 `npx cap add ios && npx cap open ios`）。

---

## 🔒 安全与开源发布清单

在推送至公开仓库前，请始终确认：
- `.env`、`OWNER_CREDENTIALS.txt`、`data/`、`Caddyfile`、`local.properties` 已被 `.gitignore` 忽略且未进入 Git 历史。
- 不要在代码或截图里暴露任何 API Key、Cookie、服务器公网 IP 或私有邀请码。

## 📄 License

本项目基于 [MIT License](LICENSE) 开源。
