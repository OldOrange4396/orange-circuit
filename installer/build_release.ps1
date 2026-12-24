param(
    [string]$Python = "C:\Users\13611\AppData\Local\Programs\Python\Python312\python.exe",
    [string]$PyInstaller = "C:\Users\13611\AppData\Local\Programs\Python\Python312\Scripts\pyinstaller.exe",
    [string]$ISCC = "C:\Users\13611\AppData\Local\Programs\Inno Setup 6\ISCC.exe"
)

$ErrorActionPreference = "Stop"
$Root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
$Release = Join-Path $Root "release"
$Build = Join-Path $Root "build"
$ReleaseAssets = Join-Path $Build "release_assets"
$AppInit = Join-Path $Root "app\__init__.py"
$Iss = Join-Path $PSScriptRoot "OrangeCircuit.iss"
$Spec = Join-Path $PSScriptRoot "OrangeCircuit.spec"
$Gallery = Join-Path $Root "图库"
$DeviceLibrary = Join-Path $Root "通用设备库.ocdb"
$Guide = Join-Path $Release "安装说明.txt"
$Logo = Join-Path $Root "logo.png"
$DefaultSettings = Join-Path $ReleaseAssets "默认设置.json"
$ExportDefaults = Join-Path $PSScriptRoot "export_default_settings.py"
$TemplateProject = Join-Path $Release "模板项目.ocdb"

foreach ($required in @($Python, $PyInstaller, $ISCC, $AppInit, $Iss, $Spec, $Gallery, $DeviceLibrary, $Logo, $ExportDefaults, $TemplateProject)) {
    if (-not (Test-Path -LiteralPath $required)) {
        throw "Missing release dependency: $required"
    }
}

New-Item -ItemType Directory -Force -Path $Release, $Build, $ReleaseAssets | Out-Null

$initText = Get-Content -LiteralPath $AppInit -Raw -Encoding UTF8
$match = [regex]::Match($initText, 'APP_VERSION\s*=\s*"([^"]+)"')
if (-not $match.Success) {
    throw "APP_VERSION was not found in $AppInit"
}
$Version = $match.Groups[1].Value.Trim()
if ($Version -notmatch '^\d+\.\d+\.\d+$') {
    throw "Invalid APP_VERSION '$Version'. Use a three-part numeric version such as 0.1.0 or 0.1.1."
}

$GalleryZip = Join-Path $Release "OrangeCircuit-$Version-图库.zip"
$DeviceCopy = Join-Path $Release "通用设备库.ocdb"
$Setup = Join-Path $Release "OrangeCircuit-$Version-安装程序.exe"
$VersionJson = Join-Path $Release "version.json"
$Checksums = Join-Path $Release "SHA256SUMS.txt"
$Icon = Join-Path $ReleaseAssets "OrangeCircuit.ico"
$StandaloneExe = Join-Path $ReleaseAssets "OrangeCircuit.exe"

if (-not (Test-Path -LiteralPath $Guide)) {
    Set-Content -LiteralPath $Guide -Value "（请在此编辑安装说明）`r`n" -Encoding utf8
}

# Remove artifacts from earlier versions so release always describes one build.
$currentArtifacts = @(
    [IO.Path]::GetFileName($Setup),
    [IO.Path]::GetFileName($GalleryZip)
)
Get-ChildItem -LiteralPath $Release -File | Where-Object {
    $_.Name -match '^OrangeCircuit-\d+(?:\.\d+){1,2}-(?:安装程序\.exe|Setup\.exe|图库\.zip)$' -and
    $_.Name -notin $currentArtifacts
} | ForEach-Object {
    Remove-Item -LiteralPath $_.FullName -Force
}

& $Python -B $ExportDefaults $DefaultSettings
if ($LASTEXITCODE -ne 0) {
    throw "Default settings export failed with exit code $LASTEXITCODE"
}

