$ErrorActionPreference = 'Stop'

$repoRoot = (Get-Location).Path
if (-not (Test-Path -LiteralPath (Join-Path $repoRoot 'pyproject.toml') -PathType Leaf)) {
    throw 'Run this script from the KadrFarm repository root.'
}

$episodeRoot = Join-Path $repoRoot 'output\episodes\EP001_NEURAL_NETWORKS_CONFIDENT_ERRORS'
$storyboard = Join-Path $episodeRoot 'production_run\storyboard.json'
$outDir = Join-Path $episodeRoot 'production_legacy_recovery'
$reportPath = Join-Path $outDir 'director_report.json'

if (-not (Test-Path -LiteralPath $storyboard -PathType Leaf)) {
    throw "Saved 45-scene storyboard was not found: $storyboard"
}
if (Test-Path -LiteralPath $outDir) {
    throw "Recovery output already exists: $outDir. Nothing was overwritten. Choose a new output directory only after reviewing it."
}

$story = Get-Content -LiteralPath $storyboard -Raw -Encoding UTF8 | ConvertFrom-Json
$scenes = @($story.scenes)
if ($scenes.Count -lt 1) {
    throw 'The saved storyboard contains no scenes.'
}
$sceneIds = @($scenes | ForEach-Object { [string]$_.id })
if (($sceneIds | Select-Object -Unique).Count -ne $sceneIds.Count) {
    throw 'The saved storyboard contains duplicate scene IDs.'
}
foreach ($scene in $scenes) {
    if ([string]::IsNullOrWhiteSpace([string]$scene.id) -or
        [string]::IsNullOrWhiteSpace([string]$scene.voice_text)) {
        throw 'A storyboard scene has an empty id or voice_text.'
    }
}

Write-Host 'KadrFarm EP001 - stable Production Director recovery' -ForegroundColor Cyan
Write-Host "Saved storyboard: $storyboard"
Write-Host "Saved scenes: $($scenes.Count)"
Write-Host "New output directory: $outDir"
Write-Host 'Engine: existing kadr_farm.production_director from the GitHub branch'
Write-Host 'Visual Story 2.0 Global/Scene candidate: NOT USED'
Write-Host 'Provider: LLM_PRIMARY only; fallback disabled'
Write-Host 'The existing failed V2 production_run will remain untouched.'

& python -c "from kadr_farm.production_director import run_pipeline; print('Stable Production Director import: PASS')"
if ($LASTEXITCODE -ne 0) {
    throw 'Could not import the existing Production Director. No paid request was sent.'
}

Write-Host ''
Write-Host 'This run reuses the saved storyboard. It does not regenerate the seven script blocks.'
Write-Host 'It will make paid primary-provider director/critic requests, synthesize Kokoro audio,'
Write-Host 'resolve Pixabay media where requested, render MP4 and run technical/visual QC.'
Write-Host 'Automatic publication is not performed.'
$approval = Read-Host 'Type exactly RUN EP001 STABLE PRODUCTION'
if ($approval -cne 'RUN EP001 STABLE PRODUCTION') {
    Write-Host 'Cancelled. No production request was started.'
    exit 1
}

$previousProvider = $env:KADR_PRODUCTION_LLM_PROVIDER
try {
    $env:KADR_PRODUCTION_LLM_PROVIDER = 'primary'
    & python -m kadr_farm.production_director `
        --storyboard $storyboard `
        --out $outDir `
        --scene-limit 999 `
        --batch-size 2 `
        --speed 0.9 `
        --revision-rounds 1
    $runExit = $LASTEXITCODE
    if ($runExit -ne 0) {
        throw "Stable Production Director exited with code $runExit. Checkpoints remain in $outDir."
    }

    if (-not (Test-Path -LiteralPath $reportPath -PathType Leaf)) {
        throw "Production ended without director_report.json: $reportPath"
    }
    $report = Get-Content -LiteralPath $reportPath -Raw -Encoding UTF8 | ConvertFrom-Json
    Write-Host ''
    Write-Host 'EP001 STABLE PRODUCTION RESULT' -ForegroundColor Green
    Write-Host "Status: $($report.status)"
    Write-Host "Scenes: $($report.scene_count)"
    Write-Host "Beats: $($report.beat_count)"
    Write-Host "Video: $($report.video)"
    Write-Host "Contact sheet: $($report.contact_sheet)"
    Write-Host "QC: $($report.postproduction_qc.status)"
    Write-Host "Report: $reportPath"
}
finally {
    if ($null -eq $previousProvider) {
        Remove-Item Env:KADR_PRODUCTION_LLM_PROVIDER -ErrorAction SilentlyContinue
    }
    else {
        $env:KADR_PRODUCTION_LLM_PROVIDER = $previousProvider
    }
}
