<#
.SYNOPSIS
    Локальний Release Gate для SD-GEN016 (заміна платного GitHub Actions CI).
    Виконує всі обов'язкові перевірки перед релізом і (за флагом -Report)
    відправляє звіт у Release Monitor на OTA-сервері (POST /ota/api/ci/report).
#>

param(
    [switch]$FullTests = $false,
    [switch]$Report = $false,
    [string]$ApkPath = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $RepoRoot

function Load-DotEnvFile {
    param([string]$Path)
    if (-not (Test-Path $Path)) { return }
    foreach ($line in Get-Content $Path) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith("#")) { continue }
        $idx = $trimmed.IndexOf("=")
        if ($idx -lt 1) { continue }
        $k = $trimmed.Substring(0, $idx).Trim()
        $v = $trimmed.Substring($idx + 1).Trim().Trim('"').Trim("'")
        if (-not [Environment]::GetEnvironmentVariable($k)) {
            [Environment]::SetEnvironmentVariable($k, $v)
        }
    }
}

$verInfo = Get-Content (Join-Path $RepoRoot "version.json") -Raw -Encoding UTF8 | ConvertFrom-Json
$verName = [string]$verInfo.versionName
$verCode = [int]$verInfo.versionCode
$commitSha = (& git rev-parse --short=12 HEAD 2>$null).Trim()
if (-not $commitSha) { $commitSha = "unknown" }

$checks = [ordered]@{}
$failed = $false
$summaryParts = @()

function Run-Check {
    param([string]$Name, [scriptblock]$Action)
    Write-Host "`n[CHECK] $Name..." -ForegroundColor Cyan
    try {
        & $Action
        $checks[$Name] = "OK"
        Write-Host "  OK: $Name" -ForegroundColor Green
    } catch {
        $checks[$Name] = "ERROR"
        $script:failed = $true
        $script:summaryParts += "${Name}=FAIL"
        Write-Host "  FAIL: $Name — $($_.Exception.Message)" -ForegroundColor Red
    }
}

Run-Check "version_consistency" {
    & python scripts/check_version_consistency.py
    if ($LASTEXITCODE -ne 0) { throw "check_version_consistency.py failed" }
}

Run-Check "changelog_entry" {
    $cl = Get-Content (Join-Path $RepoRoot "CHANGELOG.md") -Raw -Encoding UTF8
    if ($cl -notmatch [regex]::Escape($verName)) {
        throw "CHANGELOG.md does not contain version $verName"
    }
}

Run-Check "secret_hygiene" {
    $bad = git ls-files | Select-String -Pattern '(^\.env($|\.)|\.ota\.env$|\.jks$|\.keystore$|\.pem$|\.key$)' | Where-Object { $_ -notmatch '\.example$' }
    if ($bad) {
        throw "Sensitive files tracked in git: $($bad -join ', ')"
    }
}

Run-Check "js_syntax" {
    $jsFiles = @("frontend/sw.js") + (Get-ChildItem "frontend/js" -Filter "*.js" | ForEach-Object { $_.FullName })
    foreach ($f in $jsFiles) {
        & node --check $f
        if ($LASTEXITCODE -ne 0) { throw "Syntax error in $f" }
    }
}

Run-Check "pytest" {
    if ($FullTests) {
        & python -m pytest backend/tests ota-server/tests -q --tb=short
    } else {
        & python -m pytest ota-server/tests backend/tests/test_system_update.py -q --tb=short
    }
    if ($LASTEXITCODE -ne 0) { throw "pytest failed" }
}

if ($ApkPath) {
    Run-Check "apk_signature" {
        & (Join-Path $PSScriptRoot "verify_apk.ps1") -ApkPath $ApkPath -ExpectedAppId "ua.pp.sdgen.app" -ExpectedVersionName $verName -ExpectedVersionCode $verCode | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "verify_apk.ps1 failed" }
    }
}

$overallStatus = if ($failed) { "ERROR" } else { "OK" }
$summary = if ($failed) {
    "Локальні перевірки не пройдено: " + ($summaryParts -join ", ")
} else {
    "Усі локальні перевірки пройдено ($($checks.Count)/$($checks.Count))"
}

Write-Host "`n=== RELEASE GATE: $overallStatus — $summary (v$verName, $commitSha) ===" -ForegroundColor $(if ($failed) { "Red" } else { "Green" })

if ($Report) {
    Load-DotEnvFile (Join-Path $RepoRoot ".ota.env")
    $otaBase = [Environment]::GetEnvironmentVariable("OTA_BASE_URL")
    if (-not $otaBase) { $otaBase = "https://sdgen.pp.ua/ota" }
    $otaBase = $otaBase.TrimEnd("/")
    $otaToken = [Environment]::GetEnvironmentVariable("OTA_ADMIN_TOKEN")
    if (-not $otaToken) {
        throw "OTA_ADMIN_TOKEN не знайдено для -Report."
    }

    $bodyObj = @{
        status       = $overallStatus
        commit_sha   = $commitSha
        version_name = $verName
        version_code = $verCode
        source       = "local"
        summary      = $summary
        checks       = $checks
    }
    $bodyJson = $bodyObj | ConvertTo-Json -Compress -Depth 5
    $resp = Invoke-RestMethod -Uri "$otaBase/api/ci/report" -Method Post -Headers @{ "X-OTA-Admin-Token" = $otaToken } -ContentType "application/json; charset=utf-8" -Body ([System.Text.Encoding]::UTF8.GetBytes($bodyJson)) -TimeoutSec 15
    Write-Host "  Звіт надіслано в Release Monitor: id=$($resp.id), status=$($resp.status)" -ForegroundColor Green
}

if ($failed) {
    exit 1
}
