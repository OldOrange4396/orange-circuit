<#
.SYNOPSIS
    设备库共享服务 Windows 一键部署脚本（幂等，可重复运行）。

.DESCRIPTION
    适用：腾讯云 Windows Server 2016/2019/2022，已安装 Python 3.8+（含 3.8.6）。
    做这些事：
      1) 以绝对路径定位 python.exe，校验版本 >= 3.8，并验证 SYSTEM 账号能执行它；
      2) 把 server.py / store.py / index.html / library.html / browse.html 复制到 C:\oclibrary
         （不动 data/uploads/previews/avatars/backups/logs/certs）；
      3) 生成或沿用 config.json（端口 8765、监听 0.0.0.0、备份保留 7 天、HTTPS 默认关闭）；
      4) 用 Python 3.8 解释器编译并 import 检查 server.py / store.py；
      5) 创建/复用 admin 账号；
      6) 生成 run_server.cmd（控制台输出写入 logs\service.log）；
      7) 用「计划任务」以 SYSTEM 账号开机自启，失败每分钟自动重启；
      8) netsh 放通本机防火墙端口；
      9) 自检：服务进程、端口监听、HTTP 登录页、访问日志。

.PARAMETER AdminPassword
    admin 初始密码（>=6 位）。不传则交互提示；已存在 admin 时默认不重置。

.PARAMETER ResetAdminPassword
    即使 admin 已存在，也用 -AdminPassword 重置密码。

.PARAMETER PublicIp
    服务器公网 IP，仅用于最后打印访问地址（例如 118.89.24.62）。

.PARAMETER SkipFirewall
    跳过本机防火墙配置（仍会打印手动放通命令），适用于组策略统一管理防火墙的环境。

.PARAMETER DryRun
    本地演练：只做检测、复制文件、生成 config、编译检查；不建计划任务、不改防火墙、不启动服务。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\deploy_windows.ps1 -AdminPassword 'YourPass123' -PublicIp '118.89.24.62'

.EXAMPLE
    # 查看/停止/卸载（卸载在脚本末尾也会打印）
    Get-ScheduledTask -TaskName OrangeCircuitLibrary
    Stop-ScheduledTask  -TaskName OrangeCircuitLibrary
    Unregister-ScheduledTask -TaskName OrangeCircuitLibrary -Confirm:$false
#>
[CmdletBinding()]
param(
    [string]$InstallDir = "C:\oclibrary",
    [string]$TaskName = "OrangeCircuitLibrary",
    [string]$AdminUser = "admin",
    [string]$AdminPassword = "",
    [string]$PublicIp = "",
    [string]$SourceDir = "",
    [switch]$ResetAdminPassword,
    [switch]$SkipSelfTest,
    [switch]$SkipFirewall,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

function Step([int]$n, [string]$text) {
    Write-Host ""
    Write-Host ("[{0}/10] {1}" -f $n, $text) -ForegroundColor Cyan
}
function Info([string]$text) { Write-Host "         $text" }
function Ok([string]$text)   { Write-Host "         [OK] $text" -ForegroundColor Green }
function Warn([string]$text) { Write-Host "         [注意] $text" -ForegroundColor Yellow }
function Die([string]$text)  { Write-Host "         [错误] $text" -ForegroundColor Red; exit 1 }

Write-Host "==============================================================" -ForegroundColor Cyan
Write-Host "  设备库共享服务 · Windows 部署" -ForegroundColor Cyan
Write-Host "==============================================================" -ForegroundColor Cyan

# ---------------------------------------------------------------- 0. 环境
if (-not $DryRun) {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        Die "请以管理员身份运行：右键 PowerShell -> 以管理员身份运行（或 RDP 里已是 Administrator 时确认 UAC 已提权）。"
    }
}
function Test-SourceDir([string]$dir) {
    if (-not $dir -or -not (Test-Path $dir)) { return $false }
    foreach ($f in @("server.py", "store.py", "index.html", "library.html", "browse.html")) {
        if (-not (Test-Path (Join-Path $dir $f))) { return $false }
    }
    return $true
}

