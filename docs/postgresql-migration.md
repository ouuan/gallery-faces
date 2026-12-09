# 从 SQLite 迁移到 PostgreSQL 18

生产部署目录不需要项目源码。将仓库中的 `compose.prod.yml` 复制为该目录中的 `compose.yml`，并在该目录运行下列命令。web 或 worker 启动时会自动应用待执行的 PostgreSQL schema migration；多个进程通过 PostgreSQL advisory lock 串行执行升级。新部署直接启动 web 即可；已有 SQLite 图库先按以下停机流程导入，导入命令会在同一事务中创建最新 schema 并复制数据，之后启动 web 和 worker 时升级检查为空操作。仓库根目录的 `compose.yml` 是本地开发配置，不要用它处理已有图库。

任务参数和结果、审核建议及快照、识别候选等需要按键读取或更新的嵌套文档保留 JSON 结构，并在 PostgreSQL 中使用 `JSONB`。经常过滤、排序或关联的稳定字段应建为普通列或独立关联表；JSONB 用于确实灵活的文档数据，不作为关系模型的替代品。导入时解析并校验旧 SQLite 文本；应用通过 PostgreSQL JSONB 类型绑定原生 Python 对象，读取时也直接得到对象，避免把 JSON 字符串散落到数据库调用中。

1. 用旧版程序将 SQLite 升到版本 26，停止 `web` 和 `worker`，按旧版说明备份整个数据卷。保留原镜像和备份，直到验证完成。
2. 将新版本的 `compose.prod.yml` 复制并覆盖部署目录中的 `compose.yml`，在该目录的 `.env` 设置 `POSTGRES_PASSWORD`，并保持原 Compose 项目名和 `gallery-data` 卷。运行 `docker compose pull` 和 `docker compose up -d --wait postgres`。
3. 对空 PostgreSQL 数据库运行一次导入。不要提前执行 `upgrade`。

   ```sh
   docker compose run --rm web python -m app.migrate import-sqlite /data/gallery.sqlite3
   ```

   命令以只读方式打开 SQLite，在同一个 PostgreSQL 事务中创建表、复制数据、恢复 ID 序列并重建派生索引。失败会回滚；修复问题后可在同一空库重试。非空目标会被拒绝。
4. 成功后在部署目录运行 `docker compose up -d`。检查历史照片、游戏、任务队列和一次新导入，再按 README 的备份流程制作并试恢复新格式备份。

导入不会搬动照片或改写旧数据库。上线前可恢复旧版镜像并重新挂载旧卷；上线后若需回退，应恢复停机时的备份，之后新增的数据不会自动回到 SQLite。生产 schema migration 随新版本应用启动自动执行；升级前仍应按 README 的流程停机备份。
