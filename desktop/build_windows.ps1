# Empacotamento local explícito. Não instala pacotes, distribui Skills ou executa Agent.
[CmdletBinding()]
param([string]$SkillsDirectory, [switch]$IncludeMaterializedSkills, [string]$SkillsSource)

$ErrorActionPreference = 'Stop'
if ($SkillsDirectory) { throw 'Skills são distribuídas pelo Agent Hub; não embutir payload do Hub no pacote Studio.' }
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) {
    throw 'Crie .venv com py -m venv .venv e instale desktop/requirements-windows.txt antes de construir.'
}
function Get-StudioBuildIdentity {
    $sha = git --no-optional-locks rev-parse --verify HEAD
    if ($LASTEXITCODE -ne 0 -or $sha -cnotmatch '^[0-9a-f]{40}([0-9a-f]{24})?$') {
        throw 'Não foi possível identificar o commit do Studio.'
    }
    $changes = git --no-optional-locks -c core.fsmonitor=false status --porcelain --untracked-files=normal
    if ($LASTEXITCODE -ne 0) { throw 'Não foi possível conferir a árvore do Studio.' }
    $state = if ($changes) { 'dirty' } else { 'clean' }
    return "$sha-$state"
}

Push-Location $root
try {
    $identity = Get-StudioBuildIdentity
    $sha, $state = $identity.Split('-')
    $dirty = if ($state -eq 'dirty') { 'True' } else { 'False' }
    $metadata = New-Item -ItemType Directory -Force -Path (Join-Path $root 'build\identity')
    $hook = Join-Path $metadata.FullName 'studio_revision.py'
    $version = Join-Path $metadata.FullName 'studio_version.txt'
    @"
import sys
sys._lia_revision = ('$sha', $dirty)
"@ | Set-Content -LiteralPath $hook -Encoding ascii
    @"
VSVersionInfo(
  ffi=FixedFileInfo(filevers=(0,0,0,0), prodvers=(0,0,0,0), mask=0x3f, flags=0, OS=0x40004, fileType=1, subtype=0, date=(0,0)),
  kids=[StringFileInfo([StringTable('041604B0', [
    StringStruct('ProductName', 'Lia Studio'), StringStruct('FileDescription', 'Lia Studio'),
    StringStruct('FileVersion', '$identity'), StringStruct('ProductVersion', '$identity')])]),
    VarFileInfo([VarStruct('Translation', [1046, 1200])])])
"@ | Set-Content -LiteralPath $version -Encoding ascii
    & $python -m PyInstaller --noconfirm --clean --windowed --onedir --contents-directory . `
        --runtime-hook $hook --version-file $version `
        --name LiaStudio --add-data 'app/static;app/static' `
        --add-data 'desktop/hub-skills.lock.json;desktop' --add-data 'tools/Prepare-Unattended.ps1;tools' desktop.py
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller falhou ($LASTEXITCODE)" }
    $package = Join-Path $root 'dist\LiaStudio'
    $exe = Get-Item -LiteralPath (Join-Path $package 'LiaStudio.exe')
    if ($exe.VersionInfo.ProductVersion -cne $identity -or (Get-StudioBuildIdentity) -cne $identity) {
        throw 'A identidade do executável diverge da árvore usada para o pacote.'
    }
    Write-Host "Lia Studio $identity"
    foreach ($relative in @('LiaStudio.exe', 'app\static\index.html', 'desktop\hub-skills.lock.json', 'tools\Prepare-Unattended.ps1')) {
        if (-not (Test-Path (Join-Path $package $relative))) { throw "Pacote incompleto: $relative" }
    }
    if ($IncludeMaterializedSkills) {
        # Só copia o que o Hub já materializou e atestou (recibo + hashes) para o lock fixado;
        # nada é baixado ou gerado aqui. O Studio revalida a árvore completa ao ler.
        $locked = Get-Content -Raw (Join-Path $root 'desktop\hub-skills.lock.json') | ConvertFrom-Json
        $source = if ($SkillsSource) { (Resolve-Path -LiteralPath $SkillsSource).Path } else { Join-Path $root '.agents\skills' }
        $receiptFile = Join-Path $source '.hub-install.json'
        if (-not (Test-Path -LiteralPath $receiptFile -PathType Leaf)) { throw 'Skills não materializadas pelo Hub (sem recibo); rode desktop/prepare_hub_skills.ps1.' }
        $receipt = Get-Content -Raw -LiteralPath $receiptFile -Encoding utf8 | ConvertFrom-Json
        if ($receipt.sourceCommit -cne $locked.sourceCommit -or $receipt.manifestSha256 -cne $locked.manifestSha256) {
            throw 'Recibo do Hub não corresponde ao lock fixado.'
        }
        foreach ($skill in $receipt.skills.PSObject.Properties) {
            foreach ($file in $skill.Value.PSObject.Properties) {
                $path = Join-Path (Join-Path $source $skill.Name) ($file.Name.Replace('/', [string][char]92))
                if (-not (Test-Path -LiteralPath $path -PathType Leaf) -or
                    (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant() -cne $file.Value) {
                    throw "Skill divergente do recibo: $($skill.Name)/$($file.Name)"
                }
            }
        }
        $target = Join-Path $package '.agents\skills'
        New-Item -ItemType Directory -Force -Path $target | Out-Null
        Copy-Item -Path (Join-Path $source '*') -Destination $target -Recurse -Force
        Write-Host "Skills verificadas copiadas para $target."
    }
    Write-Host "Protótipo Studio em $package (Skills só com -IncludeMaterializedSkills, verificadas pelo recibo do Hub). A janela, lock e consumo Hub ainda exigem teste Windows real."
} finally {
    Pop-Location
}
