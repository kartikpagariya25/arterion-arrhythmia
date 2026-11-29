# Downloads the trained ONNX weights from GitHub Release v1.0.0 into backend/app/arrhythmia/weights/ and checks
# each file against weights.sha256 before installing it. To move to a newer release, change $tag and update weights.sha256.
$ErrorActionPreference = "Stop"
$repo = "kartikpagariya25/arterion-arrhythmia"
$tag = "v1.0.0"
$dest = Join-Path $PSScriptRoot "..\backend\app\arrhythmia\weights"
$sums = Join-Path $PSScriptRoot "..\weights.sha256"
New-Item -ItemType Directory -Force $dest | Out-Null
foreach ($f in "model.onnx", "feature_stats.json") {
  $line = Get-Content $sums | Where-Object { ($_ -split "\s+")[1] -eq $f } | Select-Object -First 1
  if (-not $line) { throw "No checksum for $f in weights.sha256" }
  $expected = ($line -split "\s+")[0]
  Write-Host "Downloading $f ($tag) ..."
  $part = Join-Path $dest "$f.part"
  Invoke-WebRequest "https://github.com/$repo/releases/download/$tag/$f" -OutFile $part
  $actual = (Get-FileHash $part -Algorithm SHA256).Hash.ToLower()
  if ($actual -ne $expected) {
    Remove-Item $part -Force
    throw "Checksum mismatch for $f (expected $expected, got $actual). Nothing was installed."
  }
  Move-Item $part (Join-Path $dest $f) -Force
}
Write-Host "Done."
