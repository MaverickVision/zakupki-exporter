param(
    [string]$HostName = "127.0.0.1",
    [int]$Port = 8765,
    [switch]$OpenBrowser,
    [switch]$AutoPort
)

$ErrorActionPreference = "Stop"

$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $scriptRoot

function Test-PythonCandidate {
    param(
        [Parameter(Mandatory = $true)][string]$Command,
        [string[]]$Arguments = @()
    )

    if ([string]::IsNullOrWhiteSpace($Command)) {
        return $false
    }

    $looksLikePath = $Command.Contains("\") -or $Command.Contains("/") -or [System.IO.Path]::IsPathRooted($Command)
    if ($looksLikePath) {
        if (-not (Test-Path -LiteralPath $Command -PathType Leaf)) {
            return $false
        }
    } elseif (-not (Get-Command $Command -ErrorAction SilentlyContinue)) {
        return $false
    }

    try {
        & $Command @Arguments -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" | Out-Null
        return $LASTEXITCODE -eq 0
    } catch {
        return $false
    }
}

$candidates = @()
$candidates += [pscustomobject]@{
    Command = Join-Path $scriptRoot "runtime\python\python.exe"
    Arguments = @()
}
$candidates += [pscustomobject]@{
    Command = Join-Path $scriptRoot "dist\zakupki-exporter-portable\runtime\python\python.exe"
    Arguments = @()
}

if ($env:ZAKUPKI_PYTHON) {
    $candidates += [pscustomobject]@{
        Command = $env:ZAKUPKI_PYTHON
        Arguments = @()
    }
}

$candidates += [pscustomobject]@{
    Command = "python"
    Arguments = @()
}
$candidates += [pscustomobject]@{
    Command = "py"
    Arguments = @("-3")
}

$selected = $null
foreach ($candidate in $candidates) {
    if (Test-PythonCandidate -Command $candidate.Command -Arguments $candidate.Arguments) {
        $selected = $candidate
        break
    }
}

if (-not $selected) {
    Write-Host "Python 3.11+ was not found."
    Write-Host "Use the portable build with runtime\python\python.exe, install Python, or set ZAKUPKI_PYTHON."
    exit 1
}

$serverArgs = @("-m", "app.main", "--host", $HostName, "--port", [string]$Port)
if ($OpenBrowser) {
    $serverArgs += "--open-browser"
}
if ($AutoPort) {
    $serverArgs += "--auto-port"
}

$pythonCommand = $selected.Command
$pythonArgs = @($selected.Arguments)
& $pythonCommand @pythonArgs @serverArgs
exit $LASTEXITCODE
