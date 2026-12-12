[CmdletBinding()]
param(
    [ValidateSet("Repair", "Silent", "Voice")]
    [string]$Mode = "Repair",
    [string]$RunDirectory = ".\output\native_visual_story_pilot_v2_silent\run_20261212_145028_000705",
    [string]$OutputDirectory = "",
    [int]$Crf = 19
)

$ErrorActionPreference = "Stop"
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Push-Location $ProjectRoot
try {
    if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
        throw "Python was not found in PATH. Open the KadrFarm environment first."
    }

    $Arguments = @("-m", "kadr_farm.native_visual_story_pilot_v2_reliable")
    switch ($Mode) {
        "Repair" {
            $ResolvedRun = if ([System.IO.Path]::IsPathRooted($RunDirectory)) {
                $RunDirectory
            } else {
                Join-Path $ProjectRoot $RunDirectory
            }
            if (-not (Test-Path -LiteralPath $ResolvedRun -PathType Container)) {
                throw "Pilot run directory does not exist: $ResolvedRun"
            }
            $Arguments += @("--repair-existing-run", $ResolvedRun)
        }
        "Silent" {
            if ([string]::IsNullOrWhiteSpace($OutputDirectory)) {
                $OutputDirectory = ".\output\native_visual_story_pilot_v2_reliable_silent"
            }
            $Arguments += @("--silent-preview", "--output-dir", $OutputDirectory, "--crf", "$Crf")
        }
        "Voice" {
            if ([string]::IsNullOrWhiteSpace($OutputDirectory)) {
                $OutputDirectory = ".\output\native_visual_story_pilot_v2_reliable_voice"
            }
            $Arguments += @("--output-dir", $OutputDirectory, "--crf", "$Crf")
        }
    }

    & python @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Native Visual Story Pilot reliable runner failed with exit code $LASTEXITCODE"
    }
}
finally {
    Pop-Location
}
