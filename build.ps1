# -*- coding: utf-8 -*-
# 重新构建 海月Fairy.exe。在项目根目录运行：
#   .\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
#   powershell -ExecutionPolicy Bypass -File .\build.ps1
param(
    [switch]$SkipTests,
    [switch]$Preview
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
$appVersion = "1.3.0"
$publishDir = if ($Preview) { "release-v$appVersion" } else { "release" }
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    throw "找不到构建虚拟环境：$py。请先创建 .venv 并安装 requirements-build.txt。"
}
if (-not $SkipTests) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $py -X utf8 -m unittest discover -s tests -v
    $testExit = $LASTEXITCODE
    $ErrorActionPreference = $previous
    if ($testExit -ne 0) { throw "测试未通过，已停止打包。" }
}
& $py -m PyInstaller --noconfirm --clean --onefile --windowed `
    --name 海月Fairy `
    --add-data "$root\assets\app.ico:assets" `
    --icon (Join-Path $root "assets\app.ico") `
    --version-file (Join-Path $root "version_info.txt") `
    (Join-Path $root "main.py")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 构建失败。" }
& $py -m PyInstaller --noconfirm --clean --onedir --windowed `
    --name 海月Fairy `
    --add-data "$root\assets\app.ico:assets" `
    --icon (Join-Path $root "assets\app.ico") `
    --version-file (Join-Path $root "version_info.txt") `
    --distpath (Join-Path $root "dist-portable") `
    --workpath (Join-Path $root "build-portable") `
    --specpath (Join-Path $root "build-portable") `
    (Join-Path $root "main.py")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 便携版构建失败。" }

# 可选：如果提供了受信任的 Authenticode 代码签名证书，则给两个 EXE 签名。
# 不提供时照常构建未签名版；不会使用自签名证书冒充受信任签名。
$signTool = $env:BILI_SIGNTOOL
$signPfx = $env:BILI_SIGN_PFX
if ($signTool -and $signPfx -and (Test-Path $signTool) -and (Test-Path $signPfx)) {
    $signPassword = $env:BILI_SIGN_PASSWORD
    foreach ($signFile in @(
        (Join-Path $root "dist\海月Fairy.exe"),
        (Join-Path $root "dist-portable\海月Fairy\海月Fairy.exe")
    )) {
        $signArgs = @("sign", "/fd", "SHA256", "/tr", "http://timestamp.digicert.com", "/td", "SHA256", "/f", $signPfx)
        if ($signPassword) { $signArgs += @("/p", $signPassword) }
        $signArgs += $signFile
        & $signTool @signArgs
        if ($LASTEXITCODE -ne 0) { throw "Authenticode 签名失败：$signFile" }
    }
    Write-Host "已使用配置的证书完成 Authenticode 签名。"
} else {
    Write-Host "未配置 BILI_SIGNTOOL / BILI_SIGN_PFX，按未签名版发布（Windows SmartScreen 可能提示）。"
}

New-Item -ItemType Directory -Force -Path (Join-Path $root "$publishDir") | Out-Null
Copy-Item (Join-Path $root "dist\海月Fairy.exe") (Join-Path $root "$publishDir\海月Fairy.exe") -Force
Copy-Item (Join-Path $root "README.md") (Join-Path $root "$publishDir\README.md") -Force
Copy-Item (Join-Path $root "assets\unblock.cmd") (Join-Path $root "$publishDir\首次使用-解除Windows拦截.cmd") -Force
$portableDir = Join-Path $root "$publishDir\Umiki-Fairy-portable"
# 只更新程序文件。ZIP 来自干净的构建目录，不能直接压缩用户运行目录。
$stage = Join-Path $root "dist-portable\海月Fairy"
Copy-Item (Join-Path $root "README.md") $stage -Force
Copy-Item (Join-Path $root "assets\unblock.cmd") (Join-Path $stage "首次使用-解除Windows拦截.cmd") -Force
$required = @("python314.dll","VCRUNTIME140.dll","VCRUNTIME140_1.dll","_ssl.pyd","PySide6\MSVCP140.dll","PySide6\plugins\platforms\qwindows.dll","PySide6\plugins\imageformats\qico.dll","assets\app.ico")
foreach ($component in $required) {
    if (-not (Test-Path -LiteralPath (Join-Path $stage "_internal\$component"))) { throw "Missing runtime: $component" }
}
Copy-Item (Join-Path $root "assets\Diagnose.cmd") $stage -Force
Copy-Item (Join-Path $root "assets\Diagnose.cmd") (Join-Path $root "$publishDir") -Force
Get-ChildItem -LiteralPath $stage -Recurse -File | Where-Object { $_.Name -ne 'Bundle.sha256' } | ForEach-Object {
    $relative = $_.FullName.Substring($stage.Length + 1)
    "{0}  {1}" -f (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash,$relative
} | Set-Content -Encoding UTF8 (Join-Path $stage "Bundle.sha256")
New-Item -ItemType Directory -Force -Path $portableDir | Out-Null
Copy-Item (Join-Path $stage "*") -Destination $portableDir -Recurse -Force

# 有些工作区/沙箱目录带 Low Mandatory Level 标签，生成出来的 exe 会继承该标签。
# 这样的 exe 即使从资源管理器启动，进程也会是低完整性，Windows 会拒绝托盘图标注册
#（Win32 错误 5）。发布前显式把 EXE 标成 Medium，避免把构建目录的权限标签带入发布物。
$icacls = Join-Path $env:SystemRoot "System32\icacls.exe"
foreach ($labelExe in @(
    (Join-Path $root "$publishDir\海月Fairy.exe"),
    (Join-Path $portableDir "海月Fairy.exe")
)) {
    & $icacls $labelExe /setintegritylevel Medium | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "设置文件完整性级别失败：$labelExe" }
}
$hash = (Get-FileHash (Join-Path $root "$publishDir\海月Fairy.exe") -Algorithm SHA256).Hash
$portableHash = (Get-FileHash (Join-Path $portableDir "海月Fairy.exe") -Algorithm SHA256).Hash
@(
    "$hash  海月Fairy.exe",
    "$portableHash  Umiki-Fairy-portable\海月Fairy.exe"
) | Set-Content -Encoding UTF8 (Join-Path $root "$publishDir\SHA256.txt")
"$hash  海月Fairy.exe" | Set-Content -Encoding UTF8 (Join-Path $root "$publishDir\Bundle.sha256")
$zip = Join-Path $root "$publishDir\Umiki-Fairy-v$appVersion-win64.zip"
if (Test-Path $zip) { Remove-Item $zip -Force }
Compress-Archive -Path @(
    (Join-Path $root "$publishDir\海月Fairy.exe"),
    (Join-Path $root "$publishDir\README.md"),
    (Join-Path $root "$publishDir\Bundle.sha256"),
    (Join-Path $root "$publishDir\Diagnose.cmd"),
    (Join-Path $root "$publishDir\首次使用-解除Windows拦截.cmd"),
    (Join-Path $root "$publishDir\SHA256.txt")
) -DestinationPath $zip -Force
$portableZip = Join-Path $root "$publishDir\Umiki-Fairy-v$appVersion-win64-portable.zip"
if (Test-Path $portableZip) { Remove-Item $portableZip -Force }
$archiveRoot = Join-Path $root ("build-portable/zip-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $archiveRoot | Out-Null
$cleanBundle = Join-Path $archiveRoot "Umiki-Fairy-portable"
Copy-Item -LiteralPath $stage -Destination $cleanBundle -Recurse
Compress-Archive -Path $cleanBundle -DestinationPath $portableZip -CompressionLevel Optimal -Force
Write-Host ""
Write-Host "构建完成："
Write-Host "  EXE : $(Join-Path $root "$publishDir\海月Fairy.exe")"
Write-Host "  便携: $portableDir"
Write-Host "  ZIP : $zip"
Write-Host "  便携ZIP : $portableZip"
Write-Host "  SHA256: $hash"
