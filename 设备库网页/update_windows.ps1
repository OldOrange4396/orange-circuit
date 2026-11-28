<#
.SYNOPSIS
    设备库共享服务 · 手工部署环境的更新脚本（不依赖 deploy 目录）。

.DESCRIPTION
    适用于先前手工复制文件到 C:\oclibrary 的服务器，只需放在「设备库网页」目录里运行。
    做这些事：
      1) 检查源文件与安装目录；
      2) 备份安装目录现有的 server.py / store.py / index.html / library.html / browse.html
         为 <文件名>.bak_时间戳（不存在则跳过）；
      3) 用脚本同目录的文件覆盖到安装目录；
      4) 若找到 TERMS.md（同目录或同目录\deploy），复制到安装目录根目录；
      5) 重启计划任务（默认 OrangeCircuitLibrary）；
      6) 用未登录请求验证 /terms 返回协议正文、/api/terms 返回 200，失败红字报错。
    config.json、data、uploads、previews、avatars、logs、backups 都不会被改动。

.PARAMETER InstallDir
    服务安装目录，默认 C:\oclibrary。

.PARAMETER TaskName
    Windows 计划任务名，默认 OrangeCircuitLibrary。

.PARAMETER SourceDir
    新文件所在目录，默认脚本自身所在目录（「设备库网页」）。

.PARAMETER Port
    自检端口；不传时读取安装目录 config.json 的 port，读不到则用 8765。

.PARAMETER SkipRestart
    只复制文件，不重启计划任务（通常用于先传文件、稍后手动重启）。

.PARAMETER SkipSelfTest
    跳过未登录请求自检。

.PARAMETER DryRun
    演练：只检查路径并打印将要执行的动作，不备份、不复制、不重启、不自检。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\update_windows.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\update_windows.ps1 -DryRun

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\update_windows.ps1 -InstallDir 'D:\oclibrary' -TaskName 'MyLibraryTask'
#>
[CmdletBinding()]
param(
    [string]$InstallDir = "C:\oclibrary",
    [string]$TaskName = "OrangeCircuitLibrary",
    [string]$SourceDir = "",
    [int]$Port = 0,
    [switch]$SkipRestart,
    [switch]$SkipSelfTest,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$UpdateFiles = @("server.py", "store.py", "index.html", "library.html", "browse.html")

function Info([string]$text) { Write-Host "         $text" }
function Ok([string]$text)   { Write-Host "         [OK] $text" -ForegroundColor Green }
function Warn([string]$text) { Write-Host "         [注意] $text" -ForegroundColor Yellow }
function Fail([string]$text) {
    Write-Host ""
    Write-Host ("         [失败] " + $text) -ForegroundColor Red
    exit 1
}
function Step([string]$text) {
    Write-Host ""
    Write-Host ("--- " + $text) -ForegroundColor Cyan
}

Write-Host "==============================================================" -ForegroundColor Cyan
Write-Host "  设备库共享服务 · 手工部署更新" -ForegroundColor Cyan
Write-Host "==============================================================" -ForegroundColor Cyan

# ---------------------------------------------------------------- 0. 定位源目录
Step "0. 检查源目录与安装目录"
if (-not $SourceDir) {
    $SourceDir = $PSScriptRoot
    if (-not $SourceDir -and $PSCommandPath) { $SourceDir = Split-Path -Parent $PSCommandPath }
    if (-not $SourceDir) { $SourceDir = (Get-Location).Path }
}
if (-not (Test-Path $SourceDir)) { Fail ("源目录不存在：" + $SourceDir) }
$SourceDir = (Resolve-Path $SourceDir).Path
Info ("源目录：  " + $SourceDir)
Info ("安装目录：" + $InstallDir)

foreach ($f in $UpdateFiles) {
    $src = Join-Path $SourceDir $f
    if (-not (Test-Path $src)) { Fail ("源目录缺少 $f，请确认脚本放在「设备库网页」目录，或用 -SourceDir 指定。") }
}
if (-not (Test-Path $InstallDir)) {
    Fail ("安装目录不存在：" + $InstallDir + "。这是更新脚本；首次安装请仍用原部署方式。")
}
Ok ("源文件齐全：" + ($UpdateFiles -join " / "))

if (-not $DryRun) {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        Fail "请以管理员身份运行（复制到 C:\oclibrary、重启计划任务都需要管理员权限）。"
    }
}

# TERMS.md 来源：脚本目录优先，其次脚本目录\deploy
$termsSrc = $null
foreach ($c in @((Join-Path $SourceDir "TERMS.md"), (Join-Path $SourceDir "deploy\TERMS.md"))) {
    if (Test-Path $c) { $termsSrc = $c; break }
}
if ($termsSrc) { Info ("协议正文：" + $termsSrc) }
else { Warn "未找到 TERMS.md，服务端会使用安装目录已有文件或内置文本。" }
if (-not (Test-Path (Join-Path $InstallDir "logo.png"))) {
    Warn "安装目录缺少 logo.png（更新脚本不覆盖静态图），页面 LOGO 可能 404。"
}

# ---------------------------------------------------------------- 1. 端口
if ($Port -le 0) {
    $cfgPath = Join-Path $InstallDir "config.json"
    $Port = 8765
    if (Test-Path $cfgPath) {
        try {
            $cfg = (Get-Content $cfgPath -Raw -Encoding UTF8) | ConvertFrom-Json
            if ($cfg.PSObject.Properties.Name -contains "port" -and $cfg.port) {
                $Port = [int]$cfg.port
            }
        } catch {
            Warn ("config.json 解析失败，自检端口回退 8765：" + $_.Exception.Message)
        }
    }
}
Info ("自检端口：" + $Port)

