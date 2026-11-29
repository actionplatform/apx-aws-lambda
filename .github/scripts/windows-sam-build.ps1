param(
    [Parameter(Mandatory)] [string] $Language,
    [Parameter(Mandatory)] [string] $Template,
    [Parameter(Mandatory)] [string] $Overlay,
    [string[]] $Required = @()
)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true

cookiecutter --no-input -o out $Template project_name=demo
cookiecutter --no-input -o overlay $Overlay project_name=demo language=$Language type=web ci=github
python -c "import shutil; shutil.copytree('overlay/demo', 'out/demo', dirs_exist_ok=True)"
Push-Location out/demo

if ($Language -eq 'python') {
    poetry lock --no-interaction
}

$env:PATH = ($env:PATH -split ';' | Where-Object {
    $_ -and -not (Test-Path (Join-Path $_ 'sh.exe')) -and -not (Test-Path (Join-Path $_ 'make.exe'))
}) -join ';'

foreach ($tool in 'sh', 'make') {
    if (Get-Command $tool -ErrorAction SilentlyContinue) {
        throw "$tool is still on PATH"
    }
}

ap-build sam-build

$built = '.aws-sam/build'

if (-not (Select-String -Path "$built/template.yaml" -Pattern '^\s+CodeUri: ApiFunction\s*$' -Quiet)) {
    throw "the built template does not point CodeUri at ApiFunction"
}

$start = if (Test-Path "$built/ApiFunction/run.sh") { 'run.sh' } else { 'bootstrap' }
python "$PSScriptRoot/lambda_zip.py" "$built/ApiFunction" $start @Required
sam validate --lint --region us-east-1 --template-file "$built/template.yaml"
Pop-Location
