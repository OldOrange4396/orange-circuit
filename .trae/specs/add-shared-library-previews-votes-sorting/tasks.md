# Tasks

- [x] 任务 1：`store.py` 数据结构迁移与计数/点赞能力
  - [x] 1.1 `SCHEMA` 中 `libraries` 增加 `download_count / like_count / dislike_count`（`INTEGER NOT NULL DEFAULT 0`），新增 `likes` 表（`PRIMARY KEY(library_id, username)`、`value INTEGER`、`mtime INTEGER`）与 `idx_likes_library`
  - [x] 1.2 `Store.__init__` 在 `executescript` 后调用 `_ensure_columns()`：读 `PRAGMA table_info(libraries)`，缺列逐列 `ALTER TABLE ... ADD COLUMN ... DEFAULT 0`，然后提交
  - [x] 1.3 `_lib_from_row` 返回三计数（`int(... or 0)`）；`libraries(sort="time")` 按 `time→mtime / downloads→(download_count,mtime) / likes→(like_count,mtime)` 降序，未知值回退 `time`
  - [x] 1.4 新增 `increment_download(lid)`，失败静默（不阻断下载响应）
  - [x] 1.5 新增 `votes_for(username)`（`{lid: -1/1}`）与 `set_vote(lid, username, value)`：0=删除、无记录=插入、有记录=更新；随后聚合 `SUM` 回写 `like_count/dislike_count`，返回 `{"like_count","dislike_count","my_vote"}`
  - [x] 1.6 `delete_library(lid)` 同步删除该库全部 `likes`
  - [x] 1.7 `add_library / replace_libraries / migrate_from_json` 保持旧字段写入，新列默认 0

- [x] 任务 2：`server.py` 排序、预览、投票、下载计数、配置与备份
  - [x] 2.1 `CONFIG_DEFAULTS` 增加 `preview_dir: "previews"`；`load_config()` 解析并 `makedirs`；提供预览目录绝对路径解析
  - [x] 2.2 `public_library(entry, user)` 增加三计数、`my_vote`；`/api/libraries` 读 `sort` 参数，调用 `Store.libraries(sort)` 后过滤，再标记每个 part 的 `has_preview`
  - [x] 2.3 新增 `save_previews(lid, items, part_count)`：校验 index 范围、base64 strict 解码、PNG 头 `\x89PNG\r\n\x1a\n`、单张 ≤400KB、整包解码 ≤32MB；先写 `.tmp` 再 `os.replace`；非法条目跳过并打印警告，不影响上传
  - [x] 2.4 新增 `preview_indices(lid)` 进程内缓存；上传/删除时失效；缺失目录返回空集合
  - [x] 2.5 新增 `GET /preview/<lib_id>/<index>`：登录校验；`size=l` 默认，`size=s` 缩略图；读 `previews/<lib_id>/<index>_{s|l}.png`；200 返回 `image/png` 且 `Cache-Control: private, max-age=86400`；不存在 404
  - [x] 2.6 新增 `POST /api/vote`：校验 `id` 存在、`value ∈ {1,-1,0}`；调用 `Store.set_vote`；返回 `ok + like_count + dislike_count + my_vote`；未登录 401，非法参数 400
  - [x] 2.7 下载计数：`_download(...)` 仅在 `_send` 完整写出且无异常后调用 `increment_download(lid)`；整库 `/library/<id>` 与单件 `/part/<id>/<index>` 均传 `lid`；异常/断开不计数
  - [x] 2.8 `do_POST /api/upload`：上传成功后若请求含合法 `previews`，调用 `save_previews`；无 `previews` 或保存失败保持上传成功返回结构
  - [x] 2.9 `remove_library` 同步删除 `previews/<lid>` 目录；`create_backup()` 的 tar 加入 `previews`（arcname=`previews`，不存在则跳过）

- [x] 任务 3：新增 `app/device_preview.py` 离屏渲染
  - [x] 3.1 `render_device_image(device, max_w, max_h, connector_id=None, pins_shown=None) -> QImage`：构造 `part={"name","kind":"cabinet"|"device","connector_id"}`、`element={"x":0,"y":0,"rotation":0,"connector_id","pins_shown"(JSON 字符串)}`，`QGraphicsScene + DeviceItem`，`scene.render(painter, QRectF(0,0,w,h), rect, KeepAspectRatio)`，白底 + 抗锯齿，结束后 `removeItem`
  - [x] 3.2 目标尺寸按 `sceneBoundingRect().adjusted(-8,-8,8,8)` 等比计算：`scale=min(max_w/w, max_h/h)`，不得先用 `scaled()` 拉伸
  - [x] 3.3 `_preview_target(device)`：terminal 取第 1 个 connector（单引脚→`pins_shown=[pin_id]`，多引脚→整插头）；controller 且 symbol 含 `pin_template` 同规则；cabinet 有 `pin_template` 按 connector，否则整柜；其他整件
  - [x] 3.4 合成 ID：`.oclib` 缺 `connector_id/pin_id` 时，按连接器顺序补 `id` 并把 `symbol.pins[].pin_id` 重映射到合成 pin_id；深拷贝 device，不修改原对象
  - [x] 3.5 `build_previews(devices, max_total_bytes=24MB, on_progress=None)`：逐件生成大图/小图；单张 >400KB 时降级 400×300 / 120×90；累计超限停止；返回 `[{"index","small","large"}]`
  - [x] 3.6 全部 Qt 对象在调用线程创建（仅 GUI 线程调用），不跨线程

