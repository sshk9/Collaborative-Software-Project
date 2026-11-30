<#
Runs full-scale metric extraction for Eastern and Western developers.

Put this file in the "Code metrics" folder and run it from there, e.g.:
  $env:GITHUB_TOKEN = "your_token"
  powershell -ExecutionPolicy Bypass -File .\run_extraction.ps1 -Metrics complexity,maintainability

Metrics: complexity, maintainability, comment, snake, naming

- Developers are split into batches (default 150). A batch whose monthly CSV
  already exists is skipped, so after a crash or reboot just run the same command again.
- -Batches 1,3 runs only those batch numbers (to rerun specific batches in parallel windows).
- naming is not batched: it has its own checkpoint and resumes by itself.
- Outputs and logs go to .\out (contains usernames: do NOT commit).
- Repo cache defaults to C:\repo_cache (outside OneDrive).
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$Metrics,
    [string]$Regions = 'Eastern,Western',
    [string]$Batches = '',
    [string]$Cache = 'C:\repo_cache',
    [int]$BatchSize = 150,
    [string]$Python = 'python',
    [switch]$DryRun
)

# Accept comma-separated lists (works with both -File and direct invocation)
$MetricList = @($Metrics -split '[,\s]+' | ForEach-Object { $_.Trim().ToLower() } | Where-Object { $_ })
$RegionList = @($Regions -split '[,\s]+' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
$BatchList = @($Batches -split '[,\s]+' | Where-Object { $_ } | ForEach-Object { [int]$_ })
$valid = 'complexity', 'maintainability', 'comment', 'snake', 'naming'
$bad = @($MetricList | Where-Object { $valid -notcontains $_ })
if ($bad.Count) { Write-Host "Unknown metric(s): $($bad -join ', '). Use: $($valid -join ', ')" -ForegroundColor Red; exit 1 }

$here = $PSScriptRoot
Set-Location $here
$screening = Join-Path (Split-Path $here -Parent) 'Screening results'
$outDir = Join-Path $here 'out'
$batchDir = Join-Path $here 'batches'

if (-not $DryRun -and -not $env:GITHUB_TOKEN) {
    Write-Host 'GITHUB_TOKEN is not set. Run: $env:GITHUB_TOKEN = "your_token"' -ForegroundColor Red
    exit 1
}
New-Item -ItemType Directory -Force $outDir, $batchDir, $Cache | Out-Null

$scripts = @{
    complexity      = 'complexity_pilot.py'
    maintainability = 'maintainability_pilot.py'
    comment         = 'comment_ratio_monthly_final.py'
    snake           = 'snake_case_share_monthly_final.py'
}

function Invoke-Step([string]$Name, [string[]]$Arguments) {
    $log = Join-Path $outDir "$Name.log"
    Write-Host "`n[$(Get-Date -Format 'yyyy-MM-dd HH:mm')] START $Name" -ForegroundColor Cyan
    if ($DryRun) { Write-Host "  $Python $($Arguments -join ' ')"; return }
    & $Python @Arguments 2>&1 | Tee-Object -FilePath $log -Append
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[$(Get-Date -Format 'HH:mm')] FAILED $Name (exit $LASTEXITCODE) - see $log; continuing" -ForegroundColor Red
    } else {
        Write-Host "[$(Get-Date -Format 'HH:mm')] DONE $Name" -ForegroundColor Green
    }
}

foreach ($region in $RegionList) {
    $reg = $region.ToLower()
    $passed = Join-Path $screening "$region\prescreen2_${reg}_v2_passed.csv"
    $man1 = Join-Path $screening "$region\prescreen1_${reg}_v2_manifest.csv"
    $man2 = Join-Path $screening "$region\prescreen2_${reg}_v2_manifest.csv"
    foreach ($f in @($passed, $man1, $man2)) {
        if (-not (Test-Path $f)) { Write-Host "Missing file: $f" -ForegroundColor Red; exit 1 }
    }

    # naming: one resumable run per region
    if ($MetricList -contains 'naming') {
        $p = "naming_$reg"
        Invoke-Step $p @('metric_naming.py', 'monthly',
            '--pre-passed', $passed, '--post-passed', $passed, '--selected', $passed,
            '--cache', $Cache, '--clone-missing', '--max-pages', '0',
            '--checkpoint', (Join-Path $outDir "${p}_checkpoint.jsonl"),
            '--monthly-out', (Join-Path $outDir "${p}_monthly.csv"),
            '--files-out', (Join-Path $outDir "${p}_files.csv"),
            '--coverage-out', (Join-Path $outDir "${p}_coverage.csv"),
            '--errors-out', (Join-Path $outDir "${p}_errors.csv"))
    }

    $batched = @($MetricList | Where-Object { $_ -ne 'naming' })
    if ($batched.Count -eq 0) { continue }

    # Split developers into fixed batches (created once, reused on reruns)
    $rows = @(Import-Csv $passed)
    $nBatches = [Math]::Ceiling($rows.Count / $BatchSize)
    for ($b = 1; $b -le $nBatches; $b++) {
        $batchFile = Join-Path $batchDir "${reg}_b${b}.csv"
        if ($BatchList.Count -and $BatchList -notcontains $b) { continue }
        if (-not (Test-Path $batchFile)) {
            $start = ($b - 1) * $BatchSize
            $end = [Math]::Min($start + $BatchSize, $rows.Count) - 1
            $rows[$start..$end] | Export-Csv $batchFile -NoTypeInformation -Encoding UTF8
        }
        foreach ($metric in $batched) {
            $p = "${metric}_${reg}_b${b}"
            if (Test-Path (Join-Path $outDir "${p}_monthly.csv")) {
                Write-Host "SKIP $p (already done)" -ForegroundColor DarkGray
                continue
            }
            Invoke-Step $p @($scripts[$metric], '--passed', $batchFile,
                '--manifest', $man1, '--manifest', $man2,
                '--repo-cache', $Cache, '--clone-missing',
                '--output', (Join-Path $outDir $p))
        }
    }
}
Write-Host "`nAll requested steps finished. Check out\*.log and out\*_errors.csv." -ForegroundColor Green