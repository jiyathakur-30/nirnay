# Package ONLY the runtime Bombay.osrm.* files (excludes .pbf, .poly, CHECKSUM.txt)
# into a compressed archive for free hosting as a GitHub Release asset.
# Prints the exact SHA-256 digest required for the OSRM_DATA_SHA256 Docker build arg.

param(
    [string]$OutFile = ""
)

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$OsrmDir = Join-Path $RepoRoot "data\osrm"
if (-not $OutFile) {
    $OutFile = Join-Path $env:TEMP "bombay-osrm-v5.27.1-mld.tar.gz"
}

if (-not (Test-Path (Join-Path $OsrmDir "Bombay.osrm.mldgr"))) {
    Write-Error "$OsrmDir\Bombay.osrm.mldgr not found. Run .\scripts\build_osrm.ps1 first."
    exit 1
}

$Files = Get-ChildItem -Path $OsrmDir -Filter "Bombay.osrm.*" -File | Select-Object -ExpandProperty Name
tar -czf $OutFile -C $OsrmDir $Files
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$SizeMb = [math]::Round((Get-Item $OutFile).Length / 1MB, 2)
$Sha256 = (Get-FileHash -Path $OutFile -Algorithm SHA256).Hash.ToLowerInvariant()
Write-Host "Created: $OutFile ($SizeMb MB)"
Write-Host "OSRM_DATA_SHA256=$Sha256"
