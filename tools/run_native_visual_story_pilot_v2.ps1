[CmdletBinding()]
param(
    [string]$ProjectRoot = (Get-Location).Path,
    [string]$OutputDir = ".\output\native_visual_story_pilot_v2",
    [switch]$SilentPreview
)
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $ProjectRoot
$argsList = @("-m", "kadr_farm.native_visual_story_pilot_v2", "--output-dir", $OutputDir)
if ($SilentPreview) { $argsList += "--silent-preview" }
& python @argsList
if ($LASTEXITCODE -ne 0) {
    throw "Native Visual Story Pilot V2 failed with exit code $LASTEXITCODE"
}