- [x] 任务 4：`app/db.py` 导出补充连接器/引脚 ID
  - [x] 4.1 `export_library_payload()` 的 `conns.append` 增加 `"connector_id": c["id"]`，`pins` 每项增加 `"pin_id": p["id"]`
  - [x] 4.2 确认 `import_library()` 忽略未知字段，导入旧/新 `.oclib` 均不受影响

- [x] 任务 5：`app/shared_library.py` 客户端与界面
  - [x] 5.1 `SharedClient.libraries(q="", sort="time")` 用 `urlencode` 拼 `sort/q`；`upload(path, progress=None, previews=None)` 在 payload 增加 `previews`（空则不写）；新增 `vote(lid, value)` 调 `/api/vote`
  - [x] 5.2 搜索行增加「排序」下拉（上传时间 / 下载次数 / 点赞数），切换立即 `_refresh()`，请求带 `sort`
  - [x] 5.3 库表扩为 7 列：设备库 / 上传者 / 上传时间 / 大小 / 零部件 / 下载 / 点赞；`_fill_libraries` 填计数
  - [x] 5.4 操作行增加「赞 N」「踩 M」按钮，选中库后启用；点击规则：当前 `my_vote` 等于点击值→发 0（取消），否则发该值（切换）；结果回写 `self._libraries` 并刷新；`sort=="likes"` 时重新 `_refresh()`
  - [x] 5.5 上传预览：`_choose_upload_local` 与 `_choose_upload` 在 GUI 线程调用 `build_previews`，状态栏显示「正在生成预览图… done/total」；生成失败/解析失败时提示并继续无预览上传；`_upload_batch(paths, previews_map=None)` 逐文件附带预览，失败重试沿用原逻辑
  - [x] 5.6 本批桌面端不做预览展示，只做排序与赞/踩

- [x] 任务 6：`设备库网页/index.html` 网页端
  - [x] 6.1 工具栏增加排序 `<select id="sort">`（time/downloads/likes），`load()` 请求带 `sort`，切换后重新拉取
  - [x] 6.2 库卡片元信息追加「下载 N · 赞 M · 踩 K」，操作区增加「赞 N」「踩 K」按钮；已投票状态高亮；点击按同值取消/异值切换调 `/api/vote`，就地更新计数；`sort=="likes"` 时重新 `load()`
  - [x] 6.3 零部件行名称前显示 40×30 缩略图（`/preview/<lib>/<index>?size=s`）；`has_preview=false` 显示统一灰底「OC」占位且不发请求
  - [x] 6.4 点击缩略图打开只读大图弹层（`?size=l`，`onerror` 回退 `?size=s`），显示名称/型号/类型；点击遮罩、✕、Esc 关闭；弹层不触发下载
  - [x] 6.5 新增文案与动态内容全部走 `esc()`，不引入第三方库，不改变现有上传/下载/删除流程

- [x] 任务 7：编译、冒烟与端到端验证
  - [x] 7.1 `python -m py_compile 设备库网页/store.py 设备库网页/server.py app/device_preview.py app/shared_library.py app/db.py` exit 0
  - [x] 7.2 `python tests/smoke_test.py` 输出 `smoke test OK` 且 exit 0
  - [x] 7.3 旧库迁移实测：手工建无三列、无 `likes` 的旧表 + 1 条记录，启动 `Store` 后断言列/表存在、计数为 0、可正常列出
  - [x] 7.4 离屏预览实测：用 `QT_QPA_PLATFORM=offscreen` 生成 simple / terminal / controller / cabinet / 单引脚预览，断言 PNG 非空、宽高比与 `sceneBoundingRect` 一致（≤1px）、体积上限生效
  - [x] 7.5 服务端联调（临时目录 `_tmp_b2`、端口 18766）：旧库迁移、预览上传与 404 占位、三种排序与非法回退、防刷序列、两用户计数、下载计数（列表/预览不增、整库/单件各 +1、中断不计）、未登录 401
  - [x] 7.6 清理 `_tmp_b2` 与临时服务进程，输出中文 Markdown 汇报（操作方式、改动文件、验证结果、未做/取舍）

