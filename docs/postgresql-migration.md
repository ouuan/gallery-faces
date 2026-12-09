# 从 SQLite 迁移到 PostgreSQL 18

本文档用于将已有 SQLite 图库停机迁移至 PostgreSQL 18。

- **全新部署**：无需执行本文步骤，直接按 [README](../README.md#生产部署) 启动即可，`web` 或 `worker` 首次启动会自动建表并应用 schema migration。
- **已有图库**：按下方步骤停机导入一次；导入命令会在同一事务中创建最新 schema 并复制数据，之后启动 `web` 和 `worker` 时升级检查为空操作。

> [!WARNING]
> 生产部署目录不需要项目源码：请将仓库中的 [`compose.prod.yml`](../compose.prod.yml) 复制为部署目录中的 `compose.yml`，并在该目录执行下列命令。仓库根目录的 `compose.yml` 仅用于本地开发，**不要**用它操作已有图库。

## 迁移前准备

1. 使用旧版程序将 SQLite 数据库升级至 **schema 版本 26**。
2. 停止旧版 `web` 和 `worker`，按旧版流程完整备份 `gallery-data` 数据卷。
3. 在新环境验证通过前，保留旧版镜像与停机备份。

## 停机迁移步骤

以下命令均在生产部署目录执行：

### 1. 更新配置并启动 PostgreSQL

将新版本的 [`compose.prod.yml`](../compose.prod.yml) 覆盖部署目录中的 `compose.yml`，并在 `.env` 中新增独立的强随机 `POSTGRES_PASSWORD`。保持原有的 Compose 项目名不变，以继续挂载原有 `gallery-data` 卷（PostgreSQL 18 数据保存在新建的 `postgres-data` 卷）。

拉取最新镜像并仅启动数据库：

```sh
docker compose pull
docker compose up -d --wait postgres
```

### 2. 导入 SQLite 数据

对**空的** PostgreSQL 数据库执行一次导入（**不要**提前运行 `app.migrate upgrade`）：

```sh
docker compose run --rm web python -m app.migrate import-sqlite /data/gallery.sqlite3
```

命令行为说明：

- 以只读方式打开 `/data/gallery.sqlite3`，不会搬动照片文件，也不会改写旧 SQLite 文件。
- 在单个 PostgreSQL 事务中创建最新 schema、解析并校验 JSON 字段（转为 PostgreSQL `JSONB`）、复制全部数据、恢复自增 ID 序列并重建派生索引。
- 若中途失败会自动回滚，修复问题后可在同一空库重新运行；若目标数据库非空，命令会直接拒绝执行。

### 3. 启动服务并验收

导入成功后启动完整服务：

```sh
docker compose up -d
```

建议按以下清单核对：

- 浏览历史照片与人物筛选，确认图片展示、原图下载与来源信息完整。
- 检查游戏榜单、任务队列历史及管理员设置。
- 执行一次新照片导入，确认 `worker` 正常运行。
- 确认无误后，按 [README 的备份与恢复流程](../README.md#备份与恢复) 制作一份新格式备份并做一次试恢复演练。

## 回退与后续升级

- **上线前（尚无新写入）**：恢复旧版镜像与旧版 `compose.yml`，重新挂载原 `gallery-data` 卷即可。
- **上线后回退**：需恢复迁移停机时制作的旧版备份；切换至 PostgreSQL 后新增的数据不会自动回写到 SQLite。
- **后续常规升级**：`web` 和 `worker` 启动时会自动执行待应用的 PostgreSQL schema migration，多进程通过 PostgreSQL advisory lock 串行加锁升级。升级前仍应按 [README](../README.md#备份与恢复) 停机备份。
