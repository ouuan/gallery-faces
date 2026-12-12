---
name: Gallery Faces
description: 照片档案馆，以照片、人物与来源记录组织浏览和审核。
colors:
  bg: '#f6f7f9'
  panel: '#fff'
  text: '#20242b'
  muted: '#5c6470'
  line: '#dce1e7'
  accent: '#245ec7'
  selection: '#e5edfc'
  bg-dark: '#17191d'
  panel-dark: '#22262c'
  text-dark: '#edf0f4'
  muted-dark: '#b4bdc9'
  line-dark: '#424a56'
  accent-dark: '#85adff'
  selection-dark: '#263b60'
  placeholder: '#68717d'
  placeholder-dark: '#a0a9b5'
  accent-hover: '#1e50ab'
  accent-pressed: '#19438f'
  accent-hover-dark: '#a3c1ff'
  accent-pressed-dark: '#6994e8'
  on-primary: '#fff'
  on-primary-dark: '#000'
  error: '#bd3b3b'
  error-dark: '#ff9292'
  match-mid: '#856500'
  match-mid-dark: '#e4c656'
  success: '#216b42'
  success-dark: '#91d5a8'
  success-bg: '#e5f3e9'
  success-bg-dark: '#20392b'
  history-accent: '#8b4c18'
  history-accent-dark: '#f2b575'
  history-selection: '#fff1de'
  history-selection-dark: '#382b21'
typography:
  title:
    fontFamily: v-sans, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif, "Apple Color Emoji", "Segoe UI Emoji", "Segoe UI Symbol"
    fontSize: 24px
    fontWeight: 700
    lineHeight: 1.4
    letterSpacing: -0.02em
  heading:
    fontFamily: v-sans, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif, "Apple Color Emoji", "Segoe UI Emoji", "Segoe UI Symbol"
    fontSize: 19px
    fontWeight: 700
    lineHeight: 1.6
  section-label:
    fontFamily: v-sans, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif, "Apple Color Emoji", "Segoe UI Emoji", "Segoe UI Symbol"
    fontSize: 16px
    fontWeight: 700
    lineHeight: 1.6
  subheading:
    fontFamily: v-sans, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif, "Apple Color Emoji", "Segoe UI Emoji", "Segoe UI Symbol"
    fontSize: 15px
    fontWeight: 700
    lineHeight: 1.6
  body:
    fontFamily: v-sans, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif, "Apple Color Emoji", "Segoe UI Emoji", "Segoe UI Symbol"
    fontSize: 14px
    fontWeight: 400
    lineHeight: 1.6
  paragraph:
    fontFamily: v-sans, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif, "Apple Color Emoji", "Segoe UI Emoji", "Segoe UI Symbol"
    fontSize: 14px
    fontWeight: 400
    lineHeight: 1.65
  label:
    fontFamily: v-sans, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif, "Apple Color Emoji", "Segoe UI Emoji", "Segoe UI Symbol"
    fontSize: 14px
    fontWeight: 550
    lineHeight: 1.6
  hint:
    fontFamily: v-sans, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif, "Apple Color Emoji", "Segoe UI Emoji", "Segoe UI Symbol"
    fontSize: 13px
    fontWeight: 400
    lineHeight: 1.6
  photo-caption:
    fontFamily: v-sans, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif, "Apple Color Emoji", "Segoe UI Emoji", "Segoe UI Symbol"
    fontSize: 12px
    fontWeight: 400
    lineHeight: 1.6
  photo-title:
    fontFamily: v-sans, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif, "Apple Color Emoji", "Segoe UI Emoji", "Segoe UI Symbol"
    fontSize: 14px
    fontWeight: 550
    lineHeight: 1.6
  button:
    fontFamily: v-sans, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif, "Apple Color Emoji", "Segoe UI Emoji", "Segoe UI Symbol"
    fontSize: 14px
    fontWeight: 400
    lineHeight: 1
  photo-caption-compact:
    fontFamily: v-sans, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif, "Apple Color Emoji", "Segoe UI Emoji", "Segoe UI Symbol"
    fontSize: 11px
    fontWeight: 400
    lineHeight: 1.6
  photo-title-compact:
    fontFamily: v-sans, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif, "Apple Color Emoji", "Segoe UI Emoji", "Segoe UI Symbol"
    fontSize: 13px
    fontWeight: 550
    lineHeight: 1.6
