# Abre o Studio do worktree atual com dados de previa separados.
[CmdletBinding()]
param([string]$PythonExecutable)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
if (-not $PythonExecutable) {
    $PythonExecutable = Join-Path $root '.venv\Scripts\python.exe'
}
if (-not (Test-Path -LiteralPath $PythonExecutable -PathType Leaf)) {
    throw 'Informe -PythonExecutable com o caminho de um Python existente que tenha pywebview, ou use a .venv deste worktree.'
}
$python = (Get-Item -LiteralPath $PythonExecutable).FullName
if ([IO.Path]::GetExtension($python) -ine '.exe') {
    throw 'Informe o caminho de um executavel Python para Windows (.exe).'
}

$hasher = [Security.Cryptography.SHA256]::Create()
try {
    $key = [BitConverter]::ToString($hasher.ComputeHash([Text.Encoding]::UTF8.GetBytes($root.ToUpperInvariant())))
    $key = $key.Replace('-', '').Substring(0, 24)
} finally {
    $hasher.Dispose()
}

$localAppData = [Environment]::GetFolderPath('LocalApplicationData')
if (-not $localAppData) { throw 'LocalAppData indisponivel para o perfil de previa.' }
$parent = $localAppData
foreach ($name in @('LiaStudioPreview', $key, 'projects')) {
    $folder = Join-Path $parent $name
    if (-not (Test-Path -LiteralPath $folder)) {
        [void][IO.Directory]::CreateDirectory($folder)
    }
    $item = Get-Item -LiteralPath $folder -Force
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Perfil de previa recusado. Use uma pasta local sem links ou redirecionamentos: $folder"
    }
    $parent = $item.FullName
}

$start = New-Object Diagnostics.ProcessStartInfo
$start.FileName = $python
$start.Arguments = 'desktop.py'
$start.WorkingDirectory = $root
$start.UseShellExecute = $false
$start.CreateNoWindow = $true
foreach ($name in @($start.EnvironmentVariables.Keys)) {
    if ($name -like 'WEBVIEW2_*') { $start.EnvironmentVariables.Remove($name) }
}
$start.EnvironmentVariables['HOST'] = '127.0.0.1'
$start.EnvironmentVariables['LIA_PROJECTS_DIR'] = $parent
Write-Host "Lia Studio - previa isolada. Projetos em $parent"
$process = [Diagnostics.Process]::Start($start)
try {
    $process.WaitForExit()
    if ($process.ExitCode -ne 0) { throw "O Studio encerrou com codigo $($process.ExitCode)." }
} finally {
    $process.Dispose()
}
