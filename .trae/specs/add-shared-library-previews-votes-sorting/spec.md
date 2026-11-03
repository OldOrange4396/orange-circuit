# 共享设备库第二批（预览图 / 排序 / 点赞点踩）Spec

## Why

第一批已完成在线共享库的登录、上传、浏览、按设备类型筛选、单件下载。当前列表只有文字，无法在下载前判断零部件长什么样；库多时只能按上传时间排列，无法按热度选择；也没有任何质量反馈机制。

本批在不引入第三方依赖、不假设 HTTPS、兼容旧 `library.db` 的前提下，补齐三项：只读预览图、三种排序、防刷的点赞/点踩与下载计数。

## What Changes

- `设备库网页/store.py`：`libraries` 表新增 `download_count / like_count / dislike_count`，新增 `likes` 表；旧库启动时自动 `ALTER TABLE` / 建表；新增下载计数、投票读写、按字段排序。
- `设备库网页/server.py`：`/api/libraries` 支持 `sort=time|downloads|likes` 并返回计数与 `my_vote`、`has_preview`；新增 `GET /preview/<lib_id>/<index>?size=s|l` 与 `POST /api/vote`；上传接受可选 `previews`；整库/单件**完整写出后**才计数；`config.json` 新增 `preview_dir`；备份包含 `previews/`。
- `app/device_preview.py`（新增）：复用 `canvas.DeviceItem` 离屏渲染，覆盖柜子、端子排 `terminal_template`、控制器/柜子 `pin_template`、单引脚实例；按源矩形等比缩放，不拉伸；生成 640×480 大图与 176×132 缩略图，带体积上限。
- `app/db.py`：`export_library_payload()` 导出连接器/引脚时追加可选 `connector_id / pin_id`，供预览精确匹配模板图形；旧导入端忽略，保持向后兼容。
- `app/shared_library.py`：客户端网络层支持 `sort`、`previews`、`vote`；库表扩为 7 列并增加排序下拉与赞/踩按钮；上传前在 GUI 线程生成预览，失败时降级为无预览上传。
- `设备库网页/index.html`：新增排序下拉、库卡片计数与赞/踩按钮、零部件缩略图、无预览统一占位、只读大图弹层。
- 不改本地设备库结构与现有本地 UI；线上共享库仍只按设备类型分类，不带柜内/柜外维度。

**BREAKING**：无。所有新增字段/接口均为增量，旧客户端、旧网页缓存、旧 `.oclib`、旧数据库继续可用。

## Impact

- Affected specs：在线共享设备库（账号、上传、浏览、下载、备份）。
- Affected code：
  - `设备库网页/store.py`
  - `设备库网页/server.py`
  - `设备库网页/index.html`
  - `app/device_preview.py`（新增）
  - `app/db.py`
  - `app/shared_library.py`

## ADDED Requirements

### Requirement: 旧库平滑迁移与统一占位

系统 SHALL 在启动时自动把旧 `library.db` 升级到新结构，不得因缺列或缺预览目录报错。

#### Scenario: 旧库首次启动
- **WHEN** 使用不含 `download_count / like_count / dislike_count` 列、无 `likes` 表的旧 `library.db` 启动服务
- **THEN** `Store.__init__` 自动补齐三列并创建 `likes` 表与索引，旧记录三项计数为 0
- **AND** `/api/libraries` 正常返回旧库，`my_vote=0`

#### Scenario: 旧库无预览图
- **WHEN** 库上传于第一批、没有 `previews/<lib_id>/` 目录
- **THEN** 该库每个 part 的 `has_preview=false`，网页显示统一灰底「OC」占位，不发起 `/preview` 请求
- **AND** 直接访问 `/preview/<id>/<index>` 返回 404，页面不报错

### Requirement: 预览图生成与只读展示

系统 SHALL 用图形化点位编辑器的同一渲染逻辑生成预览图，保证与图纸/编辑器显示一致，且宽高比不失真。