rounded:
  tag: 2px
  photo: 4px
  control: 6px
  container: 8px
  challenge: 12px
spacing:
  '4': 4px
  '6': 6px
  '8': 8px
  '10': 10px
  '12': 12px
  '16': 16px
  '20': 20px
  '24': 24px
  '28': 28px
  '32': 32px
  '36': 36px
components:
  button-primary:
    backgroundColor: '{colors.accent}'
    textColor: '{colors.on-primary}'
    typography: '{typography.button}'
    rounded: '{rounded.control}'
    height: 44px
    padding: 0px 14px
  button-default:
    typography: '{typography.button}'
    rounded: '{rounded.control}'
    height: 44px
    padding: 0px 14px
  button-text:
    textColor: '{colors.accent}'
    typography: '{typography.body}'
    padding: 8px 0px
  input:
    rounded: '{rounded.control}'
    height: 44px
    typography: '{typography.body}'
  tag:
    rounded: '{rounded.tag}'
    height: 28px
    typography: '{typography.body}'
  nav-item:
    textColor: '{colors.muted}'
    rounded: '{rounded.control}'
    padding: 8px 12px
  nav-item-selected:
    textColor: '{colors.accent}'
    backgroundColor: '{colors.selection}'
    rounded: '{rounded.control}'
    padding: 8px 12px
  form-container:
    backgroundColor: '{colors.panel}'
    textColor: '{colors.text}'
    rounded: '{rounded.container}'
    padding: 8px 24px 24px
  photo-card:
    textColor: '{colors.text}'
    padding: 0px
  person-avatar:
    backgroundColor: '{colors.selection}'
    textColor: '{colors.accent}'
    width: 44px
    height: 44px
  button-primary-hover:
    backgroundColor: '{colors.accent-hover}'
  button-primary-pressed:
    backgroundColor: '{colors.accent-pressed}'
  button-primary-hover-dark:
    backgroundColor: '{colors.accent-hover-dark}'
  button-primary-pressed-dark:
    backgroundColor: '{colors.accent-pressed-dark}'
  button-primary-dark:
    backgroundColor: '{colors.accent-dark}'
    textColor: '{colors.on-primary-dark}'
    typography: '{typography.button}'
    rounded: '{rounded.control}'
    height: 44px
    padding: 0px 14px
---

# Design System: Gallery Faces

## Overview

**Creative North Star: 照片档案馆**

照片占据浏览区，人物、发布者和日期紧跟图像。访客从缩略图进入详情，可以查看来源记录、比较版本，也可以沿原帖链接离开图库。灰色画布和细分隔线让不同来源的照片能放在一起看。

整理同一批照片时，界面把空间留给预览和当前决定。管理员沿缩略图条切换记录，在图旁确认人物和来源。浏览与整理共用系统字体、表单控件和浅深主题。

**Key Characteristics:**

- 中性画布承托照片，操作蓝标出链接和当前选择。
- 照片下方保留人物与来源，详情中保留原帖入口。
- 导航随视口收放，照片列数随内容区宽度变化。

## Colors

| 角色 | 浅色 / 深色 | 用法 |
| --- | --- | --- |
| 画布、面板 | `bg`、`panel` 及对应深色值 | 灰色画布贯穿页面，侧栏、表单与详情使用面板色 |
| 正文、次要文字、边线 | `text`、`muted`、`line` | 人物名用正文色，日期和数量用次要文字色，相邻记录用细线分隔 |
| 操作蓝、选中底色 | `accent`、`selection` | 主按钮用实色，当前导航项用浅底配蓝字；照片多选另加勾选标记和轮廓 |
| 状态色 | `error`、`match-mid`、`success`、`success-bg` | 错误提示用红色；匹配分数由红经过赭黄过渡到绿，旁边直接显示三位小数；挑战答对时使用绿色底纹 |
| 史官测验 | `history-accent`、`history-selection` | 在测验区域内用棕色强调当前导航和主操作，深色主题改用浅琥珀色 |

