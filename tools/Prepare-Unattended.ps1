# Owner-side preparation for dedicated, local-only Studio executable copies.
# No elevation, execution-policy override, agent launch or outbound rule here.
[CmdletBinding(DefaultParameterSetName='Program')]
param(
    [Parameter(Mandatory,ParameterSetName='Program')][string[]] $Program,
    [Parameter(Mandatory,ParameterSetName='Plan')][string] $PlanFile,
    [ValidateSet('Inspect','Apply','Remove')][string] $Action = 'Inspect'
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Import-Module (Join-Path ([Environment]::SystemDirectory) 'WindowsPowerShell\v1.0\Modules\NetSecurity\NetSecurity.psd1')
$groupName = 'Lia Studio local development'
if ($PSCmdlet.ParameterSetName -eq 'Plan') {
    $manifest = Get-Item -LiteralPath $PlanFile
    if ($manifest.Length -gt 262144 -or $manifest.PSIsContainer) { throw 'Relatório de preparação inválido.' }
    $report = Get-Content -LiteralPath $manifest.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($report.schema -ne 1 -or $report.coordinator_bind -ne '127.0.0.1' -or $report.firewall -isnot [array]) {
        throw 'Relatório de preparação incompatível.'
    }
    $Program = @(foreach ($row in $report.firewall) {
        if ($row.program -isnot [string] -or !$row.program) { throw 'Executável inválido no relatório.' }
        $row.program
    })
    if (!$Program.Count) { Write-Output '[]'; return }
}
$sha = [Security.Cryptography.SHA256]::Create()
try {
    $plan = @(foreach ($entry in ($Program | Sort-Object -Unique)) {
        if ($entry -notmatch '^[A-Za-z]:\\' -or $entry -match '[\x00-\x1f*?%]|(?:^|\\)\.\.(?:\\|$)') {
            throw 'Informe um caminho local absoluto da cópia privada do Studio.'
        }
        $file = [IO.Path]::GetFullPath($entry)
        if ($file -notmatch '\\unreal_worker\\[0-9a-f]{24}-[0-9a-f]{8}\\ue\\Engine\\Binaries\\Win64\\UnrealEditor(-Cmd)?\.exe$' -and
            $file -notmatch '\\LiaStudio\\diagnostics\\uba\\[0-9a-f]{64}\\UbaCli\.exe$') {
            throw 'A preparação aceita somente cópias privadas da engine ou do diagnóstico UBA.'
        }
        # Removal can also retire a rule whose temporary file has gone away.
        if ($Action -ne 'Remove' -and !(Test-Path -LiteralPath $file -PathType Leaf)) {
            throw 'O executável privado ainda não foi preparado.'
        }
        for ($node = $file; $node; $node = [IO.Path]::GetDirectoryName($node)) {
            if ((Test-Path -LiteralPath $node) -and
                ([IO.File]::GetAttributes($node) -band [IO.FileAttributes]::ReparsePoint)) {
                throw 'A preparação recusou um caminho redirecionado.'
            }
        }
        $hash = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($file.ToUpperInvariant()))).Replace('-','')
        [pscustomobject]@{Program=$file; Name=('LiaStudio-LocalOnly-'+$hash)}
    })
} finally { $sha.Dispose() }