$candidates = @()
if ($SourceDir) {
    $candidates += $SourceDir
    $candidates += (Join-Path $SourceDir "设备库网页")
} else {
    # 脚本所在目录、其上级（整个「设备库网页」文件夹一起复制过来时）
    $scriptRoot = $PSScriptRoot
    if (-not $scriptRoot -and $PSCommandPath) { $scriptRoot = Split-Path -Parent $PSCommandPath }
    if (-not $scriptRoot) { $scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path }
    if ($scriptRoot) {
        $candidates += $scriptRoot
        $candidates += (Split-Path -Parent $scriptRoot)
    }
    # 当前目录及常见放置位置（桌面 / 下载）
    $cur = (Get-Location).Path
    $candidates += $cur
    $candidates += (Join-Path $cur "设备库网页")
    $candidates += (Split-Path -Parent $cur)
    $candidates += (Join-Path $env:USERPROFILE "Desktop")
    $candidates += (Join-Path $env:USERPROFILE "Desktop\设备库网页")
    $candidates += (Join-Path $env:USERPROFILE "Downloads")
    $candidates += (Join-Path $env:USERPROFILE "Downloads\设备库网页")
}

$resolved = $null
foreach ($c in $candidates) {
    if (Test-SourceDir $c) { $resolved = (Resolve-Path $c).Path; break }
}
if (-not $resolved) {
    Write-Host ""
    Warn "只复制了 deploy_windows.ps1，服务文件还没在服务器上。"
    Info "部署需要「设备库网页」里的 server.py、store.py、index.html、library.html、browse.html"
    Info "以及本脚本 deploy\deploy_windows.ps1（可选：logo.png、deploy\TERMS.md、images\ 目录）。"
    Info "做法（任选一种）："
    Info "  A) 把整个「设备库网页」文件夹复制到服务器（推荐），再在文件夹里运行本脚本；"
    Info "  B) 只把这 5 个文件传上来，再用 -SourceDir 指向它们所在目录。"
    Info "已查找过："
    foreach ($c in $candidates) { if ($c) { Info ("  - " + $c) } }
    Die ("找不到 server.py / store.py / index.html / library.html / browse.html。" +
         "请用 -SourceDir 指定「设备库网页」目录，例如：" +
         " -SourceDir 'C:\Users\Administrator\Desktop\设备库网页'")
}
$SourceDir = $resolved
Info "源目录：$SourceDir"
Info "安装目录：$InstallDir"
if ($DryRun) { Warn "DryRun 演练模式：不会创建计划任务、改防火墙或启动服务。" }

# ---------------------------------------------------------------- 1. 检测 Python
Step 1 "检测 Python（不安装，只校验）"
$pyCmd = Get-Command python -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $pyCmd) {
    $pyCmd = Get-Command python -ErrorAction SilentlyContinue | Select-Object -First 1
}
if (-not $pyCmd) {
    Die ("未找到 python。请先在服务器安装 Python 3.8+（推荐 3.8.6 同款），安装时勾选 'Add Python to PATH'，然后重跑本脚本。" +
         " 下载：https://www.python.org/downloads/windows/")
}
$python = [System.IO.Path]::GetFullPath($pyCmd.Source)
if (-not (Test-Path $python)) {
    Die "Get-Command 返回的路径不存在：$python（可能是 Windows 商店占位符，请用真实安装的 python.exe）"
}
Info "解析到解释器绝对路径：$python"

$verRaw = ""
try {
    $verRaw = ((& $python --version 2>&1) | Out-String).Trim()
} catch {
    Die "执行 python --version 失败：$($_.Exception.Message)"
}
Info "版本输出：$verRaw"
if ($verRaw -notmatch "Python (\d+)\.(\d+)\.(\d+)") {
    Die "无法识别 Python 版本（输出：$verRaw）。若这是 Windows 商店占位符，请安装官方 Python 后重试。"
}
$vMajor = [int]$Matches[1]; $vMinor = [int]$Matches[2]; $vPatch = [int]$Matches[3]
if ($vMajor -lt 3 -or ($vMajor -eq 3 -and $vMinor -lt 8)) {
    Die ("版本过低：{0}.{1}.{2}，需要 3.8 及以上。" -f $vMajor, $vMinor, $vPatch)
}
Ok ("Python {0}.{1}.{2} 满足要求" -f $vMajor, $vMinor, $vPatch)
if ($vMinor -eq 8) { Info "Python 3.8 已停止官方维护，但本服务端仅用标准库，可正常运行。" }

