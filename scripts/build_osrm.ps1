# Download BBBike Bombay OSM extract, verify the documented MD5, and build
# self-hosted OSRM MLD routing files into data/osrm/ using Docker (v5.27.1).

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$OsrmDir = Join-Path $RepoRoot "data\osrm"
$PbfUrl = "https://download.bbbike.org/osm/bbbike/Bombay/Bombay.osm.pbf"
$PbfFile = Join-Path $OsrmDir "Bombay.osm.pbf"
$ExpectedMd5 = "0647ff75a526df9df6371e6719f3a739"
$OsrmImage = "ghcr.io/project-osrm/osrm-backend:v5.27.1"

New-Item -ItemType Directory -Force -Path $OsrmDir | Out-Null

Write-Host "==> Downloading $PbfUrl"
Invoke-WebRequest -Uri $PbfUrl -OutFile $PbfFile -UseBasicParsing

Write-Host "==> Verifying MD5 ($ExpectedMd5)"
$ActualMd5 = (Get-FileHash -Path $PbfFile -Algorithm MD5).Hash.ToLowerInvariant()
if ($ActualMd5 -ne $ExpectedMd5) {
    Write-Error "MD5 mismatch for Bombay.osm.pbf (expected $ExpectedMd5, got $ActualMd5). BBBike refreshes weekly extracts; check CHECKSUM.txt and docs/data_sources.md before updating."
    exit 1
}
Write-Host "MD5 OK: $ActualMd5"

Write-Host "==> Running osrm-extract (-p /opt/car.lua)"
docker run --rm -v "${OsrmDir}:/data" $OsrmImage osrm-extract -p /opt/car.lua /data/Bombay.osm.pbf
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "==> Running osrm-partition"
docker run --rm -v "${OsrmDir}:/data" $OsrmImage osrm-partition /data/Bombay.osrm
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "==> Running osrm-customize"
docker run --rm -v "${OsrmDir}:/data" $OsrmImage osrm-customize /data/Bombay.osrm
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "==> Done. Start services with: docker compose up -d"