#### Scenario: 覆盖各类渲染路径
- **WHEN** 上传包含柜子、端子排、控制器、单引脚实例的设备库
- **THEN** 预览生成器分别命中 `part.kind="cabinet"` 柜体路径、`symbol.terminal_template`、`symbol.pin_template`、`pins_shown` 单引脚路径
- **AND** 生成的 PNG 非空，目标宽高比与 `sceneBoundingRect` 一致（误差 ≤1px）

#### Scenario: 网页只读预览
- **WHEN** 登录用户在库卡片展开零部件
- **THEN** 每个有预览的部件行显示 40×30 缩略图
- **AND** 点击缩略图打开只读大图弹层；点击遮罩、✕ 或 Esc 关闭
- **AND** 弹层与缩略图均不触发下载计数

#### Scenario: 预览体积受控
- **WHEN** 一次上传包含大量零部件
- **THEN** 大图/小图分别按 640×480、176×132 生成；单张超过 400KB 时降级为 400×300 / 120×90
- **AND** 预览总量超过 24MB 时停止继续生成，上传仍成功，仅部分部件无预览

### Requirement: 三种排序

系统 SHALL 由服务端统一排序，网页端与桌面客户端都能切换。

#### Scenario: 切换排序
- **WHEN** 用户选择「上传时间 / 下载次数 / 点赞数」
- **THEN** `/api/libraries?sort=time|downloads|likes` 按对应字段降序返回，同值再按 `mtime` 降序
- **AND** 非法 `sort` 回退 `time`；不传 `sort` 时行为与第一批一致

### Requirement: 防刷点赞 / 点踩

系统 SHALL 保证同一用户对同一库最多一票，重复点击不重复计数，可切换、可取消。

#### Scenario: 赞 → 赞 → 踩 → 取消
- **WHEN** 同一用户依次点击赞、赞、踩、再点踩（同值取消）
- **THEN** `(like_count, dislike_count)` 依次为 `(1,0) → (1,0) → (0,1) → (0,0)`
- **AND** `likes` 表中该用户对该库始终只有 0 或 1 行

#### Scenario: 多用户独立计数
- **WHEN** 两个不同用户各点赞一次
- **THEN** `like_count=2`，各自 `my_vote=1`

#### Scenario: 未登录
- **WHEN** 未登录请求 `POST /api/vote`
- **THEN** 返回 401，不写库

### Requirement: 下载次数只在真正完成下载时计数

系统 SHALL 仅在整库或单个零部件文件完整写出后 +1，列表与预览不计数。

#### Scenario: 完整下载
- **WHEN** 客户端/浏览器完整下载一个整库
- **THEN** `download_count` +1
- **WHEN** 完整下载一个零部件
- **THEN** `download_count` +1（每次单件各 +1）

#### Scenario: 中断或未下载
- **WHEN** 只浏览列表、只加载预览图，或下载中途断开
- **THEN** `download_count` 不变

## MODIFIED Requirements

### Requirement: `/api/libraries`
在原有 `id/owner/name/size/mtime/count/mine/parts` 基础上增加：

- 库级：`download_count`、`like_count`、`dislike_count`、`my_vote`（`1/-1/0`）
- 部件级（`parts[]`）：`has_preview`（bool）

原有字段与默认 `time` 排序不变。

### Requirement: 上传 `/api/upload`
请求体新增可选 `previews`：
`[{"index": 0, "small": "<base64 PNG>", "large": "<base64 PNG>"}]`。
不带 `previews` 时请求体与第一批完全一致；预览保存失败不影响上传成功。

## REMOVED Requirements

无。

---

# 追加：产品主页（第三批第 6 条，优先实施）

## Why

当前 `/` 打开即跳登录，页面定位是“设备库工具页”，无法向第一次访问的人介绍产品；域名 `orangecircuit.cloud` 与英文名一致，需要一个能对外展示的门面。设备库功能必须完整保留，只是变成主页上的一个入口。

## What Changes

