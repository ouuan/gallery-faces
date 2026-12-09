# 链接分享（Open Graph）

在中文管理后台「管理 → 设置 → 链接分享（Open Graph）」中，可分别配置中文前端与日语只读前端的站点级分享卡片。点击「保存设置」后立即生效，无需重启服务或重新构建镜像。

## 配置字段与规则

| 设置项 | 输出标签 | 长度上限 | 留空行为 |
| --- | --- | ---: | --- |
| 分享标题 | `og:title` | 100 字符 | 回退为站点标题 |
| 分享描述 | `og:description` | 500 字符 | 不输出 |
| 预览图 URL | `og:image` | 2048 字符 | 不输出 |
| 站点 URL | `og:url` | 2048 字符 | 不输出 |

其他固定行为与约束：

- **独立配置**：中文与日语前端字段相互独立，不会互相回退。
- **自动输出字段**：`og:type` 固定为 `website`，`og:site_name` 使用站点标题，`og:locale` 分别为 `zh_CN` 与 `ja_JP`。
- **站点级范围**：同一前端下的所有路由共用同一套卡片配置，不会为单张照片或单个帖子单独生成卡片，也不会在留空时自动挑选图库照片。
- **URL 要求**：预览图 URL 与站点 URL 均须为完整的 `http://` 或 `https://` 地址，拒绝相对路径及含用户名/密码的 URL。预览图须可供外部匿名访问；站点 URL 应填写对应前端的公开地址，避免误填内部后端地址。

标签语义遵循 [Open Graph protocol](https://ogp.me/)。

## HTML 注入与部署要求

- **中文前端**：由后端在返回初始 HTML 时直接替换占位符并输出标签，中文 `dist` 应由项目后端提供服务。
- **日语前端**：构建产物保留 SSI 指令，附带的 Nginx 配置（[`deploy/nginx-ja.conf.template`](../deploy/nginx-ja.conf.template)）通过 `/api/v1/site/open-graph?locale=ja` 拉取标签并在返回 HTML 前插入。若自行托管 `dist-ja`，须启用 SSI 并代理 `/api`；普通静态托管或 `vite preview` 不会解析 SSI（参见[日语帖子前端](./japanese-frontend.md)）。
- **缓存与隐私**：两套入口均不依赖浏览器执行 JavaScript；HTML 禁止缓存以确保配置即时生效，静态 `/assets/` 仍长期缓存。日语前端的图片 CSP 保持不变，Open Graph 元数据不会导致访客浏览器主动下载预览图。
- **版本同步与本地开发**：升级时请同步更新后端、中文前端与日语前端镜像。本地开发时 Vite 会从 `API_PROXY_TARGET`（默认 `http://127.0.0.1:8000`）读取标签，后端离线时页面仍可正常加载。

## 部署后验证

部署后可直接用 `curl` 检查初始 HTML 响应，无需打开浏览器：

```sh
curl -fsS https://your-gallery.example/ | grep 'og:'
curl -fsS https://your-japanese-gallery.example/ | grep 'og:'
```

验证要点：

- 响应中应包含实际的 `<meta property="og:...">` 标签。
- HTML 中不应残留 `<!--open-graph-->` 或 `<!--# include ... -->` 占位注释。
- 社交平台与聊天软件通常会自行缓存链接卡片；修改配置后，可能需要在对应平台手动刷新抓取或等待其缓存过期。