- [x] 任务 8：`server.py` 产品名配置与主页公开访问
  - [x] 8.1 `CONFIG_DEFAULTS` 的 `site_name` 改为「橘子电气」，新增 `site_name_en: "OrangeCircuit"`
  - [x] 8.2 `site_name()` 回退值改「橘子电气」；新增 `site_name_en()` 回退 `OrangeCircuit`
  - [x] 8.3 `/` 与 `/index.html` 的返回移到 `_require_login` 之前，未登录可访问；替换 `{{SITE}}`、`{{SITE_EN}}`、`{{YEAR}}`
  - [x] 8.4 登录/注册页仍使用 `__SITE__`，`/api/*` 鉴权不变

- [x] 任务 9：`index.html` 重构为产品主页（保留设备库全部功能）
  - [x] 9.1 顶部导航：内联 SVG LOGO、`{{SITE}} / {{SITE_EN}}`、锚点「功能/设备库/关于」、主题切换、登录/用户区
  - [x] 9.2 首屏 Hero：产品名、宣传语、说明、两个按钮、内联 SVG 图纸示意
  - [x] 9.3 功能区块 5 张卡片（图形化点位、连续折线/并线/跨接、端子排/控制器、PDF/DXF、共享设备库），每张含「截图待补」占位框
  - [x] 9.4 设备库区块：未登录显示登录引导（不自动跳转）；已登录保留上传、搜索、排序、列表、预览、赞/踩、下载、删除
  - [x] 9.5 关于区块（制作人 老橘）与页脚（© 年份 + 备案号占位）
  - [x] 9.6 深色模式（跟随系统 + 手动切换 + localStorage）与 390px 移动端布局
  - [x] 9.7 favicon 内联 data URI；不引外部 CDN/字体/图片
  - [x] 9.8 保留原 JS 行为与接口路径：`/api/libraries`、`/api/upload`、`/api/vote`、`/api/delete`、`/library/`、`/part/`、`/preview/`

- [x] 任务 10：主页验证
  - [x] 10.1 未登录 `GET /` 返回 200 主页、不跳转；「进入设备库」指向 `/login`
  - [x] 10.2 登录后主页显示用户名、设备库列表、排序/赞踩/预览/下载可用
  - [x] 10.3 390px 宽度与深色模式截图级检查（无横向溢出、导航/首屏/卡片可读）
  - [x] 10.4 `python -m py_compile 设备库网页/server.py` exit 0；原有 `store.py`/客户端编译与冒烟仍通过
  - [x] 10.5 清理 `_tmp_b2` 与临时服务进程

- [x] 任务 11：`store.py` / `server.py` 头像服务端
  - [x] 11.1 `users` 增加 `avatar TEXT NOT NULL DEFAULT ''`，`_ensure_columns()` 平滑补列；`_user_from_row` 返回 `avatar`；新增 `set_avatar()`；改密保留头像
  - [x] 11.2 `CONFIG_DEFAULTS` 新增 `avatar_dir: "avatars"`，`load_config()` 的 `global` 补齐 `AVATAR_DIR` 并 `makedirs`
  - [x] 11.3 新增 `GET /api/profile`、`POST /api/profile`（base64 strict、≤2MB、magic 校验、Pillow 居中裁方形、256/64 PNG 原子写）
  - [x] 11.4 新增 `GET /avatar/<username>?size=s|l`：登录校验、`private, max-age=86400`、无头像 404
  - [x] 11.5 `public_library()` 增 `owner_avatar`；`/api/session`、`/api/libraries` 返回 `avatar_url`；备份包含 `avatars/`

- [x] 任务 12：`index.html` 网页端头像
  - [x] 12.1 导航右上角头像按钮（`#userAvIni` + `#userAvImg` 失败回退）
  - [x] 12.2 个人资料弹层：选图 2MB/类型预检、canvas 居中裁方预览、保存 `POST /api/profile`、人话错误
  - [x] 12.3 登录/登出/刷新同步头像；库卡片上传者显示头像+昵称，无头像用用户名哈希配色首字母

- [x] 任务 13：客户端头像与验证
  - [x] 13.1 `SharedClient.profile / upload_avatar / fetch_avatar / _binary` 走同一接口
  - [x] 13.2 账号区头像 28×28 + 「更换头像」；2MB/扩展名/QImage 预检、居中裁 256、临时 PNG 上传
  - [x] 13.3 本地缓存 `~/.orangecircuit/avatars/<sha1>.png + .ver`，版本一致不重下；登出复位占位
  - [x] 13.4 验证：`verify_avatar.py`、`check_avatar_ui.py`、`verify_client_avatar.py`、`verify_desktop_widget.py` 全部 PASS；旧库迁移实测；390px/深色截图检查

# Task Dependencies

- 任务 2 依赖任务 1（表结构与 `Store` 方法）。
- 任务 3 与任务 1/2 独立，可并行；任务 5.5 依赖任务 3。
- 任务 4 独立，但 3.4 的精确模板匹配依赖它（可先按合成 ID 兜底）。
- 任务 5 依赖任务 2（新接口/字段）。
- 任务 6 依赖任务 2（新接口/字段）。
- 任务 7 必须在任务 1–6 全部完成后执行。
