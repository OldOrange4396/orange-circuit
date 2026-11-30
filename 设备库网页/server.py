"""设备库共享网页：自助注册（邮箱验证码）+ 按用户共享设备库，可按单个零部件下载。

零依赖（仅 Python 标准库）。启动后在浏览器打开页面即可：
    python server.py            # Windows 也可用 start.bat
    ./start.sh                  # Linux / macOS 一键启动
默认监听 0.0.0.0:8765；局域网内同事用本机 IP 访问，放到公网后互联网也可访问。

配置文件 config.json（首次启动自动生成，路径、端口、HTTPS、邮箱、备份都在里面）：
    "host": "0.0.0.0", "port": 8765
    "site_base_url": "https://orangecircuit.cloud"   # 对外地址；留空按 Host 推导
    "redirect_http_port": 80         # 额外开 80 端口 301 跳到 HTTPS；0 关闭
    "data_dir": "data",              # SQLite 与迁移备份
    "db_path": "data/library.db"
    "upload_dir": "uploads"
    "max_upload_mb": 120
    "max_attachment_mb": 5            # 单个零部件附件上限；超限客户端预检 + 服务端 413
    "session_minutes": 720
    "https": {"enabled": true, "cert": "server.crt", "key": "server.key"}
    "smtp": {"host": "smtp.163.com", "port": 465, "ssl": true,
             "user": "你的邮箱@163.com", "password": "邮箱授权码",
             "sender": "你的邮箱@163.com", "sender_name": "设备库共享中心"}
    "register_open": false             # 默认关闭自助注册，账号由管理员后台分配
    "backup": {"enabled": true, "dir": "backups", "keep_days": 14, "hour": 3}
    "debug_show_code": false         # 仅本地自测，上线必须 false

数据目录：
    data/library.db   SQLite（账号 + 设备库索引；升级时自动导入旧 users.json/libraries.json）
    uploads/          上传的 .oclib 文件（按库 id 命名，不覆盖）
    backups/          每日定时备份（library.db + uploads + config.json 的 tar.gz）
    logs/access.log   访问日志（超过 20MB 自动轮转一次）

命令行：
    python server.py adduser <账号> <密码>     # 新增账号或重置密码
    python server.py passwd <账号> <新密码>
    python server.py deluser <账号>
    python server.py listusers
    python server.py backup                    # 立即备份一次

部署：deploy/oclibrary.service（systemd）、Dockerfile + docker-compose.yml。
公网 / HTTPS：把证书放到本目录（server.crt + server.key），或用环境变量
LIB_CERT / LIB_KEY 指定路径，服务会自动切换为 HTTPS。
"""
import base64
import hashlib
import hmac
import html
import io
import ipaddress
import json
import os
import re
import secrets
import shutil
import smtplib
import socket
import sqlite3
import ssl
import struct
import sys
import tarfile
import tempfile
import threading
import time
import zipfile
import zlib
from email.message import EmailMessage
from email.utils import formataddr
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlsplit

import store

ROOT = os.path.dirname(os.path.abspath(__file__))
INDEX_PATH = os.path.join(ROOT, "index.html")
LIBRARY_INDEX_PATH = os.path.join(ROOT, "library.html")   # /library 专用完整页面
BROWSE_INDEX_PATH = os.path.join(ROOT, "browse.html")     # /browse 只读设备库浏览页
LOGO_CANDIDATES = (os.path.join(ROOT, "logo.png"),
                   os.path.join(os.path.dirname(ROOT), "logo.png"))
CONFIG_PATH = os.path.join(ROOT, "config.json")
DATA_DIR = os.path.join(ROOT, "data")
DB_PATH = os.path.join(DATA_DIR, "library.db")
UPLOAD_DIR = os.path.join(ROOT, "uploads")
PREVIEW_DIR = os.path.join(ROOT, "previews")
AVATAR_DIR = os.path.join(ROOT, "avatars")
IMAGES_DIR = os.path.join(ROOT, "images")      # 首页功能展示位 / 首屏大图
BACKUP_DIR = os.path.join(ROOT, "backups")
LOG_DIR = os.path.join(ROOT, "logs")
GALLERY_DIR = os.path.join(ROOT, "gallery_uploads")   # 在线图库原图与缩略图
GALLERY_INDEX_PATH = os.path.join(ROOT, "gallery.html")
ADMIN_GALLERY_PATH = os.path.join(ROOT, "admin_gallery.html")
MANUAL_INDEX_PATH = os.path.join(ROOT, "manual.html")   # /manual 使用说明静态单页
LEGACY_USERS_PATH = os.path.join(ROOT, "users.json")
LEGACY_LIBS_PATH = os.path.join(ROOT, "libraries.json")
MAX_BYTES = 120 * 1024 * 1024          # 单文件上限 120MB
MAX_GALLERY_BYTES = 60 * 1024 * 1024   # 在线图库单图 / 单包上限
MIN_MODEL_UPLOAD_BYTES = 50 * 1024 * 1024
# 后台上传的首页展示图：单张上限与允许的类型（SVG 一律拒绝）
SITE_IMAGE_MAX_BYTES = 5 * 1024 * 1024
SITE_IMAGE_EXTS = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                   ".webp": "image/webp", ".gif": "image/gif"}
ALLOWED_EXT = (".oclib", ".json", ".ocdb")
LIBRARY_FORMAT = "orange-circuit-device-library"
SQLITE_MAGIC = b"SQLite format 3\x00"
# 内置设备类型英文键 → 中文名；未知键原样显示，不显示成空
BUILTIN_CATEGORY_NAMES = {
    "relay": "继电器",
    "contactor": "接触器",
    "controller": "控制器",
    "sensor": "传感器",
    "switch": "开关/按钮",
    "breaker": "断路器",
    "power": "电源",
    "terminal": "端子",
    "cabinet": "柜子",
    "other": "其他",
}
# 分类展示顺序：内置分类按工程习惯排序，自定义分类按中文名排序，「未分类」固定最后
CATEGORY_ORDER = ("controller", "terminal", "relay", "contactor", "breaker",
                  "power", "sensor", "switch", "cabinet", "other")


def category_label(key, labels=None):
    """分类键 -> 中文名（唯一来源）：库内自定义名 > 内置映射 > 原键 > 未分类。"""
    key = str(key or "").strip()
    if not key:
        return "未分类"
    if isinstance(labels, dict):
        name = str(labels.get(key) or "").strip()
        if name:
            return name
    return BUILTIN_CATEGORY_NAMES.get(key) or key


def category_summary(parts):
    """统计一组零部件覆盖的分类（键、中文名、数量），供访客页与后台共用。"""
    counts, names = {}, {}
    for part in parts or []:
        if not isinstance(part, dict):
            continue
        key = str(part.get("category") or "").strip()
        name = (str(part.get("category_name") or "").strip()
                or category_label(key))
        counts[key] = counts.get(key, 0) + 1
        names[key] = name

    def rank(item):
        key = item[0]
        if not key:
            return (2, 0, "")
        if key in CATEGORY_ORDER:
            return (0, CATEGORY_ORDER.index(key), "")
        return (1, 0, names[key])

    return [{"key": key, "name": names[key], "count": num}
            for key, num in sorted(counts.items(), key=rank)]
# 用户协议版本：修改协议措辞后必须升版本，注册接口会校验版本号
TERMS_VERSION = "1.0"
# 协议正文查找顺序：脚本目录 -> 脚本目录/deploy -> 默认安装目录及其 deploy
TERMS_CANDIDATES = (
    os.path.join(ROOT, "TERMS.md"),
    os.path.join(ROOT, "deploy", "TERMS.md"),
    os.path.join(r"C:\oclibrary", "TERMS.md"),
    os.path.join(r"C:\oclibrary", "deploy", "TERMS.md"),
)
TERMS_USED_PATH = ""          # terms_text() 实际命中的文件，空串表示使用内置文本
TERMS_FALLBACK = """# 橘子电气软件与设备库共享服务用户协议

版本 1.0 ｜ 生效日期 2026-11-02

## 一、协议接受
你勾选"我已阅读并同意"并完成注册，即视为你已阅读、理解并同意本协议全部内容。
如不同意，请不要注册或使用本服务。

## 二、服务说明
软件免费提供；设备库共享为附带功能，按"现状"提供，不承诺不间断或无错误。

## 三、账号
账号仅限本人使用，禁止转让、批量注册或自动化注册。

## 四、上传内容
你应保证拥有上传内容的权利或已获授权，不得上传侵权、违法、涉密或恶意代码；
上传即授权平台在本服务范围内存储、展示、下载分发和生成预览图。侵权责任由上传者承担。

## 五、禁止行为
禁止违法、涉密、恶意代码、冒用身份、刷量、攻击服务及批量抓取数据。

## 六、审核与下架
平台有权审核、退回、删除内容或限制账号，无需事先通知，但会尽量通知。
新上传内容默认待审核，通过后才对其他用户公开。

## 七、免责与责任限制
不保证数据不丢失，请自行备份；不对使用共享内容造成的损失负责，责任上限为零。

## 八、知识产权与隐私
软件著作权归开发者，上传内容权属归上传者；平台不对外出售个人信息。

## 九、协议变更与终止
平台可修订协议并公布新版本；继续使用即视为接受。适用中华人民共和国法律。

## 十、生效
勾选同意并完成注册即视为已阅读并同意本协议。
"""
PORT = int(os.environ.get("LIB_PORT", "8765"))
HOST = os.environ.get("LIB_HOST", "0.0.0.0")
STORE = None                           # store.Store 实例（load_config 后创建）

COOKIE_NAME = "ocl_sid"
SESSION_MINUTES = int(os.environ.get("LIB_SESSION_MINUTES", "720"))
PBKDF2_ITER = 200_000
MAX_FAILS = 8                           # 同一 IP 连续失败次数
LOCK_SECONDS = 300                      # 达到失败次数后锁定多久
CODE_TTL_MINUTES = 10                   # 验证码有效期
CODE_RESEND_SECONDS = 60                # 同一邮箱重发间隔
CODE_MAX_PER_HOUR = 5                   # 同一邮箱每小时最多发几封
CODE_IP_MAX_PER_HOUR = 20               # 同一 IP 每小时最多发几封
CODE_MAX_TRIES = 5                      # 同一验证码最多试错次数

USERNAME_RE = re.compile(r"[A-Za-z0-9_.-]{1,32}")
EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]{2,}")

CONFIG_DEFAULTS = {
    "site_name": "老橘电气",
    "site_name_en": "OrangeCircuit",
    # 旧版网站地址，用于迁移到后台的网站内容。
    "site_gitee_url": "",
    "site_github_url": "",
    # 首页作者联系方式：留空的项整条不渲染，避免出现空白图标
    "site_contacts": {"qq": "", "douyin": "", "wechat": "", "email": "136117949@qq.com"},
    # 「最新进展」上方 6 个功能展示位：标题、图片都在这里改
    # 图片放到本目录 images/ 下，这里只填文件名；image 留空显示「截图待补充」
    "site_showcase": [
        {"title": "图形化点位编辑", "image": ""},
        {"title": "EPLAN 式连续折线", "image": ""},
        {"title": "端子排与控制器点位", "image": ""},
        {"title": "线号自动标注", "image": ""},
        {"title": "PDF / DXF 导出", "image": ""},
        {"title": "共享设备库", "image": ""},
    ],
    # 首屏右侧大图（与 6 张展示位互不影响）；title 留空时用「站点名 + 原理图开发记录」
    "site_hero_image": {"title": "", "image": ""},
    # 旧键：历史安装包地址，启动时自动迁移到网站内容的 download_url
    "site_download_url": "",
    # 默认关闭自助注册，账号统一由管理员后台分配
    "register_open": False,
    # 同一 IP 在窗口期内最多注册几个账号（0 表示不限制）
    "register_ip_limit": 3,
    "register_ip_window_hours": 24,
    # 是否信任反向代理传来的 X-Forwarded-For（Nginx 等场景设为 true）
    "trust_proxy": True,
    # 新上传设备库的默认状态：pending 待审核 / approved 直接公开 / hidden 下架
    "upload_default_status": "pending",
    # 在线图库：上传后的默认状态与单文件体积上限
    "gallery_upload_status": "pending",
    "gallery_dir": "gallery_uploads",
    "max_gallery_mb": 60,
    "host": "0.0.0.0",
    "port": 8765,
    # 对外访问地址（如 https://orangecircuit.cloud）；留空则按请求 Host 推导
    "site_base_url": "",
    # 额外监听一个明文 HTTP 端口做 301 跳转（通常 80）；0 表示不启用
    "redirect_http_port": 0,
    "data_dir": "data",
    "db_path": "",
    "upload_dir": "uploads",
    "preview_dir": "previews",
    "avatar_dir": "avatars",
    "images_dir": "images",
    "log_dir": "logs",
    "max_upload_mb": 120,
    # 单个零部件附件的体积上限；超过即在客户端预检拦下，服务端同样返回 413
    "max_attachment_mb": 5,
    "session_minutes": 720,
    "https": {"enabled": True, "cert": "server.crt", "key": "server.key"},
    "smtp": {
        "host": "",
        "port": 465,
        "ssl": True,
        "user": "",
        "password": "",
        "sender": "",
        "sender_name": "橘子电气",
    },
    "backup": {"enabled": True, "dir": "backups", "keep_days": 14, "hour": 3},
    # 仅调试用：为 true 时注册接口会把验证码直接返回给浏览器
    "debug_show_code": False,
}

# 首页可编辑内容：未在后台保存过时使用这份默认文案（与 index.html 初始内容一致）
CONTENT_KEY = "site"
DEFAULT_CONTENT = {
    "site_name": "老橘电气",
    "site_name_en": "OrangeCircuit",
    "tagline": "从一个画图想法，到每天都能用的电气原理图工具。",
    "intro": ("这里按时间记录每次功能迭代、修复和踩过的坑：点位怎么画、线号怎么标、"
              "图纸怎么导出，以及哪些地方还没做好。没有发布会，只有一行行更新和一个个被补上的漏洞。"),
    "author": "老橘",
    "icp": "备案号待补充",
    "gongan_beian": "",
    "gitee_url": "",
    "github_url": "",
    "video_tutorial_url": "",
    "download_links": [],
    "now_version": "v0.7.4",
    "now_tag": "稳定迭代",
    "now_date": "2026-11",
    "now_note": "本月第 4 次构建",
    "now_commits": "12",
    "now_fixed": "9",
    "now_pending": "5",
    "feature_title": "目前已经具备的能力",
    "feature_intro": "不逐条展开，列个清单方便对照。",
    "features": [
        {"title": "图形化点位编辑", "text": "画布上直接拖拽设备与点位，自动吸附网格。"},
        {"title": "EPLAN 式连续折线", "text": "自动拐弯避让，复杂回路也能一次画顺。"},
        {"title": "并线 / 跨接", "text": "按规范自动生成并线与跨接画法。"},
        {"title": "交叉跳线半圆弧", "text": "交叉点统一用半圆弧表达，图纸更清楚。"},
        {"title": "端子排", "text": "按模板批量生成完整端子排点位。"},
        {"title": "控制器点位", "text": "引脚定义列可逐条编辑，标注同步更新。"},
        {"title": "引脚定义列", "text": "成组录入端子排与控制器点位。"},
        {"title": "线号自动标注", "text": "改设备或点位后线号自动跟着更新。"},
        {"title": "线束图多线束", "text": "一张线束图支持多条线束分组显示。"},
        {"title": "PDF 导出", "text": "打印级 PDF，适合归档与校对。"},
        {"title": "DXF 导出", "text": "可编辑 DXF，交给同事继续修改。"},
        {"title": "共享设备库", "text": "上传、下载、审核与站内通知。"},
        {"title": "预览与排序", "text": "缩略图预览，按热度或更新时间排序。"},
    ],
    "manual": [],
    "progress": [
        {"date": "11-01", "title": "图形化点位编辑稳定下来",
         "text": "画布上直接拖拽设备与点位，自动吸附到网格与端子排位置；引脚定义列可以逐条改，点错也能撤销。"},
        {"date": "10-29", "title": "连续折线 / 并线 / 跨接补齐",
         "text": "EPLAN 式连续折线自动拐弯避让，并线与跨接按规范画法生成，交叉跳线改用半圆弧表达。"},
        {"date": "10-26", "title": "端子排与控制器点位",
         "text": "按模板批量生成完整点位，单个引脚实例也能精确标注；柜内柜外按设备类型统一管理。"},
        {"date": "10-22", "title": "PDF / DXF 导出跑通",
         "text": "打印级 PDF 用于归档，可编辑 DXF 交给同事继续改；共享库在软件内支持预览、点赞与排序。"},
    ],
    "timeline": [
        {"version": "v0.7.4", "date": "2026-11-02", "title": "开发记录页改版",
         "points": ["官网首页从产品宣传页改为开发记录页，重心放到进展与问题。",
                    "新增版本时间线、已知问题与下版计划，历史版本可逐条回看。",
                    "深色模式与移动端布局同步修整，小屏不再出现横向滚动。"]},
        {"version": "v0.7.3", "date": "2026-10-29", "title": "共享库预览、点赞与排序",
         "points": ["共享设备库条目支持缩略图预览，导入前先看清器件长什么样。",
                    "新增点赞与按热度、更新时间排序，常用器件排在前面。",
                    "修复大文件导入时列表卡顿的问题。"]},
        {"version": "v0.7.2", "date": "2026-10-26", "title": "客户端注册与管理员后台",
         "points": ["客户端注册流程免验证码，注册后即可上传自己的设备库。",
                    "管理员可以退回、删除条目，并给提交者发一条站内通知。",
                    "通知系统上线，审核结果与退回原因都会带上。"]},
        {"version": "v0.7.1", "date": "2026-10-23", "title": "交叉跳线半圆弧",
         "points": ["交叉点自动识别，跨接统一改用半圆弧画法。",
                    "线与线靠得太近时自动留出间距，减少压线。"]},
        {"version": "v0.7.0", "date": "2026-10-19", "title": "图形化点位编辑",
         "points": ["设备、端子、导线直接拖到画布上，点位自动对齐网格。",
                    "引脚定义列支持逐行编辑，改动会同步到图纸标注。"]},
        {"version": "v0.6.9", "date": "2026-10-14", "title": "线束图支持多线束",
         "points": ["一张线束图可以放多条线束，按线束分组显示。",
                    "线号自动标注，换设备或改点位后编号会跟着更新。"]},
        {"version": "v0.6.8", "date": "2026-10-08", "title": "引脚定义列与线号标注",
         "points": ["新增引脚定义列，端子排与控制器点位可以成组录入。",
                    "线号自动编号，连续折线的线号不再需要手写。"]},
    ],
    "issues": [
        {"severity": "high", "title": "大图纸缩放后线号偶发重叠",
         "text": "图纸缩放到 40% 以下时，密集区域的线号会互相压住。",
         "impact": "影响：放大才能看清，打印校对标号时需要多花时间。"},
        {"severity": "mid", "title": "共享库超大文件上传只显示整体百分比",
         "text": "数百 MB 的设备库上传时，进度条只显示整体百分比。",
         "impact": "影响：看不清分片进度，等待时不好判断是否卡住。"},
        {"severity": "mid", "title": "管理员后台暂不支持批量操作",
         "text": "退回与删除目前只能逐条执行。",
         "impact": "影响：待审条目多的时候，管理员要反复点击。"},
        {"severity": "low", "title": "深色模式下导出预览对比度偏低",
         "text": "深色主题里图表预览的细线偏灰，靠近背景色。",
         "impact": "影响：导出前的目视检查容易漏看细线。"},
        {"severity": "low", "title": "窗口过窄时连续折线拐点提示稍慢",
         "text": "窗口宽度小于 900px 时，拐点提示出现有轻微延迟。",
         "impact": "影响：只影响操作手感，不影响最终图纸结果。"},
    ],
    "plan": [
        {"state": "doing", "title": "共享库批量审核", "priority": "high",
         "text": "一次勾选多条，批量通过或退回，退回时统一填写原因并通知作者。"},
        {"state": "doing", "title": "导出 SVG", "priority": "mid",
         "text": "矢量出图，方便嵌进网页和文档，缩放后线条依然清晰。"},
        {"state": "todo", "title": "图纸模板库", "priority": "mid",
         "text": "常用柜型与回路做成模板，新建图纸时一键套用，再改点位。"},
        {"state": "todo", "title": "共享库版本历史", "priority": "mid",
         "text": "保留每次提交的版本，支持对比与回滚，覆盖上线也能找回旧器件。"},
        {"state": "todo", "title": "线号避让算法优化", "priority": "mid",
         "text": "针对大图纸缩放下线号重叠，重新排布标注位置与优先级。"},
    ],
}

