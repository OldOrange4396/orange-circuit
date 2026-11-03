"""设备库共享网页：自助注册（邮箱验证码）+ 按用户共享设备库，可按单个零部件下载。

零依赖（仅 Python 标准库）。启动后在浏览器打开页面即可：
    python server.py            # Windows 也可用 start.bat
    ./start.sh                  # Linux / macOS 一键启动
默认监听 0.0.0.0:8765；局域网内同事用本机 IP 访问，放到公网后互联网也可访问。

配置文件 config.json（首次启动自动生成，路径、端口、HTTPS、邮箱、备份都在里面）：
    "host": "0.0.0.0", "port": 8765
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
import ssl
import sys
import tarfile
import threading
import time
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
LOGO_CANDIDATES = (os.path.join(ROOT, "logo.png"),
                   os.path.join(os.path.dirname(ROOT), "logo.png"))
CONFIG_PATH = os.path.join(ROOT, "config.json")
DATA_DIR = os.path.join(ROOT, "data")
DB_PATH = os.path.join(DATA_DIR, "library.db")
UPLOAD_DIR = os.path.join(ROOT, "uploads")
PREVIEW_DIR = os.path.join(ROOT, "previews")
AVATAR_DIR = os.path.join(ROOT, "avatars")
BACKUP_DIR = os.path.join(ROOT, "backups")
LOG_DIR = os.path.join(ROOT, "logs")
LEGACY_USERS_PATH = os.path.join(ROOT, "users.json")
LEGACY_LIBS_PATH = os.path.join(ROOT, "libraries.json")
MAX_BYTES = 120 * 1024 * 1024          # 单文件上限 120MB
ALLOWED_EXT = (".oclib", ".json")
LIBRARY_FORMAT = "orange-circuit-device-library"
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
    # 首页三个下载入口的地址；为空时对应按钮不渲染，全空显示「下载链接待补充」
    "site_gitee_url": "",
    "site_github_url": "",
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
    "host": "0.0.0.0",
    "port": 8765,
    "data_dir": "data",
    "db_path": "",
    "upload_dir": "uploads",
    "preview_dir": "previews",
    "avatar_dir": "avatars",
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
    "gitee_url": "",
    "github_url": "",
    "download_url": "",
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
  .badge.pending{background:#fff4e6;color:var(--warn)}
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
  @media (max-width:760px){
    .form,.edit-row .rowline,.edit-row .rowline.two{grid-template-columns:1fr}
    main{padding:12px} section{padding:12px}
    th:nth-child(3),td:nth-child(3),th:nth-child(5),td:nth-child(5){display:none}
  }
</style>
</head>
<body>
<header>
  <h1>__SITE__ · 管理后台</h1>
  <a href="/">首页</a>
  <a href="/library">设备库页面</a>
  <a href="/manual">使用说明</a>
  <a href="/logout">退出登录</a>
</header>
<main>
  <div class="msg" id="msg"></div>
  <section id="contentSec">
    <h2>网站内容（保存后首页立即生效）</h2>
    <div class="form">
      <label>站点名<input id="cSiteName" maxlength="40"></label>
      <label>英文名（默认 OrangeCircuit）<input id="cSiteNameEn" maxlength="40"></label>
      <label>副标题 / 口号<input id="cTagline" maxlength="120"></label>
      <label>Gitee 开源地址<input id="cGitee" maxlength="300" placeholder="https://gitee.com/…"></label>
      <label>GitHub 开源地址<input id="cGithub" maxlength="300" placeholder="https://github.com/…"></label>
      <label>安装包下载地址<input id="cDownload" maxlength="300" placeholder="https://…"></label>
      <label class="full">首屏简介<textarea id="cIntro" maxlength="600" rows="3"></textarea></label>
      <label>关于 / 制作人<input id="cAuthor" maxlength="40"></label>
      <label>页脚备案号<input id="cIcp" maxlength="80"></label>
    </div>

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

    <div class="edit-head"><h3>功能一览</h3>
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
  <section>
    <h2>待审核队列</h2>
    <p class="muted" style="margin:-6px 0 10px;font-size:12.5px;color:#5b6675">
      新上传的设备库默认待审核；通过后其他用户才可见，退回或删除会通知上传者。
      管理员自己上传的库也在本队列处理。
    </p>
    <div id="pending"><div class="empty">加载中…</div></div>
  </section>
  <section>
    <h2>全部设备库（含待审核 / 已下架）</h2>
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
  const STATUS = {approved:'已公开', hidden:'已下架', pending:'待审核'};
  const ACTIONS = {approve:'通过审核', hide:'退回 / 下架', delete:'删除',
                   content:'更新网站内容', 'content-reset':'恢复默认内容',
                   'role-grant':'任命管理员', 'role-revoke':'取消管理员',
                   'register-open':'开启自助注册', 'register-close':'关闭自助注册'};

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
      } else if (opts.pending){
        acts = '<button class="ok" data-act="approve" data-id="' + esc(e.id) +
                 '">通过公开</button> ' +
               '<button class="warn" data-act="hide" data-id="' + esc(e.id) +
                 '">退回</button> ' +
               '<button class="danger" data-act="delete" data-id="' +
                 esc(e.id) + '">删除</button>';
      } else {
        acts = (st !== 'approved' ? '<button class="ok" data-act="approve" data-id="' +
                 esc(e.id) + '">通过 / 公开</button> ' : '') +
               (st !== 'hidden' ? '<button class="warn" data-act="hide" data-id="' +
                 esc(e.id) + '">下架</button> ' : '') +
               '<button class="danger" data-act="delete" data-id="' +
                 esc(e.id) + '">删除</button>';
      }
      h += '<tr><td>' + esc(e.name) + (e.status_reason ?
            '<div class="muted">' + esc(e.status_reason) + '</div>' : '') + '</td>' +
           '<td>' + esc(e.owner || '—') + '</td><td>' + when(e.mtime) + '</td>' +
           '<td>' + (e.count || 0) + '</td>' +
           '<td><span class="badge ' + esc(st) + '"' + reason + '>' +
             esc(STATUS[st] || st) + '</span></td><td>' + acts + '</td></tr>';
    });
    return h + '</tbody></table>';
  }

  function renderLibs(items){
    document.getElementById('libs').innerHTML = libTable(items);
  }

  function renderPending(items){
    document.getElementById('pending').innerHTML =
      libTable(items, {pending: true, empty: '没有待审核的设备库。'});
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
                    features:'listFeatures', manual:'listManual'};
  const LIST_NAMES = {progress:'最新进展', timeline:'版本时间线',
                      issues:'已知问题', plan:'下版计划',
                      features:'功能一览', manual:'使用说明'};
  const SCALAR_IDS = {site_name:'cSiteName', site_name_en:'cSiteNameEn',
                      tagline:'cTagline', gitee_url:'cGitee', github_url:'cGithub',
                      download_url:'cDownload',
                      intro:'cIntro', author:'cAuthor', icp:'cIcp',
                      now_version:'cNowVersion', now_tag:'cNowTag',
                      now_date:'cNowDate', now_note:'cNowNote',
                      now_commits:'cNowCommits', now_fixed:'cNowFixed',
                      now_pending:'cNowPending', feature_title:'cFeatureTitle',
                      feature_intro:'cFeatureIntro'};
  let content = {};
  let contentDefaults = {};

  function blankRow(kind){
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
    if (kind === 'progress'){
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
    if (kind === 'timeline') h += area('points', (it.points || []).join('\\n'),
                                       '要点，每行一条', 3);
    if (kind === 'issues'){
      h += area('text', it.text, '问题描述');
      h += area('impact', it.impact, '影响说明（可留空）', 1);
    }
    if (kind === 'plan') h += area('text', it.text, '计划说明');
    if (kind === 'features') h += area('text', it.text, '功能说明');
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
    if (kind === 'timeline'){
      out.points = String(out.points || '').split('\\n')
        .map(function(s){ return s.trim(); }).filter(Boolean);
    }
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
        renderPending(all.filter(function(e){ return (e.status || 'approved') === 'pending'; }));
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
    if (act === 'hide' || act === 'delete'){
      const hint = act === 'hide' ? '退回原因（必填，1~200 字，会通知上传者）'
                                  : '删除原因（会通知上传者）';
      reason = prompt(hint, '') || '';
      if (act === 'hide' && !reason.trim()){ say('审核不通过必须填写备注'); return; }
      if (reason.length > 200){ say('备注最多 200 字'); return; }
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
  document.getElementById('pending').addEventListener('click', onLibAction);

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

  load();
  loadContent();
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
    global DATA_DIR, DB_PATH, UPLOAD_DIR, PREVIEW_DIR, AVATAR_DIR
    global BACKUP_DIR, LOG_DIR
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
    BACKUP_DIR = _resolve((cfg.get("backup") or {}).get("dir"), "backups")
    LOG_DIR = _resolve(cfg.get("log_dir"), "logs")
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

    for d in (DATA_DIR, UPLOAD_DIR, PREVIEW_DIR, AVATAR_DIR, LOG_DIR):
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


def save_config_value(key, value):
    """把单个配置项写回 config.json，并立即更新内存配置（无需重启）。"""
    with _CONFIG_LOCK:
        cfg = dict(_CONFIG)
    cfg[str(key)] = value
    tmp = CONFIG_PATH + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)
    except OSError as exc:
        raise ValueError("写入 config.json 失败：%s" % exc)
    with _CONFIG_LOCK:
        _CONFIG[str(key)] = value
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
    return bool(re.match(r"^(https?)://", url, re.I)) and bool(url)


def site_public_urls():
    """首页三个下载入口的有效地址；旧 config 值已由 load_site_content 一次性迁移。

    内容里显式保存为空就不再回退 config，避免新旧字段互相打架。
    """
    try:
        content = load_site_content()
    except Exception:
        content = {}
    out = {}
    for key in ("gitee_url", "github_url", "download_url"):
        url = str(content.get(key) or "").strip() if isinstance(content, dict) else ""
        out[key] = url if is_http_url(url) else ""
    return out


def site_download_url():
    """安装包地址（兼容旧调用）；非法或未配置返回空串。"""
    return site_public_urls()["download_url"]


def render_download_links():
    """渲染三个下载入口；缺哪个就不渲染哪个，全空显示占位文案。"""
    urls = site_public_urls()
    items = ((urls.get("gitee_url"), "Gitee 开源仓库", "btn-ghost"),
             (urls.get("github_url"), "GitHub 开源仓库", "btn-ghost"),
             (urls.get("download_url"), "下载安装包", "btn-primary"))
    parts = []
    for url, label, cls in items:
        if not is_http_url(url):
            continue
        parts.append('<a class="%s" href="%s" target="_blank" '
                     'rel="noopener noreferrer">%s</a>'
                     % (cls, _e(url), label))
    if not parts:
        return '<span class="dl-note">下载链接待补充</span>'
    return "\n".join(parts)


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
                       ("gitee_url", 300), ("github_url", 300),
                       ("download_url", 300), ("now_version", 24),
                       ("now_tag", 40), ("now_date", 40), ("now_note", 80),
                       ("now_commits", 12), ("now_fixed", 12),
                       ("now_pending", 12), ("feature_title", 80),
                       ("feature_intro", 300)):
        text = clean_text(src.get(key), limit)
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
                "text": clean_text(item.get("text"), 300)}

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
                "text": clean_text(item.get("text"), 400),
                "impact": clean_text(item.get("impact"), 200)}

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
                "text": clean_text(item.get("text"), 300)}

    def feature_item(item):
        title = clean_text(item.get("title"), 40)
        if not title:
            return None
        return {"title": title, "text": clean_text(item.get("text"), 160)}

    def manual_item(item):
        title = clean_text(item.get("title"), 80)
        if not title:
            return None
        return {"title": title, "body": str(item.get("body") or "")[:6000]}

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
                         ("github_url", "site_github_url"),
                         ("download_url", "site_download_url")):
        if saved and isinstance(data, dict) and key in data:
            continue
        legacy = config().get(cfg_key)
        if is_http_url(legacy):
            content[key] = str(legacy).strip()
    return content


def validate_content_urls(content):
    """保存前校验三个地址：只允许 http/https，空值允许。"""
    for key, label in (("gitee_url", "Gitee 开源地址"),
                       ("github_url", "GitHub 开源地址"),
                       ("download_url", "安装包下载地址")):
        url = str(content.get(key) or "").strip()
        if url and not is_http_url(url):
            raise ValueError("%s 必须是 http:// 或 https:// 开头的地址" % label)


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


def render_timeline_html(items):
    if not items:
        return '<li class="tl-item"><article class="tl-card"><h3>暂无版本记录</h3></article></li>'
    out = []
    for i, it in enumerate(items):
        badge = '<span class="tl-badge">最新</span>' if i == 0 else ""
        points = "".join("<li>%s</li>" % _e(p) for p in it.get("points") or [])
        points_html = '<ul class="tl-points">%s</ul>' % points if points else ""
        out.append(
            '<li class="tl-item%s"><article class="tl-card"><div class="tl-head">'
            '<span class="tl-ver">%s</span><time datetime="%s">%s</time>%s</div>'
            '<h3>%s</h3>%s</article></li>'
            % (" is-new" if i == 0 else "", _e(it.get("version")),
               _e(it.get("date")), _e(it.get("date")), badge,
               _e(it.get("title")), points_html))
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
        return '<li><b>暂无功能记录</b></li>'
    return "\n".join(
        '<li class="%s"><b>%s</b><span>%s</span></li>'
        % ("hot" if i == 0 else "", _e(it.get("title")), _e(it.get("text")))
        for i, it in enumerate(items))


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


def render_site_content():
    """首页所有可编辑占位符的替换值（全部经过 HTML 转义）。"""
    c = load_site_content()
    return {
        "HERO_TITLE": _e(c["site_name"] + "原理图开发记录"),
        "SITE_ONLINE_EN": _e(c["site_name_en"]),
        "TAGLINE": _e(c["tagline"]),
        "INTRO": _e(c["intro"]),
        "AUTHOR": _e(c["author"]),
        "ICP": _e(c["icp"]),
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
        label = str(labels.get(cat) or "").strip()
        if not label:
            label = BUILTIN_CATEGORY_NAMES.get(cat, "")
        parts.append({
            "index": i,
            "name": str(dev.get("name") or "").strip() or "未命名设备",
            "model": str(dev.get("part_number") or ""),
            "category": cat,
            "category_name": label or ("未分类" if not cat else cat),
            "connectors": len(conns),
            "pins": pins,
        })
    return parts


def parse_library(data):
    """解析 .oclib 内容，返回 (payload, parts)。parts 里 index 是 devices 下标。"""
    try:
        payload = json.loads(data.decode("utf-8"))
    except Exception:
        raise ValueError("文件不是有效的 JSON，请在软件中「设备库 → 导出设备库…」生成 .oclib 后上传")
    if not isinstance(payload, dict) or payload.get("format") != LIBRARY_FORMAT:
        raise ValueError("不是 OrangeCircuit 设备库文件（.oclib）")
    return payload, parts_from_payload(payload)


def attachment_limit_mb():
    """单个零部件附件的上限（MB）；配置非法时回退 5MB。"""
    try:
        value = float(config().get("max_attachment_mb") or 5)
    except (TypeError, ValueError):
        value = 5.0
    return value if value > 0 else 5.0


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
                    "零部件「%s」的附件 %.1fMB，超过 %gMB 上限，请压缩后再上传"
                    % (dev_name, size / 1048576.0, limit_mb))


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
    payload = json.loads(data.decode("utf-8"))
    if size <= _CACHE_MAX_BYTES:
        _PAYLOAD_CACHE[lid] = (mtime, payload)
    return payload


def build_part_payload(entry, index):
    """把某个零部件单独打包成一份最小的 .oclib（导入端可直接导入）。"""
    payload = read_payload(entry)
    devices = payload.get("devices") or []
    idx = int(index)
    if idx < 0 or idx >= len(devices):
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
                      "count": len(merged_parts), "parts": merged_parts}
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
        label = BUILTIN_CATEGORY_NAMES.get(cat, "")
    p["category_name"] = label or ("未分类" if not cat else cat)
    return p


def public_library(entry, user, votes=None):
    lid = entry.get("id")
    owner = entry.get("owner") or ""
    my_vote = int((votes or {}).get(lid) or 0)
    return {
        "id": lid,
        "owner": owner,
        "owner_avatar": avatar_url(owner),
        "name": entry.get("name") or "",
        "note": entry.get("note") or "",
        "size": int(entry.get("size") or 0),
        "mtime": int(entry.get("mtime") or 0),
        "count": int(entry.get("count") or len(entry.get("parts") or [])),
        "download_count": int(entry.get("download_count") or 0),
        "like_count": int(entry.get("like_count") or 0),
        "dislike_count": int(entry.get("dislike_count") or 0),
        "my_vote": my_vote,
        "mine": bool(user and entry.get("owner") == user),
        "status": str(entry.get("status") or "approved"),
        "status_reason": str(entry.get("status_reason") or ""),
        "status_at": int(entry.get("status_at") or 0),
        "status_by": str(entry.get("status_by") or ""),
        "parts": [normalize_part_label(p) for p in (entry.get("parts") or [])],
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
                        "site_name": site_name(),
                        "site_name_en": site_name_en()})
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
        if path == "/manual":
            content = load_site_content()
            items = content.get("manual") or []
            if items:
                body = "\n".join(
                    '<article class="chapter"><h2>%s</h2>%s</article>'
                    % (_e(it.get("title")), render_manual_body(it.get("body")))
                    for it in items)
            else:
                body = '<div class="empty">手册整理中…</div>'
            self._html(MANUAL_HTML, {"__MANUAL_BODY__": body,
                                     "__DOWNLOAD_LINKS__": render_download_links()})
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
        if path in ("/library", "/library/", "/library.html"):
            # 设备库页面仅管理员可见，公开页面不再暴露入口
            user = self._current_user()
            if not user:
                self._redirect("/admin")
                return
            if not is_admin(user):
                self._error(HTTPStatus.FORBIDDEN, "仅管理员可访问设备库管理页面")
                return
        if path in ("/", "/index.html", "/library", "/library/", "/library.html"):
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
            nav_html = '<a class="nav-dl" href="#download">下载</a>'
            hero_html = render_download_links()
            body = body.replace("{{USER}}".encode("utf-8"), user.encode("utf-8"))
            body = body.replace("{{SITE}}".encode("utf-8"),
                                _e(site_name()).encode("utf-8"))
            body = body.replace("{{SITE_EN}}".encode("utf-8"),
                                _e(site_name_en()).encode("utf-8"))
            body = body.replace("{{YEAR}}".encode("utf-8"),
                                str(time.localtime().tm_year).encode("ascii"))
            body = body.replace("{{PAGE}}".encode("utf-8"), page.encode("ascii"))
            # 公开页面不再有登录入口；库页仅管理员可见，导航登录位留空
            body = body.replace("{{LOGIN_NAV}}".encode("utf-8"), b"")
            body = body.replace("{{DOWNLOAD_NAV}}".encode("utf-8"), nav_html.encode("utf-8"))
            body = body.replace("{{DOWNLOAD_HERO}}".encode("utf-8"), hero_html.encode("utf-8"))
            if page == "home":
                # 首页文案与条目由管理员后台在线编辑；未编辑时回退默认内容
                for key, value in render_site_content().items():
                    body = body.replace(("{{%s}}" % key).encode("utf-8"),
                                        value.encode("utf-8"))
            self._send(HTTPStatus.OK, body, "text/html; charset=utf-8")
            return
        # 共享设备库浏览与整库/单件下载允许匿名访问（只能拿到 approved 库）
        anonymous_ok = (path.startswith("/library/") or path.startswith("/part/")
                        or path in ("/api/libraries", "/api/libraries/"))
        if not anonymous_ok and not self._require_login(path.startswith("/api/")):
            return
        if path == "/api/profile":
            rec = user_record(self._current_user())
            self._json({"ok": True, "user": self._current_user(),
                        "email": rec.get("email") or "",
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
        if path == "/api/libraries":
            user = self._current_user()
            qs = parse_qs(parts.query)
            sort = (qs.get("sort") or ["time"])[0]
            votes = STORE.votes_for(user) if STORE else {}
            libs = [public_library(e, user, votes) for e in load_libs(sort)]
            # 待审核/已下架库只对上传者本人和管理员可见；已删除仅上传者本人可见
            def _visible(e):
                st = e.get("status") or "approved"
                if st == "approved":
                    return True
                if st == "deleted":
                    return bool(e["mine"])
                return bool(e["mine"]) or is_admin(user)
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
                    return any(q in (p.get("name", "") + " " + p.get("model", "")).lower()
                               for p in e["parts"])
                libs = [e for e in libs if hit(e)]
            for e in libs:
                idxs = preview_indices(e["id"])
                for p in e["parts"]:
                    p["has_preview"] = p.get("index") in idxs
                e["cover"] = min(idxs) if idxs else None
            self._json({"ok": True, "user": user, "admin": is_admin(user),
                        "avatar_url": avatar_url(user),
                        "site_name": site_name(),
                        "site_name_en": site_name_en(),
                        "categories": BUILTIN_CATEGORY_NAMES,
                        "libraries": libs})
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
            self._download(body, ent.get("name") or "设备库.oclib",
                           lid=ent.get("id"))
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
        if length <= 0 or length > int(MAX_BYTES * 1.5) + 1024 * 1024:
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
            if action == "hide":
                if not reason:
                    self._error(HTTPStatus.BAD_REQUEST,
                                "审核不通过必须填写备注（1~200 字），请说明原因")
                    return
                STORE.update_library(lid, status="hidden", status_reason=reason,
                                     status_at=int(time.time()), status_by=user)
                STORE.add_notification(owner, "hidden", lid, name, reason, actor=user)
                STORE.add_admin_log(user, "hide", lid, name, reason)
                self._json({"ok": True, "status": "hidden", "reason": reason})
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
        if path == "/api/profile":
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
                parsed = json.loads(data.decode("utf-8"))
            except Exception:
                parsed = None
            if isinstance(parsed, dict):
                try:
                    check_attachment_limits(parsed)
                except ValueError as exc:
                    # 超限不落盘、不登记：客户端预检之外的服务端兜底
                    self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, str(exc))
                    return
            note = clean_note(payload.get("note"))
            library_name = clean_library_name(payload.get("library_name"))
            previews = payload.get("previews")
            try:
                res = upsert_library(user, name, data, note=note,
                                     library_name=library_name, previews=previews)
            except ValueError as exc:
                self._error(HTTPStatus.BAD_REQUEST, str(exc))
                return
            entry = res["entry"]
            self._json({"ok": True, "id": entry["id"], "name": entry["name"],
                        "count": entry.get("count") or 0,
                        "added": res["added"], "replaced": res["replaced"],
                        "created": res["created"],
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
    print("=" * 58)
    print("  设备库共享网页已启动（%s）" % scheme.upper())
    print("  本机访问： %s://127.0.0.1:%d" % (scheme, PORT))
    print("  同事访问： %s://%s:%d  （需在同一局域网）" % (scheme, lan_ip(), PORT))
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
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
