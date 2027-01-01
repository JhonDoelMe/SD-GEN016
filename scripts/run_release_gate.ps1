<#
.SYNOPSIS
    Єдина точка запуску обов'язкових перевірок SD-GEN016 перед релізом (Local Release Gate).
    Формує повний структурований JSON-звіт (15+ полів), зберігає його локально у
    build-apk/release-gate-report.json та (за флагом -Report) передає через HTTPS
    на POST /ota/api/ci/report (з підтримкою окремого OTA_CI_REPORT_TOKEN).
#>

param(
    [switch]$Quick = $false,
    [switch]$Report = $false,
    [string]$ApkPath = "",
    [string]$ReportPath = ""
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

$startedAt = (Get-Date).ToUniversalTime()
$overallSw = [System.Diagnostics.Stopwatch]::StartNew()

$verInfo = Get-Content (Join-Path $RepoRoot "version.json") -Raw -Encoding UTF8 | ConvertFrom-Json
$verName = [string]$verInfo.versionName
$verCode = [int]$verInfo.versionCode

$commitSha = (& git rev-parse HEAD 2>$null)
if ($commitSha) { $commitSha = $commitSha.Trim() } else { $commitSha = "unknown" }
$branch = (& git rev-parse --abbrev-ref HEAD 2>$null)
if ($branch) { $branch = $branch.Trim() } else { $branch = "unknown" }
$porcelain = & git status --porcelain 2>$null
$workingTreeClean = (-not $porcelain -or ($porcelain | Measure-Object).Count -eq 0)

$checks = [ordered]@{}
$failed = $false
$summaryParts = @()
$testsTotal = 0
$testsPassed = 0
$testsFailed = 0
$testsSkipped = 0

function Run-Check {
    param([string]$Name, [scriptblock]$Action)
    Write-Host "`n[CHECK] $Name..." -ForegroundColor Cyan
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    try {
        $detail = & $Action
        $sw.Stop()
        $checks[$Name] = [ordered]@{
            status           = "PASS"
            duration_seconds = [math]::Round($sw.Elapsed.TotalSeconds, 3)
            detail           = if ($detail) { [string]$detail } else { "OK" }
        }
        Write-Host "  PASS: $Name ($([math]::Round($sw.Elapsed.TotalSeconds, 2))s)" -ForegroundColor Green
    } catch {
        $sw.Stop()
        $msg = $_.Exception.Message
        $checks[$Name] = [ordered]@{
            status           = "FAIL"
            duration_seconds = [math]::Round($sw.Elapsed.TotalSeconds, 3)
            detail           = $msg.Substring(0, [math]::Min(240, $msg.Length))
        }
        $script:failed = $true
        $script:summaryParts += "${Name}=FAIL"
        Write-Host "  FAIL: $Name — $msg" -ForegroundColor Red
    }
}

Run-Check "version_consistency" {
    $out = & python scripts/check_version_consistency.py 2>&1
    if ($LASTEXITCODE -ne 0) { throw ($out -join " ") }
    return ($out | Select-Object -Last 1)
}

Run-Check "changelog_entry" {
    $cl = Get-Content (Join-Path $RepoRoot "CHANGELOG.md") -Raw -Encoding UTF8
    if ($cl -notmatch [regex]::Escape($verName)) {
        throw "CHANGELOG.md не містить версію $verName"
    }
    return "CHANGELOG.md містить $verName"
}

Run-Check "secret_hygiene" {
    $bad = git ls-files | Select-String -Pattern '(^\.env($|\.)|\.ota\.env$|\.jks$|\.keystore$|\.pem$|\.key$)' | Where-Object { $_ -notmatch '\.example$' }
    if ($bad) {
        throw "Чутливі файли у Git: $($bad -join ', ')"
    }
    return "Чутливих файлів у Git не знайдено"
}

Run-Check "js_syntax" {
    $jsFiles = @("frontend/sw.js") + (Get-ChildItem "frontend/js" -Filter "*.js" | ForEach-Object { $_.FullName })
    foreach ($f in $jsFiles) {
        $out = & node --check $f 2>&1
        if ($LASTEXITCODE -ne 0) { throw "Синтаксична помилка у $f`: $($out -join ' ')" }
    }
    return "Перевірено $($jsFiles.Count) JS-файлів"
}

Run-Check "pytest" {
    if ($Quick) {
        $pyOut = & python -m pytest ota-server/tests backend/tests/test_system_update.py -q --tb=short 2>&1
    } else {
        $pyOut = & python -m pytest backend/tests ota-server/tests -q --tb=short 2>&1
    }
    $pyExit = $LASTEXITCODE
    $summaryLine = ($pyOut | Where-Object { $_ -match '\d+\s+(passed|failed|error|skipped)' } | Select-Object -Last 1)
    if ($summaryLine) {
        if ($summaryLine -match '(\d+)\s+passed') { $script:testsPassed = [int]$Matches[1] }
        if ($summaryLine -match '(\d+)\s+failed') { $script:testsFailed += [int]$Matches[1] }
        if ($summaryLine -match '(\d+)\s+error')  { $script:testsFailed += [int]$Matches[1] }
        if ($summaryLine -match '(\d+)\s+skipped'){ $script:testsSkipped = [int]$Matches[1] }
        $script:testsTotal = $script:testsPassed + $script:testsFailed + $script:testsSkipped
    }
    if ($pyExit -ne 0) {
        throw "pytest завершився з кодом $pyExit ($summaryLine)"
    }
    return "$summaryLine"
}

if ($ApkPath) {
    Run-Check "apk_signature" {
        $vOut = & (Join-Path $PSScriptRoot "verify_apk.ps1") -ApkPath $ApkPath -ExpectedAppId "ua.pp.sdgen.app" -ExpectedVersionName $verName -ExpectedVersionCode $verCode 2>&1
        if ($LASTEXITCODE -ne 0) { throw ($vOut -join " ") }
        return "APK підпис та метадані перевірено"
    }
}

$overallSw.Stop()
$finishedAt = (Get-Date).ToUniversalTime()
$gateStatus = if ($failed) { "FAIL" } else { "PASS" }
$summary = if ($failed) {
    "Local Gate FAIL: " + ($summaryParts -join ", ")
} else {
    $wtNote = if ($workingTreeClean) { "чисте дерево" } else { "є незакомічені зміни" }
    "Усі перевірки пройдено ($($checks.Count)/$($checks.Count)), $wtNote"
}

$reportObj = [ordered]@{
    report_version       = "1"
    status               = $gateStatus
    commit_sha           = $commitSha
    branch               = $branch
    version              = $verName
    android_version_code = $verCode
    started_at           = $startedAt.ToString("o")
    finished_at          = $finishedAt.ToString("o")
    duration_seconds     = [math]::Round($overallSw.Elapsed.TotalSeconds, 3)
    working_tree_clean   = $workingTreeClean
    tests_total          = $testsTotal
    tests_passed         = $testsPassed
    tests_failed         = $testsFailed
    tests_skipped        = $testsSkipped
    runner               = "local-windows-pwsh"
    summary              = $summary
    checks               = $checks
    upload_status        = "PENDING"
}

if (-not $ReportPath) {
    $outDir = Join-Path $RepoRoot "build-apk"
    if (-not (Test-Path $outDir)) { New-Item -ItemType Directory -Path $outDir | Out-Null }
    $ReportPath = Join-Path $outDir "release-gate-report.json"
}

$reportJson = $reportObj | ConvertTo-Json -Depth 6
[System.IO.File]::WriteAllText($ReportPath, $reportJson, [System.Text.UTF8Encoding]::new($false))
Write-Host "`n=== LOCAL RELEASE GATE: $gateStatus — $summary ($($commitSha.Substring(0, [math]::Min(12, $commitSha.Length)))) ===" -ForegroundColor $(if ($failed) { "Red" } else { "Green" })
Write-Host "  Звіт збережено: $ReportPath" -ForegroundColor DarkGray

if ($Report) {
    Load-DotEnvFile (Join-Path $RepoRoot ".ota.env")
    $otaBase = [Environment]::GetEnvironmentVariable("OTA_BASE_URL")
    if (-not $otaBase) { $otaBase = "https://sdgen.pp.ua/ota" }
    $otaBase = $otaBase.TrimEnd("/")
    if (-not $otaBase.StartsWith("https://")) {
        throw "Передавання звіту CI дозволено лише через HTTPS: $otaBase"
    }
    $ciToken = [Environment]::GetEnvironmentVariable("OTA_CI_REPORT_TOKEN")
    $tokenHeader = "X-OTA-CI-Token"
    if (-not $ciToken) {
        $ciToken = [Environment]::GetEnvironmentVariable("OTA_ADMIN_TOKEN")
        $tokenHeader = "X-OTA-Admin-Token"
    }
    if (-not $ciToken) {
        $reportObj["upload_status"] = "NOT_UPLOADED"
        [System.IO.File]::WriteAllText($ReportPath, ($reportObj | ConvertTo-Json -Depth 6), [System.Text.UTF8Encoding]::new($false))
        Write-Host "  WARN: токен не знайдено — upload_status=NOT_UPLOADED" -ForegroundColor Yellow
    } else {
        try {
            $headers = @{}
            $headers[$tokenHeader] = $ciToken
            $bodyBytes = [System.Text.Encoding]::UTF8.GetBytes(($reportObj | ConvertTo-Json -Compress -Depth 6))
            $resp = Invoke-RestMethod -Uri "$otaBase/api/ci/report" -Method Post -Headers $headers -ContentType "application/json; charset=utf-8" -Body $bodyBytes -TimeoutSec 15
            $reportObj["upload_status"] = "UPLOADED"
            [System.IO.File]::WriteAllText($ReportPath, ($reportObj | ConvertTo-Json -Depth 6), [System.Text.UTF8Encoding]::new($false))
            Write-Host "  Звіт надіслано на OTA: id=$($resp.id), status=$($resp.status)" -ForegroundColor Green
        } catch {
            $reportObj["upload_status"] = "NOT_UPLOADED"
            [System.IO.File]::WriteAllText($ReportPath, ($reportObj | ConvertTo-Json -Depth 6), [System.Text.UTF8Encoding]::new($false))
            Write-Host "  WARN: не вдалося передати звіт на OTA (upload_status=NOT_UPLOADED): $($_.Exception.Message)" -ForegroundColor Yellow
        }
    }
}

if ($failed) {
    exit 1
}
