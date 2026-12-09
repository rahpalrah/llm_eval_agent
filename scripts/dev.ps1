<#
.SYNOPSIS  Makefile-equivalent for EvalPlane. Usage: ./scripts/dev.ps1 <up|down|test|lint|migrate|bootstrap> [-Project name]
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory, Position = 0)] [ValidateSet('up', 'down', 'test', 'lint', 'migrate', 'bootstrap')] [string] $Command,
    [string] $Project = 'local-dev',
    [int] $Port = 8000,
    [switch] $Volumes
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path $PSScriptRoot -Parent
Set-Location $Root

function Invoke-Native {
    param([Parameter(ValueFromRemainingArguments)] [string[]] $Arguments)
    $exe, $rest = $Arguments
    & $exe @rest
    if ($LASTEXITCODE -ne 0) { throw "$exe failed with exit code $LASTEXITCODE" }
}

function New-RandomSecret([int] $Bytes = 32) {
    $b = New-Object byte[] $Bytes
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
    [Convert]::ToBase64String($b).Replace('+', '-').Replace('/', '_')   # URL-safe base64 == valid Fernet key at 32 bytes
}

function Initialize-Env {
    # Creates .env (git-ignored) with generated local secrets the first time.
    if (Test-Path .env) { return }
    @(
        "EVALPLANE_BOOTSTRAP_TOKEN=$(New-RandomSecret 24)",
        "EVALPLANE_SECRET_KEY=$(New-RandomSecret 32)",
        "EVALPLANE_PORT=$Port"
    ) | Set-Content -Path .env -Encoding ascii
    Write-Host 'created .env with generated local secrets'
}

function Get-EnvValue([string] $Name) {
    $line = Get-Content .env | Where-Object { $_ -like "$Name=*" } | Select-Object -First 1
    if (-not $line) { throw "$Name missing from .env" }
    $line.Substring($Name.Length + 1)
}

switch ($Command) {
    'up' {
        Initialize-Env
        Invoke-Native docker compose up --build --wait -d
        Write-Host "API: http://127.0.0.1:$(Get-EnvValue 'EVALPLANE_PORT')   docs: /docs   next: ./scripts/dev.ps1 bootstrap"
    }
    'down' {
        if ($Volumes) { Invoke-Native docker compose down --volumes --remove-orphans }
        else { Invoke-Native docker compose down --remove-orphans }
    }
    'migrate' {
        Initialize-Env
        Invoke-Native docker compose run --rm migrate
    }
    'lint' {
        $paths = 'engine', 'api', 'sdk/python', 'ci', 'tests', 'scripts' | Where-Object { Test-Path $_ }
        Invoke-Native python -m ruff check @paths
        Invoke-Native python -m ruff format --check @paths
    }
    'test' {
        if (Test-Path engine) { Invoke-Native python -m pytest engine -q }
        if (Test-Path api/tests) {
            if (-not $env:DATABASE_URL) {
                Initialize-Env
                Invoke-Native docker compose up -d --wait db
                $env:DATABASE_URL = 'postgresql://evalplane:evalplane-local@127.0.0.1:55432/evalplane'
                Write-Host "using compose db on 127.0.0.1:55432 (set DATABASE_URL to override)"
            }
            Push-Location api; try { Invoke-Native python -m app.migrate; Invoke-Native python -m pytest -q } finally { Pop-Location }
        }
        if (Test-Path sdk/python) { Invoke-Native python -m pytest sdk/python -q }
        if (Test-Path sdk/js/package.json) { Push-Location sdk/js; try { Invoke-Native node --test } finally { Pop-Location } }
    }
    'bootstrap' {
        # Creates the first project + admin key via POST /v1/projects using the bootstrap token.
        Initialize-Env
        $base = "http://127.0.0.1:$(Get-EnvValue 'EVALPLANE_PORT')"
        $token = Get-EnvValue 'EVALPLANE_BOOTSTRAP_TOKEN'
        $resp = Invoke-RestMethod -Method Post -Uri "$base/v1/projects" -ContentType 'application/json' `
            -Headers @{ Authorization = "Bearer $token" } -Body (@{ name = $Project } | ConvertTo-Json)
        $json = $resp | ConvertTo-Json -Depth 8 -Compress
        $m = [regex]::Match($json, 'ep_live_[A-Za-z0-9_\-]+')   # shape-agnostic: find the one-time key in the response
        if (-not $m.Success) { throw "No ep_live_ key found in response: $json" }
        Write-Host "project '$Project' created. API key (shown once): $($m.Value)"
        Write-Host "smoke: python tests/deployment_smoke.py --base-url $base --api-key $($m.Value)"
    }
}