LOGIN_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>管理员登录 · __SITE__</title>
<style>
  :root{--bg:#f4f5f7;--card:#fff;--line:#e3e6ea;--ink:#1f2937;--ink-2:#5b6675;
        --brand:#e8611a;--brand-soft:#fff2e9;--danger:#c62828}
  *{box-sizing:border-box}
  body{margin:0;min-height:100vh;display:grid;place-items:center;padding:24px;
       background:radial-gradient(1200px 420px at 12% -10%,#ffe8d8 0%,rgba(255,232,216,0) 62%),var(--bg);
       color:var(--ink);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",system-ui,sans-serif}
  .card{width:100%;max-width:380px;background:var(--card);border:1px solid var(--line);
        border-radius:16px;padding:30px 28px;box-shadow:0 1px 2px rgba(16,24,40,.04),0 18px 40px -18px rgba(16,24,40,.25)}
  .logo{width:46px;height:46px;border-radius:12px;margin-bottom:16px;display:grid;place-items:center;
        background:linear-gradient(145deg,#ff8a4c,#e8611a);box-shadow:0 8px 18px -8px rgba(232,97,26,.75)}
  h1{font-size:19px;margin:0 0 6px}
  p.sub{margin:0 0 22px;font-size:13px;color:var(--ink-2)}
  label{display:block;font-size:12.5px;color:var(--ink-2);margin:0 0 6px}
  input{width:100%;padding:11px 13px;border:1px solid var(--line);border-radius:10px;
        font-size:14px;color:var(--ink);outline:none;transition:.15s;margin-bottom:16px;background:#fff}
  input:focus{border-color:#f0b394;box-shadow:0 0 0 3px rgba(232,97,26,.12)}
  button{width:100%;border:0;border-radius:10px;padding:12px;font-size:14px;font-weight:650;
         color:#fff;background:var(--brand);cursor:pointer;transition:.15s;
         box-shadow:0 8px 18px -10px rgba(232,97,26,.9)}
  button:hover{background:#d2560f}
  button:disabled{opacity:.6;cursor:not-allowed}
  .msg{min-height:20px;margin-top:12px;font-size:12.5px;color:var(--danger)}
  .msg.ok{color:#1f9254}
  .tip{margin-top:18px;font-size:11.8px;color:#8b95a3;line-height:1.6}
  .tip a{color:var(--brand);text-decoration:none;font-weight:600}
</style>
</head>
<body>
<form class="card" id="f">
  <div class="logo">
    <svg width="24" height="24" viewBox="0 0 24 24" fill="none">
      <path d="M4 6.5h9.5M4 12h6M4 17.5h9.5" stroke="#fff" stroke-width="2.2" stroke-linecap="round"/>
      <circle cx="17.5" cy="6.5" r="2.6" fill="#fff"/>
      <circle cx="13.5" cy="12" r="2.6" fill="#fff"/>
      <circle cx="17.5" cy="17.5" r="2.6" fill="#fff"/>
    </svg>
  </div>
  <h1>__SITE__</h1>
  <p class="sub">__SITE_EN__ · 仅管理员可登录后台</p>
  <label for="u">账号或邮箱</label>
  <input id="u" name="username" autocomplete="username" autofocus required>
  <label for="p">密码</label>
  <input id="p" name="password" type="password" autocomplete="current-password" required>
  <button id="b" type="submit">登录后台</button>
  <div class="msg" id="m"></div>
  <div class="tip">本服务器不提供公开注册与普通用户网页登录，账号由管理员在后台创建。<br>桌面客户端仍可用普通账号登录上传设备库。<br>使用前请阅读<a href="/terms" target="_blank" rel="noopener">《用户协议》</a>。__REGISTER_LINK__</div>
</form>
<script>
(function(){
  const f = document.getElementById('f'), b = document.getElementById('b'), m = document.getElementById('m');
  f.addEventListener('submit', async e => {
    e.preventDefault();
    const username = document.getElementById('u').value.trim();
    const password = document.getElementById('p').value;
    if (!username || !password) { m.textContent = '请输入账号和密码'; return; }
    b.disabled = true; m.textContent = '';
    try{
      const r = await fetch('/api/admin/login', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({username, password})
      });
      const j = await r.json().catch(() => ({}));
      if (r.ok && j.ok){ location.href = '/admin'; return; }
      m.textContent = j.error || ('登录失败（HTTP ' + r.status + '）');
    }catch(err){
      m.textContent = '网络连接失败，请稍后再试';
    }
    b.disabled = false;
  });
})();
</script>
</body>
</html>
"""

REGISTER_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>注册 · __SITE__</title>
<style>
  :root{--bg:#f4f5f7;--card:#fff;--line:#e3e6ea;--ink:#1f2937;--ink-2:#5b6675;
        --brand:#e8611a;--brand-soft:#fff2e9;--danger:#c62828;--ok:#1f9254}
  *{box-sizing:border-box}
  body{margin:0;min-height:100vh;display:grid;place-items:center;padding:24px;
       background:radial-gradient(1200px 420px at 12% -10%,#ffe8d8 0%,rgba(255,232,216,0) 62%),var(--bg);
       color:var(--ink);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",system-ui,sans-serif}
  .card{width:100%;max-width:420px;background:var(--card);border:1px solid var(--line);
        border-radius:16px;padding:30px 28px;box-shadow:0 1px 2px rgba(16,24,40,.04),0 18px 40px -18px rgba(16,24,40,.25)}
  .logo{width:46px;height:46px;border-radius:12px;margin-bottom:16px;display:grid;place-items:center;
        background:linear-gradient(145deg,#ff8a4c,#e8611a);box-shadow:0 8px 18px -8px rgba(232,97,26,.75)}
  h1{font-size:19px;margin:0 0 6px}
  p.sub{margin:0 0 22px;font-size:13px;color:var(--ink-2)}
  label{display:block;font-size:12.5px;color:var(--ink-2);margin:0 0 6px}
  input{width:100%;padding:11px 13px;border:1px solid var(--line);border-radius:10px;
        font-size:14px;color:var(--ink);outline:none;transition:.15s;margin-bottom:16px;background:#fff}
  input:focus{border-color:#f0b394;box-shadow:0 0 0 3px rgba(232,97,26,.12)}
  button{width:100%;border:0;border-radius:10px;padding:12px;font-size:14px;font-weight:650;
         color:#fff;background:var(--brand);cursor:pointer;transition:.15s;
         box-shadow:0 8px 18px -10px rgba(232,97,26,.9)}
  button:hover{background:#d2560f}
  button:disabled{opacity:.6;cursor:not-allowed}
  button.ghost{background:#f6f7f9;color:var(--ink-2);box-shadow:none}
  button.ghost:hover{background:#eef1f4;color:var(--ink)}
  .row{display:flex;gap:10px}
  .row input{margin-bottom:0}
  .row button{width:auto;flex:0 0 auto;padding:0 16px;white-space:nowrap}
  .msg{min-height:20px;margin-top:12px;font-size:12.5px;color:var(--danger)}
  .msg.ok{color:var(--ok)}
  .tip{margin-top:18px;font-size:11.8px;color:#8b95a3;line-height:1.6}
  .tip a{color:var(--brand);text-decoration:none;font-weight:600}
  hr{border:0;border-top:1px solid var(--line);margin:22px 0}
  .agree{display:flex;align-items:flex-start;gap:8px;margin:2px 0 4px;
         font-size:12.5px;color:var(--ink-2);line-height:1.55}
  .agree input{width:auto;margin:2px 0 0;flex:0 0 auto}
  .agree a{color:var(--brand);text-decoration:none;font-weight:600}
  .agree-msg{min-height:18px;font-size:12px;color:var(--warn)}
</style>
</head>
<body>
<form class="card" id="f">
  <div class="logo">
    <svg width="24" height="24" viewBox="0 0 24 24" fill="none">
      <path d="M4 6.5h9.5M4 12h6M4 17.5h9.5" stroke="#fff" stroke-width="2.2" stroke-linecap="round"/>
      <circle cx="17.5" cy="6.5" r="2.6" fill="#fff"/>
      <circle cx="13.5" cy="12" r="2.6" fill="#fff"/>
      <circle cx="17.5" cy="17.5" r="2.6" fill="#fff"/>
    </svg>
  </div>
  <h1>注册账号</h1>
  <p class="sub">填写用户名和密码即可注册，注册成功后自动登录</p>
  <label for="u">用户名（字母、数字、_ . -）</label>
  <input id="u" name="username" autocomplete="username" maxlength="32" required>
  <label for="e">邮箱（可选，用于找回账号）</label>
  <input id="e" name="email" type="email" autocomplete="email" placeholder="可留空">
  <label for="p">密码（至少 6 位）</label>
  <input id="p" name="password" type="password" autocomplete="new-password" minlength="6" required>
  <div class="agree">
    <input id="agree" type="checkbox">
    <label for="agree" style="margin:0">我已阅读并同意
      <a href="/terms" target="_blank" rel="noopener">《橘子电气软件与设备库共享服务用户协议》</a>
      （版本 __TERMS_VERSION__）</label>
  </div>
  <div class="agree-msg" id="agreeMsg">请先勾选同意用户协议</div>
  <button id="b" type="submit" style="margin-top:10px" disabled>注册并登录</button>
  <div class="msg" id="m"></div>
  <div class="tip">已有账号？<a href="/login">返回登录</a><br>同一网络 24 小时内最多注册 3 个账号（可在服务器 config.json 调整）。</div>
</form>
<script>
(function(){
  const f = document.getElementById('f'), b = document.getElementById('b'), m = document.getElementById('m');
  const agree = document.getElementById('agree'), agreeMsg = document.getElementById('agreeMsg');
  function syncAgree(){
    b.disabled = !agree.checked;
    agreeMsg.textContent = agree.checked ? '' : '请先勾选同意用户协议';
  }
  agree.addEventListener('change', syncAgree);
  syncAgree();
  function show(msg, ok){ m.textContent = msg; m.className = 'msg' + (ok ? ' ok' : ''); }
  f.addEventListener('submit', async function(e){
    e.preventDefault();
    if (!agree.checked){ agreeMsg.textContent = '请先勾选同意用户协议'; return; }
    const username = document.getElementById('u').value.trim();
    const email = document.getElementById('e').value.trim();
    const password = document.getElementById('p').value;
    if (!username || !password){ show('请输入用户名和密码'); return; }
    if (password.length < 6){ show('密码至少 6 位'); return; }
    b.disabled = true; show('正在注册…', true);
    try{
      const r = await fetch('/api/register', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({username, email, password, agree_terms:true,
                              terms_version:'__TERMS_VERSION__'})
      });
      const j = await r.json().catch(() => ({}));
      if (r.ok && j.ok){ location.href = '/'; return; }
      show(j.error || ('注册失败（HTTP ' + r.status + '）'));
    }catch(err){
      show('网络连接失败，请稍后再试');
    }
    syncAgree();
  });
})();
</script>
</body>
</html>
"""


REGISTER_CLOSED_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>账号开通 · __SITE__</title>
<style>
  :root{--bg:#f4f5f7;--card:#fff;--line:#e3e6ea;--ink:#1f2937;--ink-2:#5b6675;--brand:#e8611a}
  *{box-sizing:border-box}
  body{margin:0;min-height:100vh;display:grid;place-items:center;padding:24px;
       background:radial-gradient(1200px 420px at 12% -10%,#ffe8d8 0%,rgba(255,232,216,0) 62%),var(--bg);
       color:var(--ink);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",system-ui,sans-serif}
  .card{width:100%;max-width:420px;background:var(--card);border:1px solid var(--line);
        border-radius:16px;padding:34px 30px;text-align:center;
        box-shadow:0 1px 2px rgba(16,24,40,.04),0 18px 40px -18px rgba(16,24,40,.25)}
  h1{font-size:18px;margin:0 0 8px}
  .en{font-size:11.5px;letter-spacing:2px;color:var(--brand);font-weight:700;margin-bottom:18px}
  p{font-size:13.5px;line-height:1.8;color:var(--ink-2);margin:0 0 20px}
  a{display:inline-block;background:var(--brand);color:#fff;text-decoration:none;
    padding:10px 18px;border-radius:10px;font-size:13.5px;font-weight:650}
</style>
</head>
<body>
  <div class="card">
    <h1>__SITE__</h1>
    <div class="en">__SITE_EN__</div>
    <p>本服务器已关闭自助注册，账号由管理员统一分配。<br>请联系管理员开通账号。</p>
  </div>
</body>
</html>
"""


TERMS_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>用户协议 · __SITE__</title>
<style>
  :root{--bg:#f4f5f7;--card:#fff;--line:#e3e6ea;--ink:#1f2937;--ink-2:#5b6675;
        --brand:#e8611a;--brand-soft:#fff2e9}
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--ink);
       font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",system-ui,sans-serif}
  header{background:#fff;border-bottom:1px solid var(--line);padding:14px 20px;
         display:flex;align-items:center;gap:14px;flex-wrap:wrap}
  header b{font-size:15px}
  header .sp{flex:1}
  header a{color:var(--ink-2);text-decoration:none;font-size:13px}
  header a:hover{color:var(--brand)}
  header a.primary{color:#fff;background:var(--brand);padding:7px 14px;border-radius:8px;
         font-weight:600}
  main{max-width:820px;margin:0 auto;padding:24px 20px 48px}
  .card{background:#fff;border:1px solid var(--line);border-radius:14px;padding:28px 30px;
        box-shadow:0 1px 2px rgba(16,24,40,.04)}
  .meta{font-size:12.5px;color:var(--ink-2);margin-bottom:18px}
  h2{font-size:17px;margin:26px 0 10px;padding-top:6px}
  h2:first-of-type{margin-top:8px}
  h3{font-size:14.5px;margin:18px 0 8px}
  p{margin:0 0 10px;font-size:14px;line-height:1.85;color:#374151}
  li{font-size:14px;line-height:1.8;color:#374151;margin:0 0 6px}
  .foot{margin-top:26px;padding-top:14px;border-top:1px solid var(--line);
        font-size:12.5px;color:var(--ink-2)}
  .foot a{color:var(--brand);text-decoration:none;font-weight:600}
</style>
</head>
<body>
<header>
  <b>__SITE__ · __SITE_EN__</b>
</header>
<main>
  <div class="card">
    <div class="meta">协议版本 __TERMS_VERSION__ ｜ 使用服务即视为已阅读并同意</div>
    __TERMS_BODY__
    <div class="foot">继续使用即表示你已阅读并同意本协议。如不同意，请停止使用本服务。<br>
    账号由管理员分配，请联系管理员开通。</div>
  </div>
</main>
</body>
</html>
"""


MANUAL_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>使用说明 · __SITE__</title>
<style>
  :root{--bg:#f7f6f3;--card:#fff;--line:#e6e2dc;--ink:#1f2937;--ink-2:#5b6675;--brand:#e8611a}
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--ink);
       font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",system-ui,sans-serif}
  header{background:#fff;border-bottom:1px solid var(--line);padding:14px 22px;
         display:flex;align-items:center;gap:18px;flex-wrap:wrap;position:sticky;top:0;z-index:5}
  .brand{display:flex;flex-direction:column;line-height:1.2;text-decoration:none;color:var(--ink)}
  .brand b{font-size:15px}
  .brand i{font-size:10.5px;letter-spacing:1.6px;color:var(--brand);font-style:normal;font-weight:700}
  nav{display:flex;gap:4px;margin-left:auto;flex-wrap:wrap}
  nav a{color:var(--ink-2);text-decoration:none;font-size:13px;padding:7px 11px;border-radius:8px}
  nav a:hover,nav a.on{color:var(--brand);background:#fff2e9}
  main{max-width:840px;margin:0 auto;padding:38px 20px 60px}
  h1{font-size:clamp(26px,3vw,34px);margin:0 0 8px;letter-spacing:-.4px}
  .sub{font-size:13.5px;color:var(--ink-2);margin:0 0 28px}
  .chapter{background:var(--card);border:1px solid var(--line);border-radius:14px;
           padding:22px 24px;margin-bottom:16px;box-shadow:0 1px 2px rgba(16,24,40,.04)}
  .chapter h2{font-size:18px;margin:0 0 12px}
  .chapter h3{font-size:15px;margin:16px 0 8px}
  .chapter p{font-size:14px;line-height:1.85;color:#374151;margin:0 0 10px}
  .chapter li{font-size:14px;line-height:1.8;color:#374151;margin:0 0 6px}
  .chapter ul{padding-left:20px;margin:0 0 10px}
  .dl-links{display:flex;flex-wrap:wrap;gap:10px;margin:0 0 26px;align-items:center}
  .dl-links a{display:inline-flex;align-items:center;padding:10px 18px;border-radius:9px;
              font-size:13.5px;font-weight:600;text-decoration:none;
              border:1px solid var(--line);background:var(--card);color:var(--ink)}
  .dl-links a.btn-primary{background:#f97316;border-color:#f97316;color:#fff}
  .dl-links .dl-note{font-size:12.5px;color:#8b95a3}
  .empty{background:var(--card);border:1px dashed var(--line);border-radius:14px;
         padding:48px 20px;text-align:center;color:#8b95a3;font-size:14px}
  footer{max-width:840px;margin:0 auto;padding:0 20px 40px;font-size:12px;color:#8b95a3}
  @media (max-width:620px){main{padding-top:26px}.chapter{padding:18px 16px}}
</style>
</head>
<body>
<header>
  <a class="brand" href="/"><b>__SITE__</b><i>__SITE_EN__</i></a>
  <nav>
    <a href="/">首页</a>
    <a href="/manual" class="on">使用说明</a>
  </nav>
</header>
<main>
  <h1>使用说明</h1>
  <p class="sub">按章节整理的操作手册，内容由管理员在后台维护。</p>
  <div class="dl-links" id="download">__DOWNLOAD_LINKS__</div>
  __MANUAL_BODY__
</main>
<footer>__SITE__ · __SITE_EN__</footer>
</body>
</html>
"""


# ---------- 配置 ----------
ADMIN_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>管理后台 · __SITE__</title>
<style>
  :root{--bg:#f4f5f7;--card:#fff;--line:#e3e6ea;--ink:#1f2937;--ink-2:#5b6675;
        --brand:#e8611a;--danger:#c62828;--ok:#1f9254;--warn:#b45309}
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--ink);
       font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",system-ui,sans-serif}
  header{background:#fff;border-bottom:1px solid var(--line);padding:14px 20px;
         display:flex;align-items:center;gap:12px;flex-wrap:wrap}
  header h1{font-size:16px;margin:0;flex:1}
  header a{color:var(--ink-2);text-decoration:none;font-size:13px;padding:6px 10px;
           border:1px solid var(--line);border-radius:8px}
  main{max-width:1200px;margin:0 auto;padding:20px}
  section{background:#fff;border:1px solid var(--line);border-radius:12px;
          padding:16px;margin-bottom:18px}
  section h2{font-size:14px;margin:0 0 12px;color:var(--ink-2);font-weight:600}
  table{width:100%;border-collapse:collapse;font-size:13px}
  th,td{padding:9px 8px;border-bottom:1px solid #f0f2f4;text-align:left;vertical-align:middle}
  th{color:var(--ink-2);font-weight:600;font-size:12px}
  tr:hover td{background:#fafbfc}
  .badge{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11.5px;
         background:#eef1f4;color:var(--ink-2)}
  .badge.approved{background:#e8f6ee;color:var(--ok)}
  .badge.hidden{background:#fdecec;color:var(--danger)}
  .badge.rejected{background:#fdecec;color:var(--danger)}
  .badge.pending{background:#fff4e6;color:var(--warn)}
  tr.librow.pending td:first-child{border-left:3px solid #22c55e}
  tr.librow.rejected td:first-child{border-left:3px solid #ef4444}
  button{border:1px solid var(--line);background:#fff;color:var(--ink);
         padding:5px 10px;border-radius:7px;font-size:12.5px;cursor:pointer}
  button:hover{background:#f6f7f9}
  button.ok{border-color:#b7e1c8;color:var(--ok)}
  button.warn{border-color:#f0c9a4;color:var(--warn)}
  button.danger{border-color:#f2bcbc;color:var(--danger)}
  .msg{min-height:20px;font-size:13px;color:var(--warn);margin-bottom:8px}
  .muted{color:#8b95a3}
  .empty{color:#8b95a3;font-size:13px;padding:10px 0}
  .form{display:grid;grid-template-columns:1fr 1fr;gap:10px 14px;margin-bottom:6px}
  .form label{display:flex;flex-direction:column;gap:5px;font-size:12px;color:var(--ink-2)}
  .form label.full{grid-column:1 / -1}
  .form input,.form textarea,.edit-row input,.edit-row textarea,.edit-row select{
    width:100%;border:1px solid var(--line);border-radius:8px;padding:7px 9px;
    font-size:13px;color:var(--ink);font-family:inherit;background:#fff;
  }
  .form textarea,.edit-row textarea{resize:vertical}
  .edit-head{display:flex;align-items:center;gap:10px;margin:16px 0 8px}
  .edit-head h3{font-size:13px;margin:0;color:var(--ink-2);font-weight:600;flex:1}
  .edit-list{display:flex;flex-direction:column;gap:8px}
  .edit-row{border:1px solid var(--line-soft,#f0f2f4);border-radius:9px;padding:9px;
            background:#fbfcfd;display:grid;gap:7px}
  .edit-row .rowline{display:grid;grid-template-columns:1fr 1fr 1fr;gap:7px}
  .edit-row .rowline.two{grid-template-columns:1fr 1fr}
  .edit-row .rowacts{display:flex;gap:6px;justify-content:flex-end}
  .edit-row .rowacts button{padding:3px 8px;font-size:12px}
  .content-actions{display:flex;align-items:center;gap:10px;margin-top:16px}
  #contentState{font-size:12.5px;color:var(--ink-2)}
  .entry-row{display:grid;grid-template-columns:1fr 1fr;gap:12px}
  .entry-card{display:flex;flex-direction:column;gap:6px;padding:12px 14px;
              border:1px solid var(--line);border-radius:10px;background:#fbfcfd;
              text-decoration:none;color:var(--ink)}
  .entry-card:hover{border-color:var(--brand);background:#fff7f1}
  .entry-card b{font-size:13.5px}
  .entry-card small{font-size:12px;color:var(--ink-2);line-height:1.5}
  .entry-card span{margin-top:4px;font-size:12.5px;font-weight:600;color:var(--brand)}
  .acct-tools{display:flex;align-items:center;gap:8px;margin:12px 0;flex-wrap:wrap}
  .acct-tools input,.acct-tools select{border:1px solid var(--line);border-radius:8px;
    padding:7px 9px;font-size:13px;font-family:inherit;background:#fff}
  .acct-tools input{flex:1;min-width:180px}
  .pager{display:flex;align-items:center;gap:10px;margin-top:10px;font-size:12.5px;color:var(--ink-2)}
  .pager button{padding:4px 10px}
  .acct-role{font-size:12px;padding:2px 8px;border-radius:999px;background:#eef1f4}
  .acct-role.admin{background:#fff2e9;color:var(--brand)}
  .acct-state{font-size:12px;padding:2px 8px;border-radius:999px;background:#e8f6ee;color:var(--ok)}
  .acct-state.off{background:#fdecec;color:var(--danger)}
  .shot-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
  .shot-card{border:1px solid var(--line);border-radius:9px;padding:9px;background:#fbfcfd;
             display:flex;flex-direction:column;gap:7px}
  .shot-thumb{aspect-ratio:16/9;border:1px dashed var(--line);border-radius:7px;background:#f4f5f7;
              display:grid;place-items:center;overflow:hidden;color:#8b95a3;font-size:12px}
  .shot-thumb img{width:100%;height:100%;object-fit:cover;display:block}
  .shot-card input,.shot-hero input{border:1px solid var(--line);border-radius:8px;padding:6px 8px;
              font-size:13px;font-family:inherit;color:var(--ink);background:#fff;width:100%}
  .shot-acts{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
  .shot-acts button{padding:3px 8px;font-size:12px}
  .file-btn{display:inline-block;border:1px solid var(--line);background:#fff;color:var(--ink);
            padding:3px 8px;border-radius:7px;font-size:12px;cursor:pointer}
  .file-btn:hover{background:#f6f7f9}
  .shot-hero{display:grid;grid-template-columns:280px 1fr;gap:12px;border:1px solid var(--line);
             border-radius:9px;padding:9px;background:#fbfcfd}
  .shot-hero .shot-fields{display:flex;flex-direction:column;gap:8px}
  body{line-height:1.55}
  header{position:sticky;top:0;z-index:10;padding:14px max(20px,calc((100% - 1160px) / 2));
         box-shadow:0 2px 12px #1f29370a}
  header h1{font-size:18px;font-weight:700}
  header a:hover,.admin-jump a:hover{color:var(--brand);border-color:#f7c7a4;background:#fff6ef}
  .admin-jump{display:flex;flex-wrap:wrap;gap:7px;margin:0 0 18px}
  .admin-jump a{padding:5px 10px;border:1px solid var(--line);border-radius:8px;
                background:var(--card);color:var(--ink-2);text-decoration:none;font-size:13px}
  section{padding:22px;scroll-margin-top:85px;box-shadow:0 4px 18px #1f293709}
  section h2{font-size:17px;color:var(--ink);margin-bottom:16px}
  .edit-head{margin-top:24px;padding-top:13px;border-top:1px solid var(--line)}
  .edit-head h3{font-size:14px;color:var(--ink)}
  .form label{font-size:13px}
  .form input,.form textarea,.edit-row input,.edit-row textarea,.edit-row select{padding:9px 10px}
  :where(input,textarea,select,button,a):focus-visible{outline:2px solid var(--brand);outline-offset:2px}
  #listFeatures{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
  #listFeatures .edit-row{min-width:0;padding:12px}
  #listFeatures .rowline{grid-template-columns:minmax(0,1fr)}
  #listFeatures textarea{min-height:104px}
  #listFeatures .rowacts{flex-wrap:wrap}
  #listDownloads{display:grid;gap:8px}
  #listDownloads .rowline{grid-template-columns:minmax(0,1fr) minmax(0,2fr)}
  #saveContent,#saveDisplay{background:var(--brand);border-color:var(--brand);color:#fff;font-weight:650}
  #saveContent:hover,#saveDisplay:hover{background:#c64c12}
  @media (max-width:760px){
    .form,.edit-row .rowline,.edit-row .rowline.two,#listFeatures,#listDownloads .rowline{grid-template-columns:1fr}
    .shot-grid,.shot-hero{grid-template-columns:1fr}
    header{position:static;padding:12px}
    header h1{flex-basis:100%}
    main{padding:12px} section{padding:14px;scroll-margin-top:12px}
    th:nth-child(3),td:nth-child(3),th:nth-child(5),td:nth-child(5){display:none}
  }
</style>
</head>
<body>
<header>
  <h1>__SITE__ · 管理后台</h1>
  <a href="/">首页</a>
  <a href="/library">设备库页面</a>
  <a href="/admin/gallery">图库审核</a>
  <a href="/manual">使用说明</a>
  <a href="/logout">退出登录</a>
</header>
<main>
  <nav class="admin-jump" aria-label="管理分区">
    <a href="#contentSec">网站内容</a>
    <a href="#featuresEdit">功能一览</a>
    <a href="#siteShowcaseSec">首页截图</a>
    <a href="#accountSec">账号管理</a>
    <a href="#siteSettingsSec">站点设置</a>
    <a href="#libReviewSec">设备库审核</a>
  </nav>
  <div class="msg" id="msg"></div>
  <section id="reviewEntrySec">
    <h2>审核入口</h2>
    <div class="entry-row">
      <a class="entry-card" id="galleryEntrySec" href="/admin/gallery">
        <b>共享图库审核</b>
        <small>逐张查看原图与 DXF / STP 渲染预览，再决定通过或拒绝。</small>
        <span>进入图库审核 →</span>
      </a>
      <a class="entry-card" id="libraryEntrySec" href="/library?review=1" target="_blank">
        <b>设备库审核</b>
        <small>打开完整设备库页面，按主分类与子分类逐层查看并审核。</small>
        <span>进入设备库审核 →</span>
      </a>
    </div>
  </section>
  <section id="contentSec">
    <h2>网站内容（保存后首页立即生效）</h2>
    <div class="form">
      <label>站点名<input id="cSiteName" maxlength="40"></label>
      <label>英文名（默认 OrangeCircuit）<input id="cSiteNameEn" maxlength="40"></label>
      <label>副标题 / 口号<input id="cTagline" maxlength="120"></label>
      <label>Gitee 开源地址<input id="cGitee" maxlength="300" placeholder="https://gitee.com/…"></label>
      <label>GitHub 开源地址<input id="cGithub" maxlength="300" placeholder="https://github.com/…"></label>
      <label>视频教学链接<input id="cVideoTutorial" maxlength="300" placeholder="https://…"></label>
      <label class="full">首屏简介<textarea id="cIntro" maxlength="600" rows="3"></textarea></label>
      <label>关于 / 制作人<input id="cAuthor" maxlength="40"></label>
      <label>页脚备案号<input id="cIcp" maxlength="80"></label>
      <label>公安备案号<input id="cGonganBeian" maxlength="80" placeholder="如 京公网安备 11010802000000号"></label>
    </div>

    <div class="edit-head"><h3>下载链接（显示在右上角下载菜单）</h3>
      <button data-add="download_links">添加一条</button></div>
    <div id="listDownloads"></div>

    <div class="edit-head"><h3>当前版本（最新进展卡片）</h3></div>
    <div class="form">
      <label>版本号<input id="cNowVersion" maxlength="24"></label>
      <label>版本说明<input id="cNowTag" maxlength="40"></label>
      <label>日期<input id="cNowDate" maxlength="40"></label>
      <label>构建说明<input id="cNowNote" maxlength="80"></label>
      <label>本月提交<input id="cNowCommits" maxlength="12"></label>
      <label>已修问题<input id="cNowFixed" maxlength="12"></label>
      <label>待处理<input id="cNowPending" maxlength="12"></label>
    </div>

    <div class="edit-head"><h3>最新进展</h3>
      <button data-add="progress">添加一条</button></div>
    <div class="edit-list" id="listProgress"></div>

    <div class="edit-head"><h3>版本时间线</h3>
      <button data-add="timeline">添加一条</button></div>
    <div class="edit-list" id="listTimeline"></div>

    <div class="edit-head"><h3>已知问题</h3>
      <button data-add="issues">添加一条</button></div>
    <div class="edit-list" id="listIssues"></div>

    <div class="edit-head"><h3>下版计划</h3>
      <button data-add="plan">添加一条</button></div>
    <div class="edit-list" id="listPlan"></div>

    <div class="edit-head" id="featuresEdit" style="scroll-margin-top:85px"><h3>功能一览</h3>
      <button data-add="features">添加一条</button></div>
    <div class="form">
      <label>区块标题<input id="cFeatureTitle" maxlength="80"></label>
      <label class="full">区块说明<textarea id="cFeatureIntro" maxlength="300" rows="2"></textarea></label>
    </div>
    <div class="edit-list" id="listFeatures"></div>

    <div class="edit-head"><h3>使用说明（/manual 按章节顺序展示）</h3>
      <button data-add="manual">添加一章</button></div>
    <div class="edit-list" id="listManual"></div>

    <div class="content-actions">
      <button id="saveContent" class="ok">保存并立即生效</button>
      <button id="resetContent" class="warn">恢复默认</button>
      <span id="contentState"></span>
    </div>
  </section>
  <section id="siteShowcaseSec">
    <h2>站点展示（首页截图 / 首屏大图 / 作者联系方式）</h2>
    <p class="muted" style="margin:-6px 0 12px;font-size:12.5px">
      图片保存到服务器 images/ 目录：只支持 PNG / JPG / JPEG / WEBP / GIF，单张不超过 5MB，
      不支持 SVG；文件名自动去重，不会覆盖别人的图。文字与图片保存后首页立即生效，
      不需要改 config.json，也不需要重启服务。
    </p>
    <div class="edit-head"><h3>软件界面与功能截图（位于首页「功能一览」上方）</h3></div>
    <div class="shot-grid" id="shotList"></div>
    <div class="edit-head"><h3>首屏大图（橘子电气原理图开发记录右侧）</h3></div>
    <div id="heroBox"></div>
    <div class="edit-head"><h3>作者联系方式（留空则前台不显示）</h3></div>
    <div class="form">
      <label>QQ<input id="ctQq" maxlength="40" placeholder="留空不显示"></label>
      <label>抖音<input id="ctDouyin" maxlength="80" placeholder="留空不显示"></label>
      <label>微信<input id="ctWechat" maxlength="80" placeholder="留空不显示"></label>
      <label>邮箱<input id="ctEmail" maxlength="120" placeholder="name@example.com，留空不显示"></label>
    </div>
    <div class="content-actions">
      <button id="saveDisplay" class="ok">保存展示设置</button>
      <button id="reloadDisplay" class="warn">重新读取</button>
      <span id="displayState"></span>
    </div>
  </section>
  <section id="accountSec">
    <h2>账号管理（新建账号 / 修改密码 / 禁用启用）</h2>
    <div class="form">
      <label>用户名<input id="aUser" maxlength="32" placeholder="字母、数字、_ . -"></label>
      <label>初始密码<input id="aPass" type="password" maxlength="128" placeholder="至少 6 位"></label>
      <label>角色<select id="aRole">
        <option value="member">普通用户</option>
        <option value="admin">管理员</option>
      </select></label>
      <label>备注<input id="aNote" maxlength="100" placeholder="可选"></label>
    </div>
    <button id="createAccount" class="ok">新建账号</button>
    <div class="msg" id="accountMsg"></div>
    <div class="acct-tools">
      <input id="acctQ" placeholder="搜索用户名 / 邮箱 / 备注 / IP">
      <select id="acctRole">
        <option value="">全部角色</option>
        <option value="admin">管理员</option>
        <option value="member">普通用户</option>
      </select>
      <button id="acctSearch">搜索</button>
    </div>
    <div id="accounts"><div class="empty">加载中…</div></div>
    <div class="pager">
      <button id="acctPrev">上一页</button>
      <span id="acctPage"></span>
      <button id="acctNext">下一页</button>
    </div>
  </section>
  <section id="siteSettingsSec">
    <h2>站点设置</h2>
    <p class="muted" style="margin:-6px 0 10px;font-size:12.5px;color:#5b6675">
      仅主管理员可修改；保存后立即生效，无需重启。关闭自助注册时，注册接口返回 403，
      公开页面不显示注册入口，客户端也隐藏注册按钮。
    </p>
    <label style="display:inline-flex;align-items:center;gap:8px;font-size:13.5px">
      <input type="checkbox" id="regOpen"> 允许自助注册
    </label>
    <button id="saveSettings" class="ok" style="margin-left:12px">保存设置</button>
    <span id="settingsState" class="muted" style="margin-left:10px"></span>
  </section>
  <section id="libReviewSec">
    <h2>设备库审核</h2>
    <p class="muted" style="margin:-6px 0 10px;font-size:12.5px;color:#5b6675">
      新上传或追加内容的设备库都会重新进入待审核；通过后其他用户才可见，拒绝或删除会通知上传者。
      下架状态已取消，不符合要求的库直接删除。绿色边框=待审核，红色边框=已拒绝。
    </p>
    <div class="acct-tools" style="margin:0 0 10px">
      <select id="libStatus" title="按审核状态筛选" style="width:auto">
        <option value="" selected>全部</option>
        <option value="pending">未审核</option>
        <option value="approved">已通过</option>
        <option value="rejected">已拒绝</option>
      </select>
      <select id="libCat" title="按分类筛选"><option value="">全部分类</option></select>
      <span class="muted" id="libCatTip"></span>
    </div>
    <div id="libs"><div class="empty">加载中…</div></div>
  </section>
  <section>
    <h2>管理员操作日志</h2>
    <div id="logs"><div class="empty">加载中…</div></div>
  </section>
</main>
<script>
(function(){
  const msg = document.getElementById('msg');
  function esc(v){
    return String(v == null ? '' : v).replace(/[&<>"']/g, function(c){
      return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
    });
  }
  function when(ts){
    if (!ts) return '-';
    const d = new Date(ts * 1000);
    const p = n => (n < 10 ? '0' : '') + n;
    return d.getFullYear() + '-' + p(d.getMonth()+1) + '-' + p(d.getDate()) +
           ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
  }
  function say(text, ok){
    msg.textContent = text || '';
    msg.style.color = ok ? 'var(--ok)' : 'var(--warn)';
  }
  const STATUS = {approved:'已公开', pending:'待审核', rejected:'已拒绝',
                  deleted:'已删除'};
  const ACTIONS = {approve:'通过审核', reject:'拒绝', delete:'删除',
                   content:'更新网站内容', 'content-reset':'恢复默认内容',
                   'role-grant':'任命管理员', 'role-revoke':'取消管理员',
                   'register-open':'开启自助注册', 'register-close':'关闭自助注册',
                   'site-display':'更新站点展示', 'site-image':'上传展示图片'};

  let adminLibs = [];

  function libTable(items, opts){
    opts = opts || {};
    if (!items.length){
      return '<div class="empty">' + esc(opts.empty || '还没有设备库。') + '</div>';
    }
    let h = '<table><thead><tr><th>库名</th><th>上传者</th><th>上传时间</th>' +
            '<th>零件数</th><th>状态</th><th>操作</th></tr></thead><tbody>';
    items.forEach(function(e){
      const st = e.status || 'approved';
      const reason = e.status_reason ? ' title="' + esc(e.status_reason) + '"' : '';
      let acts;
      if (st === 'deleted'){
        acts = '<span class="muted">已删除</span>';
      } else {
        acts = (st !== 'approved' ? '<button class="ok" data-act="approve" data-id="' +
                 esc(e.id) + '">通过公开</button> ' : '<button class="warn" data-act="reject" data-id="' +
                 esc(e.id) + '">拒绝</button> ') +
               (st !== 'approved' ? '<button class="warn" data-act="reject" data-id="' +
                 esc(e.id) + '">拒绝</button> ' : '') +
               '<button class="danger" data-act="delete" data-id="' +
               esc(e.id) + '">删除</button>';
      }
      const cats = (e.categories || []);
      const catLine = cats.length
        ? '<div class="muted">分类：' + cats.map(function(c){
            return esc(c.name) + ' ' + (c.count || 0);
          }).join(' · ') + '</div>'
        : '';
      h += '<tr class="librow ' + esc(st) + '"><td>' + esc(e.name) + catLine +
           (e.status_reason ? '<div class="muted">' + esc(e.status_reason) + '</div>' : '') +
           '</td>' +
           '<td>' + esc(e.owner_name || e.owner || '—') + '</td><td>' + when(e.mtime) + '</td>' +
           '<td>' + (e.count || 0) + '</td>' +
           '<td><span class="badge ' + esc(st) + '"' + reason + '>' +
             esc(STATUS[st] || st) + '</span></td><td>' + acts + '</td></tr>';
    });
    return h + '</tbody></table>';
  }

  function buildLibCatFilter(){
    const seen = {}, order = [];
    adminLibs.forEach(function(e){
      (e.categories || []).forEach(function(c){
        const k = String(c.key || '').trim();
        if (!(k in seen)){
          seen[k] = String(c.name || '').trim() || (k || '未分类');
          order.push(k);
        }
      });
    });
    const none = order.indexOf('');
    if (none >= 0){ order.splice(none, 1); order.push(''); }
    const sel = document.getElementById('libCat');
    const cur = sel.value;
    sel.innerHTML = '<option value="">全部分类</option>' + order.map(function(k){
      return '<option value="' + esc(k || '__none__') + '">' + esc(seen[k]) + '</option>';
    }).join('');
    const keep = order.some(function(k){ return (k || '__none__') === cur; });
    sel.value = keep ? cur : '';
  }

  function renderLibs(items){
    adminLibs = items || [];
    buildLibCatFilter();
    const catSel = document.getElementById('libCat');
    const cur = catSel.value;
    const stSel = document.getElementById('libStatus');
    const st = stSel ? stSel.value : '';
    let shown = adminLibs.filter(function(e){
      const s = e.status || 'approved';
      if (s === 'hidden') return false;
      return !st || s === st;
    });
    if (cur){
      const want = cur === '__none__' ? '' : cur;
      shown = shown.filter(function(e){
        return (e.parts || []).some(function(p){
          return String(p.category || '').trim() === want;
        });
      });
    }
    document.getElementById('libs').innerHTML = libTable(shown, {
      empty: (cur || st) ? '当前筛选下没有设备库。' : '还没有设备库。'
    });
    document.getElementById('libCatTip').textContent =
      (cur ? ('分类：' + catSel.options[catSel.selectedIndex].text + ' · ') : '') +
      (st ? ('状态：' + stSel.options[stSel.selectedIndex].text + ' · ') : '') +
      shown.length + ' 个库';
  }

  document.getElementById('libCat').addEventListener('change', function(){
    renderLibs(adminLibs);
  });
  const libStatusSel = document.getElementById('libStatus');
  if (libStatusSel){
    libStatusSel.addEventListener('change', function(){ renderLibs(adminLibs); });
  }

  function renderLogs(items){
    if (!items.length){ document.getElementById('logs').innerHTML =
      '<div class="empty">暂无操作记录。</div>'; return; }
    let h = '<table><thead><tr><th>时间</th><th>管理员</th><th>操作</th>' +
            '<th>设备库</th><th>说明</th></tr></thead><tbody>';
    items.forEach(function(e){
      h += '<tr><td>' + when(e.created) + '</td><td>' + esc(e.actor) + '</td>' +
           '<td>' + esc(ACTIONS[e.action] || e.action) + '</td>' +
           '<td>' + esc(e.library_name || e.library_id || '-') + '</td>' +
           '<td>' + esc(e.detail || '-') + '</td></tr>';
    });
    document.getElementById('logs').innerHTML = h + '</tbody></table>';
  }

  // ---------- 网站内容编辑 ----------
  const LIST_IDS = {progress:'listProgress', timeline:'listTimeline',
                    issues:'listIssues', plan:'listPlan',
                    features:'listFeatures', manual:'listManual', download_links:'listDownloads'};
  const LIST_NAMES = {progress:'最新进展', timeline:'版本时间线',
                      issues:'已知问题', plan:'下版计划',
                      features:'功能一览', manual:'使用说明', download_links:'下载链接'};
  const SCALAR_IDS = {site_name:'cSiteName', site_name_en:'cSiteNameEn',
                      tagline:'cTagline', gitee_url:'cGitee', github_url:'cGithub',
                      video_tutorial_url:'cVideoTutorial',
                      intro:'cIntro', author:'cAuthor', icp:'cIcp',
                      gongan_beian:'cGonganBeian',
                      now_version:'cNowVersion', now_tag:'cNowTag',
                      now_date:'cNowDate', now_note:'cNowNote',
                      now_commits:'cNowCommits', now_fixed:'cNowFixed',
                      now_pending:'cNowPending', feature_title:'cFeatureTitle',
                      feature_intro:'cFeatureIntro'};
  let content = {};
  let contentDefaults = {};

  function blankRow(kind){
    if (kind === 'download_links') return {name:'', url:''};
    if (kind === 'progress') return {date:'', title:'', text:''};
    if (kind === 'timeline') return {version:'', date:'', title:'', points:[]};
    if (kind === 'issues') return {severity:'mid', title:'', text:'', impact:''};
    if (kind === 'features') return {title:'', text:''};
    if (kind === 'manual') return {title:'', body:''};
    return {state:'todo', priority:'mid', title:'', text:''};
  }

  function inp(field, value, ph){
    return '<input data-f="' + field + '" value="' + esc(value) + '" placeholder="' +
           esc(ph) + '">';
  }
  function area(field, value, ph, rows){
    return '<textarea data-f="' + field + '" rows="' + (rows || 2) + '" placeholder="' +
           esc(ph) + '">' + esc(value) + '</textarea>';
  }
  function opts(field, value, map){
    let h = '<select data-f="' + field + '">';
    Object.keys(map).forEach(function(k){
      h += '<option value="' + esc(k) + '"' +
           (String(value) === k ? ' selected' : '') + '>' + esc(map[k]) + '</option>';
    });
    return h + '</select>';
  }

  function rowHtml(kind, it, i, total){
    let h = '<div class="edit-row" data-kind="' + kind + '" data-idx="' + i + '"><div class="rowline">';
    if (kind === 'download_links'){
      h += inp('name', it.name, '显示名称，如 Windows 安装包') +
           inp('url', it.url, '下载地址，如 https://…');
    } else if (kind === 'progress'){
      h += inp('date', it.date, '日期，如 11-01') + inp('title', it.title, '标题');
    } else if (kind === 'timeline'){
      h += inp('version', it.version, '版本号，如 v0.7.4') +
           inp('date', it.date, '日期，如 2026-11-02') +
           inp('title', it.title, '标题');
    } else if (kind === 'issues'){
      h += opts('severity', it.severity, {high:'高', mid:'中', low:'低'}) +
           inp('title', it.title, '问题标题');
    } else if (kind === 'features'){
      h += inp('title', it.title, '功能标题');
    } else if (kind === 'manual'){
      h += inp('title', it.title, '章节标题');
    } else {
      h += opts('state', it.state, {doing:'进行中', todo:'计划中'}) +
           opts('priority', it.priority, {high:'高', mid:'中', low:'低'}) +
           inp('title', it.title, '计划标题');
    }
    h += '</div>';
    if (kind === 'progress') h += area('text', it.text, '进展说明');
    if (kind === 'issues'){
      h += area('text', it.text, '问题描述');
      h += area('impact', it.impact, '影响说明（可留空）', 1);
    }
    if (kind === 'plan') h += area('text', it.text, '计划说明');
    if (kind === 'features') h += area('text', it.text, '功能说明（最多 600 字）', 4);
    if (kind === 'manual') h += area('body', it.body, '正文：支持 # 标题、- 列表、**粗体**', 5);
    h += '<div class="rowacts">' +
         '<button data-move="-1" data-kind="' + kind + '" data-idx="' + i + '"' +
         (i === 0 ? ' disabled' : '') + '>上移</button>' +
         '<button data-move="1" data-kind="' + kind + '" data-idx="' + i + '"' +
         (i >= total - 1 ? ' disabled' : '') + '>下移</button>' +
         '<button class="danger" data-del="' + kind + '" data-idx="' + i + '">删除</button>' +
         '</div></div>';
    return h;
  }

  function renderList(kind){
    const box = document.getElementById(LIST_IDS[kind]);
    const items = content[kind] || [];
    if (!items.length){
      box.innerHTML = '<div class="empty">' + esc(LIST_NAMES[kind]) +
                      '还没有条目，点「添加一条」新增。</div>';
      return;
    }
    box.innerHTML = items.map(function(it, i){
      return rowHtml(kind, it, i, items.length);
    }).join('');
  }

  function readRow(kind, el){
    const out = blankRow(kind);
    el.querySelectorAll('[data-f]').forEach(function(node){
      const f = node.getAttribute('data-f');
      out[f] = node.value;
    });
    return out;
  }

  function collect(){
    Object.keys(SCALAR_IDS).forEach(function(k){
      content[k] = document.getElementById(SCALAR_IDS[k]).value;
    });
    Object.keys(LIST_IDS).forEach(function(kind){
      content[kind] = Array.from(
        document.querySelectorAll('#' + LIST_IDS[kind] + ' .edit-row'))
        .map(function(el){ return readRow(kind, el); });
    });
  }

  function fillScalars(){
    Object.keys(SCALAR_IDS).forEach(function(k){
      document.getElementById(SCALAR_IDS[k]).value = content[k] == null ? '' : content[k];
    });
  }

  function renderAll(){
    fillScalars();
    Object.keys(LIST_IDS).forEach(renderList);
  }

  function setState(text, ok){
    const el = document.getElementById('contentState');
    el.textContent = text || '';
    el.style.color = ok ? 'var(--ok)' : 'var(--warn)';
  }

  async function loadContent(){
    try{
      const r = await fetch('/api/admin/content');
      const j = await r.json().catch(function(){ return {}; });
      if (!r.ok || !j.ok){ setState(j.error || '网站内容读取失败', false); return; }
      content = j.content || {};
      contentDefaults = j.defaults || {};
      renderAll();
      setState(j.updated_at ? '上次保存：' + when(j.updated_at)
                            : '尚未在线编辑，当前显示默认文案', true);
    }catch(err){ setState('网络连接失败，请刷新重试', false); }
  }

  async function saveContent(){
    collect();
    const btn = document.getElementById('saveContent');
    btn.disabled = true; setState('保存中…', true);
    try{
      const r = await fetch('/api/admin/content', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({action:'save', content: content})
      });
      const j = await r.json().catch(function(){ return {}; });
      if (r.ok && j.ok){
        content = j.content || content;
        renderAll();
        setState('已保存，首页内容立即生效', true);
      } else { setState(j.error || ('保存失败（HTTP ' + r.status + '）'), false); }
    }catch(err){ setState('网络连接失败，请稍后再试', false); }
    btn.disabled = false;
  }

  async function resetContent(){
    if (!confirm('恢复默认内容？当前编辑的文案会被默认文案覆盖。')) return;
    const btn = document.getElementById('resetContent');
    btn.disabled = true; setState('正在恢复…', true);
    try{
      const r = await fetch('/api/admin/content', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({action:'reset'})
      });
      const j = await r.json().catch(function(){ return {}; });
      if (r.ok && j.ok){
        content = j.content || contentDefaults || {};
        renderAll();
        setState('已恢复默认内容，首页已更新', true);
      } else { setState(j.error || ('恢复失败（HTTP ' + r.status + '）'), false); }
    }catch(err){ setState('网络连接失败，请稍后再试', false); }
    btn.disabled = false;
  }

  document.getElementById('contentSec').addEventListener('click', function(ev){
    const add = ev.target.closest('button[data-add]');
    if (add){
      const kind = add.getAttribute('data-add');
      collect();
      (content[kind] = content[kind] || []).push(blankRow(kind));
      renderList(kind);
      setState('已添加一条，记得点「保存并立即生效」', true);
      return;
    }
    const mv = ev.target.closest('button[data-move]');
    if (mv){
      const kind = mv.getAttribute('data-kind');
      const i = Number(mv.getAttribute('data-idx'));
      const d = Number(mv.getAttribute('data-move'));
      collect();
      const list = content[kind] || [];
      const j = i + d;
      if (j < 0 || j >= list.length) return;
      const tmp = list[i]; list[i] = list[j]; list[j] = tmp;
      renderList(kind);
      setState('顺序已调整，记得点「保存并立即生效」', true);
      return;
    }
    const del = ev.target.closest('button[data-del]');
    if (del){
      const kind = del.getAttribute('data-del');
      const i = Number(del.getAttribute('data-idx'));
      collect();
      (content[kind] || []).splice(i, 1);
      renderList(kind);
      setState('已删除一条，记得点「保存并立即生效」', true);
      return;
    }
    if (ev.target.id === 'saveContent'){ saveContent(); return; }
    if (ev.target.id === 'resetContent'){ resetContent(); }
  });

  async function load(){
    try{
      const [a, b] = await Promise.all([
        fetch('/api/admin/libraries').then(r => r.json()),
        fetch('/api/admin/logs').then(r => r.json())
      ]);
      if (a.ok){
        const all = a.libraries || [];
        renderLibs(all);
      } else { say(a.error || '读取设备库失败'); }
      if (b.ok) renderLogs(b.logs || []); else say(b.error || '读取日志失败');
    }catch(err){ say('网络连接失败，请刷新重试'); }
  }

  // 待审队列与全部设备库共用同一套事件委托（P0：待审行按钮此前绑在 #libs 上点不动）
  async function onLibAction(ev){
    const btn = ev.target.closest('button[data-act]');
    if (!btn) return;
    const act = btn.getAttribute('data-act');
    const id = btn.getAttribute('data-id');
    if (!id){ say('操作失败：缺少设备库 ID'); return; }
    let reason = '';
    if (act === 'reject' || act === 'delete'){
      const hint = act === 'reject' ? '拒绝原因（必填，1~200 字，会通知上传者）'
                                    : '删除原因（会通知上传者）';
      reason = prompt(hint, '') || '';
      if (act === 'reject' && !reason.trim()){ say('拒绝必须填写原因'); return; }
      if (reason.length > 200){ say('原因最多 200 字'); return; }
      if (act === 'delete' && !reason.trim()){ say('请填写原因后再操作'); return; }
      if (act === 'delete' && !confirm('确定删除这个设备库？删除后不可恢复。')) return;
    }
    btn.disabled = true;
    try{
      const r = await fetch('/api/admin/library', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({id, action: act, reason})
      });
      const j = await r.json().catch(() => ({}));
      if (r.ok && j.ok){ say('操作成功：' + (ACTIONS[act] || act), true); await load(); }
      else { say(j.error || ('操作失败（HTTP ' + r.status + '）')); btn.disabled = false; }
    }catch(err){ say('网络连接失败，请稍后再试'); btn.disabled = false; }
  }
  document.getElementById('libs').addEventListener('click', onLibAction);

  // ---------- 账号管理 ----------
  let acctPage = 1, acctPages = 1;
  let IS_OWNER = false;
  function acctSay(text, ok){
    const el = document.getElementById('accountMsg');
    el.textContent = text || '';
    el.style.color = ok ? 'var(--ok)' : 'var(--warn)';
  }
  function renderAccounts(data){
    const box = document.getElementById('accounts');
    const items = data.accounts || [];
    if (!items.length){ box.innerHTML = '<div class="empty">没有匹配的账号。</div>'; }
    else {
      let h = '<table><thead><tr><th>用户名</th><th>角色</th><th>注册时间</th>' +
              '<th>最后登录</th><th>IP</th><th>上传库数</th><th>状态</th>' +
              '<th>操作</th></tr></thead><tbody>';
      items.forEach(function(a){
        const roleText = a.is_owner ? '主管理员'
                       : (a.role === 'admin' ? '管理员' : '普通用户');
        const roleBtn = (IS_OWNER && !a.is_owner)
          ? '<button data-acct="role" data-user="' + esc(a.username) + '" data-next="' +
            (a.role === 'admin' ? 'member' : 'admin') + '">' +
            (a.role === 'admin' ? '取消管理员' : '设为管理员') + '</button> '
          : '';
        h += '<tr><td>' + esc(a.username) + (a.note ? '<div class="muted">' +
             esc(a.note) + '</div>' : '') + '</td>' +
             '<td><span class="acct-role ' + (a.role === 'admin' ? 'admin' : '') + '">' +
             esc(roleText) + '</span></td>' +
             '<td>' + esc(a.created || '-') + '</td>' +
             '<td>' + esc(a.last_login || '-') + '</td>' +
             '<td>' + esc(a.ip || '-') + '</td>' +
             '<td>' + (a.library_count || 0) + '</td>' +
             '<td><span class="acct-state' + (a.disabled ? ' off' : '') + '">' +
             esc(a.disabled ? '已禁用' : '正常') + '</span></td>' +
             '<td>' + roleBtn +
             '<button data-acct="password" data-user="' + esc(a.username) +
             '">改密码</button> ' +
             '<button class="' + (a.disabled ? 'ok' : 'danger') + '" data-acct="' +
             (a.disabled ? 'enable' : 'disable') + '" data-user="' +
             esc(a.username) + '">' + (a.disabled ? '启用' : '禁用') + '</button></td></tr>';
      });
      box.innerHTML = h + '</tbody></table>';
    }
    acctPage = data.page || 1; acctPages = data.pages || 1;
    document.getElementById('acctPage').textContent =
      '第 ' + acctPage + ' / ' + acctPages + ' 页（共 ' + (data.total || 0) + ' 个账号）';
    document.getElementById('acctPrev').disabled = acctPage <= 1;
    document.getElementById('acctNext').disabled = acctPage >= acctPages;
  }
  async function loadAccounts(page){
    try{
      const q = document.getElementById('acctQ').value.trim();
      const role = document.getElementById('acctRole').value;
      const r = await fetch('/api/admin/accounts?page=' + (page || 1) +
        '&size=20&q=' + encodeURIComponent(q) + '&role=' + encodeURIComponent(role));
      const j = await r.json().catch(function(){ return {}; });
      if (r.ok && j.ok) renderAccounts(j);
      else acctSay(j.error || ('账号列表读取失败（HTTP ' + r.status + '）'));
    }catch(err){ acctSay('网络连接失败，请刷新重试'); }
  }
  async function createAccount(){
    const username = document.getElementById('aUser').value.trim();
    const password = document.getElementById('aPass').value;
    const role = document.getElementById('aRole').value;
    const note = document.getElementById('aNote').value.trim();
    if (!username){ acctSay('请填写用户名'); return; }
    if (password.length < 6 || password.length > 128){
      acctSay('密码长度需在 6~128 位之间'); return;
    }
    const btn = document.getElementById('createAccount');
    btn.disabled = true; acctSay('创建中…', true);
    try{
      const r = await fetch('/api/admin/account', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({action:'create', username, password, role, note})
      });
      const j = await r.json().catch(function(){ return {}; });
      if (r.ok && j.ok){
        acctSay('已创建账号 ' + username, true);
        document.getElementById('aUser').value = '';
        document.getElementById('aPass').value = '';
        document.getElementById('aNote').value = '';
        await loadAccounts(1);
      } else { acctSay(j.error || ('创建失败（HTTP ' + r.status + '）')); }
    }catch(err){ acctSay('网络连接失败，请稍后再试'); }
    btn.disabled = false;
  }
  document.getElementById('createAccount').addEventListener('click', createAccount);
  document.getElementById('acctSearch').addEventListener('click', function(){
    loadAccounts(1);
  });
  document.getElementById('acctQ').addEventListener('keydown', function(ev){
    if (ev.key === 'Enter') loadAccounts(1);
  });
  document.getElementById('acctPrev').addEventListener('click', function(){
    if (acctPage > 1) loadAccounts(acctPage - 1);
  });
  document.getElementById('acctNext').addEventListener('click', function(){
    if (acctPage < acctPages) loadAccounts(acctPage + 1);
  });
  document.getElementById('accounts').addEventListener('click', async function(ev){
    const btn = ev.target.closest('button[data-acct]');
    if (!btn) return;
    const act = btn.getAttribute('data-acct');
    const target = btn.getAttribute('data-user');
    let password = '';
    if (act === 'password'){
      password = prompt('为 ' + target + ' 设置新密码（6~128 位）', '') || '';
      if (password.length < 6 || password.length > 128){
        acctSay('密码长度需在 6~128 位之间'); return;
      }
    } else if (act === 'disable' && !confirm('确定禁用账号 ' + target + '？')) return;
    else if (act === 'role'){
      const next = btn.getAttribute('data-next');
      const text = next === 'admin'
        ? '确定把 ' + target + ' 设为管理员？'
        : '确定取消 ' + target + ' 的管理员权限？';
      if (!confirm(text)) return;
    }
    btn.disabled = true;
    try{
      const isRole = act === 'role';
      const r = await fetch(isRole ? '/api/admin/account_role' : '/api/admin/account', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify(isRole
          ? {username: target, role: btn.getAttribute('data-next')}
          : {action: act, username: target, password})
      });
      const j = await r.json().catch(function(){ return {}; });
      if (r.ok && j.ok){
        acctSay('操作成功：' + target, true);
        await loadAccounts(acctPage);
        load();
      }
      else { acctSay(j.error || ('操作失败（HTTP ' + r.status + '）')); btn.disabled = false; }
    }catch(err){ acctSay('网络连接失败，请稍后再试'); btn.disabled = false; }
  });

  // ---------- 站点设置（仅主管理员） ----------
  function settingsSay(text, ok){
    const el = document.getElementById('settingsState');
    el.textContent = text || '';
    el.style.color = ok ? 'var(--ok)' : 'var(--warn)';
  }
  async function loadSettings(){
    try{
      const r = await fetch('/api/admin/settings');
      const j = await r.json().catch(function(){ return {}; });
      if (!r.ok || !j.ok) return;
      IS_OWNER = !!j.is_owner;
      document.getElementById('regOpen').checked = !!j.register_open;
      if (!IS_OWNER) document.getElementById('siteSettingsSec').style.display = 'none';
      const optAdmin = document.querySelector('#aRole option[value="admin"]');
      if (optAdmin){
        optAdmin.disabled = !IS_OWNER;
        if (!IS_OWNER) document.getElementById('aRole').value = 'member';
      }
    }catch(err){}
  }
  document.getElementById('saveSettings').addEventListener('click', async function(){
    if (!IS_OWNER){ settingsSay('只有主管理员可以开关自助注册'); return; }
    const open = document.getElementById('regOpen').checked;
    const btn = this;
    btn.disabled = true;
    try{
      const r = await fetch('/api/admin/register_open', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({open})
      });
      const j = await r.json().catch(function(){ return {}; });
      if (r.ok && j.ok){ settingsSay('已保存：自助注册' + (open ? '已开启' : '已关闭'), true); load(); }
      else { settingsSay(j.error || ('保存失败（HTTP ' + r.status + '）')); }
    }catch(err){ settingsSay('网络连接失败，请稍后再试'); }
    btn.disabled = false;
  });

  // ---------- 站点展示（截图 / 首屏大图 / 联系方式） ----------
  let display = {showcase: [], hero: {}, contacts: {}};
  let DISPLAY_MAX_MB = 5;
  const CONTACT_IDS = {qq:'ctQq', douyin:'ctDouyin', wechat:'ctWechat', email:'ctEmail'};

  function dispSay(text, ok){
    const el = document.getElementById('displayState');
    el.textContent = text || '';
    el.style.color = ok ? 'var(--ok)' : 'var(--warn)';
  }
  function mediaUrl(v){
    v = String(v || '');
    if (!v) return '';
    if (v.indexOf('http://') === 0 || v.indexOf('https://') === 0) return v;
    return '/images/' + encodeURIComponent(v);
  }
  function shotThumb(src, alt){
    if (src) return '<div class="shot-thumb"><img src="' + esc(src) + '" alt="' +
                    esc(alt) + '" loading="lazy"></div>';
    return '<div class="shot-thumb">截图待补充</div>';
  }
  function shotCard(item, i){
    item = item || {};
    return '<div class="shot-card">' +
      shotThumb(mediaUrl(item.image), item.title || ('功能展示 ' + (i + 1))) +
      '<input data-shot-title="' + i + '" maxlength="60" value="' + esc(item.title || '') +
        '" placeholder="功能展示 ' + (i + 1) + ' 的标题">' +
      '<div class="shot-acts">' +
        '<label class="file-btn">选择图片<input type="file" data-shot-file="' + i +
          '" accept="image/png,image/jpeg,image/webp,image/gif" style="display:none"></label>' +
        '<button data-shot-move="-1" data-idx="' + i + '"' + (i === 0 ? ' disabled' : '') +
          '>上移</button>' +
        '<button data-shot-move="1" data-idx="' + i + '"' +
          (i === (display.showcase || []).length - 1 ? ' disabled' : '') + '>下移</button>' +
        '<button class="danger" data-shot-clear="' + i + '">清空图片</button>' +
      '</div></div>';
  }
  function renderHero(){
    const it = display.hero || {};
    document.getElementById('heroBox').innerHTML =
      '<div class="shot-hero">' +
        shotThumb(mediaUrl(it.image), it.title || '首屏大图') +
        '<div class="shot-fields">' +
          '<label style="font-size:12px;color:var(--ink-2)">首屏大标题' +
            '<input id="heroTitle" maxlength="80" value="' + esc(it.title || '') +
              '" placeholder="留空则显示「站点名 + 原理图开发记录」"></label>' +
          '<div class="shot-acts">' +
            '<label class="file-btn">选择图片<input type="file" data-hero-file="1" ' +
              'accept="image/png,image/jpeg,image/webp,image/gif" style="display:none"></label>' +
            '<button class="danger" data-hero-clear="1">清空图片</button>' +
          '</div>' +
          '<div class="muted" style="font-size:12px">与上面 6 张互不影响；建议 16:9 横向截图。</div>' +
        '</div>' +
      '</div>';
  }
  function fillContacts(){
    const c = display.contacts || {};
    Object.keys(CONTACT_IDS).forEach(function(k){
      document.getElementById(CONTACT_IDS[k]).value = c[k] || '';
    });
  }
  function renderDisplay(){
    document.getElementById('shotList').innerHTML =
      (display.showcase || []).map(shotCard).join('');
    renderHero();
    fillContacts();
  }
  function collectDisplay(){
    display.showcase = (display.showcase || []).map(function(it, i){
      const node = document.querySelector('[data-shot-title="' + i + '"]');
      return {title: node ? node.value.trim() : (it.title || ''), image: it.image || ''};
    });
    const ht = document.getElementById('heroTitle');
    display.hero = {title: ht ? ht.value.trim() : ((display.hero || {}).title || ''),
                    image: (display.hero || {}).image || ''};
    display.contacts = {};
    Object.keys(CONTACT_IDS).forEach(function(k){
      display.contacts[k] = document.getElementById(CONTACT_IDS[k]).value.trim();
    });
    return display;
  }
  async function loadDisplay(){
    try{
      const r = await fetch('/api/admin/site_display');
      const j = await r.json().catch(function(){ return {}; });
      if (!r.ok || !j.ok){
        dispSay(j.error || ('展示设置读取失败（HTTP ' + r.status + '）'), false);
        return;
      }
      display = {showcase: j.showcase || [], hero: j.hero || {},
                 contacts: j.contacts || {}};
      DISPLAY_MAX_MB = Number(j.max_mb || 5);
      renderDisplay();
      dispSay('', true);
    }catch(err){ dispSay('网络连接失败，请刷新重试', false); }
  }
  async function saveDisplay(auto){
    collectDisplay();
    const btn = document.getElementById('saveDisplay');
    if (!auto){ btn.disabled = true; dispSay('保存中…', true); }
    try{
      const r = await fetch('/api/admin/site_display', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({showcase: display.showcase, hero: display.hero,
                              contacts: display.contacts})
      });
      const j = await r.json().catch(function(){ return {}; });
      if (r.ok && j.ok){
        display = {showcase: j.showcase || [], hero: j.hero || {},
                   contacts: j.contacts || {}};
        renderDisplay();
        dispSay('已保存，首页展示立即生效', true);
      } else { dispSay(j.error || ('保存失败（HTTP ' + r.status + '）'), false); }
    }catch(err){ dispSay('网络连接失败，请稍后再试', false); }
    if (!auto) btn.disabled = false;
  }
  function readImageFile(file, cb){
    if (!file) return;
    const ext = (String(file.name || '').split('.').pop() || '').toLowerCase();
    if (['png', 'jpg', 'jpeg', 'webp', 'gif'].indexOf(ext) < 0){
      dispSay('只支持 PNG / JPG / JPEG / WEBP / GIF，不支持 SVG', false);
      return;
    }
    if (file.size > DISPLAY_MAX_MB * 1024 * 1024){
      dispSay('图片不能超过 ' + DISPLAY_MAX_MB + 'MB，请压缩后再上传', false);
      return;
    }
    const reader = new FileReader();
    reader.onload = function(){
      cb(String(reader.result || '').split(',')[1] || '');
    };
    reader.onerror = function(){ dispSay('读取本地图片失败，请重新选择', false); };
    reader.readAsDataURL(file);
  }
  async function uploadDisplayImage(slot, file){
    collectDisplay();
    readImageFile(file, async function(b64){
      if (!b64){ dispSay('图片内容为空，请重新选择', false); return; }
      dispSay('上传中…', true);
      try{
        const r = await fetch('/api/admin/site_image', {
          method:'POST', headers:{'Content-Type':'application/json'},
          body: JSON.stringify({slot: slot, data_b64: b64})
        });
        const j = await r.json().catch(function(){ return {}; });
        if (r.ok && j.ok){
          if (slot === 'hero') display.hero.image = j.image || '';
          else {
            const i = Number(slot.split(':')[1]);
            if (!display.showcase[i]) display.showcase[i] = {title:'', image:''};
            display.showcase[i].image = j.image || '';
          }
          renderDisplay();
          dispSay('图片已上传，首页立即生效；标题记得点保存', true);
        } else { dispSay(j.error || ('上传失败（HTTP ' + r.status + '）'), false); }
      }catch(err){ dispSay('网络连接失败，请稍后再试', false); }
    });
  }
  document.getElementById('siteShowcaseSec').addEventListener('change', function(ev){
    const t = ev.target;
    if (!t || t.type !== 'file') return;
    if (t.hasAttribute('data-shot-file')){
      const i = Number(t.getAttribute('data-shot-file'));
      uploadDisplayImage('showcase:' + i, t.files && t.files[0]);
    } else if (t.hasAttribute('data-hero-file')){
      uploadDisplayImage('hero', t.files && t.files[0]);
    }
    t.value = '';
  });
  document.getElementById('siteShowcaseSec').addEventListener('click', async function(ev){
    if (ev.target.id === 'saveDisplay'){ saveDisplay(false); return; }
    if (ev.target.id === 'reloadDisplay'){ loadDisplay(); return; }
    const mv = ev.target.closest('button[data-shot-move]');
    if (mv){
      collectDisplay();
      const i = Number(mv.getAttribute('data-idx'));
      const j = i + Number(mv.getAttribute('data-shot-move'));
      const list = display.showcase || [];
      if (j < 0 || j >= list.length) return;
      const tmp = list[i]; list[i] = list[j]; list[j] = tmp;
      renderDisplay();
      dispSay('顺序已调整，记得点「保存展示设置」', true);
      return;
    }
    const clr = ev.target.closest('button[data-shot-clear]');
    if (clr){
      collectDisplay();
      const i = Number(clr.getAttribute('data-shot-clear'));
      display.showcase[i].image = '';
      await saveDisplay(true);
      return;
    }
    if (ev.target.hasAttribute('data-hero-clear')){
      collectDisplay();
      display.hero.image = '';
      await saveDisplay(true);
    }
  });

  load();
  loadContent();
  loadDisplay();
  loadSettings().finally(function(){ loadAccounts(1); });
})();
</script>
</body>
</html>
"""


_CONFIG_LOCK = threading.Lock()
_CONFIG = dict(CONFIG_DEFAULTS)


def _merge(base, extra):
    out = dict(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _resolve(value, default):
    """相对路径按程序目录解析；绝对路径原样保留。"""
    p = str(value or default)
    return p if os.path.isabs(p) else os.path.join(ROOT, p)


def load_config():
    """读取 config.json；首次启动自动生成一份模板并提示如何填写。"""
    global _CONFIG, MAX_BYTES, SESSION_MINUTES, PORT, HOST
    global DATA_DIR, DB_PATH, UPLOAD_DIR, PREVIEW_DIR, AVATAR_DIR, IMAGES_DIR
    global BACKUP_DIR, LOG_DIR, GALLERY_DIR, MAX_GALLERY_BYTES
    cfg = dict(CONFIG_DEFAULTS)
    created = False
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = _merge(CONFIG_DEFAULTS, json.load(f))
    except FileNotFoundError:
        created = True
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(CONFIG_DEFAULTS, f, ensure_ascii=False, indent=2)
        except OSError:
            pass
    except (OSError, ValueError):
        pass
    # 环境变量可覆盖（方便云服务器用环境变量管理密码 / 端口）
    smtp = cfg.setdefault("smtp", {})
    for env, key in (("LIB_SMTP_HOST", "host"), ("LIB_SMTP_USER", "user"),
                     ("LIB_SMTP_PASS", "password"), ("LIB_SMTP_FROM", "sender")):
        val = os.environ.get(env)
        if val:
            smtp[key] = val
    if os.environ.get("LIB_SMTP_PORT"):
        try:
            smtp["port"] = int(os.environ["LIB_SMTP_PORT"])
        except ValueError:
            pass

    DATA_DIR = _resolve(cfg.get("data_dir"), "data")
    DB_PATH = _resolve(cfg.get("db_path"), os.path.join(DATA_DIR, "library.db"))
    UPLOAD_DIR = _resolve(cfg.get("upload_dir"), "uploads")
    PREVIEW_DIR = _resolve(cfg.get("preview_dir"), "previews")
    AVATAR_DIR = _resolve(cfg.get("avatar_dir"), "avatars")
    IMAGES_DIR = _resolve(cfg.get("images_dir"), "images")
    BACKUP_DIR = _resolve((cfg.get("backup") or {}).get("dir"), "backups")
    LOG_DIR = _resolve(cfg.get("log_dir"), "logs")
    GALLERY_DIR = _resolve(cfg.get("gallery_dir"), "gallery_uploads")
    try:
        MAX_GALLERY_BYTES = max(1, int(cfg.get("max_gallery_mb") or 60)) * 1024 * 1024
    except (TypeError, ValueError):
        MAX_GALLERY_BYTES = 60 * 1024 * 1024
    try:
        MAX_BYTES = max(1, int(cfg.get("max_upload_mb") or 120)) * 1024 * 1024
    except (TypeError, ValueError):
        MAX_BYTES = 120 * 1024 * 1024
    try:
        SESSION_MINUTES = max(10, int(cfg.get("session_minutes") or 720))
    except (TypeError, ValueError):
        SESSION_MINUTES = 720
    PORT = int(os.environ.get("LIB_PORT") or cfg.get("port") or 8765)
    HOST = os.environ.get("LIB_HOST") or str(cfg.get("host") or "0.0.0.0")

    for d in (DATA_DIR, UPLOAD_DIR, PREVIEW_DIR, AVATAR_DIR, IMAGES_DIR, LOG_DIR,
              GALLERY_DIR):
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            pass
    if created:
        print("=" * 58)
        print("  已生成 config.json：请填写 smtp 段（发信邮箱）后重启，")
        print("  才能使用“邮箱验证码自助注册”。不填也不影响已有账号登录。")
        print("=" * 58)
    with _CONFIG_LOCK:
        _CONFIG = cfg
    return cfg


def init_store():
    """创建 SQLite 存储，并把旧版 users.json / libraries.json 自动迁移过来。"""
    global STORE
    STORE = store.Store(DB_PATH)
    counts = store.migrate_from_json(
        STORE, LEGACY_USERS_PATH, LEGACY_LIBS_PATH,
        os.path.join(DATA_DIR, "legacy"))
    if counts.get("users") or counts.get("libraries"):
        print("  已迁移旧版数据：账号 %d 个、设备库 %d 个（原文件移到 data/legacy/）"
              % (counts["users"], counts["libraries"]))
    return STORE


def config():
    with _CONFIG_LOCK:
        return _CONFIG


def save_config_values(values):
    """一次性写回多个配置项，并立即更新内存（保存后无需重启）。"""
    values = {str(k): v for k, v in (values or {}).items()}
    if not values:
        return {}
    with _CONFIG_LOCK:
        cfg = dict(_CONFIG)
    cfg.update(values)
    tmp = CONFIG_PATH + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)
    except OSError as exc:
        raise ValueError("写入 config.json 失败：%s" % exc)
    with _CONFIG_LOCK:
        _CONFIG.update(values)
    return values


def save_config_value(key, value):
    """把单个配置项写回 config.json，并立即更新内存配置（无需重启）。"""
    save_config_values({str(key): value})
    return value


def site_name():
    """站点名优先取管理员在线编辑的内容，其次 config.json。"""
    try:
        name = str(load_site_content().get("site_name") or "").strip()
    except Exception:
        name = ""
    return name or str(config().get("site_name") or "老橘电气")


def site_name_en():
    """英文名优先取后台可编辑内容；默认固定为 OrangeCircuit（无空格）。"""
    try:
        name = str(load_site_content().get("site_name_en") or "").strip()
    except Exception:
        name = ""
    return name or str(config().get("site_name_en") or "OrangeCircuit")


def terms_text():
    """协议正文：按 TERMS_CANDIDATES 顺序取第一份可读文件，全没有才用内置文本。"""
    global TERMS_USED_PATH
    for path in TERMS_CANDIDATES:
        try:
            with open(path, "r", encoding="utf-8") as f:
                text = f.read().strip()
        except OSError:
            continue
        if text:
            TERMS_USED_PATH = path
            return text
    TERMS_USED_PATH = ""
    return TERMS_FALLBACK


def terms_body_html():
    """把协议纯文本转成简洁 HTML（转义后按标题/列表/段落排版）。"""
    out, in_list = [], False
    for raw in terms_text().splitlines():
        line = raw.strip()
        if line.startswith("- "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append("<li>%s</li>" % _e(line[2:]))
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        if not line:
            continue
        if line.startswith("### "):
            out.append("<h3>%s</h3>" % _e(line[4:]))
        elif line.startswith("## "):
            out.append("<h2>%s</h2>" % _e(line[3:]))
        elif line.startswith("# "):
            out.append("<h2>%s</h2>" % _e(line[2:]))
        else:
            out.append("<p>%s</p>" % _e(line))
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


def is_http_url(value):
    """只接受 http/https 绝对地址。"""
    url = str(value or "").strip()
    try:
        parsed = urlsplit(url)
        return (parsed.scheme in ("http", "https") and bool(parsed.hostname)
                and not any(char.isspace() for char in url))
    except ValueError:
        return False


def is_site_path(value):
    """站内相对地址：以单个 / 开头（排除 // 协议相对地址）。"""
    url = str(value or "").strip()
    return url.startswith("/") and not url.startswith("//") \
        and not any(char.isspace() for char in url)


def updates_dir_candidates():
    """安装包目录候选：config.json 的 updates_dir 优先，其次站点根目录及其上级目录下的 updates。"""
    value = str(config().get("updates_dir") or "").strip()
    out = [value] if value else []
    base = ROOT
    while True:
        out.append(os.path.join(base, "updates"))
        parent = os.path.dirname(base.rstrip("/\\"))
        if not parent or parent == base or parent.endswith(":"):
            break
        base = parent
    return out


def latest_installer():
    """在候选目录里找最新的安装包 .exe 文件名；没有时返回空串。"""
    for folder in updates_dir_candidates():
        try:
            names = [n for n in os.listdir(folder)
                     if n.lower().endswith(".exe")
                     and os.path.isfile(os.path.join(folder, n))]
        except OSError:
            continue
        if not names:
            continue
        try:
            return max(names, key=lambda n: os.path.getmtime(os.path.join(folder, n)))
        except OSError:
            continue
    return ""


def installer_url():
    """安装包的站内下载地址；没有安装包时返回空串。"""
    name = latest_installer()
    return ("/updates/" + quote(name)) if name else ""


def render_hero_links(content):
    links = []
    for key, label in (("gitee_url", "前往 Gitee"), ("github_url", "前往 GitHub"),
                       ("video_tutorial_url", "视频教学")):
        url = content.get(key)
        if is_http_url(url):
            links.append('<a class="btn-ghost" href="%s" target="_blank" '
                         'rel="noopener noreferrer">%s</a>' % (_e(url), label))
        else:
            links.append('<span class="btn-ghost repo-disabled" role="link" '
                         'aria-disabled="true" title="尚未配置地址">%s</span>' % label)
    return "\n".join(links)


PUBLIC_LINKS_STYLE = """
.repo-disabled.btn-ghost,.repo-disabled.btn-ghost:hover{
  color:var(--ink-3,#64748b);background:var(--btn-soft,#e5e7eb);
  border-color:var(--line,#d1d5db);box-shadow:none;transform:none;cursor:default
}
.site-download{position:relative;flex:none}
.site-download summary{display:block;list-style:none;cursor:pointer}
.site-download summary::-webkit-details-marker{display:none}
.site-download summary::after{content:' ▾'}
.site-download-panel{position:absolute;top:100%;right:0;padding-top:6px;z-index:2}
.site-download-links{
  display:grid;gap:2px;padding:6px;border:1px solid var(--line,#e5e7eb);border-radius:10px;
  background:var(--card,#fff);box-shadow:0 8px 22px #0002;
  width:max-content;min-width:128px;max-width:min(300px,calc(100vw - 32px));
  max-height:50vh;overflow:auto
}
.site-download-links a,.site-download-links span{
  display:block;padding:8px 10px;border-radius:6px;font-size:13px;
  color:var(--ink,#1f2937);text-decoration:none;overflow-wrap:anywhere
}
.site-download-links a:hover,.site-download-links a:focus-visible{background:var(--hover,#f3f4f6)}
.site-download-links span{color:var(--ink-3,#64748b)}
"""


def render_download_menu(content):
    links = [('<a href="%s" target="_blank" rel="noopener noreferrer">%s</a>'
              % (_e(item["url"]), _e(item["name"])))
             for item in content["download_links"]
             if item["name"] and (is_http_url(item["url"]) or is_site_path(item["url"]))]
    return ('<details class="site-download"><summary class="nav-dl">下载</summary>'
            '<div class="site-download-panel"><div class="site-download-links">%s</div></div>'
            '</details>' % ("\n".join(links) or '<span>暂无下载链接</span>')) + """
<script>
{
  const menu = document.currentScript.previousElementSibling;
  const trigger = menu.querySelector('summary');
  menu.addEventListener('pointerenter', e => { if (e.pointerType === 'mouse') menu.open = true; });
  menu.addEventListener('pointerleave', e => {
    if (e.pointerType === 'mouse' && menu.querySelector(':focus-visible') === null) menu.open = false;
  });
  trigger.addEventListener('click', e => {
    if (e.pointerType === 'mouse') {
      e.preventDefault();
      menu.open = true;
    }
  });
  document.addEventListener('click', e => { if (!menu.contains(e.target)) menu.open = false; });
  menu.addEventListener('focusout', e => { if (!menu.contains(e.relatedTarget)) menu.open = false; });
  menu.addEventListener('keydown', e => {
    if (e.key === 'Escape' && menu.open) {
      menu.open = false;
      trigger.focus();
    }
  });
}
</script>"""


def default_upload_status():
    """新库默认状态：默认待审核；非法配置回退 pending。"""
    status = str(config().get("upload_default_status") or "pending").strip()
    return status if status in ("approved", "hidden", "pending") else "pending"


def can_see_library(entry, user):
    """已公开库所有人可见；待审核/已下架库仅上传者本人和管理员可见。"""
    if not entry:
        return False
    status = str(entry.get("status") or "approved")
    if status == "approved":
        return True
    if not user:
        return False
    if status == "deleted":
        # 已删除仅保留给上传者本人看状态，管理员也不再展示
        return entry.get("owner") == user
    return entry.get("owner") == user or is_admin(user)


def smtp_ready():
    s = config().get("smtp") or {}
    return bool(s.get("host") and s.get("user"))


# ---------- 账号 ----------
def hash_password(password, salt=None, iterations=PBKDF2_ITER):
    """PBKDF2-SHA256 哈希：只保存盐与摘要，不保存明文密码。"""
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"),
                             salt.encode("utf-8"), int(iterations))
    return {"algo": "pbkdf2_sha256", "iter": int(iterations),
            "salt": salt, "hash": dk.hex()}


def load_users():
    return STORE.users() if STORE else {}


def save_users(users):
    if STORE:
        STORE.replace_users(users)


def set_user(username, password, email="", role="member", iterations=PBKDF2_ITER):
    rec = hash_password(password, iterations=iterations)
    STORE.set_user(username, rec, email=email, role=role)
    return True


def verify_user(username, password):
    u = user_record(username)
    if not isinstance(u, dict) or not u:
        return False
    try:
        calc = hashlib.pbkdf2_hmac(
            "sha256", str(password).encode("utf-8"),
            str(u["salt"]).encode("utf-8"), int(u.get("iter", PBKDF2_ITER)))
        return hmac.compare_digest(calc.hex(), str(u.get("hash")))
    except (KeyError, TypeError, ValueError):
        return False


def find_user_by_email(email):
    email = normalize_email(email)
    if not email or STORE is None:
        return None
    return STORE.user_by_email(email)


def user_record(username):
    return STORE.user(username) if STORE else {}


def is_admin(username):
    return str(user_record(username).get("role") or "") == "admin"


def is_owner(username):
    """主管理员：唯一，可任命管理员/开关自助注册。"""
    return bool(user_record(username).get("is_owner"))


def ensure_admin():
    """首次启动自动创建 admin 账号，并把随机密码打印到控制台。"""
    if STORE.count_users():
        return
    pwd = os.environ.get("LIB_ADMIN_PASS") or secrets.token_urlsafe(9)
    set_user("admin", pwd, role="admin")
    print("=" * 58)
    print("  首次启动：已创建管理员账号")
    print("    账号： admin")
    print("    密码： %s" % pwd)
    print("  请记下密码，登录后可用 adduser 命令添加其他成员。")
    print("=" * 58)


def normalize_email(email):
    return str(email or "").strip().lower()


# ---------- 邮箱验证码 ----------
_CODE_LOCK = threading.Lock()
_CODES = {}        # email -> {"code", "exp", "tries", "sent"}
_SEND_LOG = {}     # email/ip -> [时间戳]


def allow_send(key, limit):
    """同一邮箱 / IP 每小时最多发几封。"""
    now = time.time()
    with _CODE_LOCK:
        hist = [t for t in (_SEND_LOG.get(key) or []) if now - t < 3600]
        if len(hist) >= limit:
            _SEND_LOG[key] = hist
            return False
        hist.append(now)
        _SEND_LOG[key] = hist
        return True


def issue_code(email):
    code = "%06d" % secrets.randbelow(1_000_000)
    with _CODE_LOCK:
        _CODES[email] = {"code": code, "exp": time.time() + CODE_TTL_MINUTES * 60,
                         "tries": 0}
    return code


def check_code(email, code):
    """校验验证码；成功后立即作废。"""
    with _CODE_LOCK:
        ent = _CODES.get(email)
        if not ent:
            return False
        if ent["exp"] < time.time():
            _CODES.pop(email, None)
            return False
        ent["tries"] += 1
        if ent["tries"] > CODE_MAX_TRIES:
            _CODES.pop(email, None)
            return False
        if not hmac.compare_digest(str(code or ""), ent["code"]):
            return False
        _CODES.pop(email, None)
        return True


def send_code_email(to_addr, code):
    """通过配置的 SMTP 发验证码邮件；失败抛 RuntimeError（带原因）。"""
    if not smtp_ready():
        raise RuntimeError("服务器还没有配置发信邮箱，请联系管理员填写 config.json 的 smtp 段")
    s = config().get("smtp") or {}
    host = str(s.get("host") or "")
    try:
        port = int(s.get("port") or 465)
    except (TypeError, ValueError):
        port = 465
    user = str(s.get("user") or "")
    pwd = str(s.get("password") or "")
    sender = str(s.get("sender") or user)
    sender_name = str(s.get("sender_name") or site_name())
    if not user or not pwd:
        raise RuntimeError("发信邮箱缺少账号或授权码，请检查 config.json 的 smtp 段")
    msg = EmailMessage()
    msg["Subject"] = "【%s】注册验证码：%s" % (site_name(), code)
    msg["From"] = formataddr((sender_name, sender))
    msg["To"] = to_addr
    msg.set_content(
        "你正在注册「%s」。\n\n验证码：%s\n\n%d 分钟内有效。如非本人操作，请忽略本邮件。\n"
        % (site_name(), code, CODE_TTL_MINUTES))
    try:
        if bool(s.get("ssl", True)):
            with smtplib.SMTP_SSL(host, port, timeout=20) as smtp:
                smtp.login(user, pwd)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=20) as smtp:
                smtp.starttls()
                smtp.login(user, pwd)
                smtp.send_message(msg)
    except smtplib.SMTPAuthenticationError:
        raise RuntimeError("发信邮箱登录失败：请确认 smtp.user 与授权码（不是登录密码）正确，"
                           "且邮箱已开启 SMTP 服务")
    except (OSError, smtplib.SMTPException) as exc:
        raise RuntimeError("邮件发送失败：%s" % exc)


# ---------- 会话 ----------
SESSIONS = {}
_FAILS = {}
_LOCK = threading.Lock()


def new_session(user):
    token = secrets.token_urlsafe(32)
    with _LOCK:
        SESSIONS[token] = [user, time.time() + SESSION_MINUTES * 60]
    return token


def session_user(token):
    if not token:
        return None
    with _LOCK:
        ent = SESSIONS.get(token)
        if not ent:
            return None
        if ent[1] < time.time():
            SESSIONS.pop(token, None)
            return None
        user = ent[0]
    if user and user_record(user).get("disabled"):
        # 账号被管理员禁用后，已有会话立即失效
        drop_session(token)
        return None
    with _LOCK:
        ent = SESSIONS.get(token)
        if ent:
            ent[1] = time.time() + SESSION_MINUTES * 60      # 有操作就续期
    return user


def drop_session(token):
    with _LOCK:
        SESSIONS.pop(token, None)


def _fail_record(ip):
    with _LOCK:
        return _FAILS.get(ip)


def _mark_fail(ip):
    with _LOCK:
        rec = _FAILS.get(ip) or [0, 0.0]
        rec[0] += 1
        rec[1] = time.time()
        _FAILS[ip] = rec


def _clear_fail(ip):
    with _LOCK:
        _FAILS.pop(ip, None)


def too_many_fails(ip):
    rec = _fail_record(ip)
    return bool(rec and rec[0] >= MAX_FAILS
                and time.time() - rec[1] < LOCK_SECONDS)


# ---------- 设备库索引 ----------
_LIBS_LOCK = threading.Lock()
_PAYLOAD_CACHE = {}
_CACHE_MAX_BYTES = 8 * 1024 * 1024


def load_libs(sort="time"):
    return STORE.libraries(sort) if STORE else []


def save_libs(libs):
    if STORE:
        STORE.replace_libraries(libs)


NOTE_MAX_CHARS = 200
LIB_NAME_MAX_CHARS = 60


def safe_name(name):
    """文件名清洗：去掉路径与换行等控制字符，防止目录穿越。"""
    raw = str(name or "").replace("\\", "/")
    base = os.path.basename(raw)
    base = re.sub(r"[\x00-\x1f\x7f]", "", base).strip()
    return base[:150]


def clean_text(value, limit):
    """去掉控制字符、压缩首尾空白并截断到 limit 个字符。"""
    text = re.sub(r"[\x00-\x1f\x7f]", " ", str(value or "")).strip()
    return text[:int(limit)]


def clean_note(value):
    return clean_text(value, NOTE_MAX_CHARS)


def clean_multiline(value, limit):
    """保留换行的文本清洗（审核备注等），去掉其它控制字符并截断。"""
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[\x00-\x09\x0b-\x1f\x7f]", " ", text)
    return text.strip()[:int(limit)]


def clean_library_name(value):
    return clean_text(value, LIB_NAME_MAX_CHARS)


# ---------- 首页内容（管理员在线编辑，存 content 表） ----------
SEVERITY_LABELS = {"high": "高", "mid": "中", "low": "低"}
SEVERITY_CLASSES = {"high": "sev-high", "mid": "sev-mid", "low": "sev-low"}
PLAN_STATE_LABELS = {"doing": "进行中", "todo": "计划中"}
PRIORITY_LABELS = {"high": "高", "mid": "中", "low": "低"}


def _as_list(value):
    if isinstance(value, str):
        return [line.strip() for line in value.splitlines() if line.strip()]
    return value if isinstance(value, list) else []


def normalize_site_content(data):
    """把管理员提交的内容清洗到固定结构：去控制字符、限长、丢弃空条目。"""
    src = data if isinstance(data, dict) else {}
    out = {}
    for key, limit in (("site_name", 40), ("site_name_en", 40), ("tagline", 120),
                       ("intro", 600), ("author", 40), ("icp", 80),
                       ("gongan_beian", 80),
                       ("gitee_url", 300), ("github_url", 300),
                       ("video_tutorial_url", 300),
                       ("now_version", 24),
                       ("now_tag", 40), ("now_date", 40), ("now_note", 80),
                       ("now_commits", 12), ("now_fixed", 12),
                       ("now_pending", 12), ("feature_title", 80),
                       ("feature_intro", 300)):
        # 首页简介 / 功能说明允许按回车分段，保存时必须保留换行
        clean = clean_multiline if key in ("intro", "feature_intro") else clean_text
        text = clean(src.get(key), limit)
        out[key] = text or DEFAULT_CONTENT[key]

    def items(key, build, max_items):
        raw = _as_list(src.get(key)) if key in src else list(DEFAULT_CONTENT[key])
        result = []
        for item in raw[:max_items]:
            if not isinstance(item, dict):
                continue
            built = build(item)
            if built:
                result.append(built)
        return result

    def progress_item(item):
        title = clean_text(item.get("title"), 80)
        if not title:
            return None
        return {"date": clean_text(item.get("date"), 20), "title": title,
                "text": clean_multiline(item.get("text"), 300)}

    def timeline_item(item):
        title = clean_text(item.get("title"), 100)
        if not title:
            return None
        points = [clean_text(p, 200) for p in _as_list(item.get("points"))[:8]]
        return {"version": clean_text(item.get("version"), 24),
                "date": clean_text(item.get("date"), 24), "title": title,
                "points": [p for p in points if p]}

    def issue_item(item):
        title = clean_text(item.get("title"), 100)
        if not title:
            return None
        sev = str(item.get("severity") or "mid").strip().lower()
        if sev not in SEVERITY_LABELS:
            sev = "mid"
        return {"severity": sev, "title": title,
                "text": clean_multiline(item.get("text"), 400),
                "impact": clean_multiline(item.get("impact"), 200)}

    def plan_item(item):
        title = clean_text(item.get("title"), 100)
        if not title:
            return None
        state = str(item.get("state") or "todo").strip().lower()
        if state not in PLAN_STATE_LABELS:
            state = "todo"
        pri = str(item.get("priority") or "mid").strip().lower()
        if pri not in PRIORITY_LABELS:
            pri = "mid"
        return {"state": state, "priority": pri, "title": title,
                "text": clean_multiline(item.get("text"), 300)}

    def feature_item(item):
        title = clean_text(item.get("title"), 80)
        if not title:
            return None
        return {"title": title, "text": clean_multiline(item.get("text"), 600)}

    def manual_item(item):
        title = clean_text(item.get("title"), 80)
        if not title:
            return None
        return {"title": title, "body": str(item.get("body") or "")[:6000]}

    def download_item(item):
        name = clean_text(item.get("name"), 80)
        url = clean_text(item.get("url"), 300)
        return {"name": name, "url": url} if name or url else None

    if "download_links" not in src:
        legacy_url = clean_text(src.get("download_url"), 300)
        if legacy_url:
            src = dict(src, download_links=[{"name": "安装包下载", "url": legacy_url}])
    out["download_links"] = items("download_links", download_item, 50)
    out["progress"] = items("progress", progress_item, 12)
    out["timeline"] = items("timeline", timeline_item, 20)
    out["issues"] = items("issues", issue_item, 20)
    out["plan"] = items("plan", plan_item, 20)
    out["features"] = items("features", feature_item, 30)
    out["manual"] = items("manual", manual_item, 50)
    return out


def load_site_content():
    """读数据库里的首页内容；没保存过（或损坏）时回退到默认文案。

    旧版 config.json 的 site_download_url / site_gitee_url / site_github_url
    只在内容里从未保存过对应键时作为一次性迁移值，避免新旧字段互相打架。
    """
    raw = STORE.get_content(CONTENT_KEY, "") if STORE else ""
    saved = False
    if not raw:
        data = DEFAULT_CONTENT
    else:
        try:
            data = json.loads(raw)
            saved = isinstance(data, dict)
        except (ValueError, TypeError):
            data = DEFAULT_CONTENT
    content = normalize_site_content(data)
    for key, cfg_key in (("gitee_url", "site_gitee_url"),
                         ("github_url", "site_github_url")):
        if saved and isinstance(data, dict) and key in data:
            continue
        legacy = config().get(cfg_key)
        if is_http_url(legacy):
            content[key] = str(legacy).strip()
    if not saved or not ("download_links" in data or "download_url" in data):
        legacy = config().get("site_download_url")
        if is_http_url(legacy):
            content["download_links"] = [{"name": "安装包下载", "url": str(legacy).strip()}]
    return content


def validate_content_urls(content):
    """校验仓库地址和下载菜单条目。"""
    for key, label in (("gitee_url", "Gitee 开源地址"),
                       ("github_url", "GitHub 开源地址"),
                       ("video_tutorial_url", "视频教学链接")):
        url = str(content.get(key) or "").strip()
        if url and not is_http_url(url):
            raise ValueError("%s 必须是 http:// 或 https:// 开头的地址" % label)
    for index, item in enumerate(content["download_links"], 1):
        if not item["name"] or not (is_http_url(item["url"]) or is_site_path(item["url"])):
            raise ValueError("第 %d 条下载链接需填写名称，地址填 http(s):// 开头的网址，"
                             "或站内路径（如 /download）" % index)


def save_site_content(data):
    content = normalize_site_content(data)
    validate_content_urls(content)
    if STORE:
        STORE.set_content(CONTENT_KEY, json.dumps(content, ensure_ascii=False))
    return content


def _e(value):
    return html.escape(str(value or ""), quote=True)


def render_progress_html(items):
    if not items:
        return '<li><time></time><div><p>暂无进展记录。</p></div></li>'
    return "\n".join(
        '<li><time datetime="%s">%s</time><div><h3>%s</h3><p>%s</p></div></li>'
        % (_e(it.get("date")), _e(it.get("date")), _e(it.get("title")),
           _e(it.get("text"))) for it in items)


def render_gongan_beian_html(value):
    """渲染页脚公安备案：带盾牌图标，点击跳转到公安备案查询页。"""
    text = str(value or "").strip()
    if not text:
        return ""
    digits = "".join(ch for ch in text if ch.isdigit())
    href = ("https://www.beian.gov.cn/portal/registerSystemInfo?recordcode=%s"
            % digits) if digits else "https://www.beian.gov.cn/"
    icon = ('<svg class="gb-icon" viewBox="0 0 20 20" aria-hidden="true">'
            '<path fill="currentColor" d="M10 1.5l7 2.6v5.2c0 3.8-2.7 7.3-7 8.4'
            '-4.3-1.1-7-4.6-7-8.4V4.1l7-2.6z"/>'
            '<path fill="#fff" d="M8.8 12.3L6.5 10l-.9.9 3.2 3.2 4.8-4.8-.9-.9z"/></svg>')
    return ('<a class="gongan-beian" href="%s" target="_blank" '
            'rel="noopener noreferrer">%s<span>%s</span></a>'
            % (_e(href), icon, _e(text)))


def render_timeline_html(items):
    if not items:
        return '<li class="tl-item"><article class="tl-card"><h3>暂无版本记录</h3></article></li>'
    out = []
    for i, it in enumerate(items):
        badge = '<span class="tl-badge">最新</span>' if i == 0 else ""
        out.append(
            '<li class="tl-item%s"><article class="tl-card"><div class="tl-head">'
            '<span class="tl-ver">%s</span><time datetime="%s">%s</time>%s</div>'
            '<h3>%s</h3></article></li>'
            % (" is-new" if i == 0 else "", _e(it.get("version")),
               _e(it.get("date")), _e(it.get("date")), badge,
               _e(it.get("title"))))
    return "\n".join(out)


def render_issues_html(items):
    if not items:
        return ('<li class="issue sev-low"><div class="issue-main">'
                '<h3>暂无已知问题</h3></div><span class="sev sev-low">低</span></li>')
    out = []
    for it in items:
        sev = it.get("severity") if it.get("severity") in SEVERITY_LABELS else "mid"
        extra = ('<p>%s</p>' % _e(it.get("impact"))) if it.get("impact") else ""
        out.append(
            '<li class="issue %s"><div class="issue-main"><h3>%s</h3>'
            '<p>%s</p>%s</div><span class="sev %s">%s</span></li>'
            % (SEVERITY_CLASSES[sev], _e(it.get("title")), _e(it.get("text")),
               extra, SEVERITY_CLASSES[sev], SEVERITY_LABELS[sev]))
    return "\n".join(out)


def render_plan_html(items):
    if not items:
        return '<li class="plan"><div class="plan-main"><p>暂无计划。</p></div></li>'
    out = []
    for it in items:
        state = it.get("state") if it.get("state") in PLAN_STATE_LABELS else "todo"
        pri = it.get("priority") if it.get("priority") in PRIORITY_LABELS else "mid"
        out.append(
            '<li class="plan"><span class="plan-state %s">%s</span>'
            '<div class="plan-main"><h3>%s</h3><p>%s</p></div>'
            '<span class="pri p-%s">%s</span></li>'
            % (state, PLAN_STATE_LABELS[state], _e(it.get("title")),
               _e(it.get("text")), pri, PRIORITY_LABELS[pri]))
    return "\n".join(out)


def render_features_html(items):
    if not items:
        return '<li><p>暂无功能记录</p></li>'
    return "\n".join(
        '<li><h3>%s</h3><p>%s</p></li>' % (_e(it.get("title")), _e(it.get("text")))
        for it in items)


def render_manual_body(text):
    """使用说明正文：转义后只支持安全子集（标题 / 列表 / 加粗 / 段落）。"""
    out, in_list = [], False

    def inline(raw):
        safe = _e(raw)
        # 允许 **粗体**，其余标签全部已被转义
        return re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", safe)

    for raw in str(text or "").splitlines():
        line = raw.strip()
        if line.startswith("- "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append("<li>%s</li>" % inline(line[2:]))
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        if not line:
            continue
        if line.startswith("### "):
            out.append("<h3>%s</h3>" % inline(line[4:]))
        elif line.startswith("## "):
            out.append("<h2>%s</h2>" % inline(line[3:]))
        elif line.startswith("# "):
            out.append("<h2>%s</h2>" % inline(line[2:]))
        else:
            out.append("<p>%s</p>" % inline(line))
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


SHOWCASE_SLOTS = 6


def clean_site_image(value):
    """后台提交的图片值：允许 http(s) 地址或 images/ 下的文件名，其余丢弃。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if is_http_url(text):
        return text[:300]
    name = text.replace("\\", "/").lstrip("/")
    if name.startswith("images/"):
        name = name[len("images/"):]
    ext = os.path.splitext(name)[1].lower()
    if not name or "/" in name or name.startswith(".") or ext not in SITE_IMAGE_EXTS:
        return ""
    return name[:160]


def normalize_showcase(value):
    """固定 6 个展示位：标题可空（前台回退为「功能展示 N」），图片可空（占位）。"""
    raw = value if isinstance(value, list) else []
    out = []
    for i in range(SHOWCASE_SLOTS):
        item = raw[i] if i < len(raw) and isinstance(raw[i], dict) else {}
        out.append({"title": clean_text(item.get("title"), 60),
                    "image": clean_site_image(item.get("image"))})
    return out


def normalize_hero(value):
    src = value if isinstance(value, dict) else {}
    return {"title": clean_text(src.get("title"), 80),
            "image": clean_site_image(src.get("image"))}


def normalize_contacts(value, strict=False):
    """作者联系方式：留空允许，strict=True 时校验邮箱格式。"""
    src = value if isinstance(value, dict) else {}
    out = {}
    for key, limit in (("qq", 40), ("douyin", 80), ("wechat", 80), ("email", 120)):
        out[key] = clean_text(src.get(key), limit)
    if strict and out["email"] and not EMAIL_RE.fullmatch(out["email"]):
        raise ValueError("邮箱格式不正确，请填写完整的邮箱地址")
    return out


def display_state():
    """后台读取 / 保存后返回的统一结构。"""
    cfg = config()
    return {"showcase": normalize_showcase(cfg.get("site_showcase")),
            "hero": normalize_hero(cfg.get("site_hero_image")),
            "contacts": normalize_contacts(cfg.get("site_contacts"))}


def save_site_display(payload):
    """保存展示位、首屏大图与联系方式；未提交的键保持原值。"""
    if not isinstance(payload, dict):
        raise ValueError("提交内容格式不正确")
    values = {}
    if "showcase" in payload:
        values["site_showcase"] = normalize_showcase(payload.get("showcase"))
    if "hero" in payload:
        values["site_hero_image"] = normalize_hero(payload.get("hero"))
    if "contacts" in payload:
        values["site_contacts"] = normalize_contacts(payload.get("contacts"), strict=True)
    if not values:
        raise ValueError("没有需要保存的内容")
    save_config_values(values)
    return display_state()


def sniff_image_ext(data):
    """按文件头识别位图类型；识别不了（包括 SVG/HTML）一律返回空串。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return ""


def save_site_image(kind, data):
    """把后台上传的展示图写入 images/，文件名带时间戳与随机串，不覆盖旧图。"""
    if not data:
        raise ValueError("图片内容为空，请重新选择")
    if len(data) > SITE_IMAGE_MAX_BYTES:
        raise ValueError("图片不能超过 %dMB，请压缩后再上传" %
                         (SITE_IMAGE_MAX_BYTES // (1024 * 1024)))
    ext = sniff_image_ext(data)
    if not ext:
        raise ValueError("仅支持 PNG / JPG / JPEG / WEBP / GIF，不支持 SVG")
    label = "hero" if kind == "hero" else "shot"
    name = "site_%s_%s_%s%s" % (label, time.strftime("%Y%m%d%H%M%S"),
                                secrets.token_hex(3), ext)
    try:
        os.makedirs(IMAGES_DIR, exist_ok=True)
        with open(os.path.join(IMAGES_DIR, name), "wb") as f:
            f.write(data)
    except OSError as exc:
        raise ValueError("图片保存失败：%s" % exc)
    return name


def media_src(value):
    """配置里的图片值 → 可访问地址。

    - http(s) 原样使用；
    - 其余当作本目录 images/ 下的文件名，输出 /images/<文件名>。
    """
    text = str(value or "").strip()
    if not text:
        return ""
    if is_http_url(text):
        return text
    name = text.replace("\\", "/").lstrip("/")
    if name.startswith("images/"):
        name = name[len("images/"):]
    if not name or "/" in name:
        return ""
    return "/images/" + quote(name)


def render_showcase_html():
    """「最新进展」上方 6 个功能展示位；标题与图片都来自 config.json。"""
    raw = config().get("site_showcase")
    raw = raw if isinstance(raw, list) else []
    out = []
    for i in range(SHOWCASE_SLOTS):
        item = raw[i] if i < len(raw) and isinstance(raw[i], dict) else {}
        title = str(item.get("title") or "").strip() or "功能展示 %d" % (i + 1)
        src = media_src(item.get("image"))
        if src:
            media = ('<a class="shot-img shot-open" href="%s" target="_blank" rel="noopener" '
                     'aria-label="查看截图：%s"><img src="%s" alt="%s" loading="lazy" '
                     'decoding="async"></a>' % (_e(src), _e(title), _e(src), _e(title)))
        else:
            media = '<div class="shot-img"><span class="shot-empty">截图待补充</span></div>'
        out.append('<figure class="shot">%s'
                   '<figcaption>%s</figcaption></figure>' % (media, _e(title)))
    return "\n".join(out)


def render_contacts_html():
    """作者联系方式：只渲染填了值的项，全空时整块不输出。"""
    data = config().get("site_contacts")
    data = data if isinstance(data, dict) else {}
    parts = []
    for key, label in (("qq", "QQ"), ("douyin", "抖音"), ("wechat", "微信")):
        val = str(data.get(key) or "").strip()
        if val:
            parts.append('<span class="contact"><b>%s</b>%s</span>' % (label, _e(val)))
    email = str(data.get("email") or "").strip()
    if email:
        parts.append('<a class="contact" href="mailto:%s"><b>邮箱</b>%s</a>'
                     % (_e(email), _e(email)))
    if not parts:
        return ""
    return '<div class="hero-contacts">%s</div>' % " ".join(parts)


def render_site_content():
    """首页所有可编辑占位符的替换值（全部经过 HTML 转义）。"""
    c = load_site_content()
    hero = config().get("site_hero_image")
    hero = hero if isinstance(hero, dict) else {}
    hero_title = str(hero.get("title") or "").strip() or (c["site_name"] + "原理图开发记录")
    hero_src = media_src(hero.get("image"))
    intro = c["intro"]
    lines = [line.strip() for line in intro.splitlines() if line.strip()]
    if lines and all(line.startswith("⊙") for line in lines):
        intro_html = '<ul class="lead hero-points">%s</ul>' % "".join(
            "<li>%s</li>" % _e(line[1:].strip()) for line in lines)
    else:
        intro_html = '<p class="lead">%s</p>' % _e(intro)
    return {
        "HERO_TITLE": _e(hero_title),
        "HERO_ART_CLASS": " has-image" if hero_src else "",
        "HERO_IMAGE_TAG": ('<img class="hero-shot" src="%s" alt="%s">'
                           % (_e(hero_src), _e(hero_title))) if hero_src else "",
        "SHOWCASE_HTML": render_showcase_html(),
        "CONTACTS_HTML": render_contacts_html(),
        "SITE_ONLINE_EN": _e(c["site_name_en"]),
        "TAGLINE": _e(c["tagline"]),
        "INTRO": intro_html,
        "AUTHOR": _e(c["author"]),
        "ICP": _e(c["icp"]),
        "GONGAN_BEIAN": render_gongan_beian_html(c["gongan_beian"]),
        "NOW_VERSION": _e(c["now_version"]),
        "NOW_TAG": _e(c["now_tag"]),
        "NOW_DATE": _e(c["now_date"]),
        "NOW_NOTE": _e(c["now_note"]),
        "NOW_COMMITS": _e(c["now_commits"]),
        "NOW_FIXED": _e(c["now_fixed"]),
        "NOW_PENDING": _e(c["now_pending"]),
        "FEATURE_TITLE": _e(c["feature_title"]),
        "FEATURE_INTRO": _e(c["feature_intro"]),
        "FEATURES_HTML": render_features_html(c["features"]),
        "PROGRESS_HTML": render_progress_html(c["progress"]),
        "TIMELINE_HTML": render_timeline_html(c["timeline"]),
        "ISSUES_HTML": render_issues_html(c["issues"]),
        "PLAN_HTML": render_plan_html(c["plan"]),
    }


def logo_path():
    for path in LOGO_CANDIDATES:
        if os.path.isfile(path):
            return path
    return ""


def _dev_key(dev):
    """零部件去重键：名称 + 型号 + 设备类型。"""
    if not isinstance(dev, dict):
        return ("", "", "")
    return (str(dev.get("name") or "").strip().lower(),
            str(dev.get("part_number") or "").strip().lower(),
            str(dev.get("category") or "").strip().lower())


def merge_payloads(old_payload, new_payload):
    """把新库并入旧库：同键覆盖旧内容，不同键追加。

    返回 (合并后的 payload, 新 payload 下标→合并后下标, 旧 payload 下标→合并后下标,
          新增数, 覆盖数, 被覆盖的下标集合)。
    """
    def devices(payload):
        return [d for d in (payload.get("devices") or []) if isinstance(d, dict)]

    old_devices, new_devices = devices(old_payload), devices(new_payload)
    new_by_key = {}
    for dev in new_devices:
        new_by_key[_dev_key(dev)] = dev            # 同一文件内重复时以最后一件为准

    merged, used, replaced_targets, old_index_map = [], set(), set(), {}
    for i, dev in enumerate(old_devices):
        key = _dev_key(dev)
        if key in used:                              # 旧库内部重复也只保留一份
            continue
        old_index_map[i] = len(merged)
        if key in new_by_key:
            merged.append(new_by_key[key])
            replaced_targets.add(len(merged) - 1)
        else:
            merged.append(dev)
        used.add(key)
    added = 0
    for key, dev in new_by_key.items():
        if key in used:
            continue
        merged.append(dev)
        used.add(key)
        added += 1

    index_of = {_dev_key(dev): i for i, dev in enumerate(merged)}
    new_index_map = {i: index_of[_dev_key(dev)]
                     for i, dev in enumerate(new_devices)
                     if _dev_key(dev) in index_of}

    cats = dict(old_payload.get("categories") or {})
    cats.update(new_payload.get("categories") or {})
    out = dict(old_payload)
    out["categories"] = cats
    out["devices"] = merged
    out["exported_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    return (out, new_index_map, old_index_map, added,
            len(replaced_targets), replaced_targets)


def write_payload(path, payload):
    """原子写入 .oclib（JSON），返回字节数。"""
    data = json.dumps(payload, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")
    return write_raw(path, data)


def write_raw(path, data):
    """原子写入原始字节（整库原样上传），返回字节数。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)
    return len(data)


def remove_preview_index(lid, index):
    for suffix in ("s", "l"):
        path = os.path.join(preview_dir(lid), "%d_%s.png" % (int(index), suffix))
        try:
            os.remove(path)
        except OSError:
            pass
    invalidate_previews(lid)


def _preview_name(index, suffix):
    return "%d_%s.png" % (int(index), suffix)


def _copy_previews(src_lid, index_map, dest_dir, skip=()):
    """把源库预览图按 index_map 复制到 dest_dir；skip 里的目标下标不复制。"""
    src_dir = preview_dir(src_lid)
    try:
        names = os.listdir(src_dir)
    except OSError:
        return
    skip = set(skip)
    for fn in names:
        m = _PREVIEW_NAME_RE.fullmatch(fn)
        if not m:
            continue
        idx = int(m.group(1))
        if index_map is not None and idx not in index_map:
            continue
        target = index_map[idx] if index_map is not None else idx
        if target in skip:
            continue
        suffix = m.group(2)
        try:
            shutil.copyfile(os.path.join(src_dir, fn),
                            os.path.join(dest_dir, _preview_name(target, suffix)))
        except OSError:
            pass


def _drop_preview_file(dirpath, index):
    for suffix in ("s", "l"):
        try:
            os.remove(os.path.join(dirpath, _preview_name(index, suffix)))
        except OSError:
            pass


def _swap_preview_dir(lid, staging):
    """用 staging 目录整体替换预览目录；失败时保留原目录。"""
    target = preview_dir(lid)
    backup = target + ".old"
    try:
        if os.path.isdir(backup):
            shutil.rmtree(backup, ignore_errors=True)
        if os.path.isdir(target):
            os.replace(target, backup)
        os.replace(staging, target)
        if os.path.isdir(backup):
            shutil.rmtree(backup, ignore_errors=True)
    except OSError as exc:
        print("  [警告] 替换预览目录失败：%s" % exc)
        if not os.path.isdir(target) and os.path.isdir(backup):
            try:
                os.replace(backup, target)
            except OSError:
                pass
    invalidate_previews(lid)


def parts_from_payload(payload):
    """把 payload 里的 devices 整理成列表视图，index 为 devices 下标。"""
    parts = []
    labels = payload.get("categories") if isinstance(payload.get("categories"), dict) else {}
    for i, dev in enumerate(payload.get("devices") or []):
        if not isinstance(dev, dict):
            continue
        conns = [c for c in (dev.get("connectors") or []) if isinstance(c, dict)]
        pins = sum(len([p for p in (c.get("pins") or []) if isinstance(p, dict)])
                   for c in conns)
        cat = str(dev.get("category") or "")
        parts.append({
            "index": i,
            "name": str(dev.get("name") or "").strip() or "未命名设备",
            "model": str(dev.get("part_number") or ""),
            "category": cat,
            "category_name": category_label(cat, labels),
            "subcategory": str(dev.get("subcategory") or ""),
            "connectors": len(conns),
            "symbol_variant": str(dev.get("symbol_variant") or "auto"),
            "pins": pins,
        })
    return parts


def symbol_variant_label(category, declared):
    labels = {"simple": "单体符号", "split": "分离符号",
              "terminal": "端子排", "multipage": "多页分布"}
    automatic = {"relay": "split", "contactor": "split",
                 "terminal": "multipage", "controller": "multipage"}
    variant = str(declared or "").strip()
    if variant in ("", "auto"):
        variant = automatic.get(category, "simple")
    return labels.get(variant, labels["simple"])


def device_detail(entry, index):
    """只读浏览：某台设备的分类、插头与引脚明细（不返回附件与符号原始数据）。"""
    payload = read_payload(entry)
    devices = payload.get("devices") if isinstance(payload.get("devices"), list) else []
    if index < 0 or index >= len(devices) or not isinstance(devices[index], dict):
        raise ValueError("器件不存在")
    dev = devices[index]
    labels = payload.get("categories") if isinstance(payload.get("categories"), dict) else {}
    cat = str(dev.get("category") or "")
    cat_name = category_label(cat, labels)
    if cat_name == cat:
        cat_name = derived_category_names(parts_from_payload(payload)).get(cat, cat_name)
    connectors = []
    for i, conn in enumerate(dev.get("connectors") or []):
        if not isinstance(conn, dict):
            continue
        pins = []
        for pin in conn.get("pins") or []:
            if not isinstance(pin, dict):
                continue
            pins.append({
                "number": str(pin.get("number") or pin.get("pin") or ""),
                "name": str(pin.get("name") or pin.get("label") or ""),
                "type": str(pin.get("type") or ""),
                "note": str(pin.get("note") or ""),
                "definition": str(pin.get("definition") or ""),
                "description": str(pin.get("description") or ""),
                "remark": str(pin.get("remark") or ""),
            })
        connectors.append({
            "index": i,
            "name": str(conn.get("name") or "").strip() or "插头 %d" % (i + 1),
            "model": str(conn.get("model") or ""),
            "model_wire": str(conn.get("model_wire") or ""),
            "plug_no": str(conn.get("plug_no") or ""),
            "image_b64": str(conn.get("image_b64") or ""),
            "pins": pins,
        })
    layout_images = []
    for attachment in dev.get("attachments") or []:
        if not isinstance(attachment, dict):
            continue
        filename = str(attachment.get("filename") or "")
        data_b64 = str(attachment.get("data_b64") or "")
        if filename.startswith("__cabinet_layout__") and data_b64.startswith("iVBOR"):
            layout_images.append({
                "name": "二维布局图",
                "data_b64": data_b64,
            })
    return {
        "index": index,
        "name": str(dev.get("name") or "").strip() or "未命名设备",
        "model": str(dev.get("part_number") or ""),
        "category": cat,
        "category_name": cat_name,
        "subcategory": str(dev.get("subcategory") or ""),
        "symbol_variant_name": symbol_variant_label(cat, dev.get("symbol_variant")),
        "connectors": connectors,
        "layout_images": layout_images,
    }


def parse_device_db(data):
    """把整库原样上传的 .ocdb（SQLite）解析成与 .oclib 同构的 payload。

    只读 devices / connectors / pins / attachments，设备按 id 升序；
    附件与插头图片转 base64，供预览/单件下载与附件上限校验使用。
    """
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(suffix=".ocdb")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        conn = sqlite3.connect(tmp)
        conn.row_factory = sqlite3.Row
        try:
            tables = {str(r["name"]) for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if "devices" not in tables:
                raise ValueError("不是有效的设备库 .ocdb 文件（缺少 devices 表）")

            def rows_of(table):
                if table not in tables:
                    return []
                return [dict(r) for r in conn.execute(
                    "SELECT * FROM %s ORDER BY id" % table)]

            dev_rows = rows_of("devices")
            conn_rows = rows_of("connectors")
            pin_rows = rows_of("pins")
            att_rows = rows_of("attachments")
            cats = {}
            if "settings" in tables:
                try:
                    row = conn.execute(
                        "SELECT value FROM settings WHERE key=?",
                        ("categories/custom",)).fetchone()
                    if row:
                        data_obj = json.loads(row["value"] or "{}")
                        if isinstance(data_obj, dict):
                            cats = data_obj
                except (sqlite3.DatabaseError, TypeError, ValueError):
                    cats = {}
        finally:
            conn.close()
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass

    pins_by_conn = {}
    for p in pin_rows:
        pins_by_conn.setdefault(int(p.get("connector_id") or 0), []).append({
            "number": str(p.get("number") or ""),
            "name": str(p.get("name") or ""),
            "description": str(p.get("description") or ""),
            "definition": str(p.get("definition") or ""),
            "remark": str(p.get("remark") or ""),
            "pin_id": p.get("id"),
        })
    conns_by_dev = {}
    for c in conn_rows:
        img = c.get("image")
        conns_by_dev.setdefault(int(c.get("device_id") or 0), []).append({
            "model": str(c.get("model") or ""),
            "model_wire": str(c.get("model_wire") or ""),
            "plug_no": str(c.get("plug_no") or ""),
            "symbol": c.get("symbol") or "",
            "image_b64": base64.b64encode(img).decode() if img else "",
            "pins": pins_by_conn.get(int(c.get("id") or 0), []),
            "connector_id": c.get("id"),
        })
    atts_by_dev = {}
    for a in att_rows:
        atts_by_dev.setdefault(int(a.get("device_id") or 0), []).append({
            "filename": str(a.get("filename") or ""),
            "data_b64": base64.b64encode(a.get("data") or b"").decode(),
        })
    devices = []
    for dev in dev_rows:
        did = int(dev.get("id") or 0)
        devices.append({
            "scope": "global",
            "category": str(dev.get("category") or "other"),
            "subcategory": str(dev.get("subcategory") or ""),
            "name": str(dev.get("name") or ""),
            "part_number": str(dev.get("part_number") or ""),
            "remark": str(dev.get("remark") or ""),
            "symbol_variant": str(dev.get("symbol_variant") or "auto"),
            # 与客户端 export_library_payload 对齐：.ocdb 单件下载不能丢布局尺寸/深度/角度
            "layout_w": dev.get("layout_w") or 0,
            "layout_h": dev.get("layout_h") or 0,
            "layout_d": dev.get("layout_d") or 0,
            "layout_rot": dev.get("layout_rot") or 0,
            "symbol": dev.get("symbol") or "",
            "connectors": conns_by_dev.get(did, []),
            "attachments": atts_by_dev.get(did, []),
        })
    return {
        "format": LIBRARY_FORMAT,
        "version": 1,
        "app": "OrangeCircuit",
        "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "categories": cats,
        "devices": devices,
    }


def parse_library(data):
    """解析设备库内容（.oclib JSON / 整库 .ocdb SQLite），返回 (payload, parts)。

    上传文件格式按文件头自动识别；parts 里 index 是 devices 下标。
    """
    if data[:16] == SQLITE_MAGIC:
        payload = parse_device_db(data)
        return payload, parts_from_payload(payload)
    try:
        payload = json.loads(data.decode("utf-8"))
    except Exception:
        raise ValueError("文件不是有效的 JSON，请在软件中「设备库 → 导出设备库…」"
                         "生成 .oclib，或上传本地设备库 .ocdb")
    if not isinstance(payload, dict) or payload.get("format") != LIBRARY_FORMAT:
        raise ValueError("不是 OrangeCircuit 设备库文件（.oclib / .ocdb）")
    return payload, parts_from_payload(payload)


def library_ext(filename):
    """存储文件名对应的下载扩展名（只允许 .oclib / .ocdb）。"""
    ext = os.path.splitext(str(filename or ""))[1].lower()
    return ext if ext in (".oclib", ".ocdb") else ".oclib"


def attachment_limit_mb():
    """单个零部件附件的上限（MB）；配置非法时回退 5MB。"""
    try:
        value = float(config().get("max_attachment_mb") or 5)
    except (TypeError, ValueError):
        value = 5.0
    return value if value > 0 else 5.0


def attachment_title(filename):
    """附件的人话名称（与客户端一致）：布局图 / STP 网格 / 手绘轮廓 / 普通附件。"""
    name = str(filename or "")
    if name.startswith("__cabinet_layout__"):
        return "柜内布局图"
    if name.startswith("__stp_mesh__"):
        return "STP 网格"
    if name.startswith("__layout_geom__"):
        return "手绘轮廓"
    return "附件「%s」" % (name or "未命名附件")


def check_attachment_limits(payload):
    """服务端兜底校验：单个零部件附件超限时抛出人话 ValueError。"""
    limit_mb = attachment_limit_mb()
    limit_bytes = int(limit_mb * 1024 * 1024)
    for dev in payload.get("devices") or []:
        if not isinstance(dev, dict):
            continue
        dev_name = str(dev.get("name") or "").strip() or "未命名零部件"
        for att in dev.get("attachments") or []:
            if not isinstance(att, dict):
                continue
            b64 = str(att.get("data_b64") or "")
            approx = len(b64) * 3 // 4
            if approx <= limit_bytes:
                continue
            try:
                size = len(base64.b64decode(b64))
            except Exception:
                size = approx
            if size > limit_bytes:
                raise ValueError(
                    "零部件「%s」的%s %.1fMB，超过 %gMB 上限，请压缩或替换后再上传"
                    % (dev_name, attachment_title(att.get("filename")),
                       size / 1048576.0, limit_mb))


def library_file(entry):
    return os.path.join(UPLOAD_DIR, str(entry.get("file") or ""))


def read_payload(entry):
    """读取库文件的 JSON（小文件缓存，避免每次下载零件都重新解析大文件）。"""
    path = library_file(entry)
    lid = str(entry.get("id") or "")
    try:
        size = os.path.getsize(path)
        mtime = os.path.getmtime(path)
    except OSError:
        raise ValueError("库文件已不存在")
    if size <= _CACHE_MAX_BYTES:
        cached = _PAYLOAD_CACHE.get(lid)
        if cached and cached[0] == mtime:
            return cached[1]
    with open(path, "rb") as f:
        data = f.read()
    payload = parse_library(data)[0]
    if size <= _CACHE_MAX_BYTES:
        _PAYLOAD_CACHE[lid] = (mtime, payload)
    return payload


def build_part_payload(entry, index):
    """把某个零部件单独打包成一份最小的 .oclib（导入端可直接导入）。"""
    payload = read_payload(entry)
    devices = payload.get("devices") or []
    idx = int(index)
    if idx < 0 or idx >= len(devices) or not isinstance(devices[idx], dict):
        raise ValueError("零部件不存在")
    dev = devices[idx]
    cat = str(dev.get("category") or "") if isinstance(dev, dict) else ""
    cats = {}
    if cat:
        cats = {cat: (payload.get("categories") or {}).get(cat, cat)}
    out = {
        "format": LIBRARY_FORMAT,
        "version": 1,
        "app": "OrangeCircuit",
        "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "categories": cats,
        "devices": [dev],
    }
    return out, str(dev.get("name") or "零部件")


# ---------- 预览图 ----------
_PREVIEW_LOCK = threading.Lock()
_PREVIEW_CACHE = {}
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PREVIEW_MAX_BYTES = 400 * 1024
PREVIEW_TOTAL_BYTES = 32 * 1024 * 1024
_PREVIEW_NAME_RE = re.compile(r"(\d+)_(s|l)\.png")


def preview_dir(lid):
    return os.path.join(PREVIEW_DIR, str(lid))


def invalidate_previews(lid=None):
    """上传 / 删除库后失效预览下标缓存；不传 lid 则全部清空。"""
    with _PREVIEW_LOCK:
        if lid is None:
            _PREVIEW_CACHE.clear()
        else:
            _PREVIEW_CACHE.pop(str(lid), None)


def preview_indices(lid):
    """返回同时存在缩略图与大图的零部件下标集合（进程内缓存）。"""
    lid = str(lid)
    with _PREVIEW_LOCK:
        cached = _PREVIEW_CACHE.get(lid)
        if cached is not None:
            return set(cached)
    small, large = set(), set()
    try:
        names = os.listdir(preview_dir(lid))
    except OSError:
        names = []
    for fn in names:
        m = _PREVIEW_NAME_RE.fullmatch(fn)
        if not m:
            continue
        idx = int(m.group(1))
        (small if m.group(2) == "s" else large).add(idx)
    found = small & large
    with _PREVIEW_LOCK:
        _PREVIEW_CACHE[lid] = frozenset(found)
    return found


def save_previews(lid, items, part_count):
    """校验并写入预览图；非法条目跳过并打印警告，异常不外抛。"""
    try:
        if not isinstance(items, list):
            return 0
        try:
            part_count = int(part_count)
        except (TypeError, ValueError):
            part_count = 0
        target = preview_dir(lid)
        os.makedirs(target, exist_ok=True)
        total = 0
        saved = 0
        for item in items:
            try:
                if not isinstance(item, dict):
                    print("  [警告] 忽略非对象的预览条目")
                    continue
                index = item.get("index")
                if isinstance(index, bool) or not isinstance(index, int):
                    print("  [警告] 忽略 index 非整数的预览条目")
                    continue
                if index < 0 or index >= part_count:
                    print("  [警告] 忽略越界的预览 index=%s" % index)
                    continue
                blobs = {}
                for key in ("small", "large"):
                    raw = item.get(key)
                    if not isinstance(raw, str) or not raw:
                        raise ValueError("%s 不是有效的 base64 字符串" % key)
                    if len(raw) > int(PREVIEW_MAX_BYTES * 4 / 3) + 8:
                        raise ValueError("单张超过 400KB")
                    data = base64.b64decode(raw, validate=True)
                    if len(data) > PREVIEW_MAX_BYTES:
                        raise ValueError("单张超过 400KB")
                    if not data.startswith(PNG_MAGIC):
                        raise ValueError("不是 PNG 图片")
                    total += len(data)
                    if total > PREVIEW_TOTAL_BYTES:
                        raise ValueError("整包预览总量超过 32MB")
                    blobs[key] = data
                for suffix, data in (("s", blobs["small"]), ("l", blobs["large"])):
                    path = os.path.join(target, "%d_%s.png" % (index, suffix))
                    tmp = path + ".tmp"
                    with open(tmp, "wb") as f:
                        f.write(data)
                    os.replace(tmp, path)
                saved += 1
            except Exception as exc:
                print("  [警告] 跳过预览条目：%s" % exc)
        invalidate_previews(lid)
        return saved
    except Exception as exc:                      # 保存失败不能影响上传成功
        print("  [警告] 保存预览图失败：%s" % exc)
        return 0


# ---------- 头像 ----------
AVATAR_MAX_BYTES = 2 * 1024 * 1024       # 原始图片上限 2MB
AVATAR_SIZE = 256                        # 大图边长
AVATAR_SMALL = 64                        # 列表用小图边长


def avatar_key(username):
    """用户名到文件名的稳定映射，避免把用户名直接拼进路径。"""
    raw = ("oc-avatar:" + str(username or "")).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:24]


def avatar_path(username, small=False):
    return os.path.join(AVATAR_DIR, "%s_%d.png"
                        % (avatar_key(username), AVATAR_SMALL if small else AVATAR_SIZE))


def avatar_mtime(username):
    try:
        return int(os.stat(avatar_path(username)).st_mtime_ns)
    except OSError:
        return 0


def avatar_url(username):
    """带版本号的头像地址；没有头像返回空串。"""
    if not username:
        return ""
    mt = avatar_mtime(username)
    if not mt:
        return ""
    return "/avatar/%s?v=%d" % (quote(str(username), safe=""), mt)


def avatar_public_url(username):
    """游客也能访问的头像地址（共享图库 / 共享设备库卡片用）。"""
    if not username:
        return ""
    mt = avatar_mtime(username)
    if not mt:
        return ""
    return "/avatar-pub/%s?v=%d" % (quote(str(username), safe=""), mt)


_AVATAR_COLORS = ("#f97316", "#2563eb", "#0d9488", "#7c3aed", "#db2777",
                  "#ca8a04", "#4b5563", "#dc2626", "#0891b2", "#65a30d")


def owner_initial(username):
    text = owner_display_name(username).strip()
    return (text[:1] or "?").upper()


_NAME_CACHE = {"at": 0.0, "map": {}}


def display_names():
    """用户名 -> 展示名缓存（昵称优先）。5 秒刷新一次，改昵称后立即失效。"""
    now = time.time()
    if not _NAME_CACHE["map"] or now - float(_NAME_CACHE["at"] or 0) > 5:
        _NAME_CACHE["map"] = STORE.display_names() if STORE else {}
        _NAME_CACHE["at"] = now
    return _NAME_CACHE["map"]


def owner_display_name(username):
    name = str(username or "").strip()
    if not name:
        return "匿名"
    return display_names().get(name) or name


_NAME_BAD_CHARS = re.compile(r"[\x00-\x1f\x7f<>\"'\\]")


def validate_nickname(text):
    """昵称校验：去首尾空白，2~20 字，不允许控制字符/尖括号等。

    返回 (昵称, 错误说明)；空字符串表示清除昵称（回落账号名），合法。
    """
    raw = str(text or "")
    name = raw.strip()
    if not name:
        return "", ""
    if len(name) < 2:
        return "", "昵称至少 2 个字"
    if len(name) > 20:
        return "", "昵称最多 20 个字"
    if _NAME_BAD_CHARS.search(name):
        return "", "昵称不能包含引号、尖括号或控制字符"
    if name != re.sub(r"\s+", " ", name):
        return "", "昵称中间不要连续空格"
    return name, ""


def owner_color(username):
    """没有头像时，用用户名生成确定性色块颜色。"""
    name = str(username or "")
    digest = hashlib.md5(name.encode("utf-8")).hexdigest()
    return _AVATAR_COLORS[int(digest[:8], 16) % len(_AVATAR_COLORS)]


def detect_image_kind(data):
    if data.startswith(PNG_MAGIC):
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return ""


def save_avatar(username, data):
    """校验图片、居中裁成正方形、缩放出 256/64 两份 PNG；返回是否成功。"""
    if len(data) > AVATAR_MAX_BYTES:
        raise ValueError("头像不能超过 2MB")
    if not detect_image_kind(data):
        raise ValueError("只支持 JPG / PNG / WebP 图片")
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise ValueError("服务器缺少 Pillow，暂时无法处理头像，请联系管理员")
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
        im = ImageOps.exif_transpose(im)
        if im.mode not in ("RGB", "RGBA"):
            im = im.convert("RGBA" if "A" in im.getbands() else "RGB")
    except Exception:
        raise ValueError("图片无法识别，请换一张试试")
    width, height = im.size
    if not width or not height:
        raise ValueError("图片尺寸无效")
    side = min(width, height)
    left = (width - side) // 2
    top = (height - side) // 2
    im = im.crop((left, top, left + side, top + side))
    os.makedirs(AVATAR_DIR, exist_ok=True)
    for target, size in ((avatar_path(username, False), AVATAR_SIZE),
                         (avatar_path(username, True), AVATAR_SMALL)):
        scaled = im.resize((size, size), Image.LANCZOS)
        tmp = target + ".tmp"
        scaled.save(tmp, format="PNG", optimize=True)
        os.replace(tmp, target)
    if STORE:
        STORE.set_avatar(username, os.path.basename(avatar_path(username)))
    return True


def _library_title(filename):
    """默认库名：取上传文件名（去掉扩展名），没有就用「我的设备库」。"""
    stem = os.path.splitext(os.path.basename(str(filename or "")))[0]
    return clean_library_name(stem) or "我的设备库"


def _remap_preview_items(items, index_map, part_count):
    """把客户端预览条目的 index 映射成本库合并后的下标；非法条目丢弃。"""
    out = []
    if not isinstance(items, list):
        return out
    for item in items:
        if not isinstance(item, dict):
            continue
        idx = item.get("index")
        if isinstance(idx, bool) or not isinstance(idx, int):
            continue
        if idx not in index_map:
            continue
        target = index_map[idx]
        if target < 0 or target >= part_count:
            continue
        out.append({"index": target,
                    "small": item.get("small"), "large": item.get("large")})
    return out


def upsert_library(owner, filename, data, note="", library_name="", previews=None):
    """上传即「并入自己的库」：首次创建，之后按（名称+型号+类型）合并。

    返回 dict：entry（索引条目）、added（新增件数）、replaced（覆盖件数）、created。
    """
    payload, parts = parse_library(data)
    if not parts:
        raise ValueError("这个设备库里没有零部件，无法共享")
    name = safe_name(filename) or "设备库.oclib"
    if not name.lower().endswith(".oclib"):
        name += ".oclib"
    note = clean_note(note)
    user_title = clean_library_name(library_name)
    title = user_title or _library_title(name)
    now = int(time.time())
    owner = str(owner or "")

    with _LIBS_LOCK:
        existing = STORE.library_for_owner(owner) if (STORE and owner) else None
        if existing is None:
            lid = "L" + secrets.token_hex(10)
            stored = "%s__%s" % (lid, name)
            os.makedirs(UPLOAD_DIR, exist_ok=True)
            size = write_payload(os.path.join(UPLOAD_DIR, stored), payload)
            entry = {
                "id": lid, "owner": owner, "name": title, "file": stored,
                "size": size, "mtime": now, "count": len(parts),
                "parts": parts, "note": note,
                "status": default_upload_status(),
            }
            STORE.add_library(entry)
            created, added, replaced = True, len(parts), 0
        else:
            old_payload = read_payload(existing)
            (merged, new_index_map, old_index_map,
             added, replaced, replaced_targets) = merge_payloads(old_payload, payload)
            merged_parts = parts_from_payload(merged)
            size = write_payload(library_file(existing), merged)
            _PAYLOAD_CACHE.pop(str(existing["id"]), None)
            fields = {"size": size, "mtime": now,
                      "count": len(merged_parts), "parts": merged_parts,
                      "status": default_upload_status(),
                      "status_reason": "", "status_at": now, "status_by": ""}
            if user_title:                    # 只有显式给了库名才改名，避免误改
                fields["name"] = user_title
            if note:                          # 备注留空时保留旧备注
                fields["note"] = note
            STORE.update_library(existing["id"], **fields)
            entry = STORE.library(existing["id"]) or existing
            created = False
            index_map, part_count = new_index_map, len(merged_parts)

    lid = entry["id"]
    if created:
        if isinstance(previews, list) and previews:
            save_previews(lid, previews, len(parts))
        return {"entry": entry, "added": added, "replaced": replaced,
                "created": True}

    new_items = _remap_preview_items(previews, index_map, part_count)
    if new_items or replaced_targets or preview_indices(lid):
        staging_name = lid + ".merge"
        staging = preview_dir(staging_name)
        shutil.rmtree(staging, ignore_errors=True)
        os.makedirs(staging, exist_ok=True)
        # 旧预览按下标迁移；被新内容覆盖的下标先清掉
        _copy_previews(lid, old_index_map, staging, skip=replaced_targets)
        if new_items:
            save_previews(staging_name, new_items, part_count)
            with _PREVIEW_LOCK:
                _PREVIEW_CACHE.pop(staging_name, None)
        _swap_preview_dir(lid, staging)
    return {"entry": entry, "added": added, "replaced": replaced,
            "created": False}


def upsert_whole_library(owner, filename, data, payload, parts,
                         note="", library_name="", previews=None):
    """整库原样上传：保存上传的原始字节，不做 JSON 重排/合并。

    下载回来的文件与上传文件逐字节一致；预览整套替换，避免旧下标残留。
    """
    if not parts:
        raise ValueError("这个设备库里没有零部件，无法共享")
    name = safe_name(filename) or "设备库.ocdb"
    ext = library_ext(name)
    if not name.lower().endswith(ext):
        name += ext
    note = clean_note(note)
    user_title = clean_library_name(library_name)
    title = user_title or _library_title(name)
    now = int(time.time())
    owner = str(owner or "")
    old_path = None

    with _LIBS_LOCK:
        existing = STORE.library_for_owner(owner) if (STORE and owner) else None
        if existing is None:
            lid = "L" + secrets.token_hex(10)
            stored = "%s__%s" % (lid, name)
            size = write_raw(os.path.join(UPLOAD_DIR, stored), data)
            entry = {
                "id": lid, "owner": owner, "name": title, "file": stored,
                "size": size, "mtime": now, "count": len(parts),
                "parts": parts, "note": note,
                "status": default_upload_status(),
            }
            STORE.add_library(entry)
            created = True
        else:
            lid = existing["id"]
            stored = "%s__%s" % (lid, name)
            new_path = os.path.join(UPLOAD_DIR, stored)
            old_path = library_file(existing)
            size = write_raw(new_path, data)
            fields = {"file": stored, "size": size, "mtime": now,
                      "count": len(parts), "parts": parts,
                      "status": default_upload_status(),
                      "status_reason": "", "status_at": now, "status_by": ""}
            if user_title:
                fields["name"] = user_title
            if note:
                fields["note"] = note
            STORE.update_library(lid, **fields)
            entry = STORE.library(lid) or existing
            created = False

    _PAYLOAD_CACHE.pop(str(lid), None)
    if old_path and os.path.abspath(old_path) != os.path.abspath(
            os.path.join(UPLOAD_DIR, entry.get("file") or "")):
        try:
            os.remove(old_path)
        except OSError:
            pass
    # 整库替换：旧预览全部作废，按新下标重新写入
    shutil.rmtree(preview_dir(lid), ignore_errors=True)
    if isinstance(previews, list) and previews:
        save_previews(lid, previews, len(parts))
    invalidate_previews(lid)
    return {"entry": entry, "added": len(parts), "replaced": 0,
            "created": created}


def remove_library(lid, user):
    """删除自己上传的库（管理员可删任意库）。"""
    with _LIBS_LOCK:
        ent = STORE.library(lid)
        if ent is None:
            raise ValueError("设备库不存在")
        if not is_admin(user) and ent.get("owner") != user:
            raise ValueError("只能删除自己上传的设备库")
        STORE.delete_library(lid)
    _PAYLOAD_CACHE.pop(str(lid), None)
    invalidate_previews(lid)
    try:
        path = library_file(ent)
        if os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass
    try:
        shutil.rmtree(preview_dir(lid))
    except OSError:
        pass
    return ent


def tombstone_library(lid, user, reason):
    """管理员删除：保留一条 status=deleted 的元数据给上传者看状态，文件与预览清掉。"""
    with _LIBS_LOCK:
        ent = STORE.library(lid)
        if ent is None:
            raise ValueError("设备库不存在")
        STORE.update_library(lid, status="deleted", status_reason=str(reason or ""),
                             status_at=int(time.time()), status_by=str(user or ""))
    _PAYLOAD_CACHE.pop(str(lid), None)
    invalidate_previews(lid)
    try:
        path = library_file(ent)
        if os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass
    try:
        shutil.rmtree(preview_dir(lid))
    except OSError:
        pass
    return ent


def normalize_part_label(part):
    """老库索引里可能只有英文 category；读取时统一补成中文名。"""
    p = dict(part or {})
    cat = str(p.get("category") or "").strip()
    label = str(p.get("category_name") or "").strip()
    if not label or label == cat:
        label = category_label(cat)
    p["category_name"] = label
    return p


def derived_category_names(parts):
    """历史 custom_ 分类的可读名称：优先子类型，其次零部件名称。"""
    grouped, explicit = {}, {}
    for part in parts or []:
        key = str((part or {}).get("category") or "").strip()
        if not key:
            continue
        label = str(part.get("category_name") or "").strip()
        if label and label != key:
            explicit[key] = label
            continue
        sub = str(part.get("subcategory") or "").strip()
        if sub:
            candidate = sub.split("/", 1)[0].strip()
        else:
            name = str(part.get("name") or "").strip()
            runs = re.findall(r"[\u4e00-\u9fff]{2,}", name)
            candidate = max(runs, key=len) if runs else name
        if candidate:
            grouped.setdefault(key, []).append(candidate)
    result = {}
    for key, candidates in grouped.items():
        if key in explicit:
            continue
        values = list(dict.fromkeys(candidates))
        if len(values) == 1:
            result[key] = values[0]
            continue
        suffix = os.path.commonprefix([value[::-1] for value in values])[::-1]
        prefix = os.path.commonprefix(values)
        if len(suffix) >= 2 and not suffix.isascii():
            result[key] = suffix
        elif len(prefix) >= 2 and not prefix.isascii():
            result[key] = prefix
        else:
            result[key] = values[0]
    return result


def public_library(entry, user, votes=None):
    lid = entry.get("id")
    owner = entry.get("owner") or ""
    my_vote = int((votes or {}).get(lid) or 0)
    indexed_parts = entry.get("parts") or []
    if indexed_parts and any("subcategory" not in part or "symbol_variant" not in part
                             for part in indexed_parts):
        try:
            indexed_parts = parts_from_payload(read_payload(entry))
        except (OSError, ValueError):
            pass
        else:
            if STORE:
                STORE.update_library(lid, parts=indexed_parts)
    parts = [normalize_part_label(p) for p in indexed_parts]
    fallback_names = derived_category_names(parts)
    for part in parts:
        key = str(part.get("category") or "").strip()
        if key in fallback_names and (
                not part.get("category_name")
                or str(part.get("category_name")).strip() == key):
            part["category_name"] = fallback_names[key]
    return {
        "id": lid,
        "owner": owner,
        "owner_name": owner_display_name(owner),
        "owner_avatar": avatar_public_url(owner),
        "owner_initial": owner_initial(owner),
        "owner_color": owner_color(owner),
        "name": entry.get("name") or "",
        "note": entry.get("note") or "",
        "size": int(entry.get("size") or 0),
        "mtime": int(entry.get("mtime") or 0),
        "count": int(entry.get("count") or len(parts)),
        "download_count": int(entry.get("download_count") or 0),
        "like_count": int(entry.get("like_count") or 0),
        "dislike_count": int(entry.get("dislike_count") or 0),
        "my_vote": my_vote,
        "mine": bool(user and entry.get("owner") == user),
        "status": str(entry.get("status") or "approved"),
        "status_reason": str(entry.get("status_reason") or ""),
        "status_at": int(entry.get("status_at") or 0),
        "status_by": str(entry.get("status_by") or ""),
        "file_ext": library_ext(entry.get("file")),
        "parts": parts,
        "categories": category_summary(parts),
    }


def sync_legacy():
    """把 uploads 里旧版（未登记索引）的 .oclib 自动补登记为公共库。"""
    try:
        files = os.listdir(UPLOAD_DIR)
    except OSError:
        return
    known = STORE.files_in_use() if STORE else set()
    added = 0
    for fn in files:
        if fn.startswith(".") or fn in known:
            continue
        if not fn.lower().endswith(ALLOWED_EXT):
            continue
        path = os.path.join(UPLOAD_DIR, fn)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "rb") as f:
                data = f.read()
            payload, parts = parse_library(data)
        except Exception:
            continue
        if not parts:
            continue
        entry = {
            "id": "L" + secrets.token_hex(10),
            "owner": "",
            "name": fn,
            "file": fn,
            "size": len(data),
            "mtime": int(os.path.getmtime(path)),
            "count": len(parts),
            "parts": parts,
        }
        with _LIBS_LOCK:
            STORE.add_library(entry)
        added += 1
    if added:
        print("  已把 uploads 里 %d 个历史文件登记为公共设备库" % added)


def _merge_owner_libraries(owner):
    """把一个账号的多条库合并成一条；返回是否发生了合并。

    可重复执行：合并后的库已包含全部零部件，再次运行不会产生额外变化。
    文件先写临时副本，再提交数据库，最后替换预览目录；任一步失败都保留原数据。
    """
    libs = STORE.libraries_for_owner(owner)
    if len(libs) < 2:
        return False
    base = libs[-1]                       # 最新一条作为保留的库（库名也取它）
    acc = {"format": LIBRARY_FORMAT, "version": 1, "app": "OrangeCircuit",
           "categories": {}, "devices": []}
    staging_name = str(base["id"]) + ".merge"
    staging = preview_dir(staging_name)
    shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(staging, exist_ok=True)
    preview_count = 0
    try:
        for lib in libs:                  # 从旧到新：新内容覆盖同键旧内容
            payload = read_payload(lib)
            (acc, new_map, _old_map, _added, _repl,
             replaced_targets) = merge_payloads(acc, payload)
            for target in replaced_targets:
                _drop_preview_file(staging, target)
            _copy_previews(lib["id"], new_map, staging)

        merged_parts = parts_from_payload(acc)
        tmp_path = os.path.join(UPLOAD_DIR, ".merge_%s.oclib" % base["id"])
        size = write_payload(tmp_path, acc)
        os.replace(tmp_path, library_file(base))     # 先落文件，失败不影响索引
        STORE.merge_owner_libraries(base["id"], [x["id"] for x in libs[:-1]],
                                    base["name"], base["file"], size, base["mtime"],
                                    merged_parts)
        _PAYLOAD_CACHE.pop(str(base["id"]), None)
        _swap_preview_dir(base["id"], staging)       # 预览目录整体替换
        preview_count = len([f for f in os.listdir(preview_dir(base["id"]))
                             if f.endswith("_s.png")])
        # 清理被合并掉的库文件与预览目录
        for lib in libs[:-1]:
            if lib["id"] == base["id"]:
                continue
            try:
                os.remove(library_file(lib))
            except OSError:
                pass
            shutil.rmtree(preview_dir(lib["id"]), ignore_errors=True)
            _PAYLOAD_CACHE.pop(str(lib["id"]), None)
        invalidate_previews(base["id"])
        print("  已合并账号 %s 的 %d 份设备库 → %s（%d 件零部件，%d 张预览）"
              % (owner, len(libs), base["id"], len(merged_parts), preview_count))
        return True
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def migrate_owner_duplicates():
    """启动时合并同账号的重复设备库；合并前自动备份，失败保留原数据。"""
    if STORE is None:
        return 0
    owners = STORE.owners_with_duplicates()
    if not owners:
        return 0
    try:
        path = create_backup("迁移前自动备份：合并同一账号重复设备库")
        print("  检测到 %d 个账号有多份设备库，已备份：%s" % (len(owners), path))
    except Exception as exc:
        print("  [警告] 迁移前备份失败：%s（继续迁移，原数据不会被破坏）" % exc)
    done = 0
    for owner in owners:
        try:
            if _merge_owner_libraries(owner):
                done += 1
        except Exception as exc:
            print("  [警告] 合并账号 %s 的设备库失败：%s（原数据保持不变）"
                  % (owner, exc))
    if done:
        print("  已合并 %d 个账号重复设备库" % done)
    return done


# ---------- HTTP ----------
GALLERY_TYPE_LABELS = {"image": "图片", "dxf": "DXF", "stp": "STP",
                       "pack": "图库包", "other": "其他"}


def gallery_type_label(key):
    return GALLERY_TYPE_LABELS.get(str(key or "other"), "其他")


def safe_gallery_name(name):
    text = os.path.basename(str(name or "").replace("\\", "/")).strip()
    for ch in '<>:"/\\|?*\r\n\t':
        text = text.replace(ch, "_")
    text = text.strip(". ")
    return text[:120] or "未命名"


def gallery_ext_of(name):
    ext = os.path.splitext(str(name or ""))[1].lower()
    if re.fullmatch(r"\.[a-z0-9]{1,8}", ext or ""):
        return ext
    return ""


GALLERY_TYPE_DIRS = {"image": "图片", "dxf": "DXF", "stp": "STP",
                     "other": "其他", "pack": "其他"}
GALLERY_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp",
                      ".svg", ".tif", ".tiff", ".ico")
GALLERY_FILE_EXTS = {*GALLERY_IMAGE_EXTS, ".dxf", ".stp", ".step"}
GALLERY_MANIFEST = "manifest.json"
GALLERY_THUMB_PREFIX = "_thumbs/"
_GALLERY_PREVIEW_CACHE = {}
_GALLERY_MERGE_LOCK = threading.Lock()


def gallery_type_dir(key):
    return GALLERY_TYPE_DIRS.get(str(key or "other"), "其他")


def gallery_entry_type(name, key=""):
    """条目类型：优先清单里写的，缺失时按扩展名判断。"""
    key = str(key or "").strip().lower()
    if key in ("image", "dxf", "stp", "other"):
        return key
    ext = os.path.splitext(str(name or ""))[1].lower()
    if ext in GALLERY_IMAGE_EXTS:
        return "image"
    if ext == ".dxf":
        return "dxf"
    if ext in (".stp", ".step", ".stl"):
        return "stp"
    return "other"


# ---------- 纯标准库预览图：DXF 线框 / STP 三维点云首帧 ----------
def _png_encode(width, height, rows, transparent=False):
    if transparent:
        rgba = []
        for row in rows:
            pixels = bytearray()
            for i in range(0, len(row), 3):
                rgb = row[i:i + 3]
                pixels.extend(rgb)
                pixels.append(0 if rgb == b"\xff\xff\xff" else 255)
            rgba.append(pixels)
        rows = rgba
    raw = b"".join(b"\x00" + bytes(row) for row in rows)

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8,
                                         6 if transparent else 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6))
            + chunk(b"IEND", b""))


def _canvas(width, height):
    return [bytearray(b"\xff\xff\xff" * width) for _ in range(height)]


def _dot(rows, width, height, x, y, radius=1):
    x, y = int(round(x)), int(round(y))
    for dy in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            px, py = x + dx, y + dy
            if 0 <= px < width and 0 <= py < height:
                rows[py][px * 3:px * 3 + 3] = b"\x33\x42\x4a"


def _draw_line(rows, width, height, x1, y1, x2, y2):
    x1, y1, x2, y2 = int(round(x1)), int(round(y1)), int(round(x2)), int(round(y2))
    dx, dy = abs(x2 - x1), -abs(y2 - y1)
    sx = 1 if x1 < x2 else -1
    sy = 1 if y1 < y2 else -1
    err = dx + dy
    for _ in range(8192):
        _dot(rows, width, height, x1, y1, 0)
        if x1 == x2 and y1 == y2:
            break
        e2 = err * 2
        if e2 >= dy:
            err += dy
            x1 += sx
        if e2 <= dx:
            err += dx
            y1 += sy


def _fit_segments(segs, width, height, pad=14):
    xs = [s[0] for s in segs] + [s[2] for s in segs]
    ys = [s[1] for s in segs] + [s[3] for s in segs]
    minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
    scale = min((width - pad * 2) / max(maxx - minx, 1e-9),
                (height - pad * 2) / max(maxy - miny, 1e-9))
    ox = (width - (maxx - minx) * scale) / 2.0
    oy = (height - (maxy - miny) * scale) / 2.0
    return [(ox + (x1 - minx) * scale, height - (oy + (y1 - miny) * scale),
             ox + (x2 - minx) * scale, height - (oy + (y2 - miny) * scale))
            for x1, y1, x2, y2 in segs]


def _dxf_segments(raw):
    """解析 DXF 的常见线条及嵌套块参照，用于图库预览。"""
    import math
    try:
        text = raw.decode("utf-8", "replace")
    except Exception:
        return []
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    pairs = []
    for i in range(0, len(lines) - 1, 2):
        code = lines[i].strip()
        if not code:
            continue
        try:
            pairs.append((int(code), lines[i + 1].strip()))
        except ValueError:
            continue
    segs = []
    blocks = {}
    entities = []
    section = ""
    block = None
    records = []
    for code, value in pairs:
        if code == 0:
            records.append((value, {}))
        elif records:
            records[-1][1].setdefault(code, []).append(value)
    for kind, data in records:
        if kind == "SECTION":
            section = data.get(2, [""])[0].upper()
        elif kind == "ENDSEC":
            section = ""
            block = None
        elif section == "BLOCKS":
            if kind == "BLOCK":
                block = (data, [])
                blocks[data.get(2, [""])[0].casefold()] = block
            elif kind == "ENDBLK":
                block = None
            elif block is not None:
                block[1].append((kind, data))
        elif section == "ENTITIES":
            entities.append((kind, data))

    remaining = 100000

    def emit(kind, data, transform, ancestors):
        nonlocal remaining
        if len(segs) >= 20000 or remaining <= 0:
            return
        remaining -= 1

        def add(x1, y1, x2, y2):
            segs.append(transform(x1, y1) + transform(x2, y2))

        try:
            if kind == "INSERT":
                name = data[2][0].casefold()
                if name in ancestors or len(ancestors) >= 32 or name not in blocks:
                    return
                origin, members = blocks[name]
                bx, by = (float(origin.get(k, [0])[0]) for k in (10, 20))
                ix, iy = (float(data.get(k, [0])[0]) for k in (10, 20))
                sx, sy = (float(data.get(k, [1])[0]) for k in (41, 42))
                angle = math.radians(float(data.get(50, [0])[0]))
                cos_a, sin_a = math.cos(angle), math.sin(angle)

                def place(x, y):
                    u, v = (x - bx) * sx, (y - by) * sy
                    return transform(ix + u * cos_a - v * sin_a,
                                     iy + u * sin_a + v * cos_a)

                for member, fields in members:
                    emit(member, fields, place, ancestors | {name})
            elif kind == "LINE":
                add(float(data[10][0]), float(data[20][0]),
                    float(data[11][0]), float(data[21][0]))
            elif kind == "CIRCLE":
                cx, cy = float(data[10][0]), float(data[20][0])
                r = float(data[40][0])
                pts = [(cx + r * math.cos(i * 6.283185 / 32),
                        cy + r * math.sin(i * 6.283185 / 32)) for i in range(33)]
                for i in range(len(pts) - 1):
                    add(*pts[i], *pts[i + 1])
            elif kind == "ARC":
                cx, cy = float(data[10][0]), float(data[20][0])
                r = float(data[40][0])
                a0 = math.radians(float(data[50][0]))
                a1 = math.radians(float(data[51][0]))
                if a1 < a0:
                    a1 += 2 * math.pi
                pts = [(cx + r * math.cos(a0 + (a1 - a0) * i / 24),
                        cy + r * math.sin(a0 + (a1 - a0) * i / 24))
                       for i in range(25)]
                for i in range(len(pts) - 1):
                    add(*pts[i], *pts[i + 1])
            elif kind == "LWPOLYLINE":
                xs = [float(v) for v in data.get(10, [])]
                ys = [float(v) for v in data.get(20, [])]
                pts = list(zip(xs, ys))
                for i in range(len(pts) - 1):
                    add(*pts[i], *pts[i + 1])
                if int(float(data.get(70, ["0"])[0] or 0)) & 1 and len(pts) > 2:
                    add(*pts[-1], *pts[0])
        except (KeyError, ValueError, IndexError):
            pass

    for kind, data in entities:
        emit(kind, data, lambda x, y: (x, y), set())
    return segs[:20000]


_STEP_POINT_RE = re.compile(
    r"CARTESIAN_POINT\s*\(\s*'[^']*'\s*,\s*\(\s*"
    r"([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*\)", re.I)


def _stp_points(raw):
    try:
        text = raw.decode("utf-8", "replace")
    except Exception:
        return []
    pts = []
    for m in _STEP_POINT_RE.finditer(text):
        try:
            pts.append((float(m.group(1)), float(m.group(2)), float(m.group(3))))
        except ValueError:
            continue
        if len(pts) >= 40000:
            break
    return pts


def gallery_preview_png(name, raw, width=360, height=260):
    """把 DXF / STP 渲染成 PNG 示意图；无法渲染返回 None。"""
    key = gallery_entry_type(name)
    try:
        if key == "dxf":
            segs = _dxf_segments(raw)
            if not segs:
                return None
            segs = _fit_segments(segs, width, height)
            rows = _canvas(width, height)
            for x1, y1, x2, y2 in segs:
                _draw_line(rows, width, height, x1, y1, x2, y2)
            return _png_encode(width, height, rows, transparent=True)
        if key == "stp":
            pts = _stp_points(raw)
            if len(pts) < 2:
                return None
            step = max(1, len(pts) // 6000)
            pts = pts[::step]
            c30, s30 = 0.8660254, 0.5
            proj = [((x - y) * c30, (x + y) * s30 - z) for x, y, z in pts]
            us = [p[0] for p in proj]
            vs = [p[1] for p in proj]
            minu, maxu, minv, maxv = min(us), max(us), min(vs), max(vs)
            scale = min((width - 24) / max(maxu - minu, 1e-9),
                        (height - 24) / max(maxv - minv, 1e-9))
            ox = (width - (maxu - minu) * scale) / 2.0
            oy = (height - (maxv - minv) * scale) / 2.0
            rows = _canvas(width, height)
            for u, v in proj:
                _dot(rows, width, height, ox + (u - minu) * scale,
                     height - (oy + (v - minv) * scale), 1)
            return _png_encode(width, height, rows)
    except Exception:
        return None
    return None


# ---------- 一人一图库包 ----------
def gallery_pack_name(owner):
    return "%s 的图库" % (str(owner or "").strip() or "匿名")


def gallery_zip_entries(raw, supported_only=False):
    """解析图库 ZIP：返回 (内容条目, 缩略图字典)。"""
    entries, thumbs = [], {}
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        names = set(zf.namelist())
        items = []
        if GALLERY_MANIFEST in names:
            try:
                manifest = json.loads(
                    zf.read(GALLERY_MANIFEST).decode("utf-8", "replace"))
                items = manifest.get("items") or []
            except (ValueError, KeyError):
                items = []
        if not items:
            items = [{"file": n, "name": os.path.basename(n)}
                     for n in names
                     if n != GALLERY_MANIFEST and not n.endswith("/")
                     and not n.startswith(GALLERY_THUMB_PREFIX)]
        for ent in items:
            arc = str(ent.get("file") or "").replace("\\", "/")
            if not arc or arc not in names or arc.endswith("/") \
                    or arc.startswith("../"):
                continue
            name = str(ent.get("name") or os.path.basename(arc))
            ext = gallery_ext_of(name)
            if supported_only and (ext not in GALLERY_FILE_EXTS
                                   or ext != gallery_ext_of(arc)):
                continue
            try:
                data = zf.read(arc)
            except (OSError, KeyError):
                continue
            entries.append({
                "name": name,
                "type": gallery_entry_type(name, "" if supported_only else ent.get("type")),
                "path": arc,
                "raw": data,
                "sha256": str(ent.get("sha256") or hashlib.sha256(data).hexdigest()),
                "source": str(ent.get("source") or ""),
                "created": int(ent.get("created") or 0) or int(time.time()),
            })
        for n in names:
            if n.startswith(GALLERY_THUMB_PREFIX) and n.lower().endswith(".png"):
                try:
                    thumbs[os.path.basename(n)[:-4]] = zf.read(n)
                except (OSError, KeyError):
                    pass
    return entries, thumbs


def gallery_item_entries(item):
    """把一条图库记录展开成内容条目（单张记录也视为一个条目）。"""
    fp = gallery_local_file(item)
    if not fp:
        return [], {}
    try:
        with open(fp, "rb") as f:
            raw = f.read()
    except OSError:
        return [], {}
    if item.get("type") == "pack" or str(item.get("name") or "").lower().endswith(".zip"):
        try:
            return gallery_zip_entries(raw)
        except (zipfile.BadZipFile, ValueError, OSError):
            return [], {}
    name = item.get("name") or os.path.basename(fp)
    sha = str(item.get("sha256") or hashlib.sha256(raw).hexdigest())
    entry = {"name": name, "type": gallery_entry_type(name, item.get("type")),
             "raw": raw, "sha256": sha,
             "source": str(item.get("source") or ""),
             "created": int(item.get("created") or 0) or int(time.time())}
    thumbs = {}
    tfp = gallery_local_file(item, thumb=True)
    if tfp:
        try:
            with open(tfp, "rb") as f:
                thumbs[sha] = f.read()
        except OSError:
            pass
    return [entry], thumbs


def _archive_gallery_file(rel):
    """迁移时把旧文件移到归档子目录，不直接删除，便于人工找回。"""
    name = os.path.basename(str(rel or ""))
    if not name or name.startswith("."):
        return
    src = os.path.join(GALLERY_DIR, name)
    if not os.path.isfile(src):
        return
    dest_dir = os.path.join(GALLERY_DIR, "_merged_archive",
                            time.strftime("%Y%m%d_%H%M%S"))
    try:
        os.makedirs(dest_dir, exist_ok=True)
        shutil.move(src, os.path.join(dest_dir, name))
    except OSError:
        pass


def gallery_owner_pack(owner):
    """当前账号唯一的那一个图库包（没有返回 None；下架包不参与）。"""
    rows = STORE.gallery_items(owner=owner, limit=2000) if STORE else []
    for row in rows:
        if row.get("type") == "pack" and gallery_local_file(row) \
                and row.get("status") != "hidden":
            return row
    return None


def _unique_arc(used, name, key, path=""):
    name = safe_gallery_name(name)
    root = gallery_type_dir(key)
    parts = str(path).replace("\\", "/").split("/")
    folders = parts[1:-1] if parts[0].casefold() == root.casefold() else []
    folders = [part for part in folders if part not in ("", ".", "..")
               and safe_gallery_name(part) == part]
    arc = "/".join([root, *folders, name])
    stem, ext = os.path.splitext(arc)
    i = 2
    while arc in used:
        arc = "%s (%d)%s" % (stem, i, ext)
        i += 1
    used.add(arc)
    return arc


def gallery_write_pack(item, entries, thumbs, *, name=None, status=None,
                       note=None, cover_png=b"", source=None):
    """把条目写成一条图库包 ZIP 并更新数据库记录。"""
    used = set()
    manifest = {"format": "orange-circuit-gallery", "version": 1,
                "app": "OrangeCircuit",
                "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "items": []}
    gid = str(item["id"])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for ent in entries:
            raw = ent.get("raw") or b""
            if not raw:
                continue
            sha = str(ent.get("sha256") or hashlib.sha256(raw).hexdigest())
            arc = _unique_arc(used, ent.get("name") or "未命名", ent.get("type"), ent.get("path"))
            zf.writestr(arc, raw)
            manifest["items"].append({
                "file": arc, "name": ent.get("name") or os.path.basename(arc),
                "type": gallery_entry_type(ent.get("name"), ent.get("type")),
                "size": len(raw), "sha256": sha,
                "source": str(ent.get("source") or ""),
                "created": int(ent.get("created") or time.time()),
            })
            png = thumbs.get(sha)
            if png and png.startswith(b"\x89PNG"):
                zf.writestr("%s%s.png" % (GALLERY_THUMB_PREFIX, sha), png)
        zf.writestr(GALLERY_MANIFEST,
                    json.dumps(manifest, ensure_ascii=False, indent=2))
    data = buf.getvalue()
    stored = gid + ".zip"
    tmp = os.path.join(GALLERY_DIR, "." + stored + ".part")
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, os.path.join(GALLERY_DIR, stored))
    thumb_name = str(item.get("thumb") or "")
    if cover_png and cover_png.startswith(b"\x89PNG"):
        thumb_name = gid + ".thumb.png"
        try:
            with open(os.path.join(GALLERY_DIR, thumb_name), "wb") as f:
                f.write(cover_png)
        except OSError:
            thumb_name = str(item.get("thumb") or "")
    base_status = status or item.get("status") or "approved"
    return STORE.gallery_replace(gid, {
        "owner": item.get("owner") or "",
        "name": name or item.get("name") or gallery_pack_name(item.get("owner")),
        "type": "pack", "ext": ".zip", "size": len(data), "sha256": "",
        "source": source if source is not None else item.get("source") or "",
        "note": note if note is not None else item.get("note") or "",
        "file": stored, "thumb": thumb_name, "status": base_status,
        "status_reason": item.get("status_reason") or "",
        "status_at": int(item.get("status_at") or 0),
        "status_by": item.get("status_by") or "",
    })


def gallery_merge_owner(owner, extra_entries=None, extra_thumbs=None,
                        extra_thumb_png=b"", note=None, source=None,
                        lib_name=None):
    """把一个账号的所有图库内容合并成唯一一个图库包（串行执行避免并发建出两个包）。"""
    with _GALLERY_MERGE_LOCK:
        return _gallery_merge_owner(owner, extra_entries, extra_thumbs,
                                    extra_thumb_png, note, source, lib_name)


def _gallery_merge_owner(owner, extra_entries=None, extra_thumbs=None,
                         extra_thumb_png=b"", note=None, source=None,
                         lib_name=None):
    """把一个账号的所有图库内容合并成唯一一个图库包。

    返回 (图库包记录, 新增条目数)。重复执行结果稳定；同内容按 SHA-256 去重。
    lib_name 非空时更新库名；note 非 None 时更新说明。
    """
    if STORE is None:
        return None, 0
    owner = str(owner or "").strip()
    if not owner:
        return None, 0
    rows = STORE.gallery_items(owner=owner, limit=2000)
    # 历史「下架」记录不参与合并、也不展示；文件保留在原处，不静默删除
    rows = [r for r in rows if r.get("status") != "hidden"]
    packs = [r for r in rows
             if r.get("type") == "pack" and gallery_local_file(r)]
    base = packs[0] if packs else (rows[0] if rows else None)
    created = int(base.get("created") or 0) if base else int(time.time())
    entries, thumbs, seen = [], {}, set()

    def add(entry):
        raw = entry.get("raw") or b""
        if not raw:
            return 0
        sha = str(entry.get("sha256") or hashlib.sha256(raw).hexdigest())
        if sha in seen:
            return 0
        seen.add(sha)
        entry["sha256"] = sha
        entries.append(entry)
        return 1

    added = 0
    for row in ([base] if base else []) + [r for r in rows if r is not base]:
        its, th = gallery_item_entries(row)
        for ent in its:
            add(ent)
        thumbs.update({k: v for k, v in th.items() if v})
    for ent in (extra_entries or []):
        added += add(ent)
    thumbs.update({k: v for k, v in (extra_thumbs or {}).items() if v})

    if base is None:
        gid = secrets.token_hex(12)
        status = str(config().get("gallery_upload_status") or "pending")
        if status not in ("pending", "approved", "hidden"):
            status = "pending"
        base = STORE.gallery_add({
            "id": gid, "owner": owner,
            "name": lib_name or gallery_pack_name(owner),
            "type": "pack", "ext": ".zip", "size": 0, "sha256": "",
            "source": source or "共享图库（在线）", "note": note or "",
            "file": gid + ".zip", "thumb": "", "status": status,
            "created": created,
        })

    statuses = {r.get("status") for r in rows}
    status = "approved" if "approved" in statuses else (base.get("status") or "pending")
    cover = extra_thumb_png or b""
    if not cover:
        tfp = gallery_local_file(base, thumb=True)
        if tfp:
            try:
                with open(tfp, "rb") as f:
                    cover = f.read()
            except OSError:
                cover = b""
    item = gallery_write_pack(base, entries, thumbs, status=status, note=note,
                              name=lib_name, cover_png=cover, source=source)
    old_file = str(base.get("file") or "")
    if old_file and old_file != str(base.get("id")) + ".zip":
        _archive_gallery_file(old_file)
    for row in rows:
        if row.get("id") == base.get("id"):
            continue
        _archive_gallery_file(row.get("file"))
        _archive_gallery_file(row.get("thumb"))
        STORE.gallery_delete(row["id"])
    return item, added


def migrate_gallery_packs():
    """启动时把历史上的多包 / 单张记录收敛为「一人一包」。"""
    if STORE is None:
        return 0
    done = 0
    for owner in STORE.gallery_owners():
        rows = [r for r in STORE.gallery_items(owner=owner, limit=2000)
                if r.get("status") != "hidden"]
        if not rows:
            # 只有历史下架记录：保留原文件，不生成空图库包
            continue
        if len(rows) == 1 and rows[0].get("type") == "pack" \
                and gallery_local_file(rows[0]):
            continue
        try:
            item, _added = gallery_merge_owner(owner)
            if item:
                done += 1
        except Exception as exc:
            print("  [警告] 合并账号 %s 的图库失败：%s（原数据保持不变）"
                  % (owner, exc))
    if done:
        print("  已把 %d 个账号的图库收敛为一人一包" % done)
    return done


def gallery_pack_entries(item):
    """读取图库包内的清单，返回可单独预览 / 下载的条目列表。"""
    fp = gallery_local_file(item)
    if not fp:
        return []
    try:
        with zipfile.ZipFile(fp, "r") as zf:
            names = set(zf.namelist())
            entries = []
            if GALLERY_MANIFEST in names:
                try:
                    manifest = json.loads(
                        zf.read(GALLERY_MANIFEST).decode("utf-8", "replace"))
                    entries = manifest.get("items") or []
                except Exception:
                    entries = []
            if not entries:
                entries = [{"file": n, "name": os.path.basename(n)}
                           for n in names
                           if n != GALLERY_MANIFEST and not n.endswith("/")
                           and not n.startswith(GALLERY_THUMB_PREFIX)]
            out = []
            for ent in entries:
                arc = str(ent.get("file") or "").replace("\\", "/")
                if not arc or arc not in names or arc.startswith("../"):
                    continue
                if arc.endswith("/"):
                    continue
                name = str(ent.get("name") or os.path.basename(arc))
                key = gallery_entry_type(name, ent.get("type"))
                try:
                    size = zf.getinfo(arc).file_size
                except KeyError:
                    size = int(ent.get("size") or 0)
                sha = str(ent.get("sha256") or "")
                url = "/gallery/%s/entry?path=%s" % (quote(item["id"]),
                                                     quote(arc, safe=""))
                thumb_arc = GALLERY_THUMB_PREFIX + sha + ".png"
                if sha and thumb_arc in names:
                    thumb_url = "/gallery/%s/entry?path=%s" % (
                        quote(item["id"]), quote(thumb_arc, safe=""))
                elif key == "image":
                    thumb_url = url
                else:
                    thumb_url = url + "&thumb=1"
                out.append({
                    "name": name, "type": key,
                    "type_label": gallery_type_label(key),
                    "size": int(size or 0), "path": arc, "sha256": sha,
                    "download_url": url,
                    "thumb_url": thumb_url,
                })
            return out
    except (OSError, zipfile.BadZipFile, ValueError):
        return []


def build_owner_gallery_zip(owner):
    """某位上传者的整包 ZIP（一人一包后就是他的图库包本身）。"""
    pack = gallery_owner_pack(owner)
    if pack:
        fp = gallery_local_file(pack)
        if fp:
            try:
                with open(fp, "rb") as f:
                    return f.read(), len(gallery_pack_entries(pack))
            except OSError:
                pass
    items = STORE.gallery_items(status="approved", owner=owner, limit=2000)
    buf = io.BytesIO()
    manifest = {"format": "orange-circuit-gallery", "version": 1,
                "app": "OrangeCircuit",
                "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "items": []}
    used = set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for item in items:
            for ent in gallery_item_entries(item)[0]:
                raw = ent.get("raw") or b""
                if not raw:
                    continue
                arc = _unique_arc(used, ent.get("name"), ent.get("type"))
                zf.writestr(arc, raw)
                manifest["items"].append({
                    "file": arc, "name": ent.get("name"),
                    "type": ent.get("type"), "size": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "source": ent.get("source") or "共享图库（在线）",
                    "created": ent.get("created") or time.time(),
                })
        zf.writestr(GALLERY_MANIFEST, json.dumps(manifest, ensure_ascii=False,
                                                 indent=2))
    return buf.getvalue(), len(manifest["items"])


def gallery_local_file(item, thumb=False):
    """在线图库文件只保存 basename，读取时拼回 GALLERY_DIR，杜绝目录穿越。"""
    rel = str(item.get("thumb") if thumb else item.get("file") or "")
    name = os.path.basename(rel)
    if not name or name.startswith("."):
        return ""
    fp = os.path.join(GALLERY_DIR, name)
    return fp if os.path.isfile(fp) else ""


def gallery_cover_raw(item):
    """封面图：优先上传的缩略图，否则从包内第一张图 / 可渲染的 DXF、STP 生成。"""
    tfp = gallery_local_file(item, thumb=True)
    if tfp:
        try:
            with open(tfp, "rb") as f:
                return f.read(), "image/png"
        except OSError:
            pass
    entries, thumbs = gallery_item_entries(item)
    for ent in entries:
        png = thumbs.get(ent.get("sha256") or "")
        if png and png.startswith(b"\x89PNG"):
            return png, "image/png"
    for ent in entries:
        if ent.get("type") == "image":
            ext = os.path.splitext(ent.get("name") or "")[1].lower()
            ctype = {".png": "image/png", ".jpg": "image/jpeg",
                     ".jpeg": "image/jpeg", ".webp": "image/webp",
                     ".gif": "image/gif", ".bmp": "image/bmp",
                     ".svg": "image/svg+xml"}.get(ext, "application/octet-stream")
            return ent.get("raw") or b"", ctype
    for ent in entries:
        if ent.get("type") in ("dxf", "stp"):
            png = gallery_preview_png(ent.get("name"), ent.get("raw") or b"")
            if png:
                return png, "image/png"
    return b"", ""


def gallery_public(item, with_thumb=False, with_entries=False, my_vote=0):
    fp = gallery_local_file(item)
    data = {
        "ok": True,
        "id": item["id"],
        "name": item["name"],
        "type": item.get("type") or "other",
        "type_label": gallery_type_label(item.get("type")),
        "size": int(item.get("size") or 0),
        "owner": item.get("owner") or "",
        "owner_name": owner_display_name(item.get("owner")),
        "owner_avatar": avatar_public_url(item.get("owner")),
        "owner_initial": owner_initial(item.get("owner")),
        "owner_color": owner_color(item.get("owner")),
        "note": item.get("note") or "",
        "status": item.get("status") or "",
        "status_reason": item.get("status_reason") or "",
        "created": int(item.get("created") or 0),
        "updated": int(item.get("updated") or 0),
        "download_count": int(item.get("download_count") or 0),
        "like_count": int(item.get("like_count") or 0),
        "dislike_count": int(item.get("dislike_count") or 0),
        "my_vote": int(my_vote or 0),
        "downloadable": bool(fp),
        "thumb_url": "/gallery/%s/thumb" % item["id"] if fp else "",
    }
    if with_thumb:
        tfp = gallery_local_file(item, thumb=True)
        if tfp:
            try:
                with open(tfp, "rb") as f:
                    data["thumb_b64"] = base64.b64encode(f.read()).decode("ascii")
            except OSError:
                pass
    if with_entries:
        entries = gallery_pack_entries(item)
        counts = {"image": 0, "dxf": 0, "stp": 0, "other": 0}
        folder_counts = {}
        for ent in entries:
            counts[ent["type"]] = counts.get(ent["type"], 0) + 1
            path = str(ent.get("path") or "").replace("\\", "/").split("/")
            folders = [part for part in path[1:-1] if part]
            if folders:
                folder = "/".join(folders)
                key = (ent["type"], folder)
                folder_counts[key] = folder_counts.get(key, 0) + 1
        data["entry_count"] = len(entries)
        data["counts"] = counts
        data["folders"] = [
            {"type": key[0], "type_label": gallery_type_label(key[0]),
             "path": key[1], "label": "%s / %s" % (gallery_type_label(key[0]), key[1]),
             "count": count}
            for key, count in sorted(folder_counts.items())
        ]
    return data


class Handler(BaseHTTPRequestHandler):
    server_version = "OrangeLibrary/1.2"

    # ---------- 工具 ----------
    def _send(self, code, body=b"", ctype="application/json; charset=utf-8", extra=None):
        extra = extra or {}
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if "Cache-Control" not in extra:
            self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _json(self, obj, code=HTTPStatus.OK, extra=None):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(code, raw, extra=extra)

    def _error(self, code, msg):
        self._json({"ok": False, "error": msg}, code)

    def _redirect(self, location):
        self._send(HTTPStatus.FOUND, b"", "text/plain; charset=utf-8",
                   {"Location": location})

    def _cookie_token(self):
        raw = self.headers.get("Cookie") or ""
        try:
            jar = SimpleCookie()
            jar.load(raw)
        except Exception:
            return ""
        morsel = jar.get(COOKIE_NAME)
        return morsel.value if morsel is not None else ""

    def _current_user(self):
        return session_user(self._cookie_token())

    def _is_https(self):
        return isinstance(self.connection, ssl.SSLSocket)

    def _session_cookie(self, token="", max_age=None):
        parts = ["%s=%s" % (COOKIE_NAME, token), "Path=/", "HttpOnly", "SameSite=Lax"]
        if max_age is None:
            max_age = SESSION_MINUTES * 60
        parts.append("Max-Age=%d" % max_age)
        if self._is_https():
            parts.append("Secure")
        return "; ".join(parts)

    def _require_login(self, api):
        """未登录：接口返回 401，页面跳转登录。返回 True 表示已登录可继续。"""
        if self._current_user():
            return True
        if api:
            self._json({"ok": False, "error": "未登录或登录已过期", "need_login": True},
                       HTTPStatus.UNAUTHORIZED)
        else:
            self._redirect("/admin")
        return False

    def _gallery_visible(self, item):
        """公开图库条目：已通过审核的任何人都能看；待审核仅本人和管理员能看。"""
        if not item:
            return False
        if item.get("status") == "approved":
            return True
        user = self._current_user()
        return bool(user and (is_admin(user) or item.get("owner") == user))

    def _client_ip(self):
        """真实客户端 IP：可信代理场景取 X-Forwarded-For 首段，否则用 socket 地址。"""
        remote = self.client_address[0] if self.client_address else "?"
        if not bool(config().get("trust_proxy", True)):
            return remote
        forwarded = (self.headers.get("X-Forwarded-For")
                     or self.headers.get("X-Real-IP") or "").strip()
        if forwarded:
            first = forwarded.split(",")[0].strip()
            try:
                ipaddress.ip_address(first)
                return first
            except ValueError:
                pass
        return remote

    def _html(self, tpl, extra=None):
        body = (tpl.replace("__SITE__", _e(site_name()))
                .replace("__SITE_EN__", _e(site_name_en())))
        for key, value in (extra or {}).items():
            body = body.replace(key, value)
        self._send(HTTPStatus.OK, body.encode("utf-8"), "text/html; charset=utf-8")

    def _download(self, body, name, ctype="application/octet-stream", lid=None):
        disp = ("attachment; filename=\"%s\"; filename*=UTF-8''%s"
                % (name.encode("ascii", "ignore").decode() or "library.oclib",
                   quote(name)))
        self._send(HTTPStatus.OK, body, ctype, {"Content-Disposition": disp})
        # 仅在整段 body 完整写出后才计数；客户端中断 / 写失败不计数
        if lid:
            try:
                self.wfile.flush()
            except (BrokenPipeError, OSError):
                return
            if STORE:
                STORE.increment_download(lid)

    def _find_lib(self, lid):
        return STORE.library(lid) if STORE else None

    # ---------- 路由 ----------
    def do_GET(self):
        parts = urlsplit(self.path)
        path = parts.path
        if path in ("/logo.png", "/favicon.ico"):
            fp = logo_path()
            if not fp:
                self._error(HTTPStatus.NOT_FOUND, "缺少 logo.png，请把软件根目录的 logo.png 放到本目录")
                return
            try:
                with open(fp, "rb") as f:
                    body = f.read()
            except OSError:
                self._error(HTTPStatus.NOT_FOUND, "LOGO 读取失败")
                return
            self._send(HTTPStatus.OK, body, "image/png",
                       {"Cache-Control": "public, max-age=604800"})
            return
        # 首页功能展示图：只允许 images/ 下的常见位图，禁止目录穿越与 SVG（同源脚本风险）
        if path.startswith("/images/"):
            name = unquote(path[len("/images/"):])
            ext = os.path.splitext(name)[1].lower()
            ctype = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                     ".webp": "image/webp", ".gif": "image/gif"}.get(ext)
            if (not name or ctype is None or "/" in name or "\\" in name
                    or name.startswith(".")):
                self._error(HTTPStatus.NOT_FOUND, "图片不存在")
                return
            fp = os.path.join(IMAGES_DIR, name)
            if not os.path.isfile(fp):
                self._error(HTTPStatus.NOT_FOUND, "图片不存在")
                return
            try:
                with open(fp, "rb") as f:
                    body = f.read()
            except OSError:
                self._error(HTTPStatus.NOT_FOUND, "图片读取失败")
                return
            self._send(HTTPStatus.OK, body, ctype,
                       {"Cache-Control": "public, max-age=3600"})
            return
        # 软件下载：自动指向 updates 目录里最新的安装包，版本升级后无需再改后台链接
        if path in ("/download", "/download/"):
            target = installer_url()
            if not target:
                self._error(HTTPStatus.NOT_FOUND, "安装包尚未上传，请稍后再试")
                return
            self._redirect(target)
            return
        # 公开路由：必须放在任何登录校验之前，未登录也能读协议（注册前就要看）
        if path in ("/terms", "/terms/"):
            body = (TERMS_HTML.replace("__SITE__", _e(site_name()))
                    .replace("__SITE_EN__", _e(site_name_en()))
                    .replace("__TERMS_VERSION__", _e(TERMS_VERSION))
                    .replace("__TERMS_BODY__", terms_body_html()))
            self._send(HTTPStatus.OK, body.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path in ("/api/terms", "/api/terms/"):
            self._json({"ok": True, "version": TERMS_VERSION})
            return
        if path in ("/api/config", "/api/config/"):
            # 客户端用来判断是否展示注册入口；无需登录
            self._json({"ok": True,
                        "register_open": bool(config().get("register_open", False)),
                        "max_attachment_mb": attachment_limit_mb(),
                        "max_gallery_mb": max(1, int(config().get("max_gallery_mb") or 60)),
                        "site_name": site_name(),
                        "site_name_en": site_name_en()})
            return
        # ---------- 在线图库：公开页面与只读接口 ----------
        if path in ("/gallery", "/gallery/", "/gallery.html"):
            try:
                with open(GALLERY_INDEX_PATH, "r", encoding="utf-8") as f:
                    tpl = f.read()
            except OSError:
                self._error(HTTPStatus.NOT_FOUND, "图库页面缺失")
                return
            self._html(tpl, {"__SITE__": _e(site_name()),
                             "__SITE_EN__": _e(site_name_en())})
            return
        if path in ("/admin/gallery", "/admin/gallery/"):
            user = self._current_user()
            if not user:
                self._redirect("/admin")
                return
            if not is_admin(user):
                self._error(HTTPStatus.FORBIDDEN, "仅管理员可访问")
                return
            try:
                with open(ADMIN_GALLERY_PATH, "r", encoding="utf-8") as f:
                    tpl = f.read()
            except OSError:
                self._error(HTTPStatus.NOT_FOUND, "图库审核页面缺失")
                return
            self._html(tpl, {"__SITE__": _e(site_name()),
                             "__SITE_EN__": _e(site_name_en())})
            return
        if path in ("/api/admin/gallery", "/api/admin/gallery/"):
            user = self._current_user()
            if not user:
                self._json({"ok": False, "error": "未登录", "need_login": True},
                           HTTPStatus.UNAUTHORIZED)
                return
            if not is_admin(user):
                self._error(HTTPStatus.FORBIDDEN, "仅管理员可操作")
                return
            qs = parse_qs(parts.query)
            status = (qs.get("status") or [""])[0].strip()
            q = (qs.get("q") or [""])[0].strip()
            type_key = (qs.get("type") or [""])[0].strip()
            sort = (qs.get("sort") or ["time"])[0].strip()
            items = STORE.gallery_items(status=status, q=q, type_key=type_key,
                                        sort=sort)
            votes = STORE.gallery_votes_for(user)
            # 下架状态不再展示，后台直接删除即可
            items = [it for it in items if it.get("status") != "hidden"]
            self._json({"ok": True,
                        "items": [gallery_public(it, with_thumb=True,
                                                 with_entries=True,
                                                 my_vote=votes.get(it["id"], 0))
                                  for it in items],
                        "types": GALLERY_TYPE_LABELS})
            return
        if path in ("/api/gallery", "/api/gallery/"):
            qs = parse_qs(parts.query)
            with_thumb = (qs.get("thumbs") or ["1"])[0] != "0"
            q = (qs.get("q") or [""])[0].strip()
            type_key = (qs.get("type") or [""])[0].strip()
            mine = (qs.get("mine") or [""])[0] == "1"
            sort = (qs.get("sort") or ["time"])[0].strip()
            user = self._current_user()
            votes = STORE.gallery_votes_for(user)
            if mine and user:
                items = STORE.gallery_items(q=q, type_key=type_key, owner=user,
                                            sort=sort)
                # 自己的：待审核 / 已通过 / 已拒绝都列出来，方便看审核状态
                items = [it for it in items if it.get("status") in
                         ("pending", "approved", "rejected")]
            else:
                if user and is_admin(user):
                    # 管理员在图库页也能看到全部状态（未审核 / 已拒绝带边框），
                    # 审核动作仍在后台页面完成。
                    items = [it for it in STORE.gallery_items(
                                q=q, type_key=type_key, sort=sort)
                             if it.get("status") in ("pending", "approved", "rejected")]
                else:
                    items = STORE.gallery_items(status="approved", q=q,
                                                type_key=type_key, sort=sort)
                if user and not is_admin(user):
                    # 上传者本人也能立刻看到自己待审核 / 被拒绝的图库，
                    # 避免“刚上传完整库却什么都没有”。
                    own = [it for it in STORE.gallery_items(
                                owner=user, q=q, type_key=type_key, sort=sort)
                           if it.get("status") in ("pending", "rejected")]
                    known = {it["id"] for it in items}
                    items.extend(it for it in own if it["id"] not in known)
            self._json({"ok": True,
                        "items": [gallery_public(it, with_thumb=with_thumb,
                                                 with_entries=True,
                                                 my_vote=votes.get(it["id"], 0))
                                  for it in items],
                        "types": GALLERY_TYPE_LABELS})
            return
        if path.startswith("/api/gallery/") and path.endswith("/entries"):
            gid = unquote(path[len("/api/gallery/"):-len("/entries")]).strip("/")
            item = STORE.gallery(gid)
            if not self._gallery_visible(item):
                self._error(HTTPStatus.NOT_FOUND, "图库条目不存在")
                return
            self._json({"ok": True, "entries": gallery_pack_entries(item)})
            return
        if path.startswith("/gallery/owner/") and path.lower().endswith(".zip"):
            owner = unquote(path[len("/gallery/owner/"):-len(".zip")]).strip("/")
            if not owner:
                self._error(HTTPStatus.NOT_FOUND, "上传者不存在")
                return
            pack = gallery_owner_pack(owner)
            if pack and not self._gallery_visible(pack):
                self._error(HTTPStatus.NOT_FOUND, "该上传者的图库尚未公开")
                return
            body, count = build_owner_gallery_zip(owner)
            if count <= 0:
                self._error(HTTPStatus.NOT_FOUND, "该上传者还没有公开的图库内容")
                return
            filename = safe_gallery_name(owner) + "_共享图库.zip"
            disp = ("attachment; filename=\"gallery.zip\"; filename*=UTF-8''%s"
                    % quote(filename))
            self._send(HTTPStatus.OK, body, "application/zip",
                       {"Content-Disposition": disp})
            return
        if path.startswith("/gallery/"):
            seg = [s for s in unquote(path[len("/gallery/"):]).split("/") if s]
            if len(seg) == 2 and seg[1] == "entry":
                item = STORE.gallery(seg[0])
                if not self._gallery_visible(item):
                    self._error(HTTPStatus.NOT_FOUND, "图库条目不存在")
                    return
                qs = parse_qs(parts.query)
                arc = (qs.get("path") or [""])[0].replace("\\", "/")
                want_thumb = (qs.get("thumb") or [""])[0] == "1"
                if not arc or arc.startswith("../") or arc.startswith("/"):
                    self._error(HTTPStatus.NOT_FOUND, "图库文件路径不正确")
                    return
                fp = gallery_local_file(item)
                if not fp:
                    self._error(HTTPStatus.NOT_FOUND, "图库包不存在")
                    return
                try:
                    with zipfile.ZipFile(fp, "r") as zf:
                        raw = zf.read(arc)
                except (OSError, KeyError, zipfile.BadZipFile):
                    self._error(HTTPStatus.NOT_FOUND, "图库包内没有该文件")
                    return
                if arc.startswith(GALLERY_THUMB_PREFIX) or want_thumb:
                    if arc.startswith(GALLERY_THUMB_PREFIX):
                        ctype = "image/png"
                    else:
                        ext = os.path.splitext(arc)[1].lower()
                        ctype = {".png": "image/png", ".jpg": "image/jpeg",
                                 ".jpeg": "image/jpeg", ".webp": "image/webp",
                                 ".gif": "image/gif", ".bmp": "image/bmp",
                                 ".svg": "image/svg+xml"}.get(ext, "")
                    if not ctype:
                        cache_key = (item["id"], arc)
                        png = _GALLERY_PREVIEW_CACHE.get(cache_key)
                        if png is None:
                            png = gallery_preview_png(os.path.basename(arc), raw)
                            if png:
                                if len(_GALLERY_PREVIEW_CACHE) > 300:
                                    _GALLERY_PREVIEW_CACHE.clear()
                                _GALLERY_PREVIEW_CACHE[cache_key] = png
                        if not png:
                            self._error(HTTPStatus.NOT_FOUND,
                                        "该文件暂不支持预览")
                            return
                        raw, ctype = png, "image/png"
                    name = os.path.basename(arc)
                    disp = ("inline; filename=\"%s\"; filename*=UTF-8''%s"
                            % (name.encode("ascii", "ignore").decode() or "preview",
                               quote(name)))
                    self._send(HTTPStatus.OK, raw, ctype,
                               {"Content-Disposition": disp,
                                "Cache-Control": "public, max-age=600"})
                    return
                ext = os.path.splitext(arc)[1].lower()
                ctype = {".png": "image/png", ".jpg": "image/jpeg",
                         ".jpeg": "image/jpeg", ".webp": "image/webp",
                         ".gif": "image/gif", ".bmp": "image/bmp",
                         ".svg": "image/svg+xml", ".dxf": "application/dxf",
                         ".stp": "application/step", ".step": "application/step",
                         ".pdf": "application/pdf"}.get(
                             ext, "application/octet-stream")
                name = os.path.basename(arc)
                inline = ctype.startswith("image/")
                disp = ("%s; filename=\"%s\"; filename*=UTF-8''%s"
                        % ("inline" if inline else "attachment",
                           name.encode("ascii", "ignore").decode() or "download",
                           quote(name)))
                self._send(HTTPStatus.OK, raw, ctype,
                           {"Content-Disposition": disp,
                            "Cache-Control": "public, max-age=300"})
                return
            if len(seg) != 2 or seg[1] not in ("thumb", "file"):
                self._error(HTTPStatus.NOT_FOUND, "图库地址不正确")
                return
            item = STORE.gallery(seg[0])
            if not self._gallery_visible(item):
                self._error(HTTPStatus.NOT_FOUND, "图库条目不存在")
                return
            is_thumb = seg[1] == "thumb"
            fp = gallery_local_file(item, thumb=is_thumb)
            if is_thumb and not fp:
                body, ctype = gallery_cover_raw(item)
                if body:
                    self._send(HTTPStatus.OK, body, ctype,
                               {"Cache-Control": "public, max-age=600"})
                    return
            if not fp:
                self._error(HTTPStatus.NOT_FOUND, "图库文件不存在")
                return
            try:
                with open(fp, "rb") as f:
                    body = f.read()
            except OSError:
                self._error(HTTPStatus.NOT_FOUND, "图库文件读取失败")
                return
            if is_thumb:
                self._send(HTTPStatus.OK, body, "image/png",
                           {"Cache-Control": "public, max-age=3600"})
                return
            ext = os.path.splitext(fp)[1].lower()
            ctype = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                     ".webp": "image/webp", ".gif": "image/gif", ".svg": "image/svg+xml",
                     ".dxf": "application/dxf", ".stp": "application/step",
                     ".step": "application/step", ".zip": "application/zip",
                     ".pdf": "application/pdf"}.get(ext,
                                                    "application/octet-stream")
            name = item.get("name") or os.path.basename(fp)
            disp = ("attachment; filename=\"%s\"; filename*=UTF-8''%s"
                    % (name.encode("ascii", "ignore").decode() or "download",
                       quote(name)))
            STORE.increment_gallery_download(item["id"])
            self._send(HTTPStatus.OK, body, ctype,
                       {"Content-Disposition": disp,
                        "Cache-Control": "private, max-age=0"})
            return
        if path in ("/login", "/login/"):
            # 网页端只保留管理员后台登录，旧登录地址统一跳后台
            self._redirect("/admin")
            return
        if path in ("/register", "/register/"):
            # 仅当主管理员打开自助注册时提供注册页；否则统一跳后台
            if bool(config().get("register_open", False)):
                self._html(REGISTER_HTML, {"__TERMS_VERSION__": _e(TERMS_VERSION)})
            else:
                self._redirect("/admin")
            return
        if path in ("/manual", "/manual/", "/manual.html"):
            # 使用说明：直接返回自包含单页（游客可读，无需登录）
            try:
                with open(MANUAL_INDEX_PATH, "rb") as f:
                    body = f.read()
            except OSError:
                self._error(HTTPStatus.NOT_FOUND, "manual.html 缺失")
                return
            self._send(HTTPStatus.OK, body, "text/html; charset=utf-8")
            return
        if path in ("/logout", "/api/logout"):
            token = self._cookie_token()
            user = session_user(token)
            drop_session(token)
            if path == "/logout":
                self._redirect("/admin")
            else:
                self._json({"ok": True, "user": user or ""},
                           extra={"Set-Cookie": self._session_cookie("", 0)})
            return
        if path == "/api/session":
            user = self._current_user()
            if not user:
                self._json({"ok": False, "need_login": True}, HTTPStatus.UNAUTHORIZED)
                return
            rec = user_record(user)
            self._json({"ok": True, "user": user,
                        "email": rec.get("email") or "",
                        "nickname": rec.get("nickname") or "",
                        "display_name": owner_display_name(user),
                        "avatar_url": avatar_url(user),
                        "admin": is_admin(user),
                        "site_name": site_name(),
                        "site_name_en": site_name_en(),
                        "categories": BUILTIN_CATEGORY_NAMES})
            return
        if path.startswith("/avatar/"):
            if not self._require_login(True):
                return
            uname = unquote(path[len("/avatar/"):]).strip()
            qs = parse_qs(parts.query)
            small = (qs.get("size") or [""])[0] == "s"
            fp = avatar_path(uname, small)
            try:
                with open(fp, "rb") as f:
                    body = f.read()
            except OSError:
                self._error(HTTPStatus.NOT_FOUND, "头像不存在")
                return
            self._send(HTTPStatus.OK, body, "image/png",
                       {"Cache-Control": "private, max-age=86400"})
            return
        if path.startswith("/avatar-pub/"):
            # 共享图库 / 共享设备库卡片用：游客也能看到的头像
            uname = unquote(path[len("/avatar-pub/"):]).strip()
            fp = avatar_path(uname, False)
            try:
                with open(fp, "rb") as f:
                    body = f.read()
            except OSError:
                self._error(HTTPStatus.NOT_FOUND, "头像不存在")
                return
            self._send(HTTPStatus.OK, body, "image/png",
                       {"Cache-Control": "public, max-age=86400"})
            return
        if path.startswith("/preview/"):
            # 预览属于读操作：匿名也可看，未公开库由 can_see_library 统一 404
            seg = unquote(path[len("/preview/"):]).split("/")
            if len(seg) != 2 or not re.fullmatch(r"\d+", seg[1]):
                self._error(HTTPStatus.NOT_FOUND, "预览地址不正确")
                return
            ent = self._find_lib(seg[0])
            if ent is None or not can_see_library(ent, self._current_user()):
                self._error(HTTPStatus.NOT_FOUND, "设备库不存在")
                return
            qs = parse_qs(parts.query)
            suffix = "s" if (qs.get("size") or ["l"])[0] == "s" else "l"
            idx = int(seg[1])
            fp = os.path.join(preview_dir(ent.get("id")),
                              "%d_%s.png" % (idx, suffix))
            try:
                with open(fp, "rb") as f:
                    body = f.read()
            except OSError:
                self._error(HTTPStatus.NOT_FOUND, "预览图不存在")
                return
            self._send(HTTPStatus.OK, body, "image/png",
                       {"Cache-Control": "private, max-age=86400"})
            return
        if path == "/admin":
            user = self._current_user()
            if not user:
                # 后台未登录：显示管理员登录表单（只有管理员能登录成功）
                reg_link = ""
                if bool(config().get("register_open", False)):
                    reg_link = '<br><a href="/register">注册新账号</a>（自助注册已开启）'
                self._html(LOGIN_HTML, {"__REGISTER_LINK__": reg_link})
                return
            if not is_admin(user):
                self._error(HTTPStatus.FORBIDDEN, "仅管理员可访问后台")
                return
            self._html(ADMIN_HTML)
            return
        if path in ("/browse", "/browse/", "/browse.html"):
            # 只读浏览页：不需要登录，页面内不提供上传/修改/删除/下载入口
            try:
                with open(BROWSE_INDEX_PATH, "rb") as f:
                    body = f.read()
            except OSError:
                self._error(HTTPStatus.NOT_FOUND, "browse.html 缺失")
                return
            nav_html = render_download_menu(load_site_content())
            body = body.replace("{{SITE}}".encode("utf-8"), _e(site_name()).encode("utf-8"))
            body = body.replace("{{SITE_EN}}".encode("utf-8"),
                                _e(site_name_en()).encode("utf-8"))
            body = body.replace("{{YEAR}}".encode("utf-8"),
                                str(time.localtime().tm_year).encode("ascii"))
            body = body.replace("{{DOWNLOAD_NAV}}".encode("utf-8"), nav_html.encode("utf-8"))
            body = body.replace(b"{{PUBLIC_LINKS_STYLE}}", PUBLIC_LINKS_STYLE.encode("utf-8"))
            self._send(HTTPStatus.OK, body, "text/html; charset=utf-8")
            return
        if path in ("/", "/index.html", "/library", "/library/", "/library.html"):
            # 设备库页面游客可读：匿名也能浏览/下载已公开库；上传/点赞等写操作由接口 401。
            # 页面不在公开导航里露出入口，仅直接访问 /library 进入。
            page = "home" if path in ("/", "/index.html") else "library"
            # 首页与库页是两份独立模板：首页源码不含登录/上传/库区块。
            tpl_path = LIBRARY_INDEX_PATH if page == "library" else INDEX_PATH
            try:
                with open(tpl_path, "rb") as f:
                    body = f.read()
            except OSError:
                self._error(HTTPStatus.NOT_FOUND, "%s 缺失"
                            % os.path.basename(tpl_path))
                return
            user = self._current_user() or ""
            content = load_site_content()
            nav_html = render_download_menu(content)
            hero_links = render_hero_links(content)
            body = body.replace("{{USER}}".encode("utf-8"), user.encode("utf-8"))
            body = body.replace("{{SITE}}".encode("utf-8"),
                                _e(site_name()).encode("utf-8"))
            body = body.replace("{{SITE_EN}}".encode("utf-8"),
                                _e(site_name_en()).encode("utf-8"))
            body = body.replace("{{YEAR}}".encode("utf-8"),
                                str(time.localtime().tm_year).encode("ascii"))
            body = body.replace("{{PAGE}}".encode("utf-8"), page.encode("ascii"))
            # 公开页面不再有登录入口；库页游客可读，导航登录位留空
            body = body.replace("{{LOGIN_NAV}}".encode("utf-8"), b"")
            body = body.replace("{{DOWNLOAD_NAV}}".encode("utf-8"), nav_html.encode("utf-8"))
            body = body.replace(b"{{HERO_LINKS}}", hero_links.encode("utf-8"))
            body = body.replace(b"{{PUBLIC_LINKS_STYLE}}", PUBLIC_LINKS_STYLE.encode("utf-8"))
            if page == "home":
                # 首页文案与条目由管理员后台在线编辑；未编辑时回退默认内容
                for key, value in render_site_content().items():
                    body = body.replace(("{{%s}}" % key).encode("utf-8"),
                                        value.encode("utf-8"))
            self._send(HTTPStatus.OK, body, "text/html; charset=utf-8")
            return
        # 共享设备库浏览与整库/单件下载允许匿名访问（只能拿到 approved 库）
        anonymous_ok = (path.startswith("/library/") or path.startswith("/part/")
                        or path.startswith(("/api/browse/", "/api/device-detail/"))
                        or path in ("/api/libraries", "/api/libraries/"))
        if not anonymous_ok and not self._require_login(path.startswith("/api/")):
            return
        if path == "/api/profile":
            rec = user_record(self._current_user())
            self._json({"ok": True, "user": self._current_user(),
                        "email": rec.get("email") or "",
                        "nickname": rec.get("nickname") or "",
                        "display_name": owner_display_name(self._current_user()),
                        "avatar_url": avatar_url(self._current_user()),
                        "admin": is_admin(self._current_user())})
            return
        if path == "/api/notifications":
            user = self._current_user()
            if not user:
                self._json({"ok": False, "error": "查看通知需要先登录",
                            "need_login": True}, HTTPStatus.UNAUTHORIZED)
                return
            items = STORE.notifications(user) if STORE else []
            unread = STORE.unread_notifications(user) if STORE else 0
            self._json({"ok": True, "unread": int(unread), "notifications": items})
            return
        if path == "/api/admin/settings":
            user = self._current_user()
            if not is_admin(user):
                self._error(HTTPStatus.FORBIDDEN, "只有管理员可以访问后台")
                return
            self._json({"ok": True,
                        "register_open": bool(config().get("register_open", False)),
                        "is_owner": is_owner(user),
                        "owner": STORE.owner_name() if STORE else ""})
            return
        if path == "/api/admin/accounts":
            if not is_admin(self._current_user()):
                self._error(HTTPStatus.FORBIDDEN, "只有管理员可以访问账号列表")
                return
            qs = parse_qs(parts.query)
            q = (qs.get("q") or [""])[0].strip()
            role = (qs.get("role") or [""])[0].strip().lower()
            try:
                page = max(1, int((qs.get("page") or ["1"])[0]))
            except (TypeError, ValueError):
                page = 1
            try:
                size = min(100, max(5, int((qs.get("size") or ["20"])[0])))
            except (TypeError, ValueError):
                size = 20
            items, total = STORE.admin_accounts(
                q=q, role=role, offset=(page - 1) * size, limit=size)
            self._json({"ok": True, "accounts": items, "total": total,
                        "page": page, "size": size, "pages": max(1, (total + size - 1) // size)})
            return
        if path == "/api/admin/libraries":
            if not is_admin(self._current_user()):
                self._error(HTTPStatus.FORBIDDEN, "只有管理员可以访问后台")
                return
            user = self._current_user()
            votes = STORE.votes_for(user) if STORE else {}
            libs = [public_library(e, user, votes) for e in load_libs("time")]
            # 下架状态不再展示：后台直接删除，列表里也不出现
            libs = [e for e in libs if (e.get("status") or "approved") != "hidden"]
            self._json({"ok": True, "libraries": libs})
            return
        if path == "/api/admin/logs":
            if not is_admin(self._current_user()):
                self._error(HTTPStatus.FORBIDDEN, "只有管理员可以访问后台")
                return
            self._json({"ok": True, "logs": STORE.admin_logs(200) if STORE else []})
            return
        if path == "/api/admin/content":
            if not is_admin(self._current_user()):
                self._error(HTTPStatus.FORBIDDEN, "只有管理员可以编辑网站内容")
                return
            self._json({
                "ok": True,
                "content": load_site_content(),
                "defaults": normalize_site_content(DEFAULT_CONTENT),
                "updated_at": STORE.content_updated_at(CONTENT_KEY) if STORE else 0,
            })
            return
        if path == "/api/admin/site_display":
            if not is_admin(self._current_user()):
                self._error(HTTPStatus.FORBIDDEN, "只有管理员可以编辑站点展示")
                return
            state = display_state()
            self._json({"ok": True,
                        "max_mb": SITE_IMAGE_MAX_BYTES // (1024 * 1024),
                        "exts": ["png", "jpg", "jpeg", "webp", "gif"],
                        "showcase": state["showcase"], "hero": state["hero"],
                        "contacts": state["contacts"]})
            return
        if path == "/api/libraries":
            user = self._current_user()
            qs = parse_qs(parts.query)
            sort = (qs.get("sort") or ["time"])[0]
            review = ((qs.get("review") or [""])[0] == "1"
                      and is_admin(user))
            votes = STORE.votes_for(user) if STORE else {}
            libs = [public_library(e, user, votes) for e in load_libs(sort)]
            # 公开页只展示审核通过的库；完整审核页通过 review=1 单独取待审核数据。
            def _visible(e):
                st = e.get("status") or "approved"
                if review:
                    return st in ("approved", "pending", "rejected")
                return st == "approved"
            libs = [e for e in libs if _visible(e)]
            mine = (qs.get("mine") or [""])[0] == "1"
            if mine:
                libs = [e for e in libs if e["mine"]]
            q = (qs.get("q") or [""])[0].strip().lower()
            if q:
                def hit(e):
                    if q in (e["name"] + " " + e["owner"] + " "
                             + e.get("note", "")).lower():
                        return True
                    return any(q in (p.get("name", "") + " " + p.get("model", "") + " "
                                     + p.get("subcategory", "")).lower()
                               for p in e["parts"])
                libs = [e for e in libs if hit(e)]
            for e in libs:
                idxs = preview_indices(e["id"])
                for p in e["parts"]:
                    p["has_preview"] = p.get("index") in idxs
                e["cover"] = min(idxs) if idxs else None
            self._json({"ok": True, "user": user, "admin": is_admin(user),
                        "nickname": STORE.nickname(user) if user else "",
                        "display_name": owner_display_name(user) if user else "",
                        "avatar_url": avatar_url(user),
                        "site_name": site_name(),
                        "site_name_en": site_name_en(),
                        "categories": BUILTIN_CATEGORY_NAMES,
                        "libraries": libs})
            return
        if path.startswith("/api/device-detail/"):
            seg = unquote(path[len("/api/device-detail/"):]).split("/")
            if len(seg) != 2 or not re.fullmatch(r"\d+", seg[1]):
                self._error(HTTPStatus.NOT_FOUND, "浏览地址不正确")
                return
            ent = self._find_lib(seg[0])
            if ent is None or not can_see_library(ent, self._current_user()):
                self._error(HTTPStatus.NOT_FOUND, "设备库不存在")
                return
            try:
                payload, _name = build_part_payload(ent, seg[1])
            except ValueError as exc:
                self._error(HTTPStatus.NOT_FOUND, str(exc))
                return
            if parse_qs(urlsplit(self.path).query).get("preview") == ["1"]:
                dev = dict(payload["devices"][0])
                dev.pop("attachments", None)
                dev["connectors"] = [
                    {key: value for key, value in connector.items() if key != "image_b64"}
                    for connector in dev.get("connectors") or [] if isinstance(connector, dict)
                ]
                payload["devices"] = [dev]
            self._json(payload)
            return
        if path.startswith("/api/browse/"):
            # 只读浏览：公开库的设备分类、插头与引脚明细；匿名可读
            seg = unquote(path[len("/api/browse/"):]).split("/")
            if len(seg) != 2 or not re.fullmatch(r"\d+", seg[1]):
                self._error(HTTPStatus.NOT_FOUND, "浏览地址不正确")
                return
            ent = self._find_lib(seg[0])
            if ent is None or not can_see_library(ent, self._current_user()):
                self._error(HTTPStatus.NOT_FOUND, "设备库不存在")
                return
            try:
                data = device_detail(ent, int(seg[1]))
            except ValueError as exc:
                self._error(HTTPStatus.NOT_FOUND, str(exc))
                return
            data.update({"ok": True, "id": ent.get("id"),
                         "library": ent.get("name") or ""})
            self._json(data)
            return
        if path.startswith("/library/"):
            lid = unquote(path[len("/library/"):]).strip()
            ent = self._find_lib(lid)
            if ent is None or not can_see_library(ent, self._current_user()):
                self._error(HTTPStatus.NOT_FOUND, "设备库不存在")
                return
            try:
                with open(library_file(ent), "rb") as f:
                    body = f.read()
            except OSError:
                self._error(HTTPStatus.NOT_FOUND, "库文件已不存在")
                return
            self._download(body, (ent.get("name") or "设备库")
                           + library_ext(ent.get("file")), lid=ent.get("id"))
            return
        if path.startswith("/part/"):
            rest = unquote(path[len("/part/"):])
            seg = rest.split("/") if rest else []
            if len(seg) < 2:
                self._error(HTTPStatus.NOT_FOUND, "下载地址不正确")
                return
            ent = self._find_lib(seg[0])
            if ent is None or not can_see_library(ent, self._current_user()):
                self._error(HTTPStatus.NOT_FOUND, "设备库不存在")
                return
            try:
                payload, name = build_part_payload(ent, seg[1])
            except ValueError as exc:
                self._error(HTTPStatus.NOT_FOUND, str(exc))
                return
            raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            fname = safe_name(name) or "零部件"
            self._download(raw, fname + ".oclib", lid=ent.get("id"))
            return
        self._error(HTTPStatus.NOT_FOUND, "未知地址")

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        # base64 编码后体积约为原文件的 1.34 倍，按比例放宽
        limit = int(MAX_BYTES * 1.5) + 1024 * 1024
        if urlsplit(self.path).path == "/api/gallery/upload":
            # 预览图另有 3 MiB 上限，也会随文件做 Base64 编码。
            model_payload = MIN_MODEL_UPLOAD_BYTES + 3 * 1024 * 1024
            limit = max(limit, 4 * ((model_payload + 2) // 3) + 1024 * 1024)
        if length <= 0 or length > limit:
            self._error(HTTPStatus.BAD_REQUEST, "请求体为空或过大")
            return None
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._error(HTTPStatus.BAD_REQUEST, "请求格式错误")
            return None
        return payload if isinstance(payload, dict) else {}

    def do_POST(self):
        path = urlsplit(self.path).path
        payload = self._read_json()
        if payload is None:
            return

        if path in ("/api/gallery/vote", "/api/gallery/vote/"):
            user = self._current_user()
            if not user:
                self._json({"ok": False, "error": "请先登录后再评价图库",
                            "need_login": True}, HTTPStatus.UNAUTHORIZED)
                return
            gid = str(payload.get("id") or "").strip()
            item = STORE.gallery(gid)
            if not item or not self._gallery_visible(item):
                self._error(HTTPStatus.NOT_FOUND, "图库条目不存在")
                return
            try:
                result = STORE.set_gallery_vote(
                    gid, user, int(payload.get("value") or 0))
            except (TypeError, ValueError):
                self._error(HTTPStatus.BAD_REQUEST, "无效的评价")
                return
            self._json({"ok": True, **result})
            return

        # ---------- 在线图库：上传 / 删除自己的条目 ----------
        if path in ("/api/gallery/upload", "/api/gallery/delete"):
            # 网页端只提供浏览与下载：上传入口只在桌面客户端（带专用 UA / 头）生效。
            # 这样即使有人直接向网页接口 POST，也不会落库。
            if path.endswith("/upload"):
                ua = str(self.headers.get("User-Agent") or "")
                is_client = (ua.startswith("OrangeCircuit-Desktop/")
                             or (self.headers.get("X-OC-Client") or "").strip().lower()
                             == "desktop")
                if not is_client:
                    self._error(HTTPStatus.FORBIDDEN,
                                "网页端只提供浏览与下载，上传请使用桌面客户端")
                    return
            user = self._current_user()
            if not user:
                self._json({"ok": False, "error": "请先登录后再上传图库",
                            "need_login": True}, HTTPStatus.UNAUTHORIZED)
                return
            if path.endswith("/delete"):
                item = STORE.gallery(str(payload.get("id") or ""))
                if not item or (item.get("owner") != user and not is_admin(user)):
                    self._error(HTTPStatus.NOT_FOUND, "条目不存在或无权删除")
                    return
                for key, thumb in (("file", False), ("thumb", True)):
                    fp = gallery_local_file(item, thumb=thumb)
                    if fp:
                        try:
                            os.remove(fp)
                        except OSError:
                            pass
                STORE.gallery_delete(item["id"])
                self._json({"ok": True})
                return
            raw_b64 = str(payload.get("data_b64") or "")
            try:
                raw = base64.b64decode(raw_b64.encode("ascii"), validate=False)
            except Exception:
                self._error(HTTPStatus.BAD_REQUEST, "文件内容格式错误")
                return
            if not raw:
                self._error(HTTPStatus.BAD_REQUEST, "文件内容为空")
                return
            name = safe_gallery_name(payload.get("name"))
            ext = gallery_ext_of(name)
            if ext not in GALLERY_FILE_EXTS and ext != ".zip":
                self._error(HTTPStatus.BAD_REQUEST, "图库只支持上传 DXF、STP、图片或图库 ZIP。")
                return
            upload_limit = MAX_GALLERY_BYTES
            if ext in (".stp", ".step", ".stl"):
                upload_limit = max(upload_limit, MIN_MODEL_UPLOAD_BYTES)
            if len(raw) > upload_limit:
                self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                            "单个文件超过 %d MB 上限"
                            % max(1, upload_limit // (1024 * 1024)))
                return
            type_key = "pack" if ext == ".zip" else gallery_entry_type(name)
            source = str(payload.get("source") or "客户端上传")[:200]
            lib_name = str(payload.get("lib_name") or "").strip()[:60] or None
            desc = payload.get("desc")
            if desc is None:
                desc = payload.get("note")
            desc = None if desc is None else str(desc)[:500]
            thumb_raw = b""
            thumb_b64 = str(payload.get("thumb_b64") or "")
            if thumb_b64:
                try:
                    thumb_raw = base64.b64decode(thumb_b64.encode("ascii"),
                                                 validate=False)
                except Exception:
                    thumb_raw = b""
                if not (thumb_raw.startswith(b"\x89PNG")
                        and len(thumb_raw) <= 3 * 1024 * 1024):
                    thumb_raw = b""
            now = int(time.time())
            extra_entries = []
            extra_thumbs = {}
            if type_key == "pack" or ext == ".zip":
                try:
                    pack_entries, pack_thumbs = gallery_zip_entries(raw, supported_only=True)
                except (zipfile.BadZipFile, ValueError, OSError):
                    pack_entries, pack_thumbs = [], {}
                extra_entries = pack_entries
                if not extra_entries:
                    self._error(HTTPStatus.BAD_REQUEST, "ZIP 中没有支持的 DXF、STP 或图片文件。")
                    return
                extra_thumbs = {e["sha256"]: pack_thumbs[e["sha256"]] for e in extra_entries
                                if e["sha256"] in pack_thumbs}
            else:
                raw_sha = hashlib.sha256(raw).hexdigest()
                extra_entries = [{
                    "name": name, "type": type_key, "raw": raw,
                    "path": str(payload.get("path") or name).replace("\\", "/"),
                    "sha256": raw_sha, "source": source, "created": now}]
            if thumb_raw and extra_entries:
                extra_thumbs[extra_entries[0]["sha256"]] = thumb_raw
            item, added = gallery_merge_owner(
                user, extra_entries=extra_entries, extra_thumbs=extra_thumbs,
                extra_thumb_png=thumb_raw, note=desc, source=source,
                lib_name=lib_name)
            if not item:
                self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "保存图库失败")
                return
            data = gallery_public(item, with_thumb=True, with_entries=True)
            data["added"] = int(added)
            if added <= 0:
                data["duplicate"] = True
            self._json(data)
            return

        # ---------- 后台图库审核 ----------
        if path == "/api/admin/gallery":
            user = self._current_user()
            if not user:
                self._json({"ok": False, "error": "未登录", "need_login": True},
                           HTTPStatus.UNAUTHORIZED)
                return
            if not is_admin(user):
                self._error(HTTPStatus.FORBIDDEN, "仅管理员可操作")
                return
            item = STORE.gallery(str(payload.get("id") or ""))
            if not item:
                self._error(HTTPStatus.NOT_FOUND, "图库条目不存在")
                return
            action = str(payload.get("action") or "").strip().lower()
            reason = str(payload.get("reason") or "")[:300]
            if action == "hide":
                # 下架不再保留状态：直接按删除处理
                action = "delete"
            mapping = {"approve": "approved", "reject": "rejected",
                       "restore": "approved"}
            if action in mapping:
                STORE.gallery_update(item["id"], status=mapping[action],
                                     status_reason=reason, status_at=int(time.time()),
                                     status_by=user)
                self._json({"ok": True, "item": gallery_public(STORE.gallery(item["id"]))})
                return
            if action == "delete":
                for thumb in (False, True):
                    fp = gallery_local_file(item, thumb=thumb)
                    if fp:
                        try:
                            os.remove(fp)
                        except OSError:
                            pass
                STORE.gallery_delete(item["id"])
                self._json({"ok": True})
                return
            self._error(HTTPStatus.BAD_REQUEST, "未知操作")
            return

        # ---------- 管理员后台登录（普通账号即使密码正确也不发会话） ----------
        if path == "/api/admin/login":
            ip = self._client_ip()
            if too_many_fails(ip):
                self._error(HTTPStatus.TOO_MANY_REQUESTS,
                            "失败次数过多，请 %d 分钟后再试" % (LOCK_SECONDS // 60))
                return
            ident = str(payload.get("username") or "").strip()
            password = str(payload.get("password") or "")
            if not ident or not password:
                self._error(HTTPStatus.BAD_REQUEST, "请输入账号和密码")
                return
            username = ident
            if "@" in ident:
                username = find_user_by_email(ident) or ident
            if not verify_user(username, password):
                _mark_fail(ip)
                self._error(HTTPStatus.UNAUTHORIZED, "账号或密码不正确")
                return
            if user_record(username).get("disabled"):
                self._error(HTTPStatus.FORBIDDEN,
                            "该账号已被管理员禁用，请联系管理员")
                return
            if not is_admin(username):
                self._error(HTTPStatus.FORBIDDEN, "仅管理员可登录后台")
                return
            _clear_fail(ip)
            STORE.touch_login(username, ip)
            token = new_session(username)
            self._json({"ok": True, "user": username, "admin": True},
                       extra={"Set-Cookie": self._session_cookie(token)})
            return

        # ---------- 客户端软登录（普通账号可用，网页不暴露入口） ----------
        if path == "/api/login":
            ip = self._client_ip()
            if too_many_fails(ip):
                self._error(HTTPStatus.TOO_MANY_REQUESTS,
                            "失败次数过多，请 %d 分钟后再试" % (LOCK_SECONDS // 60))
                return
            ident = str(payload.get("username") or "").strip()
            password = str(payload.get("password") or "")
            if not ident or not password:
                self._error(HTTPStatus.BAD_REQUEST, "请输入账号和密码")
                return
            username = ident
            if "@" in ident:
                username = find_user_by_email(ident) or ident
            if not verify_user(username, password):
                _mark_fail(ip)
                self._error(HTTPStatus.UNAUTHORIZED, "账号或密码不正确")
                return
            if user_record(username).get("disabled"):
                self._error(HTTPStatus.FORBIDDEN,
                            "该账号已被管理员禁用，请联系管理员")
                return
            _clear_fail(ip)
            STORE.touch_login(username, ip)
            token = new_session(username)
            self._json({"ok": True, "user": username},
                       extra={"Set-Cookie": self._session_cookie(token)})
            return

        # ---------- 注册（无需验证码，注册成功直接登录） ----------
        if path == "/api/register/request":
            if not config().get("register_open", False):
                self._error(HTTPStatus.FORBIDDEN,
                            "本服务器未开放自助注册，账号由管理员分配，请联系管理员开通")
                return
            self._error(HTTPStatus.BAD_REQUEST,
                        "现在注册不需要验证码，请直接填写用户名和密码注册")
            return
        if path == "/api/register":
            if not config().get("register_open", False):
                self._error(HTTPStatus.FORBIDDEN,
                            "本服务器未开放自助注册，账号由管理员分配，请联系管理员开通")
                return
            if payload.get("agree_terms") is not True:
                self._error(HTTPStatus.BAD_REQUEST,
                            "请先阅读并勾选同意《用户协议》后再注册")
                return
            terms_version = str(payload.get("terms_version") or "").strip()
            if terms_version != TERMS_VERSION:
                self._error(
                    HTTPStatus.BAD_REQUEST,
                    "用户协议已更新（当前版本 %s），请刷新注册页面重新阅读并勾选后再注册"
                    % TERMS_VERSION)
                return
            username = str(payload.get("username") or "").strip()
            email = normalize_email(payload.get("email"))
            password = str(payload.get("password") or "")
            if not username or not password:
                self._error(HTTPStatus.BAD_REQUEST, "请输入用户名和密码")
                return
            if not USERNAME_RE.fullmatch(username):
                self._error(HTTPStatus.BAD_REQUEST,
                            "用户名只能包含字母、数字、_ . -，长度 1~32")
                return
            if len(password) < 6:
                self._error(HTTPStatus.BAD_REQUEST, "密码至少 6 位，请换一个更长的密码")
                return
            if len(password) > 128:
                self._error(HTTPStatus.BAD_REQUEST, "密码过长，请控制在 128 位以内")
                return
            if email:
                if not EMAIL_RE.fullmatch(email) or len(email) > 120:
                    self._error(HTTPStatus.BAD_REQUEST, "邮箱格式不正确，可留空不填")
                    return
                if find_user_by_email(email):
                    self._error(HTTPStatus.CONFLICT,
                                "这个邮箱已经注册过账号，请直接登录或换一个邮箱")
                    return

            ip = self._client_ip()
            limit = int(config().get("register_ip_limit") or 0)
            hours = int(config().get("register_ip_window_hours") or 24)
            if limit > 0:
                since = int(time.time()) - max(1, hours) * 3600
                if STORE.register_count(ip, since) >= limit:
                    self._error(
                        HTTPStatus.TOO_MANY_REQUESTS,
                        "同一网络 %d 小时内最多注册 %d 个账号，已达到上限。"
                        "请稍后再试，或联系管理员开通账号。" % (hours, limit))
                    return

            if username in load_users():
                self._error(HTTPStatus.CONFLICT, "这个用户名已被占用，请换一个")
                return
            try:
                set_user(username, password, email=email, role="member")
            except Exception as exc:
                print("  [警告] 创建账号失败：%s" % exc)
                self._error(HTTPStatus.INTERNAL_SERVER_ERROR,
                            "账号创建失败，请稍后再试或联系管理员")
                return
            STORE.record_register(ip, username)
            STORE.set_user_ip(username, ip)
            try:
                STORE.add_consent(username, TERMS_VERSION, ip)
            except Exception as exc:
                print("  [警告] 记录用户协议同意失败：%s" % exc)
            token = new_session(username)
            self._json({"ok": True, "user": username, "auto_login": True,
                        "terms_version": TERMS_VERSION},
                       extra={"Set-Cookie": self._session_cookie(token)})
            return

        if not self._require_login(True):
            return
        user = self._current_user()

        if path == "/api/logout":
            drop_session(self._cookie_token())
            self._json({"ok": True}, extra={"Set-Cookie": self._session_cookie("", 0)})
            return
        if path == "/api/notifications/read":
            ids = payload.get("ids")
            if not isinstance(ids, list):
                ids = None
            changed = STORE.mark_notifications_read(user, ids) if STORE else 0
            unread = STORE.unread_notifications(user) if STORE else 0
            self._json({"ok": True, "changed": int(changed), "unread": int(unread)})
            return
        if path == "/api/admin/account":
            if not is_admin(user):
                self._error(HTTPStatus.FORBIDDEN, "只有管理员可以管理账号")
                return
            action = str(payload.get("action") or "").strip().lower()
            target = str(payload.get("username") or "").strip()
            if not target:
                self._error(HTTPStatus.BAD_REQUEST, "请填写用户名")
                return
            if action == "create":
                if not USERNAME_RE.fullmatch(target):
                    self._error(HTTPStatus.BAD_REQUEST,
                                "用户名只能包含字母、数字、_ . -，长度 1~32")
                    return
                password = str(payload.get("password") or "")
                if len(password) < 6 or len(password) > 128:
                    self._error(HTTPStatus.BAD_REQUEST, "密码长度需在 6~128 位之间")
                    return
                if user_record(target):
                    self._error(HTTPStatus.CONFLICT, "这个用户名已存在")
                    return
                role = str(payload.get("role") or "member").strip().lower()
                if role not in ("member", "admin"):
                    role = "member"
                if role == "admin" and not is_owner(user):
                    self._error(HTTPStatus.FORBIDDEN, "只有主管理员可以任命管理员")
                    return
                note = clean_text(payload.get("note"), 100)
                set_user(target, password, role=role)
                STORE.set_user_note(target, note)
                STORE.add_admin_log(user, "account-create", "", "",
                                    "新建账号 %s（%s）" % (target, role))
                self._json({"ok": True, "username": target, "role": role})
                return
            if action == "password":
                if not user_record(target):
                    self._error(HTTPStatus.NOT_FOUND, "账号不存在")
                    return
                password = str(payload.get("password") or "")
                if len(password) < 6 or len(password) > 128:
                    self._error(HTTPStatus.BAD_REQUEST, "密码长度需在 6~128 位之间")
                    return
                STORE.set_password_hash(target, hash_password(password))
                STORE.add_admin_log(user, "account-password", "", "",
                                    "修改密码 %s" % target)
                self._json({"ok": True, "username": target})
                return
            if action in ("disable", "enable"):
                if not user_record(target):
                    self._error(HTTPStatus.NOT_FOUND, "账号不存在")
                    return
                disable = action == "disable"
                if disable and is_owner(target):
                    self._error(HTTPStatus.BAD_REQUEST, "主管理员不可被禁用")
                    return
                if disable and target == user:
                    self._error(HTTPStatus.BAD_REQUEST, "不能禁用当前登录的管理员账号")
                    return
                if disable and is_admin(target):
                    admins = [n for n, rec in load_users().items()
                              if rec.get("role") == "admin" and not rec.get("disabled")]
                    if len(admins) <= 1:
                        self._error(HTTPStatus.BAD_REQUEST, "不能禁用最后一个管理员账号")
                        return
                STORE.set_user_disabled(target, disable)
                STORE.add_admin_log(user, action, "", "",
                                    ("禁用" if disable else "启用") + "账号 " + target)
                self._json({"ok": True, "username": target, "disabled": disable})
                return
            if action == "note":
                if not user_record(target):
                    self._error(HTTPStatus.NOT_FOUND, "账号不存在")
                    return
                note = clean_text(payload.get("note"), 100)
                STORE.set_user_note(target, note)
                self._json({"ok": True, "username": target, "note": note})
                return
            self._error(HTTPStatus.BAD_REQUEST, "未知的账号操作")
            return
        if path == "/api/admin/account_role":
            if not is_admin(user):
                self._error(HTTPStatus.FORBIDDEN, "只有管理员可以访问后台")
                return
            if not is_owner(user):
                self._error(HTTPStatus.FORBIDDEN, "只有主管理员可以任命管理员")
                return
            target = str(payload.get("username") or "").strip()
            role = str(payload.get("role") or "").strip().lower()
            if role not in ("admin", "member"):
                self._error(HTTPStatus.BAD_REQUEST, "角色只能是 admin 或 member")
                return
            rec = user_record(target)
            if not rec:
                self._error(HTTPStatus.NOT_FOUND, "账号不存在")
                return
            if rec.get("is_owner"):
                self._error(HTTPStatus.BAD_REQUEST, "主管理员不可被降级")
                return
            current = str(rec.get("role") or "member")
            if role == current:
                self._json({"ok": True, "username": target, "role": role,
                            "changed": False})
                return
            if role == "member" and STORE.active_admin_count() <= 1:
                self._error(HTTPStatus.BAD_REQUEST, "不能取消最后一个管理员")
                return
            STORE.set_user_role(target, role)
            action = "role-grant" if role == "admin" else "role-revoke"
            STORE.add_admin_log(user, action, "", "",
                                ("设为管理员：" if role == "admin" else "取消管理员：") + target)
            self._json({"ok": True, "username": target, "role": role,
                        "changed": True, "is_owner": is_owner(target)})
            return
        if path == "/api/admin/register_open":
            if not is_admin(user):
                self._error(HTTPStatus.FORBIDDEN, "只有管理员可以访问后台")
                return
            if not is_owner(user):
                self._error(HTTPStatus.FORBIDDEN, "只有主管理员可以开关自助注册")
                return
            if "open" not in payload:
                self._error(HTTPStatus.BAD_REQUEST, "缺少开关状态")
                return
            opened = bool(payload.get("open"))
            try:
                save_config_value("register_open", opened)
            except ValueError as exc:
                self._error(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))
                return
            STORE.add_admin_log(user, "register-open" if opened else "register-close",
                                "", "", "自助注册已" + ("开启" if opened else "关闭"))
            self._json({"ok": True, "register_open": opened})
            return
        if path == "/api/admin/library":
            if not is_admin(user):
                self._error(HTTPStatus.FORBIDDEN, "只有管理员可以执行该操作")
                return
            lid = str(payload.get("id") or "")
            action = str(payload.get("action") or "").strip().lower()
            raw_reason = str(payload.get("reason") or "").strip()
            if len(raw_reason) > 200:
                self._error(HTTPStatus.BAD_REQUEST, "备注最多 200 字，请精简后再提交")
                return
            reason = clean_multiline(raw_reason, 200)
            ent = self._find_lib(lid)
            if ent is None:
                self._error(HTTPStatus.NOT_FOUND, "设备库不存在或已被删除")
                return
            name = str(ent.get("name") or "")
            owner = str(ent.get("owner") or "")
            if action == "approve":
                note = reason or "管理员已通过审核，设备库已公开"
                STORE.update_library(lid, status="approved", status_reason="",
                                     status_at=int(time.time()), status_by=user)
                STORE.add_notification(owner, "approved", lid, name, note, actor=user)
                STORE.add_admin_log(user, "approve", lid, name,
                                    reason or "通过审核并公开")
                self._json({"ok": True, "status": "approved"})
                return
            if action in ("reject", "hide"):
                if not reason:
                    self._error(HTTPStatus.BAD_REQUEST,
                                "审核不通过必须填写备注（1~200 字），请说明原因")
                    return
                STORE.update_library(lid, status="rejected", status_reason=reason,
                                     status_at=int(time.time()), status_by=user)
                STORE.add_notification(owner, "rejected", lid, name, reason, actor=user)
                STORE.add_admin_log(user, "reject", lid, name, reason)
                self._json({"ok": True, "status": "rejected", "reason": reason})
                return
            if action == "delete":
                if not reason:
                    reason = "管理员删除：内容不符合共享要求"
                STORE.add_notification(owner, "deleted", lid, name, reason, actor=user)
                try:
                    tombstone_library(lid, user, reason)
                except ValueError as exc:
                    self._error(HTTPStatus.BAD_REQUEST, str(exc))
                    return
                STORE.add_admin_log(user, "delete", lid, name, reason)
                self._json({"ok": True, "status": "deleted"})
                return
            self._error(HTTPStatus.BAD_REQUEST, "未知的管理操作")
            return
        if path == "/api/admin/content":
            if not is_admin(user):
                self._error(HTTPStatus.FORBIDDEN, "只有管理员可以编辑网站内容")
                return
            action = str(payload.get("action") or "save").strip().lower()
            if action == "reset":
                if STORE:
                    STORE.delete_content(CONTENT_KEY)
                STORE.add_admin_log(user, "content-reset", "", "", "恢复默认网站内容")
                self._json({"ok": True, "content": load_site_content(),
                            "reset": True})
                return
            if action != "save":
                self._error(HTTPStatus.BAD_REQUEST, "未知的内容操作")
                return
            try:
                content = save_site_content(payload.get("content"))
            except ValueError as exc:
                self._error(HTTPStatus.BAD_REQUEST, str(exc))
                return
            STORE.add_admin_log(user, "content", "", "", "更新网站内容")
            self._json({"ok": True, "content": content})
            return
        if path == "/api/admin/site_display":
            if not is_admin(user):
                self._error(HTTPStatus.FORBIDDEN, "只有管理员可以编辑站点展示")
                return
            try:
                state = save_site_display(payload)
            except ValueError as exc:
                self._error(HTTPStatus.BAD_REQUEST, str(exc))
                return
            STORE.add_admin_log(user, "site-display", "", "", "更新首页展示与联系方式")
            self._json({"ok": True, "showcase": state["showcase"],
                        "hero": state["hero"], "contacts": state["contacts"]})
            return
        if path == "/api/admin/site_image":
            if not is_admin(user):
                self._error(HTTPStatus.FORBIDDEN, "只有管理员可以上传站点展示图")
                return
            slot = str(payload.get("slot") or "").strip().lower()
            if slot != "hero" and not re.fullmatch(r"showcase:[0-5]", slot):
                self._error(HTTPStatus.BAD_REQUEST, "展示位不正确")
                return
            try:
                raw = base64.b64decode(str(payload.get("data_b64") or ""),
                                       validate=True)
            except Exception:
                self._error(HTTPStatus.BAD_REQUEST, "图片内容解析失败，请重新选择")
                return
            try:
                name = save_site_image("hero" if slot == "hero" else "shot", raw)
            except ValueError as exc:
                self._error(HTTPStatus.BAD_REQUEST, str(exc))
                return
            cfg = config()
            try:
                if slot == "hero":
                    hero = normalize_hero(cfg.get("site_hero_image"))
                    hero["image"] = name
                    save_config_values({"site_hero_image": hero})
                else:
                    idx = int(slot.split(":", 1)[1])
                    items = normalize_showcase(cfg.get("site_showcase"))
                    items[idx]["image"] = name
                    save_config_values({"site_showcase": items})
            except ValueError as exc:
                self._error(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))
                return
            STORE.add_admin_log(user, "site-image", "", "", "上传首页展示图：" + name)
            self._json({"ok": True, "slot": slot, "image": name,
                        "url": media_src(name), "display": display_state()})
            return
        if path == "/api/profile":
            user = self._current_user()
            if "nickname" in payload:
                name, err = validate_nickname(payload.get("nickname"))
                if err:
                    self._error(HTTPStatus.BAD_REQUEST, err)
                    return
                if STORE.nickname_taken(name, exclude=user):
                    self._error(HTTPStatus.CONFLICT, "昵称「%s」已被占用，请换一个" % name)
                    return
                STORE.set_nickname(user, name)
                _NAME_CACHE["at"] = 0
                self._json({"ok": True, "nickname": name,
                            "display_name": owner_display_name(user)})
                return
            try:
                raw = base64.b64decode(str(payload.get("image_b64") or ""),
                                       validate=True)
            except Exception:
                self._error(HTTPStatus.BAD_REQUEST, "图片内容解析失败，请重新选择")
                return
            if not raw:
                self._error(HTTPStatus.BAD_REQUEST, "请选择一张图片")
                return
            try:
                save_avatar(user, raw)
            except ValueError as exc:
                self._error(HTTPStatus.BAD_REQUEST, str(exc))
                return
            except Exception as exc:
                print("  [警告] 保存头像失败：%s" % exc)
                self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "头像保存失败，请稍后再试")
                return
            self._json({"ok": True, "avatar_url": avatar_url(user)})
            return
        if path == "/api/upload":
            name = safe_name(payload.get("name"))
            if not name or not name.lower().endswith(ALLOWED_EXT):
                self._error(HTTPStatus.BAD_REQUEST,
                            "仅支持 %s 文件" % " / ".join(ALLOWED_EXT))
                return
            try:
                data = base64.b64decode(payload.get("data_b64") or "")
            except Exception:
                self._error(HTTPStatus.BAD_REQUEST, "文件内容解析失败")
                return
            if not data:
                self._error(HTTPStatus.BAD_REQUEST, "文件内容为空")
                return
            if len(data) > MAX_BYTES:
                self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "文件超过 120MB")
                return
            try:
                parsed, parts = parse_library(data)
            except ValueError as exc:
                self._error(HTTPStatus.BAD_REQUEST, str(exc))
                return
            try:
                check_attachment_limits(parsed)
            except ValueError as exc:
                # 超限不落盘、不登记：客户端预检之外的服务端兜底
                self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, str(exc))
                return
            note = clean_note(payload.get("note"))
            library_name = clean_library_name(payload.get("library_name"))
            previews = payload.get("previews")
            # 整库入口（或直接上传 .ocdb）：原样保存字节，不重排、不合并
            mode = str(payload.get("mode") or "").strip().lower()
            whole = mode == "whole" or name.lower().endswith(".ocdb")
            try:
                if whole:
                    res = upsert_whole_library(
                        user, name, data, parsed, parts, note=note,
                        library_name=library_name, previews=previews)
                else:
                    res = upsert_library(user, name, data, note=note,
                                         library_name=library_name,
                                         previews=previews)
            except ValueError as exc:
                self._error(HTTPStatus.BAD_REQUEST, str(exc))
                return
            entry = res["entry"]
            self._json({"ok": True, "id": entry["id"], "name": entry["name"],
                        "count": entry.get("count") or 0,
                        "added": res["added"], "replaced": res["replaced"],
                        "created": res["created"],
                        "file_ext": library_ext(entry.get("file")),
                        "status": str(entry.get("status") or "approved")})
            return
        if path == "/api/library/rename":
            new_name = clean_library_name(payload.get("name"))
            if not new_name:
                self._error(HTTPStatus.BAD_REQUEST, "库名不能为空")
                return
            ent = STORE.library_for_owner(user) if STORE else None
            if ent is None:
                self._error(HTTPStatus.NOT_FOUND, "你还没有设备库，先上传一个再改名")
                return
            STORE.update_library(ent["id"], name=new_name)
            self._json({"ok": True, "id": ent["id"], "name": new_name})
            return
        if path == "/api/vote":
            lid = str(payload.get("id") or "")
            if self._find_lib(lid) is None:
                self._error(HTTPStatus.NOT_FOUND, "设备库不存在")
                return
            try:
                value = int(payload.get("value"))
            except (TypeError, ValueError):
                self._error(HTTPStatus.BAD_REQUEST, "投票值必须是 1、-1 或 0")
                return
            if value not in (1, -1, 0):
                self._error(HTTPStatus.BAD_REQUEST, "投票值必须是 1、-1 或 0")
                return
            try:
                res = STORE.set_vote(lid, user, value)
            except ValueError as exc:
                self._error(HTTPStatus.BAD_REQUEST, str(exc))
                return
            self._json({"ok": True, "like_count": res["like_count"],
                        "dislike_count": res["dislike_count"],
                        "my_vote": res["my_vote"]})
            return
        if path == "/api/delete":
            lid = str(payload.get("id") or "")
            if not lid:
                self._error(HTTPStatus.BAD_REQUEST, "缺少设备库 id")
                return
            try:
                ent = remove_library(lid, user)
            except ValueError as exc:
                self._error(HTTPStatus.FORBIDDEN, str(exc))
                return
            self._json({"ok": True, "name": ent.get("name") or ""})
            return
        self._error(HTTPStatus.NOT_FOUND, "未知地址")

    def log_message(self, fmt, *args):
        line = "[%s] %s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"),
                                 self._client_ip(), fmt % args)
        sys.stdout.write(line)
        sys.stdout.flush()
        write_access_log(line)


# ---------- 访问日志与备份 ----------
_LOG_LOCK = threading.Lock()
ACCESS_LOG_MAX = 20 * 1024 * 1024


def write_access_log(line):
    """访问日志写 logs/access.log；超过 20MB 轮转为 access.log.1。"""
    try:
        path = os.path.join(LOG_DIR, "access.log")
        with _LOG_LOCK:
            if os.path.isfile(path) and os.path.getsize(path) > ACCESS_LOG_MAX:
                os.replace(path, path + ".1")
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
    except OSError:
        pass


def create_backup(reason="manual"):
    """生成 backups/backup_时间.tar.gz：SQLite 在线快照 + uploads + config.json。"""
    if STORE is None:
        raise RuntimeError("存储尚未初始化")
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    snap = os.path.join(BACKUP_DIR, ".library-%s.db" % stamp)
    STORE.backup_to(snap)
    name = os.path.join(BACKUP_DIR, "backup_%s.tar.gz" % stamp)
    tmp = name + ".part"
    with tarfile.open(tmp, "w:gz") as tar:
        tar.add(snap, arcname="library.db")
        if os.path.isdir(UPLOAD_DIR):
            tar.add(UPLOAD_DIR, arcname="uploads")
        if os.path.isfile(CONFIG_PATH):
            tar.add(CONFIG_PATH, arcname="config.json")
        if os.path.isdir(PREVIEW_DIR):
            tar.add(PREVIEW_DIR, arcname="previews")
        if os.path.isdir(AVATAR_DIR):
            tar.add(AVATAR_DIR, arcname="avatars")
        info = tarfile.TarInfo("BACKUP_INFO.txt")
        text = ("OrangeCircuit 设备库备份\n时间：%s\n原因：%s\n"
                % (stamp, reason)).encode("utf-8")
        info.size = len(text)
        info.mtime = int(time.time())
        tar.addfile(info, io.BytesIO(text))
    os.replace(tmp, name)
    try:
        os.remove(snap)
    except OSError:
        pass
    return name


def prune_backups(keep_days=14):
    """删除超过 keep_days 天的备份文件。"""
    if keep_days <= 0 or not os.path.isdir(BACKUP_DIR):
        return 0
    cutoff = time.time() - keep_days * 86400
    removed = 0
    for fn in os.listdir(BACKUP_DIR):
        if not (fn.startswith("backup_") and fn.endswith(".tar.gz")):
            continue
        path = os.path.join(BACKUP_DIR, fn)
        try:
            if os.path.getmtime(path) < cutoff:
                os.remove(path)
                removed += 1
        except OSError:
            pass
    return removed


_BACKUP_THREAD = None


def start_backup_scheduler():
    """后台线程：每天到达配置的小时后备份一次，并清理过期备份。"""
    global _BACKUP_THREAD
    b = config().get("backup") or {}
    if not b.get("enabled", True):
        return None
    try:
        hour = int(b.get("hour") or 3)
    except (TypeError, ValueError):
        hour = 3
    try:
        keep_days = int(b.get("keep_days") or 14)
    except (TypeError, ValueError):
        keep_days = 14

    def loop():
        while True:
            today = time.strftime("%Y-%m-%d")
            if time.localtime().tm_hour >= hour and STORE.meta_get("last_backup_date") != today:
                try:
                    path = create_backup("auto")
                    prune_backups(keep_days)
                    STORE.meta_set("last_backup_date", today)
                    print("  已自动备份：%s" % path)
                except Exception as exc:      # 备份失败不能拖垮服务
                    print("  [警告] 自动备份失败：%s" % exc)
            time.sleep(60)

    t = threading.Thread(target=loop, name="oclibrary-backup", daemon=True)
    t.start()
    _BACKUP_THREAD = t
    return t


# ---------- 启动 ----------
def lan_ip():
    """本机局域网 IP：先探测默认出口，失败则回退到主机名解析。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(1.0)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        pass
    finally:
        s.close()
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if not ip.startswith("127."):
                return ip
    except Exception:
        pass
    return "127.0.0.1"


def cli(argv):
    """命令行：adduser / passwd / deluser / listusers / backup。"""
    if not argv:
        return None
    cmd = argv[0].lower()
    if cmd in ("adduser", "passwd"):
        if len(argv) < 3:
            print("用法：python server.py %s <账号> <密码>" % cmd)
            return 1
        name, pwd = argv[1].strip(), argv[2]
        if not USERNAME_RE.fullmatch(name):
            print("账号只能包含字母、数字、_ . -，长度 1~32")
            return 1
        if len(pwd) < 6:
            print("密码至少 6 位")
            return 1
        rec = user_record(name)
        role = rec.get("role") or ("admin" if not STORE.count_users() else "member")
        set_user(name, pwd, email=(rec.get("email") or ""), role=role)
        print(("已保存账号：%s" if cmd == "adduser" else "已修改密码：%s") % name)
        return 0
    if cmd == "deluser":
        if len(argv) < 2:
            print("用法：python server.py deluser <账号>")
            return 1
        if not user_record(argv[1]):
            print("账号不存在：%s" % argv[1])
            return 1
        if is_owner(argv[1]):
            print("主管理员不可被删除")
            return 1
        STORE.delete_user(argv[1])
        print("已删除账号：%s" % argv[1])
        return 0
    if cmd in ("listusers", "users"):
        users = load_users()
        if not users:
            print("还没有账号，运行 python server.py 会自动创建 admin。")
            return 0
        print("现有账号：")
        for name in sorted(users):
            rec = users[name]
            if not isinstance(rec, dict):
                continue
            email = rec.get("email") or "-"
            role = rec.get("role") or "member"
            last = rec.get("last_login") or "-"
            print("  - %-18s %-28s %-7s 最近登录：%s" % (name, email, role, last))
        return 0
    if cmd == "backup":
        try:
            path = create_backup("manual")
        except Exception as exc:
            print("备份失败：%s" % exc)
            return 1
        print("已生成备份：%s" % path)
        return 0
    if cmd in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    print("未知命令：%s（可用 adduser / passwd / deluser / listusers / backup）" % argv[0])
    return 1


def public_base_url():
    """对外访问基地址（config.json 的 site_base_url）；未配置返回空串。"""
    url = str(config().get("site_base_url") or "").strip()
    return url.rstrip("/") if is_http_url(url) else ""


class _HttpRedirectHandler(BaseHTTPRequestHandler):
    """明文端口只做跳转：浏览器输入域名（HTTP）时自动切到 HTTPS。"""

    server_version = "OrangeCircuit-Redirect"

    def _target(self):
        base = public_base_url()
        if not base:
            host = (self.headers.get("Host") or "").strip().split(":")[0]
            base = "https://" + (host or lan_ip()) + ("" if PORT == 443 else ":%d" % PORT)
        return base + (self.path or "/")

    def _redirect(self, code):
        self.send_response(code)
        self.send_header("Location", self._target())
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        self._redirect(HTTPStatus.MOVED_PERMANENTLY)

    def do_HEAD(self):
        self._redirect(HTTPStatus.MOVED_PERMANENTLY)

    def do_POST(self):
        self._redirect(308)          # 保持原方法与请求体语义

    do_PUT = do_DELETE = do_PATCH = do_POST

    def log_message(self, fmt, *args):
        pass


def start_http_redirect():
    """按 redirect_http_port 额外监听明文端口并跳到 HTTPS；失败仅告警。"""
    try:
        port = int(config().get("redirect_http_port") or 0)
    except (TypeError, ValueError):
        port = 0
    if port <= 0 or port == PORT:
        return None
    try:
        srv = ThreadingHTTPServer((HOST, port), _HttpRedirectHandler)
    except OSError as exc:
        print("[警告] 无法监听 %d 端口做 HTTPS 跳转：%s（需管理员权限或端口被占用）"
              % (port, exc))
        return None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def make_server():
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    h = config().get("https") or {}
    cert = os.environ.get("LIB_CERT") or _resolve(h.get("cert"), "server.crt")
    key = os.environ.get("LIB_KEY") or _resolve(h.get("key"), "server.key")
    # enabled 且证书存在才启用 HTTPS；证书缺失时退回 HTTP，局域网用法不受影响
    if bool(h.get("enabled", True)) and os.path.isfile(cert) and os.path.isfile(key):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
        return srv, "https"
    return srv, "http"


def main():
    load_config()
    init_store()
    if sys.argv[1:]:
        return cli(sys.argv[1:])
    ensure_admin()
    STORE.ensure_owner()
    sync_legacy()
    migrate_owner_duplicates()
    migrate_gallery_packs()
    if not STORE.ensure_owner_unique_index():
        print("  [警告] 仍有账号存在多份设备库，暂未建立「一人一库」唯一约束")
    start_backup_scheduler()
    try:
        srv, scheme = make_server()
    except OSError as exc:
        print("[错误] 无法监听 %s:%s —— %s" % (HOST, PORT, exc))
        print("      端口可能被占用，可设置环境变量 LIB_PORT 换端口后重试。")
        return 1
    except ssl.SSLError as exc:
        print("[错误] 证书加载失败 —— %s" % exc)
        print("      请检查 server.crt / server.key，或删除它们以使用 HTTP。")
        return 1
    redirect_srv = start_http_redirect() if scheme == "https" else None
    print("=" * 58)
    print("  设备库共享网页已启动（%s）" % scheme.upper())
    print("  本机访问： %s://127.0.0.1:%d" % (scheme, PORT))
    print("  同事访问： %s://%s:%d  （需在同一局域网）" % (scheme, lan_ip(), PORT))
    print("  对外地址： %s" % (public_base_url() or "（未配置 site_base_url）"))
    print("  自助注册： %s" % ("已开启（邮箱验证码）" if config().get("register_open", False)
                              else "已关闭（仅管理员建号）"))
    print("  发信邮箱： %s" % ("已配置：" + str((config().get("smtp") or {}).get("user"))
                              if smtp_ready() else "未配置 —— 打开 config.json 填写 smtp 段后才能注册"))
    terms_text()  # 启动时解析一次，日志里打印实际使用的协议文件
    print("  用户协议： %s（版本 %s）"
          % (TERMS_USED_PATH or "内置文本", TERMS_VERSION))
    print("  上传目录： %s" % UPLOAD_DIR)
    print("  数据库：   %s" % DB_PATH)
    print("  备份目录： %s（每天 %s 点后自动备份，保留 %s 天）"
          % (BACKUP_DIR, (config().get("backup") or {}).get("hour", 3),
             (config().get("backup") or {}).get("keep_days", 14)))
    print("  访问日志： %s" % os.path.join(LOG_DIR, "access.log"))
    print("  公网访问：把 %d 端口映射/转发到本机（或用 frp、云服务器反向代理），" % PORT)
    print("            并把证书放到本目录（或用 config.json 的 https 段指定）自动启用 HTTPS。")
    print("  账号管理：python server.py adduser 账号 密码 / passwd 账号 新密码 / deluser 账号")
    print("  立即备份：python server.py backup")
    print("  按 Ctrl+C 停止")
    print("=" * 58)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        if redirect_srv is not None:
            redirect_srv.shutdown()
            redirect_srv.server_close()
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