$probe = ((& $python -c "import sys,sqlite3,ssl,tarfile;print('OK',sys.version.split()[0],sqlite3.sqlite_version)" 2>&1) | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $probe -notmatch "OK") {
    Die "Python 标准库自检失败：$probe"
}
Ok "标准库可用：$probe"

# ---------------------------------------------------------------- 2. 创建目录（保留数据）
Step 2 "准备安装目录（保留已有数据目录）"
foreach ($d in @($InstallDir, (Join-Path $InstallDir "data"), (Join-Path $InstallDir "uploads"),
                 (Join-Path $InstallDir "backups"), (Join-Path $InstallDir "logs"),
                 (Join-Path $InstallDir "certs"), (Join-Path $InstallDir "deploy"))) {
    if (-not (Test-Path $d)) {
        New-Item -ItemType Directory -Path $d -Force | Out-Null
        Info "新建目录：$d"
    } else {
        Info "已存在（保留）：$d"
    }
}
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
foreach ($f in @("server.py", "store.py", "index.html", "library.html", "browse.html")) {
    $src = Join-Path $SourceDir $f
    $dst = Join-Path $InstallDir $f
    if (Test-Path $dst) {
        $bak = "{0}.bak_{1}" -f $dst, $stamp
        Copy-Item $dst $bak -Force
        Info ("已备份旧文件：{0} -> {1}" -f $f, (Split-Path -Leaf $bak))
    }
    Copy-Item $src $dst -Force
    Ok "已复制 $f"
}
# 用户协议正文（可选：只传了 server.py 时服务端会用内置文本）
$termsSrc = Join-Path (Join-Path $SourceDir "deploy") "TERMS.md"
if (Test-Path $termsSrc) {
    $termsDstDir = Join-Path $InstallDir "deploy"
    if (-not (Test-Path $termsDstDir)) { New-Item -ItemType Directory -Path $termsDstDir -Force | Out-Null }
    Copy-Item $termsSrc (Join-Path $termsDstDir "TERMS.md") -Force
    Ok "已复制 deploy\TERMS.md"
} else {
    Info "源目录没有 deploy\TERMS.md，/terms 将使用服务端内置协议文本"
}
# 站点 LOGO（可选：缺失时页面 logo 会 404）
$logoSrc = Join-Path $SourceDir "logo.png"
if (Test-Path $logoSrc) {
    Copy-Item $logoSrc (Join-Path $InstallDir "logo.png") -Force
    Ok "已复制 logo.png"
} else {
    Info "源目录没有 logo.png，页面 LOGO 会 404（可从软件根目录手工复制）"
}
# 首页功能展示图（可选：缺失时 6 个展示位显示「截图待补充」）
$imagesSrc = Join-Path $SourceDir "images"
if (Test-Path $imagesSrc) {
    $imagesDst = Join-Path $InstallDir "images"
    if (-not (Test-Path $imagesDst)) { New-Item -ItemType Directory -Path $imagesDst -Force | Out-Null }
    Copy-Item (Join-Path $imagesSrc "*") $imagesDst -Force -ErrorAction SilentlyContinue
    Ok "已复制 images 目录"
} else {
    Info "源目录没有 images 目录，功能展示位会显示「截图待补充」"
}

