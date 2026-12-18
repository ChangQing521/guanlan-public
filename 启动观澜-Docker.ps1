$ErrorActionPreference = 'Stop'

$projectRoot = $PSScriptRoot
$dockerDesktop = 'C:\Program Files\Docker\Docker\Docker Desktop.exe'
$runtimeRoots = @(
  (Join-Path $env:LOCALAPPDATA 'Docker\run'),
  (Join-Path $env:LOCALAPPDATA 'docker-secrets-engine')
)

function Test-DockerEngine {
  $previousErrorAction = $ErrorActionPreference
  $ErrorActionPreference = 'Continue'
  try {
    & docker info --format '{{.ServerVersion}}' 2>$null | Out-Null
    return $LASTEXITCODE -eq 0
  }
  finally {
    $ErrorActionPreference = $previousErrorAction
  }
}

function Reset-DockerRuntimeSockets {
  Get-Process -Name 'Docker Desktop', 'com.docker.backend', 'docker' -ErrorAction SilentlyContinue |
    Stop-Process -Force -ErrorAction SilentlyContinue
  wsl --shutdown
  Start-Sleep -Seconds 2

  $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
  foreach ($runtimeRoot in $runtimeRoots) {
    if (-not (Test-Path -LiteralPath $runtimeRoot)) {
      New-Item -ItemType Directory -Path $runtimeRoot -Force | Out-Null
      continue
    }

    $parent = Split-Path -Parent $runtimeRoot
    $leaf = Split-Path -Leaf $runtimeRoot
    $staleRoot = Join-Path $parent "$leaf-stale-$stamp"
    [System.IO.Directory]::Move($runtimeRoot, $staleRoot)
    New-Item -ItemType Directory -Path $runtimeRoot | Out-Null
  }
}

if (-not (Test-DockerEngine)) {
  Write-Host 'Recovering Docker Desktop runtime...' -ForegroundColor Cyan
  Reset-DockerRuntimeSockets
  Start-Process -FilePath $dockerDesktop -WindowStyle Hidden

  $ready = $false
  for ($attempt = 1; $attempt -le 45; $attempt++) {
    Start-Sleep -Seconds 2
    if (Test-DockerEngine) {
      $ready = $true
      break
    }
  }

  if (-not $ready) {
    throw 'Docker Desktop did not start within 90 seconds. Check its logs.'
  }
}

Push-Location $projectRoot
try {
  Write-Host 'Starting Guanlan containers...' -ForegroundColor Cyan
  & docker compose up -d --build
  if ($LASTEXITCODE -ne 0) {
    throw "docker compose failed with exit code $LASTEXITCODE."
  }

  # Docker Desktop can occasionally miss the first published-port attachment
  # after its runtime has been recovered. Recreate only the web container so
  # localhost:3333 is guaranteed to be attached.
  & docker compose up -d --force-recreate web
  if ($LASTEXITCODE -ne 0) {
    throw "web container recreation failed with exit code $LASTEXITCODE."
  }
}
finally {
  Pop-Location
}

Start-Process 'http://localhost:3333/'
Write-Host 'Guanlan is ready: http://localhost:3333/' -ForegroundColor Green
