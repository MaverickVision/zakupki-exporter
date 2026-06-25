param(
    [string]$OutputDir = "",
    [string]$PythonSource = ""
)

$ErrorActionPreference = "Stop"

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$distRoot = Join-Path $projectRoot "dist"
if ([string]::IsNullOrWhiteSpace($OutputDir)) {
    $OutputDir = Join-Path $distRoot "zakupki-exporter-portable"
}

$resolvedDistRoot = [System.IO.Path]::GetFullPath($distRoot)
$resolvedOutputDir = [System.IO.Path]::GetFullPath($OutputDir)
if (-not $resolvedOutputDir.StartsWith($resolvedDistRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "OutputDir must be inside $resolvedDistRoot"
}

function Resolve-PythonRuntime {
    param([string]$Source)

    $sources = @()
    if (-not [string]::IsNullOrWhiteSpace($Source)) {
        $sources += $Source
    }
    if ($env:ZAKUPKI_PORTABLE_PYTHON) {
        $sources += $env:ZAKUPKI_PORTABLE_PYTHON
    }
    $sources += (Join-Path $projectRoot "runtime\python")
    if ($env:ZAKUPKI_PYTHON) {
        $sources += $env:ZAKUPKI_PYTHON
    }
    $pythonCommand = Get-Command python -ErrorAction SilentlyContinue
    if ($pythonCommand -and $pythonCommand.Source) {
        $sources += $pythonCommand.Source
    }

    foreach ($candidate in $sources) {
        if ([string]::IsNullOrWhiteSpace($candidate)) {
            continue
        }
        $candidatePath = [System.IO.Path]::GetFullPath($candidate)
        if (Test-Path -LiteralPath $candidatePath -PathType Leaf) {
            $candidatePath = Split-Path -Parent $candidatePath
        }
        $pythonExe = Join-Path $candidatePath "python.exe"
        if (Test-Path -LiteralPath $pythonExe -PathType Leaf) {
            return $candidatePath
        }
    }

    throw "Python runtime not found. Pass -PythonSource <path-to-python-folder-or-python.exe>."
}

if (Test-Path -LiteralPath $resolvedOutputDir) {
    Remove-Item -LiteralPath $resolvedOutputDir -Recurse -Force
}
New-Item -ItemType Directory -Path $resolvedOutputDir | Out-Null

$items = @("app", "web", "run.ps1", "start.bat", "README.md")
foreach ($item in $items) {
    Copy-Item -LiteralPath (Join-Path $projectRoot $item) -Destination (Join-Path $resolvedOutputDir $item) -Recurse -Force
}

$runtimeParent = Join-Path $resolvedOutputDir "runtime"
New-Item -ItemType Directory -Path $runtimeParent -Force | Out-Null
$pythonRuntime = Resolve-PythonRuntime -Source $PythonSource
Copy-Item -LiteralPath $pythonRuntime -Destination (Join-Path $runtimeParent "python") -Recurse -Force

Get-ChildItem -LiteralPath $resolvedOutputDir -Recurse -Directory -Filter "__pycache__" |
    Remove-Item -Recurse -Force

$portablePython = Join-Path $resolvedOutputDir "runtime\python\python.exe"
& $portablePython -m app.main --help | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "Portable Python failed to run app.main --help."
}

Write-Host "Portable build created:"
Write-Host $resolvedOutputDir
