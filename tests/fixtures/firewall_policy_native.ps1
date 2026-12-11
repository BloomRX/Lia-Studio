# Optional Windows owner test. Exercise the real NetSecurity provider without launching an agent or a listener.
[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$principal = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (!$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'A homologacao real exige um terminal administrativo do proprietario.'
}
$prepare = Join-Path $PSScriptRoot '..\..\tools\Prepare-Unattended.ps1'
# Keep this fixture under Program Files so ordinary workers cannot swap its executable or directories.
$base = [Environment]::GetFolderPath([Environment+SpecialFolder]::ProgramFiles)
$nonce = [Guid]::NewGuid().ToString('N')
$root = Join-Path $base "LiaFirewallFixture-$nonce"
$folders = @($root)
foreach ($part in @('LiaStudio', 'diagnostics', 'uba', ($nonce + $nonce))) {
    $folders += Join-Path $folders[-1] $part
}
$program = Join-Path $folders[-1] 'UbaCli.exe'
$made = @()
$copied = $false
$attempted = $false
function Confirm-State([string]$action, [string]$expected) {
    $rows = @((& $prepare -Program $program -Action $action) | ConvertFrom-Json)
    if ($rows.Count -ne 1 -or $rows[0].Program -ne $program -or
        $rows[0].State -ne $expected -or $rows[0].Local -ne $expected) {
        throw "Resultado inesperado do Firewall em $action para $program."
    }
}
try {
    foreach ($folder in $folders) {
        $null = New-Item -ItemType Directory -Path $folder -ErrorAction Stop
        $made += $folder
    }
    [IO.File]::Copy((Join-Path ([Environment]::SystemDirectory) 'where.exe'), $program, $false)
    $copied = $true
    Confirm-State Inspect missing
    $attempted = $true
    Confirm-State Apply prepared
    Confirm-State Inspect prepared
    Confirm-State Apply prepared
} finally {
    if ($attempted) {
        # On a policy conflict keep the path and report it for review. Never remove a foreign rule.
        try {
            Confirm-State Remove missing
            Confirm-State Inspect missing
        } catch {
            throw "Confira a regra e a fixture preservada em $root. $($_.Exception.Message)"
        }
    }
    if ($copied) { [IO.File]::Delete($program) }
    for ($i = $made.Count - 1; $i -ge 0; $i--) {
        [IO.Directory]::Delete($made[$i], $false)
    }
}
[pscustomobject]@{applied=$true; idempotent=$true; removed=$true; fixture_removed=!(Test-Path -LiteralPath $root)} |
    ConvertTo-Json -Compress
