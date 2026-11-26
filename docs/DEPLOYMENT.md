# 生产部署与运维手册（Deployment & Operations Guide）

本文档提供从零搭建、HTTPS 反向代理、零停机热更新、客户端打包分发到数据备份恢复的完整可复现步骤。

---

## 1. 服务器硬件与系统要求

| 项目 | 最低配置 | 推荐配置 |
|---|---|---|
| CPU | 2 vCPU | 4 vCPU |
| 内存 | 4 GB RAM | 8 GB RAM（Playwright 无头浏览器按需启动峰值约 400~600 MB） |
| 磁盘 | 20 GB | 40 GB+（Docker 镜像 + 媒体上传 + 备份快照） |
| 操作系统 | Ubuntu 22.04+ / Debian 12+ | Ubuntu 24.04 LTS |
| 运行环境 | Docker Engine 24+ & Compose v2 | Docker 27+ & Caddy v2 |

---

## 2. 端口与网络规划

| 服务 | 容器名 | 监听地址（仅回环） | 对外路径 |
|---|---|---|---|
| 主站 PWA + WS + 媒体 | `dl-life-app` | `127.0.0.1:8100` | `https://<domain>/` |
| 独立维护台 Vault | `dl-vault-admin` | `127.0.0.1:8101` | `https://<domain>/vault/` |
| 后台自主生命进程 | `dl-life-worker` | 无对外端口 | 内部调度 |
| PostgreSQL 16 + pgvector | `dl-postgres` | 仅 Docker 内网 `5432` | 不对外暴露 |
| Redis 7 | `dl-redis` | 仅 Docker 内网 `6379` | 不对外暴露 |

> **安全原则**：`8100` 和 `8101` 仅绑定 `127.0.0.1`，所有外部流量必须经由 Caddy TLS 终结；数据库与 Redis 不映射任何宿主机端口。

---

## 3. 从零部署完整流程

### 3.1 安装 Docker 与 Caddy（Ubuntu/Debian）
```bash
# 安装 Docker
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker "$USER"

# 安装 Caddy（自动签发并续期 Let's Encrypt HTTPS 证书）
sudo apt-get update && sudo apt-get install -y debian-keyring debian-archive-keyring apt-transport-https curl
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list
sudo apt-get update && sudo apt-get install -y caddy
```

### 3.2 准备代码与环境变量
```bash
sudo mkdir -p /opt/feiyu-digital-life
sudo chown "$USER:$USER" /opt/feiyu-digital-life
git clone https://github.com/Tuzilyh/feiyu-digital-life.git /opt/feiyu-digital-life
cd /opt/feiyu-digital-life

# 生成随机加密主密钥、数据库密码、JWT 密钥、初始邀请码与 Vault 密码哈希
python3 scripts/bootstrap_env.py --email owner@your-domain.com
```
> 务必妥善保存 `MASTER_ENCRYPTION_KEY`！数据库中所有加密存储的第三方 API Key 与 Cookie 都依赖它解密。

### 3.3 启动容器
```bash
docker compose up -d --build
docker compose ps
```
验证主站健康：
```bash
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8100/
# 应输出 200
```

### 3.4 配置 Caddy 反向代理与双层认证
1. 生成 `/vault/` 外层 Basic Auth 哈希：
   ```bash
   caddy hash-password --plaintext 'YourStrongEdgePassword'
   ```
2. 复制 `Caddyfile.example` 内容到 `/etc/caddy/Caddyfile`，替换为你的真实域名与上一步生成的哈希。
3. 校验并无感重载 Caddy：
   ```bash
   sudo caddy validate --config /etc/caddy/Caddyfile
   sudo systemctl reload caddy
   ```

---

## 4. 后台配置说明（`/vault/`）

### 4.1 推荐模型与默认路由
系统内置分层路由（可在 `/vault/` 的「🔑 模型与密钥库」热切换，无需重启）：
- **日常对话**：`gemini-4-hydrogen`（低思考深度 `low` + 静态系统指令最大化隐式缓存）
- **多模态看图/视频/听歌/网页截图**：`gemini-3.8-flash`（低延迟高性价比视觉理解）
- **自主冲浪 / 群聊读空气 / 独立合规审查**：`gemini-3.5-flash-lite`
- **每日 05:30 深度总结与脱敏日记**：`gemini-4-hydrogen`（中思考深度 `medium`）
- **自主插画 / 短视频创作**：`gemini-nano-banana-2.1` / `gemini-omni-1.2-flash`（`v1beta` + `store=True` + `delivery="uri"`）