function Get-PreparationState($item, $store, $index) {
    # Also detect a colliding name outside the managed group.
    $entry = @(if ($null -eq $index) { Get-NetFirewallRule -PolicyStore $store | Where-Object Name -eq $item.Name }
               elseif ($index.ContainsKey($item.Name)) { $index[$item.Name] })
    if (!$entry.Count) { return 'missing' }
    if ($entry.Count -ne 1 -or $entry[0].Group -ne $groupName -or $entry[0].Enabled -ne 'True' -or
        $entry[0].Direction -ne 'Inbound' -or $entry[0].Action -ne 'Block' -or $entry[0].Profile -ne 'Any') {
        return 'conflict'
    }
    $app = $entry[0] | Get-NetFirewallApplicationFilter
    $port = $entry[0] | Get-NetFirewallPortFilter
    $address = $entry[0] | Get-NetFirewallAddressFilter
    $interface = $entry[0] | Get-NetFirewallInterfaceFilter
    $type = $entry[0] | Get-NetFirewallInterfaceTypeFilter
    $service = $entry[0] | Get-NetFirewallServiceFilter
    $security = $entry[0] | Get-NetFirewallSecurityFilter
    if ($app.Program -ne $item.Program -or $port.Protocol -ne 'Any' -or $port.LocalPort -ne 'Any' -or
        $port.RemotePort -ne 'Any' -or $address.LocalAddress -ne 'Any' -or $address.RemoteAddress -ne 'Any' -or
        ($app.Package -and $app.Package -ne 'Any') -or $service.Service -ne 'Any' -or
        $interface.InterfaceAlias -ne 'Any' -or $type.InterfaceType -ne 'Any' -or
        $security.LocalUser -ne 'Any' -or $security.RemoteUser -ne 'Any' -or $security.RemoteMachine -ne 'Any' -or
        $security.Authentication -ne 'NotRequired' -or $security.Encryption -ne 'NotRequired' -or
        $entry[0].Platform -or $entry[0].LocalOnlyMapping -eq $true -or $entry[0].LooseSourceMapping -eq $true) {
        return 'conflict'
    }
    if ($store -eq 'ActiveStore') {
        $statuses = @($entry[0].EnforcementStatus)
        if ('Enforced' -notin $statuses -or @($statuses | Where-Object { $_ -notin 'Enforced','ProfileInactive' }).Count) {
            return 'inactive'
        }
    }
    return 'prepared'
}

function Invoke-Preparation($plan, $action, [bool]$administrator) {
    $active = Get-NetFirewallRule -PolicyStore ActiveStore | Group-Object -Property Name -AsHashTable -AsString
    $persistent = Get-NetFirewallRule -PolicyStore PersistentStore | Group-Object -Property Name -AsHashTable -AsString
    $rows = @(foreach ($item in $plan) {
        $state = Get-PreparationState $item 'ActiveStore' $active
        $local = Get-PreparationState $item 'PersistentStore' $persistent
        [pscustomobject]@{Program=$item.Program; Name=$item.Name; State=$state; Local=$local}
    })
    if ($action -eq 'Inspect') { return $rows }
    if (@($rows | Where-Object { $_.State -eq 'conflict' -or $_.Local -eq 'conflict' }).Count) {
        throw 'Há divergência na política. Nenhuma alteração foi iniciada.'
    }
    if ($action -eq 'Apply' -and @($rows | Where-Object {
            $_.State -eq 'inactive' -or ($_.Local -eq 'prepared' -and $_.State -eq 'missing') }).Count) {
        throw 'O Windows não aplica a regra existente. Consulte a política efetiva antes da rodada.'
    }
    if (!$administrator) {
        throw 'Execute esta preparação uma vez no terminal administrativo do proprietário.'
    }
    foreach ($row in $rows) {
        if ($Action -eq 'Apply' -and $row.Local -eq 'missing' -and $row.State -eq 'missing') {
            New-NetFirewallRule -PolicyStore PersistentStore -Name $row.Name -DisplayName $row.Name -Group $groupName `
                -Program $row.Program -Profile Any -Direction Inbound -Action Block -Enabled True | Out-Null
        } elseif ($Action -eq 'Remove' -and $row.Local -eq 'prepared') {
            Remove-NetFirewallRule -PolicyStore PersistentStore -Name $row.Name
        }
        $row.State = Get-PreparationState $row 'ActiveStore'
        if ($Action -eq 'Apply' -and $row.State -ne 'prepared') { throw 'A política efetiva não confirmou o bloqueio.' }
        $row.Local = Get-PreparationState $row 'PersistentStore'
        if ($action -eq 'Remove' -and $row.Local -ne 'missing') { throw 'A política local não confirmou a remoção.' }
    }
    return $rows
}
$identity = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
$rows = @(Invoke-Preparation $plan $Action ($identity.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)))
ConvertTo-Json -InputObject $rows -Compress