浅色主操作从 #245ec7 过渡到悬停的 #1e50ab 和按下的 #19438f，深色对应 #85adff、#a3c1ff 和 #6994e8。主题选择器提供跟随系统、浅色和深色三项。[全局颜色](../frontend/src/app/style.css) · [Naive UI 主题覆盖](../frontend/src/app/theme-colors.ts)

热力图用蓝色色阶和数量图例表达频次。人物关系图用分组色区分节点，优先采用已配置的颜色，其他组按当前主题分配颜色。[热力图色阶](../frontend/src/heatmap/heatmap.ts) · [分组颜色](../frontend/src/people/group-colors.ts)

**The 数据用色 Rule.** 分组、频次与匹配度各有自己的颜色含义；在同一视图内保留对应的组名、图例或数值。

## Typography

系统无衬线字体承载中文、日文及数字。浏览器中的正文为 14px、行高 1.6；根字号 15px 决定 rem 尺寸。段落行高 1.65，表格、日期、计数和匹配分数使用等宽数字以便对齐。

| 内容 | 字号 / 字重 | 使用位置 |
| --- | --- | --- |
| 页面标题 | 24px / 700 | h1 行高 1.4，字距 −0.02em；挑战标题随宽度缩放 |
| 分区标题 | 19px / 700、16px / 700 | 常规 h2 用 19px，筛选与详情来源标题用 16px |
| 字段和提示 | 14px / 550、13px / 400 | 字段标签比说明更重；表头为 13px / 550 |
| 照片图注 | 人物 14px / 550，元信息 12px / 400 | 照片容器窄于 640px 时分别缩至 13px 和 11px |

长来源正文保留原有换行，URL 可在行内折断。正文超过三行时显示“展开正文”，展开后可收起。[来源正文](../frontend/src/gallery/SourceText.vue)

## Layout

页头吸顶，常规高度 64px。图库外壳按视口分配导航和筛选空间，内层按照片区的可用宽度排图。UnoCSS 的间距单位为 4px；工具常用 8–12px 间隔，字段组之间留 24px。[断点](../frontend/src/shared/breakpoints.ts) · [布局与间距](../frontend/uno.config.ts)

| 视口宽度 | 中文图库 |
| --- | --- |
| <640px | 页面横向留白 16px；菜单与筛选各用左侧抽屉 |
| 640px 至 <768px | 内容内边距 20px；继续使用抽屉 |
| 768px 至 <1000px | 筛选栏宽 210px，顶部图库导航仅显示有无障碍名称的图标 |
| ≥1000px | 筛选栏宽 248px，内容内边距 28px，导航显示图标和文字 |

| 照片容器宽度 | 瀑布流与方形 | 等高排列 |
| --- | --- | --- |
| <640px | 两列，列距 12px | 图高 170px |
| 640px 至 <71rem | 三列，列距 16px | 图高 220px |
| ≥71rem | 四列，列距 16px | 图高 250px |

瀑布流默认按原比例把下一张照片放入最短列，键盘浏览沿文档顺序进行。等高排列完整显示图像，方形布局居中裁切。筛选栏占用空间后，即使视口变宽，照片也可能从三列回到两列。[照片布局](../frontend/src/gallery/Gallery.vue) · [瀑布流定位](../frontend/src/gallery/use-masonry.ts)

管理区内容最宽 1400px。宽度 ≥768px 且高度 >600px 时，192px 管理侧栏独立滚动；同宽的矮窗口改用横向导航，宽度 <768px 时使用抽屉。审核容器达到 58.5rem 后，右侧编辑区宽 336px，左侧预览在距视口顶部 88px 处吸顶。[管理导航](../frontend/src/admin/AdminNavigation.vue) · [审核工作区](../frontend/src/review/Review.vue)

日文帖子页采用单列时间线，外壳最宽 1120px。视口达到 1000px 后才显示 320px 筛选栏；更窄时用日文筛选抽屉，日期标签预留两个字宽。[帖子列表](../frontend/src/posts/Posts.vue) · [筛选表单](../frontend/src/filters/Filters.vue)

## Elevation & Depth

