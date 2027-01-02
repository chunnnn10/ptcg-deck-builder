<#
.SYNOPSIS
DEPRECATED manual VPS deployment helper.

.DESCRIPTION
DEPRECATED: hosts now auto-deploy with the pull-deploy timer (deploy/auto-deploy.md)
The old GitHub Actions SSH workflow was removed with the dead Singapore VPS.
See deploy/auto-deploy.md instead.

If a manual Windows/WSL sync is still required, set the following environment
variables before running this script:
  $env:VPS_HOST = 'your-vps.example.com'   # required
  $env:VPS_USER = 'deploy'                 # required
  $env:VPS_PORT = '22'                     # optional (default: 22)
  $env:VPS_PATH = '/opt/ptcg'              # optional (default: /opt/ptcg)
#>

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

Write-Warning 'DEPRECATED: .github/workflows/deploy.yml was removed. See deploy/auto-deploy.md for the pull-deploy timer.'

$ProjectRoot = Resolve-Path (Join-Path $PSScriptRoot '..')
Push-Location $ProjectRoot

try {
    if (-not (Get-Command wsl -ErrorAction SilentlyContinue)) {
        throw 'wsl is not available on this machine.'
    }

    if (-not (Get-Command ssh -ErrorAction SilentlyContinue)) {
        throw 'ssh is not available on this machine.'
    }

    $VpsHost = $env:VPS_HOST
    $VpsPort = if ($env:VPS_PORT) { $env:VPS_PORT } else { '22' }
    $VpsUser = $env:VPS_USER
    $VpsPath = if ($env:VPS_PATH) { $env:VPS_PATH } else { '/opt/ptcg' }

    if ([string]::IsNullOrWhiteSpace($VpsHost)) {
        throw 'Missing required environment variable: VPS_HOST (e.g. $env:VPS_HOST = "your-vps.example.com").'
    }
    if ([string]::IsNullOrWhiteSpace($VpsUser)) {
        throw 'Missing required environment variable: VPS_USER (e.g. $env:VPS_USER = "deploy").'
    }
    if ($VpsPort -notmatch '^\d+$') {
        throw "Invalid VPS_PORT environment variable: '$VpsPort' (must be numeric)."
    }

    $RsyncExcludes = @(
        '--exclude=.env'
        '--exclude=.env.local'
        '--exclude=.env.production'
        '--exclude=.git'
        '--exclude=.reasonix'
        '--exclude=.codex'
        '--exclude=/data/'
        '--exclude=__pycache__'
        '--exclude=.pytest_cache'
        '--exclude=.mypy_cache'
        '--exclude=.ruff_cache'
        '--exclude=node_modules'
        '--exclude=dist'
        '--exclude=build'
        '--exclude=*.pyc'
        '--exclude=*.dump'
        '--include=/backend/migrations/*.sql'
        '--exclude=*.sql'
        '--exclude=*.backup'
        '--exclude=*.zip'
        '--exclude=*.7z'
        '--exclude=*.tar'
        '--exclude=*.tar.gz'
    )

    $VpsTarget = "${VpsUser}@${VpsHost}:${VpsPath}/"

    Write-Host "[1/3] Syncing code to $VpsTarget"
    $RsyncArgs = @(
        'rsync'
        '-avz'
        '--delete'
        '--partial'
        '--checksum'
        '--info=progress2'
    ) + $RsyncExcludes + @(
        './'
        $VpsTarget
        '-e'
        "ssh -p $VpsPort"
    )
    & wsl @RsyncArgs
    if ($LASTEXITCODE -ne 0) {
        throw "rsync failed with exit code $LASTEXITCODE."
    }

    Write-Host "[2/3] Rebuilding web container on VPS"
    $RemoteRestart = "cd $VpsPath && docker compose --env-file .env.production -f docker-compose.prod.yml -f docker-compose.prod.local.yml up -d --build db ptcg-web"
    & ssh -p $VpsPort "$VpsUser@$VpsHost" $RemoteRestart
    if ($LASTEXITCODE -ne 0) {
        throw "remote restart failed with exit code $LASTEXITCODE."
    }

    Write-Host "[3/3] Verifying API"
    $RemoteCheck = 'for i in $(seq 1 60); do curl --max-time 8 -fsS http://127.0.0.1:5577/api/ready > /dev/null && exit 0; sleep 2; done; exit 1'
    & ssh -p $VpsPort "$VpsUser@$VpsHost" $RemoteCheck
    if ($LASTEXITCODE -ne 0) {
        throw "API verification failed with exit code $LASTEXITCODE."
    }

    Write-Host 'Deployment complete.'
}
finally {
    Pop-Location
}
