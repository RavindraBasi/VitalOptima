<#
.SYNOPSIS
    Single NFR Verification Runner for VitalOptima (Windows PowerShell 5.1 & PowerShell 7).
.DESCRIPTION
    1. Runs scripts/nfr_benchmark.py (200-bed optimization < 10s, backend dashboard refresh < 3s).
    2. Stops and reports failure if the performance benchmark fails.
    3. Sets APP_ENV=testing and runs pytest with pytest-cov (--cov-fail-under=60).
    4. Prints a unified summary and exits non-zero if any requirement fails.
#>

$ErrorActionPreference = "Continue"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
Push-Location $ProjectRoot

$PerfStatus = "FAIL"
$TestStatus = "FAIL"
$CoverageDisplay = "N/A"
$FinalExitCode = 1

try {
    Write-Host "=== Step 1/2: Running VitalOptima NFR Performance Benchmark ===" -ForegroundColor Cyan
    python scripts/nfr_benchmark.py
    $PerfExit = $LASTEXITCODE

    if ($PerfExit -ne 0) {
        $PerfStatus = "FAIL"
        $TestStatus = "SKIPPED"
        Write-Host ""
        Write-Host "Performance benchmark failed (exit code $PerfExit). Stopping NFR verification." -ForegroundColor Red
        Write-Host ""
        Write-Host "VITALOPTIMA NFR VERIFICATION"
        Write-Host ""
        Write-Host "Performance Benchmark: $PerfStatus"
        Write-Host "Test Suite: $TestStatus"
        Write-Host "Code Coverage: $CoverageDisplay"
        Write-Host ""
        Write-Host "FINAL RESULT: FAIL"
        exit 1
    }

    $PerfStatus = "PASS"

    Write-Host ""
    Write-Host "=== Step 2/2: Running Pytest Suite & Coverage Verification (>= 60%) ===" -ForegroundColor Cyan
    $env:APP_ENV = "testing"

    $PytestOutput = @()
    python -m pytest tests/ --cov=services --cov=models --cov=db --cov=src --cov-report=term-missing --cov-fail-under=60 2>&1 | Tee-Object -Variable PytestOutput
    $PytestExit = $LASTEXITCODE

    $CoverageValue = $null
    foreach ($Line in $PytestOutput) {
        $LineText = [string]$Line
        if ($LineText -match "Total coverage:\s*(\d+(?:\.\d+)?)%") {
            $CoverageValue = [double]$Matches[1]
        } elseif (($null -eq $CoverageValue) -and ($LineText -match "TOTAL\s+\d+\s+\d+\s+(\d+(?:\.\d+)?)%")) {
            $CoverageValue = [double]$Matches[1]
        }
    }

    if ($null -ne $CoverageValue) {
        $CoverageDisplay = ("{0:N2}%" -f $CoverageValue)
    }

    if ($PytestExit -eq 0) {
        $TestStatus = "PASS"
    } else {
        $TestStatus = "FAIL"
    }

    $FinalPass = ($PerfStatus -eq "PASS") -and ($TestStatus -eq "PASS")
    $FinalResult = if ($FinalPass) { "PASS" } else { "FAIL" }
    $FinalExitCode = if ($FinalPass) { 0 } else { 1 }

    Write-Host ""
    Write-Host "VITALOPTIMA NFR VERIFICATION"
    Write-Host ""
    Write-Host "Performance Benchmark: $PerfStatus"
    Write-Host "Test Suite: $TestStatus"
    Write-Host "Code Coverage: $CoverageDisplay"
    Write-Host ""
    Write-Host "FINAL RESULT: $FinalResult"

    exit $FinalExitCode
}
finally {
    Pop-Location
}