- `设备库网页/server.py`：`/` 改为公开页面（未登录可访问）；`site_name` 默认改为「橘子电气」，新增 `site_name_en` 默认「OrangeCircuit」；页面模板替换 `{{SITE}}`、`{{SITE_EN}}`、`{{YEAR}}`；登录/注册页继续使用 `site_name`。
- `设备库网页/index.html`：重构为产品主页 + 设备库入口。保留全部原功能（登录态、上传、浏览、下载、单件下载、搜索、排序、赞/踩、预览）与接口路径。
- 不引入任何外部 CDN / 字体 / 图片；LOGO、favicon、功能图标、首屏示意图全部内联 SVG。

## 页面结构与文案

1. 顶部导航：LOGO + 「橘子电气 / OrangeCircuit」；锚点「功能」「设备库」「关于」；主题切换；登录/用户区。
2. 首屏 Hero：
   - 产品名「橘子电气」，英文副标 `OrangeCircuit`；
   - 宣传语：「让电气图纸，画得更快、更清楚。」
   - 说明：「橘子电气是一套面向电气设计的绘图工具：图形化点位编辑、EPLAN 式连线、端子排与控制器点位、PDF/DXF 导出，还能共享设备库。」
   - 主按钮「进入设备库」（未登录跳 `/login`，已登录滚动到 `#library`）；次按钮「了解功能」（锚点到 `#features`）。
   - 右侧内联 SVG 图纸示意（网格、连续折线、端子块、点位）。
3. 功能区块（每项含短说明 + 「截图待补」占位框）：
   - 图形化点位编辑：拖拽点位、实时预览，符号与图纸一致。
   - 连续折线 / 并线 / 跨接：EPLAN 式正交走线，跨接点自动半弧。
   - 端子排 / 控制器点位：多插头、多层端子排与控制器点位逐页排布，单引脚可独立成图。
   - 导出 PDF / DXF：图框、元件列表、点击跳转，便于交付。
   - 共享设备库：多人上传、按设备类型筛选、单件下载，支持预览、排序、点赞。
4. 设备库区块 `#library`：未登录显示登录引导卡片（不自动跳转）；已登录显示原有上传、搜索、排序、列表、预览、赞/踩、下载、删除。
5. 关于区块：制作人「老橘」+ 一句话简介。
6. 页脚：`© {{YEAR}} 老橘 · 橘子电气 OrangeCircuit`，备案号占位「备案号待补充」。

## ADDED Requirements

### Requirement: 未登录可浏览主页
系统 SHALL 允许未登录访问 `/` 并看到完整主页；设备库数据接口仍需登录。

#### Scenario: 首次访问
- **WHEN** 未登录用户打开 `http://<host>:8765/`
- **THEN** 返回主页 HTML（200），不跳转 `/login`
- **AND** 「进入设备库」跳转 `/login`；设备库区块显示登录引导

#### Scenario: 已登录访问
- **WHEN** 已登录用户打开 `/`
- **THEN** 导航显示用户名与退出，「进入设备库」滚动到 `#library`，列表正常加载

### Requirement: 产品名集中配置
系统 SHALL 从 `config.json` 的 `site_name` / `site_name_en` 读取产品名，页面标题、导航、页脚、登录/注册页统一使用。

#### Scenario: 修改产品名
- **WHEN** 修改 `site_name` 为其它名称并重启
- **THEN** 全站中文产品名同步变化，无需改 HTML

### Requirement: 深色模式与移动端
系统 SHALL 跟随系统深色偏好，并允许手动切换；390px 宽度下导航、首屏、功能卡、设备库卡片均可用。

#### Scenario: 深色模式
- **WHEN** 系统为深色或用户点击主题按钮
- **THEN** 背景、卡片、文字、边框切换为深色变量，橙色强调色保持可读
- **AND** 选择保存在 `localStorage`，刷新后保持

### Requirement: 原功能不丢失
系统 SHALL 保留第一批/第二批全部设备库功能与接口路径。

