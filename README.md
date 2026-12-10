# Gallery Faces

自托管照片库，支持从 Instagram、X 和本地目录导入照片与持续监控，按人物浏览、审核人脸识别结果并整理重复图片。访客可直接浏览，管理操作需使用管理员密码。

## 主要功能

- **公开人脸识别**：上传一张照片，按脸查看最相似的五位图库人物。照片不会加入图库。
- **照片浏览与筛选**：按人物、分组、发布者与发布时间筛选，支持多选批量打包下载 ZIP，以及通过右上角 RSS 订阅当前筛选结果。
- **专题视图与小游戏**：提供「每日一图」「随机图片」「热力图」（按日统计新照片或帖子）、「人物关系图」（展示常同框伙伴），以及支持单人和多人对战的「认脸挑战」「史官测验」（窄屏可从顶栏菜单进入）。
- **导入与识别整理**：支持本地目录导入、单帖/账号导入、定时发布者监控、人脸检测与匹配、人工识别审核、重复图片归并及回收站恢复。
- **离线审核与多前端**：在管理员设置中保存 Agent 审核规则后，可从「识别审核」导出离线审核包；导入返回的 JSON 或 ZIP 后，在建议队列中决定是否应用（导入本身不会直接修改图库）。另可搭配独立的[日语只读帖子前端](docs/japanese-frontend.md)，并在后台分别配置中日文[链接分享卡片（Open Graph）](docs/open-graph.md)。

## 生产部署

部署环境需安装 Docker Compose。

1. 在部署目录准备配置文件：将 [`compose.prod.yml`](./compose.prod.yml) 下载或复制为 `compose.yml`，并参考 [`.env.example`](./.env.example) 创建 `.env`。
2. 按需编辑 `.env`（参数说明见下表）。
3. 启动服务：

   ```sh
   docker compose up -d
   ```

服务默认监听 `127.0.0.1:8000`（本机访问 <http://localhost:8000>）；对外提供服务时，请通过 HTTPS 反向代理转发至该地址。

照片与模型保存在 `gallery-data` 卷，PostgreSQL 18 数据保存在 `postgres-data` 卷。如果已有旧版 SQLite 数据，请先按[迁移指南](docs/postgresql-migration.md)执行停机导入。

### 环境变量

#### 必填配置

| 变量 | 说明 |
| --- | --- |
| `ADMIN_PASSWORD` | 管理员登录密码，请使用强随机字符串 |
| `POSTGRES_PASSWORD` | PostgreSQL 数据库密码，请与管理员密码区分并使用强随机字符串 |

#### 常用可选配置

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `IMPORT_PATH` | `./imports` | 本地导入目录（只读挂载到 `/imports`）；确保容器用户 UID `10001` 可读 |
| `TZ` | `UTC` | API 时区，决定「每日一图」与「史官测验」的本地日期（如 `Asia/Shanghai`） |
| `COOKIE_SECURE` | `true` | 通过 HTTPS 反向代理访问时保持 `true`；仅在本机用 HTTP 访问时改为 `false` |
| `WORKER_CONCURRENCY` | `auto` | 图片检测/匹配并发数；`auto` 按可用 CPU 自动选择（上限 4），内存紧张时建议设为 `1` |
| `WORKER_IDLE_TIMEOUT_SECONDS` | `300` | worker 持续空闲多少秒后释放内存中的模型缓存；设为 `0` 禁用 |
| `MEDIA_CACHE_WAIT_SECONDS` | `10` | 图片缓存未命中时的基础等待恢复秒数（非负整数）；`0` 表示后台恢复但不等待 |

可选的本地磁盘缓存自动清理变量（`MEDIA_CACHE_LOW_FREE_GIB`、`MEDIA_CACHE_TARGET_FREE_GIB`、`MEDIA_CACHE_MIN_IDLE_HOURS`）默认关闭，配置方法见[图片缓存与 Cloudflare 部署](docs/deployment-cache.md)。

