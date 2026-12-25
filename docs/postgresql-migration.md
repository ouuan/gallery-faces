# 从 SQLite 迁移到 PostgreSQL 18

当前版本只支持 PostgreSQL。仍在使用 SQLite 的图库需要先用旧版升级到 SQLite schema 26，再用支持导入的版本迁入 PostgreSQL 18。

已经使用 PostgreSQL 的图库请跳过 SQLite 导入。如果旧版后台迁移尚未完成，先让原版本的 `web` 和 `worker` 完成处理，再按 [README 常规升级](../README.md#常规升级)。不要用下方的中间版本降级现有 PostgreSQL 数据库。

以下命令在生产部署目录执行。全程保持 Compose 项目名、`gallery-data` 卷和额外挂载不变。每次更换配置时只保留一个生效的 Compose 文件，避免旧的 `compose.yaml` 优先于 `compose.yml`。仓库根目录的 `compose.yml` 仅用于开发。

## 1. 停机备份并升级 SQLite

停止 `web` 和 `worker`，按[旧版备份流程](https://github.com/ouuan/gallery-faces/blob/af0f27aa0afd7bf161411cfe7226108abc375243/README.md#备份与恢复)完整备份数据卷，另行备份独立挂载的媒体目录。保留原镜像、配置和备份，验收前暂停外部访问。

使用 [af0f27a 的部署配置](https://github.com/ouuan/gallery-faces/blob/af0f27aa0afd7bf161411cfe7226108abc375243/compose.yaml)，将 `web` 和 `worker` 的 `image` 均固定为：

```yaml
image: ghcr.io/ouuan/gallery-faces:sha-af0f27aa0afd7bf161411cfe7226108abc375243
```

单独运行初始化，确认输出的数据库版本为 `26`。这一步也会将尚未迁移的旧 Cookie 文件导入下载账号，并清理旧文件。如果找不到已有数据库，请先核对卷和项目名。

```sh
docker compose run --rm --no-deps web python -c '
from app import db
if not (db.DATA / "gallery.sqlite3").is_file():
    raise SystemExit("Missing /data/gallery.sqlite3")
db.init()
with db.connect() as conn:
    print(conn.execute("SELECT version FROM schema_version").fetchone()[0])
'
```

## 2. 导入空的 PostgreSQL 数据库

换用 [1b3ae0b 的生产配置](https://github.com/ouuan/gallery-faces/blob/1b3ae0b1f7def86d21a969906f0847121b9c57a2/compose.prod.yml) 作为 `compose.yml`，在 `.env` 中新增独立的强随机 `POSTGRES_PASSWORD`。将 `web` 和 `worker` 的 `image` 均固定为：

```yaml
image: ghcr.io/ouuan/gallery-faces:sha-1b3ae0b1f7def86d21a969906f0847121b9c57a2
```

仅启动数据库。导入前不要启动应用或运行 `app.migrate upgrade`，否则自动建表会使目标库不再为空。以下导入命令只在指定的中间版本中执行。

```sh
docker compose up -d --wait postgres
docker compose run --rm web python -m app.migrate import-sqlite /data/gallery.sqlite3
```

导入器只读打开 SQLite，在一个 PostgreSQL 事务中建表、复制数据、恢复自增序列并重建分组索引。导入失败会回滚，排除原因后可对空库重试。若提示目标库非空，先核实是否已导入成功或连到了其他图库，保留已有数据。

## 3. 运行中间版本并验收

导入成功后保持镜像版本不变，启动两个服务。启动时会补齐可读取的媒体哈希和原图文件名，随后 worker 在后台转换旧展示图、JPEG 缩略图和未压缩的查重特征。

```sh
docker compose up -d web worker
docker compose logs web worker
```

在此版本上用以下查询检查剩余工作量。大图库需等待后台处理，重复查询可观察进度。

```sh
docker compose exec -T postgres psql -U gallery -d gallery <<'SQL'
SELECT count(*) FILTER (WHERE NOT hidden AND display_mode = 'legacy') AS old_displays,
       count(*) FILTER (WHERE thumbnail_format = 'jpeg') AS jpeg_thumbnails,
       count(*) FILTER (WHERE NOT hidden AND
           (image_sha256 IS NULL OR thumbnail_sha256 IS NULL OR original_filename IS NULL)) AS missing_metadata
FROM images;
SELECT count(*) AS uncompressed_features FROM duplicate_features WHERE NOT compressed;
SQL
```

若计数长期不变，检查日志、挂载和文件权限。补回缺失文件后重启中间版本重试。缺少可验证原图时，部分旧展示图可能无法转换。新版仍可读取旧展示图、JPEG 缩略图（包括回收站）和未压缩特征，但不会继续批量转换或补齐哈希。

核对照片数量、人物筛选、原图下载、回收站预览、下载账号和任务历史。确认无误后停止 `web`、`worker`，保持 `postgres` 运行，按 [README 备份流程](../README.md#备份)制作 PostgreSQL 和媒体的联合备份，暂不重启应用。

## 4. 升级或回退

换回当前的 [`compose.prod.yml`](../compose.prod.yml)，解除两个应用镜像的版本固定，按 [README 常规升级](../README.md#常规升级)拉取镜像并启动服务。首次启动会自动应用剩余的 PostgreSQL 迁移。再次核对图库后恢复外部访问。

如需回退到 SQLite，停止服务，恢复迁移前的完整备份、配置及镜像。中间版本可能已更新媒体文件，单独切换镜像无法恢复原状态。迁入 PostgreSQL 后的新增数据不会自动回写 SQLite。
