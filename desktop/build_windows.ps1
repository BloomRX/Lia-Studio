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
Push-Location $root
try {
    & $python -m PyInstaller --noconfirm --clean --windowed --onedir --contents-directory . `
        --name LiaStudio --add-data 'app/static;app/static' `
        --add-data 'desktop/hub-skills.lock.json;desktop' --add-data 'tools/Prepare-Unattended.ps1;tools' desktop.py
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller falhou ($LASTEXITCODE)" }
    $package = Join-Path $root 'dist\LiaStudio'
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
