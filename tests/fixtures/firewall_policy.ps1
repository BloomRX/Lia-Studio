# Run the production decision functions against an in-memory NetSecurity provider.
# Never import NetSecurity, launch tools, elevate, or write a Windows rule.
param([string]$Source)
$ErrorActionPreference = 'Stop'
$tokens = $errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($Source, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw $errors[0] }
foreach ($name in 'Get-PreparationState', 'Invoke-Preparation') {
    $fn = $ast.Find({param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name}, $false)
    if (!$fn) { throw "Missing $name" }
    . ([scriptblock]::Create($fn.Extent.Text))
}
$groupName = 'fixture group'
$rules = @{}
$audit = [Collections.Generic.List[string]]::new()
$one = [pscustomobject]@{Name='fixture-one'; Program='X:\fixture\one.exe'}
$two = [pscustomobject]@{Name='fixture-two'; Program='X:\fixture\two.exe'}
function Get-NetFirewallRule($PolicyStore) {
    foreach ($entry in $rules.Values) {
        if ($PolicyStore -ne 'ActiveStore' -or $entry.Name -ne $missingFromActiveStore) { $entry }
    }
}
function Get-NetFirewallApplicationFilter { process { $_ } }
function Get-NetFirewallPortFilter { process { $_ } }
function Get-NetFirewallAddressFilter { process { $_ } }
function Get-NetFirewallInterfaceFilter { process { $_ } }
function Get-NetFirewallInterfaceTypeFilter { process { $_ } }
function Get-NetFirewallServiceFilter { process { $_ } }
function Get-NetFirewallSecurityFilter { process { $_ } }
function New-NetFirewallRule($PolicyStore,$Name,$DisplayName,$Group,$Program,$Profile,$Direction,$Action,$Enabled) {
    if ($PolicyStore -ne 'PersistentStore' -or $Action -ne 'Block' -or $Direction -ne 'Inbound') { throw 'wrong rule' }
    if ($Name -eq $failAt) { throw 'injected failure' }
    $audit.Add("create $Name")
    $rules[$Name] = [pscustomobject]@{ Name=$Name; Program=$Program; Group=$Group; Enabled=$Enabled; Profile=$Profile
        Action=$Action; Direction=$Direction; Protocol='Any'; LocalPort='Any'; RemotePort='Any'; LocalAddress='Any'
        RemoteAddress='Any'; InterfaceAlias='Any'; InterfaceType='Any'; Service='Any'; LocalUser='Any'; RemoteUser='Any'
        RemoteMachine='Any'; Authentication='NotRequired'; Encryption='NotRequired'; EnforcementStatus=@('Enforced') }
}
function Remove-NetFirewallRule($PolicyStore,$Name) {
    if ($PolicyStore -ne 'PersistentStore') { throw 'wrong store' }
    $audit.Add("remove $Name")
    $rules.Remove($Name)
}
function Require($condition) { if (!$condition) { throw "assertion failed at $($MyInvocation.ScriptLineNumber)" } }
$plan = @($one,$two)
$failAt = $null
Require (@(Invoke-Preparation $plan Inspect $false | Where-Object State -eq missing).Count -eq 2)
try { Invoke-Preparation $plan Apply $false; throw 'unexpected success' } catch { Require ($_.Exception.Message -like '*administrativo*') }
Require ($audit.Count -eq 0)
$failAt = $two.Name
try { Invoke-Preparation $plan Apply $true; throw 'unexpected success' } catch { Require ($_.Exception.Message -eq 'injected failure') }
Require ($audit.Count -eq 1)
$failAt = $null
Require (@(Invoke-Preparation $plan Apply $true | Where-Object State -eq prepared).Count -eq 2)
$null = Invoke-Preparation $plan Apply $true
Require ($audit.Count -eq 2)
$missingFromActiveStore = $one.Name
$third = [pscustomobject]@{Name='fixture-third'; Program='X:\fixture\three.exe'}
try { Invoke-Preparation @($third,$one) Apply $true; throw 'unexpected success' } catch {
    Require ($_.Exception.Message -like '*regra existente*')
}
Require ($audit.Count -eq 2)
$missingFromActiveStore = $null
$rules[$two.Name].Service = 'OtherService'
try { Invoke-Preparation $plan Remove $true; throw 'unexpected success' } catch { Require ($_.Exception.Message -like '*pol*tica*') }
Require ($audit.Count -eq 2)
$rules[$two.Name].Service = 'Any'
$rules[$one.Name].EnforcementStatus = @('ProfileInactive','Enforced')
Require (@(Invoke-Preparation $plan Inspect $false | Where-Object State -eq prepared).Count -eq 2)
$rules[$one.Name].EnforcementStatus = @('Enforced','LocalFirewallRulesDisallowed')
Require (@(Invoke-Preparation $plan Inspect $false | Where-Object State -eq inactive).Count -eq 1)
$rules[$one.Name].EnforcementStatus = @('ProfileInactive')
Require (@(Invoke-Preparation $plan Inspect $false | Where-Object State -eq inactive).Count -eq 1)
try { Invoke-Preparation $plan Apply $true; throw 'unexpected success' } catch { Require ($_.Exception.Message -like '*regra existente*') }
$rules['foreign'] = [pscustomobject]@{Name='foreign'; Group='owner'}
$null = Invoke-Preparation $plan Remove $true
$null = Invoke-Preparation $plan Remove $true
Require ($audit.Count -eq 4 -and $rules.Count -eq 1 -and $rules.ContainsKey('foreign'))
Write-Output 'fixture verified'
