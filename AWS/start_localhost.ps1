param(
    [ValidateRange(1, 65535)]
    [int]$Port = 8765,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$appDirectory = Split-Path -Parent $MyInvocation.MyCommand.Path
$serverPath = Join-Path $appDirectory "web_server.py"

$arguments = @($serverPath, "--port", $Port)
if ($NoBrowser) {
    $arguments += "--no-browser"
}

Write-Host "Starting AI Coding Agent at http://127.0.0.1:$Port"
python @arguments
git 