# ---------------------------------------------------------------- 2. 备份
Step "1. 备份现有文件"
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
foreach ($f in $UpdateFiles) {
    $dst = Join-Path $InstallDir $f
    if (-not (Test-Path $dst)) {
        Info ("安装目录还没有 $f（首次复制）")
        continue
    }
    $bak = ("{0}.bak_{1}" -f $dst, $stamp)
    if ($DryRun) {
        Info ("将备份 $f -> " + (Split-Path -Leaf $bak))
    } else {
        Copy-Item $dst $bak -Force
        Ok ("已备份 $f -> " + (Split-Path -Leaf $bak))
    }
}

# ---------------------------------------------------------------- 3. 复制
Step "2. 复制新文件"
foreach ($f in $UpdateFiles) {
    $src = Join-Path $SourceDir $f
    $dst = Join-Path $InstallDir $f
    if ($DryRun) {
        Info ("将复制 $f -> " + $dst)
    } else {
        Copy-Item $src $dst -Force
        Ok ("已复制 $f")
    }
}
if ($termsSrc) {
    $termsDst = Join-Path $InstallDir "TERMS.md"
    if ($DryRun) {
        Info ("将复制 TERMS.md -> " + $termsDst)
    } else {
        Copy-Item $termsSrc $termsDst -Force
        Ok "已复制 TERMS.md"
    }
}

# ---------------------------------------------------------------- 4. 重启任务
Step "3. 重启计划任务"
if ($SkipRestart) {
    Warn "已跳过重启（-SkipRestart）。新文件要生效，请稍后手动重启服务。"
} elseif ($DryRun) {
    Info ("将停止并启动计划任务：" + $TaskName)
} else {
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not $task) {
        Fail ("找不到计划任务 '" + $TaskName + "'。请用 -TaskName 指定实际任务名，或手动重启服务。")
    }
    if ($task.State -eq "Running") {
        try {
            Stop-ScheduledTask -TaskName $TaskName -ErrorAction Stop
            Start-Sleep -Seconds 2
            Ok "已停止旧任务实例"
        } catch {
            Warn ("停止计划任务失败：" + $_.Exception.Message)
        }
    }
    Start-ScheduledTask -TaskName $TaskName -ErrorAction Stop
    Ok ("已启动计划任务：" + $TaskName)
}

# ---------------------------------------------------------------- 5. 自检
function Get-RawHttp([string]$url) {
    $req = [System.Net.HttpWebRequest]::Create($url)
    $req.Method = "GET"
    $req.AllowAutoRedirect = $false
    $req.Timeout = 5000
    $req.ReadWriteTimeout = 5000
    $req.UserAgent = "update_windows.ps1"
    try {
        $resp = $req.GetResponse()
    } catch [System.Net.WebException] {
        if ($_.Exception.Response -eq $null) { throw }
        $resp = $_.Exception.Response
    }
    $code = [int]$resp.StatusCode
    $loc = $resp.Headers["Location"]
    $sr = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
    $body = $sr.ReadToEnd()
    $sr.Close()
    $resp.Close()
    return [pscustomobject]@{ Code = $code; Body = $body; Location = $loc }
}

Step "4. 未登录自检"
if ($SkipSelfTest) {
    Warn "已跳过自检（-SkipSelfTest）。"
} elseif ($SkipRestart) {
    Warn "已跳过重启，因此不做自检（当前运行的仍是旧进程）。重启后再访问 /terms 验证。"
} elseif ($DryRun) {
    Info ("将请求 http://127.0.0.1:{0}/terms 与 /api/terms 验证未登录可访问" -f $Port)
} else {
    $ready = $false
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Seconds 1
        try {
            $probe = Get-RawHttp ("http://127.0.0.1:{0}/login" -f $Port)
            if ($probe.Code -eq 200) { $ready = $true; break }
        } catch {
        }
    }
    if (-not $ready) {
        Fail ("服务在 30 秒内未就绪，请检查计划任务状态与安装目录 logs\service.log。")
    }
    Ok ("服务已就绪：http://127.0.0.1:{0}/login" -f $Port)

    try {
        $terms = Get-RawHttp ("http://127.0.0.1:{0}/terms" -f $Port)
    } catch {
        Fail ("请求 /terms 失败：" + $_.Exception.Message)
    }
    if ($terms.Code -ne 200) {
        Fail ("未登录访问 /terms 返回 HTTP " + $terms.Code + "（Location: " + $terms.Location + "），应直接返回 200。")
    }
    if ($terms.Body -notmatch "用户协议" -or $terms.Body -notmatch "同意") {
        Fail "未登录访问 /terms 未拿到协议正文（可能仍被跳转到登录页）。"
    }
    Ok "未登录 /terms 返回 200 且正文可读"

    try {
        $api = Get-RawHttp ("http://127.0.0.1:{0}/api/terms" -f $Port)
    } catch {
        Fail ("请求 /api/terms 失败：" + $_.Exception.Message)
    }
    if ($api.Code -ne 200 -or $api.Body -notmatch "version") {
        Fail ("未登录访问 /api/terms 异常：HTTP " + $api.Code + "，客户端注册会拿不到协议版本。")
    }
    Ok "未登录 /api/terms 返回 200"
}

# ---------------------------------------------------------------- 汇总
Write-Host ""
Write-Host "==============================================================" -ForegroundColor Green
Write-Host "  更新完成" -ForegroundColor Green
Write-Host "==============================================================" -ForegroundColor Green
if ($DryRun) { Warn "DryRun：以上均为演练，未改动任何文件、未重启服务。" }
Write-Host ("  安装目录： " + $InstallDir)
Write-Host ("  计划任务： " + $TaskName)
Write-Host ("  访问地址： http://127.0.0.1:{0}" -f $Port)