# ---------------------------------------------------------------- 3. SYSTEM 可执行性
Step 3 "校验 SYSTEM 账号能执行该 Python"
if ($DryRun) {
    Warn "DryRun：跳过 SYSTEM 探针计划任务（仅在目标服务器上验证）。"
} else {
    $probeCmd = Join-Path (Join-Path $InstallDir "logs") "_probe_python.cmd"
    $probeOut = Join-Path (Join-Path $InstallDir "logs") "_probe_python.txt"
    $probeTask = "$TaskName-PythonProbe"
    Remove-Item $probeOut -Force -ErrorAction SilentlyContinue
    $probeLines = @('@echo off', ('"{0}" --version > "{1}" 2>&1' -f $python, $probeOut))
    Set-Content -Path $probeCmd -Value $probeLines -Encoding ASCII
    $probeResult = ""
    try {
        Unregister-ScheduledTask -TaskName $probeTask -Confirm:$false -ErrorAction SilentlyContinue
        $pAction = New-ScheduledTaskAction -Execute "cmd.exe" -Argument ('/c "{0}"' -f $probeCmd) -WorkingDirectory $InstallDir
        $pTrigger = New-ScheduledTaskTrigger -Once -At ((Get-Date).AddMinutes(10))
        $pPrincipal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
        Register-ScheduledTask -TaskName $probeTask -Action $pAction -Trigger $pTrigger `
            -Principal $pPrincipal -Force | Out-Null
        Start-ScheduledTask -TaskName $probeTask
        for ($i = 0; $i -lt 20; $i++) {
            Start-Sleep -Milliseconds 500
            if (Test-Path $probeOut) {
                $txt = Get-Content $probeOut -Raw -ErrorAction SilentlyContinue
                if ($txt -and $txt.Trim().Length -gt 0) { $probeResult = $txt.Trim(); break }
            }
        }
    } finally {
        Unregister-ScheduledTask -TaskName $probeTask -Confirm:$false -ErrorAction SilentlyContinue
        Remove-Item $probeCmd -Force -ErrorAction SilentlyContinue
        Remove-Item $probeOut -Force -ErrorAction SilentlyContinue
    }
    if ($probeResult -notmatch "Python 3\.") {
        Die ("SYSTEM 账号无法执行该 Python（探针输出：'{0}'）。解决：用官方安装包重新安装，选 'Install for all users'（装到 C:\Program Files\Python38），再重跑本脚本。" -f $probeResult)
    }
    Ok "SYSTEM 可执行该 Python（探针输出：$probeResult）"
}

# ---------------------------------------------------------------- 4. config.json
Step 4 "生成/检查 config.json"
$cfgPath = Join-Path $InstallDir "config.json"
$cfg = $null
if (Test-Path $cfgPath) {
    try {
        $cfg = (Get-Content $cfgPath -Raw -Encoding UTF8) | ConvertFrom-Json
    } catch {
        Die "已有 config.json 不是合法 JSON（常见原因：UTF-8 BOM 或少了逗号）。请修正或删除后重跑。"
    }
    Ok "沿用已有 config.json（不覆盖你的 SMTP / HTTPS 设置）"
} else {
    $defaults = [ordered]@{
        site_name       = "设备库共享中心"
        register_open   = $false
        host            = "0.0.0.0"
        port            = 8765
        data_dir        = "data"
        db_path         = ""
        upload_dir      = "uploads"
        log_dir         = "logs"
        max_upload_mb   = 120
        session_minutes = 720
        https           = [ordered]@{ enabled = $false; cert = "certs/server.crt"; key = "certs/server.key" }
        smtp            = [ordered]@{ host = ""; port = 465; ssl = $true; user = ""; password = ""; sender = ""; sender_name = "设备库共享中心" }
        backup          = [ordered]@{ enabled = $true; dir = "backups"; keep_days = 7; hour = 3 }
        debug_show_code = $false
    }
    # 必须写成 UTF-8 无 BOM，否则 Python 的 json.load 会失败
    $json = $defaults | ConvertTo-Json -Depth 8
    [System.IO.File]::WriteAllText($cfgPath, $json, (New-Object System.Text.UTF8Encoding($false)))
    Ok "已生成 config.json（HTTPS 关闭 / 备份保留 7 天）"
}
# 统一从文件读回，保证后面读到的都是 PSCustomObject
$cfg = (Get-Content $cfgPath -Raw -Encoding UTF8) | ConvertFrom-Json
$effectivePort = 8765
if ($cfg.PSObject.Properties.Name -contains "port" -and $cfg.port) { $effectivePort = [int]$cfg.port }
$httpsOn = $false
if ($cfg.PSObject.Properties.Name -contains "https" -and $cfg.https) {
    if ($cfg.https.PSObject.Properties.Name -contains "enabled") { $httpsOn = [bool]$cfg.https.enabled }
}
Info ("监听端口：{0}；HTTPS：{1}" -f $effectivePort, $(if ($httpsOn) { "开启（证书缺失时会自动退回 HTTP）" } else { "关闭" }))
if (-not ($cfg.PSObject.Properties.Name -contains "backup")) { Warn "config.json 缺少 backup 段，自动备份不会生效。" }
elseif ($cfg.backup.PSObject.Properties.Name -contains "keep_days") { Info ("备份保留天数：{0}" -f $cfg.backup.keep_days) }

# ---------------------------------------------------------------- 5. 3.8 编译/导入检查
Step 5 "用当前 Python 编译并导入检查服务端代码"
Push-Location $InstallDir
try {
    $compileOut = ((& $python -m py_compile "server.py" "store.py" 2>&1) | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) { Die "py_compile 失败（Python $vMajor.$vMinor）：$compileOut" }
    Ok "server.py / store.py 语法编译通过"
    $importOut = ((& $python -c "import store, server; print('IMPORT_OK')" 2>&1) | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or $importOut -notmatch "IMPORT_OK") {
        Die "import 检查失败：$importOut"
    }
    Ok "store / server 模块可正常导入（无 3.9+ 语法依赖）"
} finally {
    Pop-Location
}

# ---------------------------------------------------------------- 6. admin 账号
Step 6 "创建管理员账号"
$serverPy = Join-Path $InstallDir "server.py"
$listOut = ((& $python $serverPy listusers 2>&1) | Out-String)
$adminExists = $listOut -match ("\s-\s+" + [regex]::Escape($AdminUser) + "\s")
if ($DryRun) {
    Warn "DryRun：跳过创建 admin（目标服务器上会执行 python server.py adduser $AdminUser <密码>）。"
} elseif ($adminExists -and -not $ResetAdminPassword) {
    Warn "账号 $AdminUser 已存在，跳过创建。如需重置：$python $serverPy passwd $AdminUser 新密码（或加 -ResetAdminPassword 重跑）"
} else {
    if (-not $AdminPassword) { $AdminPassword = Read-Host "请输入 $AdminUser 的密码（至少 6 位，不会写入日志）" }
    if ($AdminPassword.Length -lt 6) { Die "密码至少 6 位。" }
    $addOut = ((& $python $serverPy adduser $AdminUser $AdminPassword 2>&1) | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) { Die "创建账号失败：$addOut" }
    Ok "已创建/重置管理员账号：$AdminUser"
}

# ---------------------------------------------------------------- 7. 启动包装
Step 7 "生成 run_server.cmd（控制台输出写入 logs\service.log）"
$runCmdPath = Join-Path $InstallDir "run_server.cmd"
$logPath = Join-Path $InstallDir "logs\service.log"
$runLines = @(
    '@echo off',
    'chcp 65001 >nul',
    ('cd /d "{0}"' -f $InstallDir),
    ('"{0}" "{1}" > "{2}" 2>&1' -f $python, $serverPy, $logPath)
)
Set-Content -Path $runCmdPath -Value $runLines -Encoding ASCII
Ok "已写入：$runCmdPath"

# ---------------------------------------------------------------- 8. 防火墙
Step 8 "放通 Windows 防火墙 TCP $effectivePort"
$firewallOk = $true
$fwManual = ('netsh advfirewall firewall add rule name="OrangeCircuit Library {0}" dir=in action=allow protocol=TCP localport={0} profile=any' -f $effectivePort)
if ($DryRun) {
    Warn "DryRun：跳过 netsh（目标上会执行 netsh advfirewall firewall add rule ... localport=$effectivePort）。"
} elseif ($SkipFirewall) {
    $firewallOk = $false
    Warn "已跳过防火墙（-SkipFirewall）。外部访问前请手动执行："
    Info $fwManual
} else {
    $ruleName = "OrangeCircuit Library $effectivePort"
    $null = & netsh advfirewall firewall delete rule name="$ruleName" 2>&1
    $addOut = ((& netsh advfirewall firewall add rule name="$ruleName" dir=in action=allow protocol=TCP localport=$effectivePort profile=any 2>&1) | Out-String).Trim()
    $addCode = $LASTEXITCODE
    if ($addCode -ne 0) {
        Warn ("netsh 失败（退出码 {0}）：{1}" -f $addCode, $addOut)
        Info "改用 PowerShell 防火墙命令重试（New-NetFirewallRule）…"
        try {
            Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue |
                Remove-NetFirewallRule -ErrorAction SilentlyContinue
            New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Protocol TCP `
                -LocalPort $effectivePort -Action Allow -Profile Any -ErrorAction Stop | Out-Null
            Ok "已用 New-NetFirewallRule 创建规则"
        } catch {
            $svcState = "查询失败"
            try { $svcState = (Get-Service MpsSvc -ErrorAction Stop).Status.ToString() } catch { }
            $firewallOk = $false
            Warn ("放通端口 {0} 失败。netsh：{1}；PowerShell：{2}；防火墙服务 MpsSvc 状态：{3}" -f $effectivePort, $addOut, $_.Exception.Message, $svcState)
            Warn "先继续部署；请稍后手动放通（管理员 PowerShell）："
            Info $fwManual
            Info "若手动也报错，检查服务 MpsSvc 是否运行 / 是否有组策略接管防火墙。"
        }
    }
    if ($firewallOk) {
        $fw = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
        if (-not $fw) {
            $firewallOk = $false
            Warn "防火墙规则创建后未查到：$ruleName，请手动执行：$fwManual"
        } else {
            Ok "本机防火墙已放通 TCP $effectivePort（规则名：$ruleName）"
        }
    }
    Info "别忘了腾讯云控制台 -> 轻量/CVM 防火墙 也要放通 $effectivePort 与 3389。"
}

