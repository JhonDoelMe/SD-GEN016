<#
.SYNOPSIS
    Обов'язкова верифікація підписаного Android APK перед публікацією на OTA.
    Перевіряє: наявність APK, структуру архіву, applicationId, versionName, versionCode,
    підпис apksigner та (за наявності OTA_EXPECTED_APK_CERT_SHA256) SHA-256 fingerprint сертифіката.
    Якщо apksigner відсутній або перевірка не пройдена — завершується з ненульовим кодом.
#>

param(
    [Parameter(Mandatory = $true)]
    [string]$ApkPath,
    [string]$ExpectedAppId = "ua.pp.sdgen.app",
    [string]$ExpectedVersionName = "",
    [int]$ExpectedVersionCode = 0,
    [string]$ExpectedCertSha256 = ""
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path -LiteralPath $ApkPath -PathType Leaf)) {
    throw "APK файл не знайдено: $ApkPath"
}

$resolvedApk = (Resolve-Path -LiteralPath $ApkPath).Path
$apkSize = (Get-Item -LiteralPath $resolvedApk).Length
if ($apkSize -lt 10240) {
    throw "APK файл занадто малий ($apkSize байт) або пошкоджений: $resolvedApk"
}

# Resolve Android SDK path
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$sdkDir = ""
$localProps = Join-Path $RepoRoot "android\local.properties"
if (Test-Path $localProps) {
    $sdkLine = Get-Content $localProps | Where-Object { $_ -match '^sdk\.dir=' } | Select-Object -First 1
    if ($sdkLine) {
        $sdkDir = $sdkLine.Substring(8).Replace("\\", "\").Replace("\:", ":").Trim()
    }
}
if (-not $sdkDir -and $env:ANDROID_HOME) { $sdkDir = $env:ANDROID_HOME }
if (-not $sdkDir -and $env:ANDROID_SDK_ROOT) { $sdkDir = $env:ANDROID_SDK_ROOT }
if (-not $sdkDir) {
    throw "Android SDK не знайдено (перевірте android/local.properties або ANDROID_HOME). Верифікація підпису APK обов'язкова!"
}

$btRoot = Join-Path $sdkDir "build-tools"
if (-not (Test-Path $btRoot)) {
    throw "Каталог Android build-tools не знайдено: $btRoot"
}

$apksigner = Get-ChildItem -Path $btRoot -Filter "apksigner*" -Recurse -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -in @("apksigner.bat", "apksigner") } |
    Sort-Object FullName -Descending | Select-Object -First 1
if (-not $apksigner) {
    throw "apksigner не знайдено у $btRoot! Публікація неперевіреного APK заборонена."
}

$aapt2 = Get-ChildItem -Path $btRoot -Filter "aapt2*" -Recurse -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -in @("aapt2.exe", "aapt2") } |
    Sort-Object FullName -Descending | Select-Object -First 1
if (-not $aapt2) {
    throw "aapt2 не знайдено у $btRoot! Обов'язкова перевірка package ID та версій APK неможлива."
}

# 1. Verify APK signature + extract certificate SHA-256
$sigOutput = & $apksigner.FullName verify --print-certs $resolvedApk 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Host ($sigOutput -join "`n") -ForegroundColor Red
    throw "Перевірка підпису apksigner провалилась!"
}

$certSha = ""
foreach ($line in $sigOutput) {
    if ($line -match 'certificate SHA-256 digest:\s*([0-9a-fA-F:]+)') {
        $certSha = $Matches[1].ToLower().Replace(":", "")
        break
    }
}
if (-not $certSha) {
    throw "Не вдалося отримати SHA-256 fingerprint сертифіката підпису APK."
}

$envExpectedCert = [Environment]::GetEnvironmentVariable("OTA_EXPECTED_APK_CERT_SHA256")
if (-not $ExpectedCertSha256 -and $envExpectedCert) {
    $ExpectedCertSha256 = $envExpectedCert
}
if (-not $ExpectedCertSha256) {
    # Pinned production release signing certificate SHA-256 fingerprint
    $ExpectedCertSha256 = "e2a4ec0903e020fc143bbaba93ed4d357fd13e134a2069c95b3d3a85291f3597"
}
$normExpected = $ExpectedCertSha256.Trim().ToLower().Replace(":", "")
if ($certSha -ne $normExpected) {
    throw "Невідповідність SHA-256 fingerprint сертифіката APK! Отримано: $certSha, очікувалось: $normExpected"
}

# 2. Mandatory APK badging metadata check (applicationId, versionName, versionCode) via aapt2
$badging = & $aapt2.FullName dump badging $resolvedApk 2>&1
if ($LASTEXITCODE -ne 0) {
    throw "Не вдалося прочитати метадані APK через aapt2."
}
$pkgLine = $badging | Where-Object { $_ -match '^package:\s+' } | Select-Object -First 1
if (-not $pkgLine) {
    throw "aapt2 не повернув рядок package: для APK."
}
$actualAppId = ""
$actualVerName = ""
$actualVerCode = 0
if ($pkgLine -match "name='([^']+)'") { $actualAppId = $Matches[1] }
if ($pkgLine -match "versionCode='(\d+)'") { $actualVerCode = [int]$Matches[1] }
if ($pkgLine -match "versionName='([^']+)'") { $actualVerName = $Matches[1] }
if (-not $actualAppId -or -not $actualVerName -or $actualVerCode -lt 1) {
    throw "Неповні метадані APK: appId='$actualAppId', versionName='$actualVerName', versionCode=$actualVerCode"
}
if ($ExpectedAppId -and $actualAppId -ne $ExpectedAppId) {
    throw "Невірний applicationId в APK: '$actualAppId' (очікується '$ExpectedAppId')"
}
if ($ExpectedVersionName -and $actualVerName -ne $ExpectedVersionName) {
    throw "Невірний versionName в APK: '$actualVerName' (очікується '$ExpectedVersionName')"
}
if ($ExpectedVersionCode -gt 0 -and $actualVerCode -ne $ExpectedVersionCode) {
    throw "Невірний versionCode в APK: $actualVerCode (очікується $ExpectedVersionCode)"
}

$apkSha256 = (Get-FileHash -LiteralPath $resolvedApk -Algorithm SHA256).Hash.ToLower()

[PSCustomObject]@{
    apkPath         = $resolvedApk
    fileSize        = $apkSize
    sha256          = $apkSha256
    certSha256      = $certSha
    applicationId   = $actualAppId
    versionName     = $actualVerName
    versionCode     = $actualVerCode
    signatureStatus = "verified"
} | ConvertTo-Json -Compress
