param(
    [ValidateSet('prepare', 'bootstrap', 'up', 'stop', 'status')]
    [string]$Action = 'up'
)
$ErrorActionPreference = 'Stop'
$workspace = Split-Path -Parent $PSScriptRoot
$composePath = Join-Path $workspace 'compose.osrm.yaml'
$dataPath = Join-Path $workspace 'docker/osrm/data'

function Invoke-Docker {
    param([string[]]$DockerArgs)
    & docker @DockerArgs
    if ($LASTEXITCODE -ne 0) { throw "Docker command failed: $($DockerArgs -join ' ')" }
}

if ($Action -in @('prepare', 'bootstrap')) {
    $preparationLock = [System.Threading.Mutex]::new($false, 'Local\TravelWebOsrmPreparation')
    if (-not $preparationLock.WaitOne(0)) {
        $preparationLock.Dispose()
        throw 'Another OSRM preparation script is already running.'
    }
    try {
    New-Item -ItemType Directory -Path $dataPath -Force | Out-Null
    $pbfPath = Join-Path $dataPath 'vietnam.osm.pbf'
    $checksumPath = Join-Path $dataPath 'vietnam.osm.pbf.md5'
    if (-not (Test-Path -LiteralPath $pbfPath)) {
        $partialPath = "$pbfPath.partial"
        & curl.exe --fail --location --retry 3 --continue-at - --output $partialPath 'https://download.geofabrik.de/asia/vietnam-latest.osm.pbf'
        if ($LASTEXITCODE -ne 0) { throw 'Vietnam map download failed; partial download kept for resume.' }
        & curl.exe --fail --location --retry 3 --output $checksumPath 'https://download.geofabrik.de/asia/vietnam-latest.osm.pbf.md5'
        if ($LASTEXITCODE -ne 0) { throw 'Could not download map checksum.' }
        $expected = ((Get-Content -LiteralPath $checksumPath -Raw).Trim() -split '\s+')[0]
        if ((Get-FileHash -LiteralPath $partialPath -Algorithm MD5).Hash -ne $expected) {
            throw 'Map checksum mismatch. Partial data retained; do not build from it.'
        }
        Move-Item -LiteralPath $partialPath -Destination $pbfPath
    } else {
        if (-not (Test-Path -LiteralPath $checksumPath)) { throw 'Existing map has no checksum file.' }
        $expected = ((Get-Content -LiteralPath $checksumPath -Raw).Trim() -split '\s+')[0]
        if ((Get-FileHash -LiteralPath $pbfPath -Algorithm MD5).Hash -ne $expected) { throw 'Existing map checksum mismatch.' }
    }
    # Build sequentially, without restricting geographic coverage or Docker resources.
    foreach ($mode in @('motorbike', 'car', 'walking', 'bicycle')) {
        $running = @(& docker ps --filter 'label=com.docker.compose.project=travel-web-osrm' `
            --filter "label=com.docker.compose.service=prepare-$mode" --format '{{.ID}}')
        if ($LASTEXITCODE -ne 0) { throw 'Could not inspect running preparation containers.' }
        if ($running.Count -gt 0) {
            Write-Output "Waiting for the existing $mode graph preparation: $($running -join ', ')"
            $codes = @(& docker wait @running)
            if ($LASTEXITCODE -ne 0 -or @($codes | Where-Object { $_ -ne '0' }).Count -gt 0) {
                throw "Existing $mode preparation failed. Its data has been retained."
            }
        }
        Invoke-Docker -DockerArgs @('compose', '-f', $composePath, 'run', '--rm', "prepare-$mode")
    }
    if ($Action -eq 'bootstrap') {
        Invoke-Docker -DockerArgs @('compose', '-f', $composePath, 'up', '-d', 'car', 'motorbike', 'walking', 'bicycle')
        $python = Join-Path $workspace '.venv/Scripts/python.exe'
        if (-not (Test-Path -LiteralPath $python)) { $python = 'python' }
        $ready = $false
        for ($attempt = 0; $attempt -lt 12; $attempt++) {
            & $python -B (Join-Path $PSScriptRoot 'check_osrm.py')
            if ($LASTEXITCODE -eq 0) { $ready = $true; break }
            Start-Sleep -Seconds 5
        }
        if (-not $ready) { throw 'OSRM servers started but the live routing check did not pass.' }
        Write-Output 'All four Vietnam routing graphs are ready and checked.'
    }
    } finally {
        $preparationLock.ReleaseMutex()
        $preparationLock.Dispose()
    }
} elseif ($Action -eq 'up') {
    Invoke-Docker -DockerArgs @('compose', '-f', $composePath, 'up', '-d', 'car', 'motorbike', 'walking', 'bicycle')
} elseif ($Action -eq 'stop') {
    Invoke-Docker -DockerArgs @('compose', '-f', $composePath, 'stop')
} else {
    Invoke-Docker -DockerArgs @('compose', '-f', $composePath, 'ps', '-a')
}