# ---------------------------------------------------------------- 9. 计划任务
Step 9 "注册计划任务（SYSTEM / 开机自启 / 失败每分钟重启）"
if ($DryRun) {
    Warn "DryRun：跳过计划任务注册。目标上会执行 Register-ScheduledTask -TaskName $TaskName ..."
} else {
    # 先停旧任务并释放端口，避免升级时端口占用
    $old = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($old -and $old.State -eq "Running") {
        Stop-ScheduledTask -TaskName $TaskName
        Start-Sleep -Seconds 2
        Info "已停止旧任务实例"
    }
    $listeners = Get-NetTCPConnection -LocalPort $effectivePort -State Listen -ErrorAction SilentlyContinue
    foreach ($l in @($listeners)) {
        if ($null -eq $l) { continue }
        $proc = Get-Process -Id $l.OwningProcess -ErrorAction SilentlyContinue
        if ($proc -and $proc.Path -and ($proc.Path -ne $python)) {
            Die ("端口 {0} 被其它程序占用：{1}（PID {2}）。请先释放该端口或改 config.json 的 port。" -f $effectivePort, $proc.Path, $proc.Id)
        }
        Stop-Process -Id $l.OwningProcess -Force -ErrorAction SilentlyContinue
        Info ("已结束占用端口的旧进程 PID {0}" -f $l.OwningProcess)
    }

    $action = New-ScheduledTaskAction -Execute "cmd.exe" `
        -Argument ('/c "{0}"' -f $runCmdPath) -WorkingDirectory $InstallDir
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $taskPrincipal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
        -Principal $taskPrincipal -Settings $settings -Force | Out-Null
    if (-not (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue)) {
        Die "计划任务注册失败：$TaskName"
    }
    Ok "计划任务已注册：$TaskName（SYSTEM，开机启动，失败重启）"
    Start-ScheduledTask -TaskName $TaskName
    Ok "已启动任务"
}

# ---------------------------------------------------------------- 10. 自检
Step 10 "自检"
if ($DryRun -or $SkipSelfTest) {
    Warn "已跳过自检（DryRun 或 -SkipSelfTest）。"
} else {
    $running = $false
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Seconds 1
        $state = (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue).State
        $listen = Get-NetTCPConnection -LocalPort $effectivePort -State Listen -ErrorAction SilentlyContinue
        if ($state -eq "Running" -and $listen) { $running = $true; break }
    }
    if (-not $running) {
        $tail = ""
        if (Test-Path $logPath) { $tail = (Get-Content $logPath -Tail 20 -Encoding UTF8 | Out-String) }
        $stateNow = (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue).State
        Die ("服务未在 30 秒内就绪。计划任务状态：{0}。service.log 末尾：`n{1}" -f $stateNow, $tail)
    }
    Ok "计划任务运行中，端口 $effectivePort 正在监听"

    $url = "http://127.0.0.1:$effectivePort/login"
    $pageOk = $false
    $lastErr = ""
    for ($i = 0; $i -lt 20; $i++) {
        try {
            $resp = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 5
            if ($resp.StatusCode -eq 200 -and $resp.Content -match "登录") { $pageOk = $true; break }
            $lastErr = "HTTP $($resp.StatusCode)"
        } catch {
            $lastErr = $_.Exception.Message
            Start-Sleep -Seconds 1
        }
    }
    if (-not $pageOk) { Die "本机访问 $url 失败：$lastErr" }
    Ok "本机 HTTP 登录页返回 200：$url"

    # 协议页必须公开：未登录直接 200；若被跳到 /login，正文里不会有「用户协议」
    try {
        $termsResp = Invoke-WebRequest -Uri ("http://127.0.0.1:{0}/terms" -f $effectivePort) `
            -UseBasicParsing -TimeoutSec 5 -ErrorAction Stop
        $termsText = [string]$termsResp.Content
        if ($termsText -notmatch "用户协议" -or $termsText -notmatch "同意") {
            Die "未登录访问 /terms 未拿到协议正文（可能被跳转到登录页）。请确认已部署新版 server.py 并重启服务。"
        }
        Ok "未登录访问 /terms 返回 200 且正文可读"
        $apiTermsResp = Invoke-WebRequest -Uri ("http://127.0.0.1:{0}/api/terms" -f $effectivePort) `
            -UseBasicParsing -TimeoutSec 5 -ErrorAction Stop
        if ([string]$apiTermsResp.Content -notmatch "version") {
            Die "未登录访问 /api/terms 返回异常，客户端注册时拿不到协议版本。"
        }
        Ok "未登录访问 /api/terms 返回 200"
    } catch {
        Die ("协议页自检失败：{0}（需新版 server.py，改完要重启服务）" -f $_.Exception.Message)
    }

    $accessLog = Join-Path $InstallDir "logs\access.log"
    $logOk = (Test-Path $accessLog) -and ((Get-Item $accessLog).Length -gt 0)
    if (-not $logOk) { Warn "access.log 还没有内容（首次请求后应生成）。" } else { Ok "访问日志已写入：$accessLog" }
    if ((Test-Path $logPath) -and ((Get-Item $logPath).Length -gt 0)) {
        Ok "启动日志已写入：$logPath"
    }
}