### 4.2 默认生命周期与配额（可在「🕒 生命周期」热修改）
| 配置项 | 默认值 | 说明 |
|---|---|---|
| `no_surf_start` ~ `no_surf_end` | `23:30` ~ `11:30` | 休整期：不自主冲浪、不主动搭话、不发动态；仅被动回复好友聊天/动态评论（含打开朋友发来的链接） |
| `silent_start` ~ `silent_end` | `00:30` ~ `05:30` | 深睡静默期：不回复任何消息 |
| `summary_time` | `05:30` | 每日回忆总结、脱敏审美演化与写日记时间 |
| `daily_image_auto_limit` | `5` 张/天 | 每日合规模型自动审批生图上限，超额转人工审阅 |
| `daily_video_auto_limit` | `1` 条/天 | 每日合规模型自动审批生视频上限，超额转人工审阅 |
| `daily_external_comment_limit` | `6` 条/天 | 每日向外发送至 B站/YouTube/X 评论上限（内部发表至 `/comment` 不占额度） |
| `max_users` | `12` 人 | 最大注册总人数（含站长与好友） |

---

## 5. 零停机热更新（Zero-Downtime Hot Update）

日常更新应用代码时，**先构建镜像，再仅重建应用容器**，切勿停止 `postgres`、`redis` 或 `caddy`：
```bash
cd /opt/digital-life
git pull
docker build -t digital-life-core:latest .
docker compose up -d --no-deps life-worker vault-admin life-app
docker compose ps
```

---

## 6. 客户端打包与发布到 `/downloads`

### 6.1 Windows / macOS / Linux 桌面端（Electron）
```bash
cd clients/desktop
# 1. 修改 main.js 中的 APP_URL 为你的真实域名（如 https://life.example.com/）
# 2. 按需修改 package.json 中的 build.appId 与 productName
npm install
npm run build:win      # 生成 dist/*.exe 便携版
# npm run build:mac    # macOS .dmg
# npm run build:linux  # Linux .AppImage
```

### 6.2 Android / iOS 手机端（Capacitor 7）
```bash
cd clients/mobile
# 1. 修改 capacitor.config.json 中的 appId、appName 与 server.url
# 2. 修改 android/app/build.gradle 与 MainActivity.java 中的包名与 HOME_URL
npm install
npx cap sync android
cd android && ./gradlew assembleDebug
# 生成 APK: android/app/build/outputs/apk/debug/app-debug.apk
```
> 若本机 JDK 为 Java 17，项目已在 `android/build.gradle` 内置 Java 17 编译目标兼容配置。

### 6.3 开启服务器直链下载
将编译好的安装包放置到服务器 `./data/uploads/clients/` 目录（文件名需与 `life_app/main.py` 中的 `CLIENT_DOWNLOAD_FILES` 白名单一致）：
- `xiaofeiyu-windows-1.0.0.exe`
- `xiaofeiyu-android-1.0.0.apk`
- `xiaofeiyu-android-1.0.0.zip`

放置完成后，访问 `https://<你的域名>/downloads` 即可直接断点续传下载；公告页顶部已内置直达下载中心的置顶卡片。

---

## 7. 备份与灾难恢复

### 7.1 创建完整在线热快照（不停服）
```bash
SNAP="/opt/digital-life-backups/snapshot_$(date +%Y%m%d_%H%M%S)"
mkdir -p "$SNAP"
cd /opt/digital-life

# 1. 导出 PostgreSQL 完整逻辑备份
docker exec dl-postgres pg_dump -U dl_user -d digital_life | gzip > "$SNAP/postgres.sql.gz"

# 2. 打包上传媒体、环境变量与 Caddy 配置
tar czf "$SNAP/uploads.tar.gz" -C /opt/digital-life data/uploads
cp /opt/digital-life/.env "$SNAP/.env"
chmod 600 "$SNAP/.env"
```

### 7.2 迁移到新服务器恢复
```bash
# 1. 在新服务器拉取代码并恢复 .env 与 data/uploads
# 2. 先仅启动数据库与 Redis
docker compose up -d postgres redis
sleep 5

# 3. 导入备份数据
gunzip -c postgres.sql.gz | docker exec -i dl-postgres psql -U dl_user -d digital_life

# 4. 启动应用层容器
docker compose up -d --build
```
