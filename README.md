# Gallery Faces

自托管照片库，支持从 Instagram、X 和本地目录导入照片 / 持续监控，按人物浏览、审核人脸识别结果及整理重复图片。访客可直接浏览，管理操作需使用管理员密码。

## 部署

需要 Docker Compose。

1. 在部署目录准备配置文件：将 [`compose.prod.yml`](./compose.prod.yml) 的内容下载或复制到 `compose.yml`，并参考 [`.env.example`](./env.example) 准备 `.env`。

2. 编辑 `.env`：

   - `ADMIN_PASSWORD`：设置强随机管理员密码。
   - `POSTGRES_PASSWORD`：设置独立的强随机数据库密码。
   - `IMPORT_PATH`（可选）：本地导入目录，默认 `./imports`；确保容器用户 UID 10001 可读取目录和文件。
   - `COOKIE_SECURE`：默认 `true`，通过 HTTPS 反向代理访问。仅在本机使用 HTTP 时改为 `false`。
   - `WORKER_CONCURRENCY`：图片处理并发数，默认 `auto`，按可用 CPU 自动选择，最多 4；也可设为正整数，内存紧张时建议设为 1。
   - `REQUEST_RATE_PER_SECOND` / `REQUEST_GLOBAL_RATE_PER_SECOND` / `REQUEST_MAX_CONCURRENCY`：每 IP 请求速率、全局请求速率及并发请求上限，默认 10 / 50 / 64。
   - `FEEDBACK_RATE_LIMIT_PER_MINUTE` / `FEEDBACK_RATE_LIMIT_PER_DAY`：每个 IP 在滚动 60 秒 / 24 小时内的反馈提交上限，默认 5 / 50，须为正整数；跨图片累计，共享出口 IP 的访客共享额度。
   - `FORWARDED_ALLOW_IPS`：可信反向代理的 IP 或 CIDR，逗号分隔，默认 `127.0.0.1,::1`。Docker 中需按实际网络填写，可能为宿主机网关地址。代理须正确设置或追加 `X-Forwarded-For`，多层代理须配置完整可信链；不要信任不可信客户端所在网段或 `*`，否则可能被伪造请求头绕过限流。未配置时，额度将按代理地址累计。

3. 启动服务：

   ```sh
   docker compose up -d
   ```

服务默认监听 `127.0.0.1:8000`。本机访问 <http://localhost:8000>；对外访问时，将 HTTPS 反向代理指向该地址。

照片和模型保存在 `gallery-data`，PostgreSQL 18 数据保存在 `gallery-postgres`。已有 SQLite 图库请先按[迁移指南](docs/postgresql-migration.md)停机导入，不要先执行 `upgrade`。

可选的本地磁盘清理、独立挂载、公开图片缓存和 Cloudflare 配置见[缓存部署指南](docs/deployment-cache.md)。

可另行构建部署[日语只读帖子前端](docs/japanese-frontend.md)，与中文版共享后端。

管理员设置中可分别配置中日文前端的[链接分享卡片（Open Graph）](docs/open-graph.md)。

中文图库导航提供「每日一图」「随机图片」；「热力图」按日统计新照片或帖子，「人物关系图」展示常同框的伙伴。「认脸挑战」和「史官测验」支持单人及多人对战。窄屏可从顶栏菜单进入；右上角的 RSS 可订阅当前筛选结果。

在管理员设置中保存 Agent 审核规则后，可从「识别审核」导出离线图片审核包。导入返回的 JSON 或 ZIP 后，管理员在建议队列中决定是否应用；导入本身不会修改图库。

## 备份与恢复

升级前先备份。为保证照片与数据库一致，备份和恢复时均需停止服务。

```sh
mkdir -p backups
docker compose stop web worker
python3 /path/to/backup.py backup backups/gallery.tar
docker compose start web worker
```

在部署目录运行以上命令；`backup.py` 可单独下载或复制到任意位置。恢复到空数据库和空媒体卷时运行 `python3 /path/to/backup.py restore backups/gallery.tar`。两种操作均须保留 `postgres` 服务运行，并妥善保护含凭据的备份文件。

## 本地开发

在项目根目录启动完整开发环境：

```sh
docker compose up
```

Compose 会启动 PostgreSQL、带热重载的 API 和 Vite 前端，并运行后端与前端测试。访问 <http://localhost:5173>，管理员密码为 `dev-password`；API 位于 <http://localhost:8000>。照片、模型、数据库和前端依赖都保存在本地目录；开发数据库使用固定凭据，不要用于部署。

修改 API 后，重新生成接口类型：

```sh
cd backend
uv run python -c 'import json; from app.main import app; from pathlib import Path; Path("../docs/openapi.json").write_text(json.dumps(app.openapi(), indent=2))'
cd ../frontend
pnpm run types
```

安装前后端依赖后，可直接运行端到端测试。测试命令先构建前端，再由临时图库后端提供页面和 API，不会改动开发数据。若设置 `PLAYWRIGHT_BASE_URL`，测试会向指定服务写入数据，请仅指向使用空白图库、管理员密码为 `test-password` 的测试实例。

```sh
cd frontend
pnpm exec playwright install chromium
pnpm run test:e2e
```
