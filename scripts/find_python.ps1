[CmdletBinding()]
param(
    [string[]]$Python = @(),
    [switch]$All,
    [switch]$Json
)

$ErrorActionPreference = "Stop"
$checkScript = Join-Path $PSScriptRoot "check_env.py"
$candidates = [System.Collections.Generic.List[string]]::new()

function Add-Candidate {
    param([AllowNull()][string]$Path)

    if ([string]::IsNullOrWhiteSpace($Path)) {
        return
    }
    $expanded = [Environment]::ExpandEnvironmentVariables($Path.Trim().Trim('"'))
    if (-not (Test-Path -LiteralPath $expanded -PathType Leaf)) {
        return
    }
    $resolved = [IO.Path]::GetFullPath($expanded)
    if (-not $candidates.Contains($resolved)) {
        $candidates.Add($resolved)
    }
}

Add-Candidate $env:DXF_SKILL_PYTHON
foreach ($item in $Python) {
    Add-Candidate $item
}

$explicitOnly = $candidates.Count -gt 0
if (-not $explicitOnly) {
    $pyLauncher = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($pyLauncher) {
        try {
            $active = & $pyLauncher.Source -3 -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0) {
                Add-Candidate ($active | Select-Object -Last 1)
            }
        }
        catch {
            # Store aliases and other non-runnable launchers are ignored.
        }
        try {
            $installed = & $pyLauncher.Source -0p 2>$null
            foreach ($line in @($installed)) {
                if ($line -match "([A-Za-z]:\\.*?python\.exe)") {
                    Add-Candidate $Matches[1]
                }
            }
        }
        catch {
            # Continue with direct executable candidates.
        }
    }

    Get-Command python.exe -CommandType Application -All -ErrorAction SilentlyContinue |
        ForEach-Object { Add-Candidate $_.Source }

    $patterns = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python*\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Python\pythoncore-*\python.exe"),
        (Join-Path $env:ProgramFiles "Python*\python.exe"),
        "C:\Python*\python.exe"
    )
    if (${env:ProgramFiles(x86)}) {
        $patterns += (Join-Path ${env:ProgramFiles(x86)} "Python*\python.exe")
    }
    foreach ($pattern in $patterns) {
        Get-ChildItem -Path $pattern -File -ErrorAction SilentlyContinue |
            ForEach-Object { Add-Candidate $_.FullName }
    }
}

$usable = [System.Collections.Generic.List[object]]::new()
$rejected = [System.Collections.Generic.List[object]]::new()
foreach ($candidate in $candidates) {
    try {
        $raw = & $candidate $checkScript --json 2>$null
    }
    catch {
        $rejected.Add([pscustomobject]@{
            python = $candidate
            reason = "could not execute"
        })
        continue
    }
    if ($LASTEXITCODE -ne 0) {
        $reason = "environment check failed"
        try {
            $failedReport = ($raw -join "`n") | ConvertFrom-Json
            $missing = @(
                $failedReport.dependencies |
                    Where-Object { -not $_.ok } |
                    ForEach-Object { $_.distribution }
            )
            if ($missing.Count -gt 0) {
                $reason = "missing " + ($missing -join ", ")
            }
        }
        catch {
            # Keep the generic reason when the candidate emits non-JSON output.
        }
        $rejected.Add([pscustomobject]@{
            python = $candidate
            reason = $reason
        })
        continue
    }
    try {
        $report = ($raw -join "`n") | ConvertFrom-Json
    }
    catch {
        continue
    }
    $usable.Add([pscustomobject]@{
        python = $candidate
        ok = [bool]$report.ok
        version = [string]$report.python.version
    })
    if (-not $All) {
        break
    }
}

if ($usable.Count -eq 0) {
    if ($rejected.Count -gt 0) {
        foreach ($item in $rejected) {
            [Console]::Error.WriteLine(
                ("[X] Python found but environment is incomplete: {0} ({1})" -f
                    $item.python, $item.reason)
            )
            [Console]::Error.WriteLine(
                ("    Install dependencies with: `"{0}`" -m pip install -r `"{1}`"" -f
                    $item.python,
                    (Join-Path (Split-Path -Parent $PSScriptRoot) "requirements.txt"))
            )
        }
    } else {
        [Console]::Error.WriteLine(
            "[X] No Python 3.9+ interpreter found. Install Python or set DXF_SKILL_PYTHON."
        )
    }
    exit 1
}

if ($Json) {
    $value = if ($All) { $usable.ToArray() } else { $usable[0] }
    $value | ConvertTo-Json -Depth 5 -Compress
} else {
    $usable | ForEach-Object { $_.python }
}