#### 限流与反向代理

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `REQUEST_RATE_PER_SECOND` | `10` | 每 IP 请求速率上限（次/秒） |
| `REQUEST_GLOBAL_RATE_PER_SECOND` | `50` | 全局请求速率上限（次/秒） |
| `REQUEST_MAX_CONCURRENCY` | `64` | 单 API 进程并发请求上限 |
| `FEEDBACK_RATE_LIMIT_PER_MINUTE` | `5` | 每 IP 滚动 60 秒反馈提交上限（正整数，跨图片累计） |
| `FEEDBACK_RATE_LIMIT_PER_DAY` | `50` | 每 IP 滚动 24 小时反馈提交上限（正整数，跨图片累计） |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1,::1` | 可信反向代理 IP/CIDR（逗号分隔） |

关于 `FORWARDED_ALLOW_IPS`：Docker 环境中需按实际网络填写（可能是宿主机网桥网关地址）。反向代理须正确设置或追加 `X-Forwarded-For`，多层代理须配置完整可信链；**不要**信任不可信客户端所在网段或 `*`，以免被伪造请求头绕过限流。未正确配置时，所有经代理访问的访客会共享同一限流额度。

### 常规升级

升级前先按下一节完成停机备份，然后拉取新镜像并重启：

```sh
docker compose pull
docker compose up -d
```

`web` 或 `worker` 启动时会自动应用待执行的 PostgreSQL schema migration。

## 备份与恢复

为保证数据库与照片文件一致，备份和恢复期间均须停止 `web` 和 `worker`，同时**保持 `postgres` 运行**。[`scripts/backup.py`](./scripts/backup.py) 无额外第三方依赖，可单独复制到部署主机任意路径运行。

### 备份

在部署目录执行：

```sh
mkdir -p backups
docker compose stop web worker
python3 /path/to/backup.py backup backups/gallery.tar
docker compose start web worker
```

备份文件包含数据库转储（含凭据与配置），以及原图、展示图、缩略图、人物参考图、模型、审核导出包和下载断点。公开人脸识别上传及临时结果不在媒体备份范围内。请妥善保管备份并限制访问权限。

### 恢复

恢复要求目标数据库和媒体卷均为**空**。在部署目录执行：

```sh
docker compose stop web worker
docker compose up -d --wait postgres
python3 /path/to/backup.py restore backups/gallery.tar
docker compose up -d
```

## 本地开发

在仓库根目录启动完整开发环境：

```sh
docker compose up -d
```

本地开发 [`compose.yml`](./compose.yml) 会启动 PostgreSQL 18、带热重载的 FastAPI 后端、Vite 前端以及一次前后端单元测试：

- 前端地址：<http://localhost:5173>
- API 地址：<http://localhost:8000>
- 管理员密码：`dev-password`

照片、模型、数据库和前端依赖均保存在仓库本地目录（`./data`、`./data/postgres`）；开发数据库使用固定凭据，**不要**用于生产部署。

### 更新接口类型

修改后端 API 后，重新导出 OpenAPI Schema 并生成前端类型定义：

```sh
cd backend
uv run python -c 'import json; from app.main import app; from pathlib import Path; Path("../docs/openapi.json").write_text(json.dumps(app.openapi(), indent=2))'
cd ../frontend
pnpm run types
```

### 运行测试

单元测试可通过 Compose 运行，或在本地安装依赖后直接执行：

```sh
# 通过 Compose 运行前后端单元测试
docker compose run --rm backend-tests
docker compose run --rm frontend-tests
```

运行浏览器端到端（E2E）测试前，需在本地安装前后端依赖，并准备一个可供隔离建 schema 的 PostgreSQL 18 实例（通过 `TEST_DATABASE_URL` 指定）：

```sh
cd frontend
pnpm exec playwright install chromium
TEST_DATABASE_URL=postgresql://gallery:test@127.0.0.1:5432/gallery pnpm run test:e2e
```

默认情况下，测试命令会先构建前端，再启动指向临时数据目录和临时 PostgreSQL schema 的后端实例，不会改动开发数据。若显式设置 `PLAYWRIGHT_BASE_URL`，测试会向该服务写入数据，请**仅**指向使用空白图库且管理员密码为 `test-password` 的测试实例。

日语前端专用浏览器测试见[日语帖子前端](docs/japanese-frontend.md#验证)。
