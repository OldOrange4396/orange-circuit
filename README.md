# 橘子电气 OrangeCircuit

![OrangeCircuit](logo.png)

面向电气成套设计的 Windows 桌面绘图软件：**原理图、线束图、开孔图、柜内布局图** 在同一套工程（`.ocdb`）里打通，配合设备库、图库与在线更新，完成从设计到出图交付的完整流程。

当前版本：**0.1.2**（2026-11-28）

## 功能概览

- **原理图**：设备库与零部件、插头/引脚放置、导线绘制、线号标注、跨接点、查找与交叉引用、出图前检查（ERC）、BOM 导出、PDF / DXF 导出。
- **线束图**：图纸管理、插头卡片与表格、电缆绘制、分段与长度、连接点标注、线号与原理图同步、PDF / DXF / XLSX 导出。
- **开孔图**：柜体与柜壳设置、面选择、孔型与自定义孔、DXF 孔导入、孔位列表与阵列、标注定位、三维预览、PDF / DXF 导出。
- **柜内布局**：版面与板面设置、导轨/线槽/端子、零部件放置与对齐、跨版面跳转、三维预览、图片 / DXF / STP 导入、PDF / DXF 导出。
- **其他**：参考文件、图纸多语言（中文 / English）、项目资料一键打包导出、`.ozip` 设置备份迁移、在线更新。
- **配套服务**：`设备库网页` 提供共享设备库与共享图库的 Web 服务，支持账号管理、审核、附件上传与站点内容维护。

## 技术栈

| 组件 | 用途 |
| --- | --- |
| Python 3.10+（推荐 3.12） | 运行环境 |
| PySide6 | 桌面界面 |
| ezdxf | DXF 读写与导出 |
| PyMuPDF | PDF 导出与预览 |
| openpyxl | Excel / BOM 导出 |
| cadquery-ocp-novtk（OCP） | STEP 解析与三维预览 |
| libredwg（`app/assets/libredwg`） | DWG 转 DXF 预览 |
| 标准库 `http.server` + SQLite | 共享设备库 Web 服务（零第三方依赖） |

## 目录结构

```text
main.py                 程序入口
app/                    桌面端 UI 与业务模块（原理图、线束、开孔、柜内布局、更新等）
app/assets/             内置素材（线端子 STP、libredwg）
设备库网页/             共享设备库 / 共享图库 Web 服务（server.py、store.py、前端页面）
图库/                   符号与图片素材库
通用设备库.ocdb         默认设备库
installer/              打包脚本与 Inno Setup 安装脚本
docs/                   使用说明、发版与在线更新文档
启动.ps1 / 启动.bat     源码运行启动脚本
release/                打包输出（已在 .gitignore 中排除）
```

## 快速开始

环境：Windows 10/11，Python 3.10 及以上。

```powershell
pip install -r requirements.txt
python main.py
```

也可以直接双击 `启动.ps1` 或 `启动.bat`。

首次使用：启动后在起始页新建工程（扩展名 `.ocdb`），再通过「设备库 → 新建零部件…」维护自己的设备库。详细步骤见 [使用说明](docs/使用说明.md)。

## 打包与发版

1. 修改 [app/__init__.py](app/__init__.py) 中的 `APP_VERSION` 与 `APP_BUILD_DATE`。
2. 在仓库根目录执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File installer\build_release.ps1
```

3. 产物在 `release/`：安装程序、图库压缩包、`version.json`、`SHA256SUMS.txt`。

安装包特性：

- 单用户安装到 `%LOCALAPPDATA%\OrangeCircuit`，升级不需要管理员权限。
- 固定 `AppId`，新版本会识别旧版本并原地覆盖。
- 只覆盖程序文件；`图库`、`通用设备库.ocdb`、模板与用户设置升级时保留。

## 在线更新

客户端启动 4 秒后静默检查更新，发现新版本才提示；下载安装包后校验大小与 SHA-256，等待主程序退出再静默安装。

- 版本清单：`https://orangecircuit.cloud/updates/version.json`
- 发版流程、服务器 nginx 静态配置与常见问题见 [发版与在线更新](docs/发版与在线更新.md)

## 共享设备库网页

`设备库网页/server.py` 仅依赖 Python 标准库，启动后浏览器访问即可：

```powershell
python server.py        # Windows 也可运行 start.bat
```

默认监听 `0.0.0.0:8765`，提供账号管理、共享设备库、共享图库审核、站点内容编辑、附件上传、每日备份等功能；数据存放在 SQLite（`data/library.db`）。

部署方式：

- Windows 服务器：`设备库网页/deploy/deploy_windows.ps1`（计划任务开机自启、防火墙、自检）
- Docker：`设备库网页/docker-compose.yml`

注意：`config.json`、`data/`、`uploads/`、`logs/` 等含敏感信息或运行时数据，已在 `.gitignore` 中排除，请勿提交。

## 文档

- [使用说明](docs/使用说明.md)：原理图、线束图、开孔图、柜内布局与交付流程
- [发版与在线更新](docs/发版与在线更新.md)：版本清单、安装包上传、nginx 静态配置与排查

## 反馈

官网：<https://orangecircuit.cloud>
