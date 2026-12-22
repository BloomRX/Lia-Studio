# Invocado somente pelo Job de homologa_janela.py. UI Automation limitada ao WebView.
param([Parameter(Mandatory=$true)][string]$Exe)
$ErrorActionPreference = 'Stop'
$root = (Get-Location).Path
if ($env:USERPROFILE -ne (Join-Path $root 'home') -or
    $env:LOCALAPPDATA -ne (Join-Path $root 'local') -or
    $env:LIA_PROJECTS_DIR -ne (Join-Path $root 'store') -or
    -not (Test-Path -LiteralPath (Join-Path $root 'bancada')) -or
    -not (Test-Path -LiteralPath (Join-Path $root 'bin\codex.exe')) -or
    [IO.Path]::GetFileName($Exe) -ne 'LiaStudio.exe') { exit 1 }

Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Drawing
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class Photo {
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] public static extern bool PostMessageW(IntPtr h, uint msg, IntPtr w, IntPtr l);
    [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr dc, uint flags);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out Rect r);
    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
    public struct Rect { public int Left, Top, Right, Bottom; }
}
'@
[void][Photo]::SetProcessDPIAware()
function Save-StudioFrame([string]$Name) {
    $rect = New-Object Photo+Rect
    if (-not [Photo]::GetWindowRect($handle, [ref]$rect)) { throw 'janela ausente' }
    $bitmap = New-Object Drawing.Bitmap ($rect.Right-$rect.Left),($rect.Bottom-$rect.Top)
    try {
        $graphics = [Drawing.Graphics]::FromImage($bitmap)
        try {
            $dc = $graphics.GetHdc()
            try {
                if (-not [Photo]::PrintWindow($handle, $dc, 2)) { throw 'captura indisponivel' }
            } finally { $graphics.ReleaseHdc($dc) }
        } finally { $graphics.Dispose() }
        $bitmap.Save((Join-Path (Split-Path $root -Parent) $Name), [Drawing.Imaging.ImageFormat]::Png)
    } finally { $bitmap.Dispose() }
}

function Wait-StudioElement($Parent, $Type, [string]$Pattern) {
    $condition = New-Object System.Windows.Automation.PropertyCondition (
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty, $Type)
    $until = [DateTime]::UtcNow.AddSeconds(20)
    do {
        if ($studio.HasExited) { throw 'janela encerrada' }
        foreach ($item in $Parent.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condition)) {
            if ($item.Current.Name -match $Pattern) { return $item }
        }
        Start-Sleep -Milliseconds 150
    } while ([DateTime]::UtcNow -lt $until)
    throw 'controle do WebView indisponivel'
}

# A janela herda o Job do PowerShell. O supervisor fecha somente esse Job.
$info = New-Object System.Diagnostics.ProcessStartInfo
$info.FileName = $Exe
$info.WorkingDirectory = $root
$info.UseShellExecute = $false
$info.CreateNoWindow = $true
$info.EnvironmentVariables['LIA_CONSENT_TRACE'] = '1'
$info.EnvironmentVariables['WEBVIEW2_USER_DATA_FOLDER'] = Join-Path $root 'webview'
$info.EnvironmentVariables['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = '--force-renderer-accessibility --disable-background-networking --disable-component-update'
$studio = [Diagnostics.Process]::Start($info)
$deadline = [DateTime]::UtcNow.AddSeconds(30)
do {
    Start-Sleep -Milliseconds 200
    $studio.Refresh()
    if ($studio.HasExited -or [DateTime]::UtcNow -gt $deadline) { exit 1 }
} until ($studio.MainWindowTitle -eq 'Lia Studio' -and $studio.MainWindowHandle -ne [IntPtr]::Zero)
$handle = $studio.MainWindowHandle
$window = [System.Windows.Automation.AutomationElement]::FromHandle($handle)
if ($window.Current.ProcessId -ne $studio.Id) { exit 1 }
$doc = Wait-StudioElement $window ([System.Windows.Automation.ControlType]::Document) 'In.cio .*Lia Studio'
$summary = Wait-StudioElement $doc ([System.Windows.Automation.ControlType]::Button) '^Usar conta existente$'
Save-StudioFrame 'pacote-abrir.png'
$expand = $null
if ($summary.TryGetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$expand)) {
    $expand.Expand()
} else {
    $summary.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
}
$card = Wait-StudioElement $doc ([System.Windows.Automation.ControlType]::Button) '^Codex.*Conta do Studio.*Usar conta existente$'
if (-not $card.Current.IsEnabled) { exit 1 }
try {
    $card.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
    [void](Wait-StudioElement $doc ([System.Windows.Automation.ControlType]::Text) 'Aguardando confirma.* do Windows')
    Save-StudioFrame 'pacote-gate.png'
} finally {
    # WM_CLOSE apenas ao HWND original do Studio, mesmo se estiver desabilitado
    # pela modal. O produto cancela o pedido antes de sair. Nunca operar o broker.
    [uint32]$owner = 0
    $sent = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
    if (-not [Photo]::GetWindowThreadProcessId($handle, [ref]$owner) -or
        $owner -ne $studio.Id -or $studio.HasExited -or
        -not [Photo]::PostMessageW($handle, 0x0010, [IntPtr]::Zero, [IntPtr]::Zero)) {
        throw 'janela do Studio indisponivel'
    }
    $exited = $studio.WaitForExit(20000)
    $end = if ($exited) { ([DateTimeOffset]$studio.ExitTime).ToUnixTimeMilliseconds() } else { 0 }
    $file = [IO.File]::Open((Join-Path $root 'tempos-studio'), [IO.FileMode]::CreateNew)
    try {
        $bytes = [Text.Encoding]::ASCII.GetBytes("$sent $end")
        $file.Write($bytes, 0, $bytes.Length)
    } finally { $file.Dispose() }
    if (-not $exited -or $studio.ExitCode -ne 0) {
        throw 'encerramento do Studio nao confirmado'
    }
}
exit 3