& $Python -B -c @"
from pathlib import Path
from PIL import Image
source = Path(r'$Logo')
target = Path(r'$Icon')
image = Image.open(source).convert('RGBA')
image.save(target, format='ICO', sizes=[(16,16), (24,24), (32,32), (48,48), (64,64), (128,128), (256,256)])
"@
if ($LASTEXITCODE -ne 0) {
    throw "Icon conversion failed with exit code $LASTEXITCODE"
}

& $PyInstaller `
    --noconfirm `
    --clean `
    --distpath $ReleaseAssets `
    --workpath (Join-Path $Build "pyinstaller") `
    $Spec
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE"
}

# Distribute the same consistent SQLite snapshot that the executable embeds.
$BundledLibrary = Join-Path $ReleaseAssets "library\通用设备库-发行版.ocdb"
Copy-Item -LiteralPath $BundledLibrary -Destination $DeviceCopy -Force

& $Python -B (Join-Path $PSScriptRoot "package_gallery.py") $ISCC $Version $StandaloneExe $Iss $GalleryZip
if ($LASTEXITCODE -ne 0) {
    throw "Inno Setup failed with exit code $LASTEXITCODE"
}
if (-not (Test-Path -LiteralPath $Setup)) {
    throw "Installer was not created: $Setup"
}

$SetupItem = Get-Item -LiteralPath $Setup
if ($SetupItem.VersionInfo.ProductVersion.Trim() -ne $Version) {
    throw "Installer version does not match APP_VERSION $Version"
}
$SetupHash = (Get-FileHash -LiteralPath $Setup -Algorithm SHA256).Hash.ToLowerInvariant()
$VersionData = [ordered]@{
    version = $Version
    release_date = (Get-Date -Format "yyyy-MM-dd")
    notes = "橘子电气 $Version"
    url = $SetupItem.Name
    size = [int64]$SetupItem.Length
    sha256 = $SetupHash
    force = $false
}
$JsonText = ($VersionData | ConvertTo-Json -Depth 4) + [Environment]::NewLine
$Utf8NoBom = [System.Text.UTF8Encoding]::new($false)
[IO.File]::WriteAllText($VersionJson, $JsonText, $Utf8NoBom)
$WebsiteUpdates = Join-Path $Root "设备库网页\updates"
if (Test-Path -LiteralPath $WebsiteUpdates -PathType Container) {
    Copy-Item -LiteralPath $VersionJson -Destination (Join-Path $WebsiteUpdates "version.json") -Force
}

$ChecksumLines = foreach ($file in @($Setup, $GalleryZip, $DeviceCopy, $TemplateProject, $Guide, $VersionJson)) {
    $hash = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLowerInvariant()
    "$hash  $([IO.Path]::GetFileName($file))"
}
$ChecksumLines | Set-Content -LiteralPath $Checksums -Encoding utf8

# Remove a standalone exe left by older build scripts. New builds keep the
# PyInstaller output under build\release_assets, outside the release folder.
$LegacyStandaloneExe = Join-Path $Release "OrangeCircuit.exe"
if (Test-Path -LiteralPath $LegacyStandaloneExe) {
    Remove-Item -LiteralPath $LegacyStandaloneExe -Force
}
$RuntimeGallery = Join-Path $Release "图库"
if (Test-Path -LiteralPath $RuntimeGallery) {
    $resolvedGallery = [IO.Path]::GetFullPath($RuntimeGallery)
    if (-not $resolvedGallery.StartsWith([IO.Path]::GetFullPath($Release + '\'), [StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to remove runtime gallery outside release: $resolvedGallery"
    }
    Remove-Item -LiteralPath $RuntimeGallery -Recurse -Force
}
$LegacyIcon = Join-Path $Release "OrangeCircuit.ico"
if (Test-Path -LiteralPath $LegacyIcon) {
    Remove-Item -LiteralPath $LegacyIcon -Force
}

Write-Output ""
Write-Output "Release build completed: version $Version"
foreach ($file in @($Setup, $GalleryZip, $DeviceCopy, $Guide, $VersionJson, $Checksums)) {
    $item = Get-Item -LiteralPath $file
    Write-Output ("{0}  {1:N0} bytes" -f $item.Name, $item.Length)
}
