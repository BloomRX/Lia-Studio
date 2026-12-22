# Invocado somente pelo Job de homologa_janela.py. UI Automation limitada ao WebView.
param([Parameter(Mandatory=$true)][string]$Exe, [switch]$FecharCedo)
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

function Read-StudioEvents {
    # O proprio Studio registra mudancas de visibilidade por PID, nascimento
    # e HWND novo. Nenhuma consulta de texto, imagem ou UIA no broker.
    $path = Join-Path $root 'consentimento.jsonl'
    if (-not [IO.File]::Exists($path)) { return }
    $file = Get-Item -LiteralPath $path
    if ($file.Length -gt 65536 -or ($file.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'registro invalido'
    }
    $raw = Get-Content -LiteralPath $path -Encoding ASCII -Raw
    if ($raw) {
        $lines = $raw -split "`n"
        for ($i = 0; $i -lt $lines.Length - 1; $i++) {
            $lines[$i] | ConvertFrom-Json
        }
    }
}

function Wait-StudioConsent {
    $clock = [Diagnostics.Stopwatch]::StartNew()
    do {
        if ($studio.HasExited) { throw 'janela encerrada' }
        $created = $null
        $visible = $false
        foreach ($row in Read-StudioEvents) {
            switch ($row.evento) {
                'criado' { $created = [long]$row.utc_ms }
                'janela_visivel' { $visible = $true }
                'janela_ausente' { $visible = $false }
                'inventario_indisponivel' { $visible = $false }
                'estado_final' { throw 'operacao ja encerrada' }
                'thread_fim' { throw 'pedido encerrado' }
            }
        }
        if ($created) {
            if ($FecharCedo) {
                if ([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() -ge ($created + 200)) { return }
            } elseif ($visible) { return }
        }
        Start-Sleep -Milliseconds 10
    } while ($clock.Elapsed.TotalSeconds -lt 15)
    throw 'pedido do Windows nao observado'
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
    if (-not $FecharCedo) {
        [void](Wait-StudioElement $doc ([System.Windows.Automation.ControlType]::Text) 'Aguardando confirma.* do Windows')
        Save-StudioFrame 'pacote-gate.png'
    }
} finally {
    Wait-StudioConsent
    # WM_CLOSE apenas ao HWND original do Studio.
    [uint32]$owner = 0
    $sent = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
    if (-not [Photo]::GetWindowThreadProcessId($handle, [ref]$owner) -or
        $owner -ne $studio.Id -or $studio.HasExited -or
        -not [Photo]::PostMessageW($handle, 0x0010, [IntPtr]::Zero, [IntPtr]::Zero)) {
        throw 'janela do Studio indisponivel'
    }
    # A captura nao deve atrasar o envio na variante de 200 ms.
    if ($FecharCedo -and -not $studio.HasExited -and
        [Photo]::GetWindowThreadProcessId($handle, [ref]$owner) -and $owner -eq $studio.Id) {
        Save-StudioFrame 'pacote-gate.png'
    }
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $warned = $false
    while (-not $studio.WaitForExit(100) -and $clock.Elapsed.TotalSeconds -lt 20) {
        if ((Read-StudioEvents).evento -contains 'aviso') {
            $warned = $true
            # O evento antecede a MessageBox do Studio. Nao confirme o aviso.
            # Use apenas o processo iniciado por esta bancada, pelo handle.
            if (-not $studio.WaitForExit(250)) { $studio.Kill() }
            [void]$studio.WaitForExit(3000)
            break
        }
    }
    $exited = $studio.HasExited
    $end = if ($exited) { ([DateTimeOffset]$studio.ExitTime).ToUnixTimeMilliseconds() } else { 0 }
    $file = [IO.File]::Open((Join-Path $root 'tempos-studio'), [IO.FileMode]::CreateNew)
    try {
        $bytes = [Text.Encoding]::ASCII.GetBytes("$sent $end")
        $file.Write($bytes, 0, $bytes.Length)
    } finally { $file.Dispose() }
    if ($warned -or -not $exited -or $studio.ExitCode -ne 0) {
        throw 'encerramento do Studio nao confirmado'
    }
}
exit 3