# ---------------------------------------------------------------- 汇总
Write-Host ""
Write-Host "==============================================================" -ForegroundColor Green
Write-Host "  部署完成" -ForegroundColor Green
Write-Host "==============================================================" -ForegroundColor Green
Write-Host ("  安装目录   : {0}" -f $InstallDir)
Write-Host ("  配置文件   : {0}" -f $cfgPath)
Write-Host ("  数据库     : {0}" -f (Join-Path $InstallDir "data\library.db"))
Write-Host ("  上传目录   : {0}" -f (Join-Path $InstallDir "uploads"))
Write-Host ("  备份目录   : {0}" -f (Join-Path $InstallDir "backups"))
Write-Host ("  运行日志   : {0}" -f $logPath)
Write-Host ("  访问日志   : {0}" -f (Join-Path $InstallDir "logs\access.log"))
Write-Host ("  本机地址   : http://127.0.0.1:{0}" -f $effectivePort)
if ($PublicIp) { Write-Host ("  公网地址   : http://{0}:{1}" -f $PublicIp, $effectivePort) -ForegroundColor Yellow }
if (-not $firewallOk) {
    Write-Host "  [注意] 本机防火墙未确认放通，外部访问前请手动执行：" -ForegroundColor Yellow
    Write-Host ("         " + $fwManual) -ForegroundColor Yellow
    Write-Host "         并确认腾讯云控制台防火墙已放通 8765。" -ForegroundColor Yellow
}
Write-Host ""
Write-Host "  常用命令："
Write-Host ("    查看状态 : Get-ScheduledTask -TaskName {0} | Format-List State,TaskPath" -f $TaskName)
Write-Host ("    启动     : Start-ScheduledTask -TaskName {0}" -f $TaskName)
Write-Host ("    停止     : Stop-ScheduledTask  -TaskName {0}" -f $TaskName)
Write-Host ("    看日志   : Get-Content '{0}' -Tail 50 -Wait" -f $logPath)
Write-Host ("    手动备份 : & '{0}' '{1}' backup" -f $python, $serverPy)
Write-Host ("    卸载     : Stop-ScheduledTask -TaskName {0}; Unregister-ScheduledTask -TaskName {0} -Confirm:`$false" -f $TaskName)
Write-Host ("               netsh advfirewall firewall delete rule name=`"OrangeCircuit Library {0}`"" -f $effectivePort)
Write-Host ""

