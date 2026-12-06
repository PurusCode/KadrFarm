param([string]$OutDir, [int]$ProcId)
$cp = Join-Path $OutDir "asset_checkpoints"
while ($true) {
  if (Test-Path $cp) {
    $files = Get-ChildItem $cp -Filter *.json -ErrorAction SilentlyContinue
    if ($files.Count -ge 1) {
      Start-Sleep -Milliseconds 500
      Stop-Process -Id $ProcId -Force
      Write-Host "Interrupted after checkpoint: $($files[0].Name)"
      break
    }
  }
  Start-Sleep -Milliseconds 300
}