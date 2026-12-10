$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$configPath = $env:FITBAUS_NARRATOR_CONFIG
if (-not $configPath) {
    $configPath = Join-Path $env:LOCALAPPDATA 'FitBaus\narrator.json'
}
$config = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
if (-not $config.distribution) {
    throw 'Active Narrator configuration has no WSL distribution.'
}
$destination = Join-Path $root 'assets\narrator\b1'
$staging = Join-Path ([System.IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString('N'))
$assets = [ordered]@{
    profile = 'B1-profile.json'
    reference_audio = 'B1_mature_british_male.wav'
    reference_text = 'B1-reference.txt'
}
New-Item -ItemType Directory -Path $staging | Out-Null
Push-Location $root
try {
    foreach ($key in $assets.Keys) {
        $value = $config.$key
        if (-not $value -or -not $value.StartsWith('/')) {
            throw "Invalid active Narrator path: $key"
        }
        $source = wsl.exe --distribution $config.distribution --exec wslpath -w $value
        if ($LASTEXITCODE -ne 0 -or -not $source -or @($source).Count -ne 1) {
            throw "Cannot resolve active Narrator asset: $key"
        }
        Copy-Item -LiteralPath $source.Trim() -Destination (Join-Path $staging $assets[$key])
    }
    py -3.12 -m transcriber.narrator_reference verify-reference --profile (Join-Path $staging $assets.profile) --audio (Join-Path $staging $assets.reference_audio) --text (Join-Path $staging $assets.reference_text)
    if ($LASTEXITCODE -ne 0) {
        throw 'Active B1 reference verification failed.'
    }
    foreach ($name in $assets.Values) {
        $target = Join-Path $destination $name
        if ((Test-Path -LiteralPath $target) -and
            (Get-FileHash -LiteralPath $target).Hash -ne (Get-FileHash -LiteralPath (Join-Path $staging $name)).Hash) {
            throw "Refusing to replace different repository asset: $name"
        }
    }
    New-Item -ItemType Directory -Path $destination -Force | Out-Null
    foreach ($name in $assets.Values) {
        $target = Join-Path $destination $name
        if (-not (Test-Path -LiteralPath $target)) {
            Copy-Item -LiteralPath (Join-Path $staging $name) -Destination $target
        }
    }
    py -3.12 -m transcriber.narrator_reference verify-reference --profile (Join-Path $destination $assets.profile) --audio (Join-Path $destination $assets.reference_audio) --text (Join-Path $destination $assets.reference_text)
    if ($LASTEXITCODE -ne 0) {
        throw 'Repository B1 reference verification failed.'
    }
    Write-Host 'Verified B1 reference exported to assets/narrator/b1. Review and commit the three assets.'
}
finally {
    Pop-Location
    Remove-Item -LiteralPath $staging -Recurse -Force
}