#### Scenario: 登录后完整流程
- **WHEN** 用户登录后进入设备库
- **THEN** 可上传、搜索、切换排序、展开预览大图、赞/踩、整库下载、单件下载、删除自己的库

## 取舍与风险

- 截图为设计占位（标注「截图待补」），待后续替换真实截图。
- 备案号、产品名变更均为文本占位，集中在配置/页脚一处。
- 不假设 HTTPS；主页仍按 `http://118.89.24.62:8765` 工作。

---

# 追加：用户头像（网页端与客户端共用）

## Why

登录后只能看到用户名，无法快速识别上传者；网页端与桌面客户端也没有个人资料入口。头像作为同一份资料在两端共用，可提升共享设备库的可辨识度，并为后续个人资料扩展留出位置。

## What Changes

- `设备库网页/store.py`：`users` 表新增 `avatar TEXT NOT NULL DEFAULT ''`（存文件名），`_ensure_columns()` 平滑补齐；新增 `set_avatar()`；`set_password_hash()` 改密时保留头像/邮箱/角色。
- `设备库网页/server.py`：新增 `GET/POST /api/profile`、`GET /avatar/<username>?size=s`；`/api/session`、`/api/libraries` 增加 `avatar_url` / `owner_avatar`；`CONFIG_DEFAULTS` 新增 `avatar_dir: "avatars"`；备份包含 `avatars/`。
- `设备库网页/index.html`：导航右上角头像按钮；个人资料弹层（预览、居中裁方形、2MB 预检、更换）；库卡片上传者显示头像+昵称，无头像用用户名哈希配色首字母。
- `app/shared_library.py`：登录后在账号区显示头像并提供「更换头像」；上传前 2MB/扩展名/可解码预检，居中裁 256 后走同一接口；本地 `~/.orangecircuit/avatars/` 缓存 + `.ver` 版本，未变化不重下。

## ADDED Requirements

### Requirement: 头像存储与接口

系统 SHALL 为每个用户保存一份 256×256 方形头像与 64×64 小图，并提供读取与上传接口。

#### Scenario: 上传头像
- **WHEN** 已登录用户向 `POST /api/profile` 提交 `{"image_b64": "..."}`
- **THEN** 服务端校验大小 ≤2MB、扩展/真实图片头（PNG/JPEG/WebP）、解码成功
- **AND** 居中裁成方形并输出 `avatars/<key>_256.png`、`<key>_64.png`，返回 `ok + avatar_url`

#### Scenario: 读取头像
- **WHEN** 已登录用户请求 `GET /avatar/<username>`（`?size=s` 取 64）
- **THEN** 返回 `image/png` 且 `Cache-Control: private, max-age=86400`
- **AND** 用户无头像返回 404，前端回退占位，不报错

### Requirement: 旧库与旧用户兼容

系统 SHALL 在旧 `library.db` 上平滑新增 `avatar` 字段，旧用户无头像时正常显示占位。

#### Scenario: 旧库迁移
- **WHEN** 用无 `avatar` 列的旧库启动
- **THEN** `ALTER TABLE users ADD COLUMN avatar TEXT NOT NULL DEFAULT ''` 成功，旧用户 `avatar_url=""`，列表与登录正常

### Requirement: 两端共用与缓存

网页端与桌面客户端 SHALL 使用同一份头像数据，客户端不得每次启动重复下载。

#### Scenario: 客户端缓存
- **WHEN** 客户端已缓存某用户头像且服务端 `avatar_url` 版本未变
- **THEN** 直接读取本地缓存，不发起下载
- **AND** 上传新头像后版本变化，重新拉取并更新缓存

### Requirement: 安全校验

系统 SHALL 阻止路径穿越与脚本注入。

#### Scenario: 非法上传
- **WHEN** 提交超大文件、伪造图片头、非白名单类型或含路径字符的用户名
- **THEN** 返回 400/404，不写入 `avatars/`，不覆盖其他用户头像
