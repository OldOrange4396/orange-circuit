# OrangeCircuit - 设备库共享网页 launcher
# 启动本地服务并在浏览器打开上传/下载页面（局域网内其他人可直接访问同一地址）

Set-Location $PSScriptRoot

$port = if ($env:LIB_PORT) { $env:LIB_PORT } else { "8765" }
$url  = "http://127.0.0.1:$port"

Write-Host ""
Write-Host "启动设备库共享网页（端口 $port）…" -ForegroundColor Cyan

# 延迟 2 秒后自动打开浏览器（等服务起好）
Start-Process -FilePath "powershell.exe" `
    -ArgumentList "-NoProfile", "-WindowStyle", "Hidden", "-Command", "Start-Sleep -Seconds 2; Start-Process '$url'" `
    -WindowStyle Hidden | Out-Null

python "设备库网页\server.py"

if ($LASTEXITCODE -ne 0) {
    Write-Host ""
    Write-Host "[ERROR] 服务未能启动（代码 $LASTEXITCODE）" -ForegroundColor Red
    Write-Host "        请确认已安装 Python，或端口被占用（可先设置 `$env:LIB_PORT=8766`）" -ForegroundColor DarkGray
    Read-Host "按回车退出"
}