常驻区域用面板色和 1px 分隔线建立边界。照片详情、抽屉和菜单使用 Naive UI 的浮层样式。输入框用焦点光晕标示编辑位置；按钮、链接和原生输入的键盘焦点为 2px 操作色轮廓，通常向外偏移 3px。

异步操作在原位置显示进度。按钮加载时保留文字所占宽度，图库和审核区的加载提示覆盖已有区域。系统开启减少动态效果时，关闭动画、过渡和平滑滚动。[基础交互样式](../frontend/src/app/style.css)

## Shapes

照片圆角 4px，中号输入和按钮 6px，表单面板和桌面详情 8px。人物分组标签用 2px 小圆角，人物列表的参考头像为 44px 圆形；没有参考图或加载失败时显示人物图标并提供对应的无障碍名称。挑战图片使用 12px 圆角。[人物头像](../frontend/src/people/PersonAvatar.vue) · [挑战页面](../frontend/src/games/challenge.css)

## Components

- **导航与筛选。** 当前导航项以选中底色和操作色文字标出。导航抽屉宽度为 `min(288px, 88vw)`，筛选抽屉为 `min(340px, 100vw)`。筛选先编辑草稿，“清空”重置草稿；日期有效时，应用按钮、遮罩或 Esc 均会提交并关闭。无效日期保留在抽屉中供修改。[导航](../frontend/src/app/NavigationMenu.vue) · [筛选抽屉](../frontend/src/filters/FilterDrawer.vue)
- **按钮与输入。** 中号按钮、单行输入、选择器和级联选择器高 44px。主按钮为实色，普通按钮为细描边，清空和展开正文用文字按钮。人物选择可按组浏览或搜索，空列表与无匹配结果分别提示。弹窗里的选择菜单限制高度并可滚动。[组件配置](../frontend/src/App.vue) · [表单样式](../frontend/src/app/style.css)
- **照片卡片与来源。** 图片在上，标题和来源在下。悬停仅把图像亮度降至 94%，选中时额外显示 2px 轮廓和勾选标记。详情中的“平台 · 发布者”打开站内帖子，旁边单独的外链图标打开原帖。日期、尺寸和共同作者可换行。[图库卡片](../frontend/src/gallery/Gallery.vue) · [来源记录](../frontend/src/gallery/PhotoSources.vue)
- **详情与表单弹窗。** 桌面照片详情宽高各比视口少 48px，来源栏宽 340px，在 768–999px 视口收至 280px。更窄时详情占满屏幕，图像区高 55dvh，来源接在图下。普通表单弹窗最宽 560px，两侧至少留 16px，最高 90dvh。[照片详情](../frontend/src/gallery/DetailDialogs.vue)
- **数据与审核。** 热力图同时提供图例和当前日期的照片、帖子数量。审核以横向缩略图条定位当前记录，预览上叠加人脸框，旁边编辑身份与来源。需要比较照片时并排展示两张图。[年度热力图](../frontend/src/heatmap/HeatmapYear.vue) · [审核](../frontend/src/review/Review.vue) · [图片对比](../frontend/src/gallery/ComparisonPair.vue)
- **内容状态。** 空图库居中显示图标、说明与可用操作。请求失败时展示错误与重试入口；照片缺少身份时显示“未知人物”。日文帖子页沿用主题与控件，使用日文加载、空状态和重试文案。[图库](../frontend/src/gallery/Gallery.vue) · [日文帖子页](../frontend/src/posts/Posts.vue)

## Do's and Don'ts

### Do:

- **Do** 同时核对浅色与深色主题中的操作、选中和焦点状态。
- **Do** 在图片旁保留来源入口，让长发布者名、正文与 URL 自然换行。
- **Do** 保留主要控件的 44px 高度，图标按钮提供动作名称。
- **Do** 用数量、文字或标记说明数据与状态，让颜色作为补充。

### Don't:

- **Don't** 在瀑布流或等高排列中裁掉照片边缘。
- **Don't** 用视口宽度替代照片列数或审核双栏的容器查询。
- **Don't** 虚构照片、人物或来源；文档中的几何占位图标明“布局示例”。

## 文案约定

简单文案末尾不要句号
