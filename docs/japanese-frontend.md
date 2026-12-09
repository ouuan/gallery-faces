# 日语帖子前端

日语版是独立构建的只读前端，以 X / Instagram 官方 embed 展示单列帖子时间线，不提供管理后台、反馈、图片下载或页脚。界面语言在构建时确定，不提供运行时语言切换。

## Docker Compose 部署

CI 自动发布镜像 `ghcr.io/ouuan/gallery-faces-ja`，版本标签与中文主镜像一致。

在生产部署目录（已将 [`compose.prod.yml`](../compose.prod.yml) 复制为 `compose.yml`）中，中文服务与 `worker` 保持原配置，额外启用 `ja` profile 即可：

```sh
docker compose --profile ja pull web-ja
docker compose --profile ja up -d
```

- 中文入口：`http://127.0.0.1:8000`
- 日语入口：`http://127.0.0.1:8001`

为两个入口分别配置 HTTPS 域名反向代理即可同时对外提供服务；若仅公开日语站，可只对外代理 `8001`，保留 `8000` 供内部管理使用。外部反向代理与可信代理配置沿用[主部署文档](../README.md#生产部署)。

### 独立运行或从源码构建镜像

日语镜像仅包含静态文件与 Nginx（见 [`deploy/nginx-ja.conf.template`](../deploy/nginx-ja.conf.template)），不包含数据库、`worker` 或后端。环境变量 `BACKEND_URL` 默认为 `http://web:8000`，也可指向其他主机的后端地址（需包含协议与端口，**不带**末尾斜杠或路径）。后端仍需单独运行并同步升级。

从源码单独构建并运行：

```sh
docker build --target japanese -t gallery-faces-ja .
docker run --rm -p 127.0.0.1:8001:80 \
  -e BACKEND_URL=http://your-backend:8000 \
  gallery-faces-ja
```

### 手动构建与自行托管

在 `frontend` 目录下：

- `pnpm dev:ja`：本地启动日语版开发服务器
- `pnpm build:ja`：生成日语版构建产物 `dist-ja`（中文版为 `pnpm build` -> `dist`）

若不使用自带 Nginx 镜像而自行托管 `dist-ja`，需满足三点：

1. 将 `/api` 反向代理至升级后的同一后端。
2. 将 SPA 路由回退到 `index.html`。
3. 启用 Nginx SSI（参考 [`deploy/nginx-ja.conf.template`](../deploy/nginx-ja.conf.template)），以便在初始 HTML 中注入[可配置的 Open Graph 分享标签](./open-graph.md)；普通静态托管不会解析 SSI 指令。

## 名称、筛选与界面用语

- **名称与站点标题**：在中文管理界面的「人物与分组」编辑中可填写日语名称，留空时回退原名（快捷创建人物或分组后可再补充）。站点标题复用现有站点设置。
- **帖子查询与筛选**：页面调用 `/api/v1/posts`，分页前按平台帖子 ID 去重（同一帖子多张图仅展示一次；同图出现在不同帖子时分别展示）。人物筛选沿用公开代表图身份，支持「任一所选人物」或「全部同框」，两种模式均可勾选「選んだ人だけ」（排除其他已识别人物，但允许未知人物）。日期区间包含起点、不含终点；默认排除未检测到人脸的图片。
- **固定 UI 用语**：

| 概念 | 日语用语 |
| --- | --- |
| 帖子 | 投稿 |
| 发布者 | 投稿者 |
| 照片中的人物 | 写真に写っている人物 |
| 筛选 | 絞り込み |
| 未登记数据 | 登録されていません |
| 搜索无结果 | 見つかりません |

## Embed 展示与安全边界

- **前端媒体隔离**：日语版不请求本站图片、头像或下载接口，帖子接口响应也不包含媒体 URL。顶层 CSP（`img-src data:; media-src 'none'`）仅允许内联 SVG favicon，禁止直接加载本站或外站图片与音视频，仅允许官方 embed 域名作为 `frame-src`。帖子媒体由平台跨域 frame 自行加载，不经本站代理；加载失败时仅显示提示、重试按钮与原帖链接，不回退到本站图片。
- **非后端访问控制**：上述限制属于前端展示边界，**不是**后端权限隔离——共享后端仍保留中文版所需的图片与管理 API，不要将日语入口或共享后端视为接口隔离网关。
- **平台行为依赖**：帖子可能因原帖删除、隐私设置、禁止嵌入、网络环境或浏览器限制而无法加载；frame 内部文案及 Instagram 卡片样式由平台决定。网站自身 UI 为日语，帖子原文不做翻译。

## 验证

在 `frontend` 目录构建日语产物并运行专用 Playwright 浏览器测试：

```sh
cd frontend
pnpm build:ja
pnpm run test:e2e:ja
```

专用测试使用受控的平台脚本与跨域 frame，验证手机/桌面布局、加载失败重试及零本地图片请求，不依赖外部平台实时可用性。
