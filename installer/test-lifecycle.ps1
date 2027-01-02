#Requires -RunAsAdministrator
param([switch]$Disposable, [string]$PreviousMsi)

$ErrorActionPreference = 'Stop'
$app = Join-Path $env:ProgramFiles 'TGVault'
$storage = Join-Path $env:ProgramData 'TGVault'
$shortcut = Join-Path ([Environment]::GetFolderPath('CommonPrograms')) 'TGVault.lnk'
$package = (Resolve-Path "$PSScriptRoot\..\.work\WIN-x64\TGVault-x64.msi").Path
if (-not $Disposable -or (Test-Path -LiteralPath $app) -or
    (Test-Path -LiteralPath $storage) -or (Test-Path -LiteralPath $shortcut) -or
    (Get-Service TGVault -ErrorAction SilentlyContinue) -or
    (Get-NetTCPConnection -LocalPort 5212 -State Listen -ErrorAction SilentlyContinue)) {
    throw 'Solo para una maquina virtual desechable y limpia con el puerto 5212 libre.'
}

function Invoke-TGVaultMsi([string]$action, [string]$file) {
    $process = Start-Process -FilePath 'msiexec.exe' -WindowStyle Hidden -Wait -PassThru `
        -ArgumentList "$action `"$file`" /qn /norestart"
    if ($process.ExitCode -ne 0) { throw "Windows Installer $action fallo con codigo $($process.ExitCode)" }
}

function Test-TGVaultService {
    $service = Get-CimInstance -ClassName Win32_Service -Filter "Name='TGVault'"
    if ($service.StartName -ne 'NT SERVICE\TGVault' -or $service.StartMode -ne 'Auto' -or
        $service.State -ne 'Running' -or -not (Test-Path -LiteralPath $shortcut)) {
        throw 'Comprueba la cuenta del servicio, el tipo de inicio y el acceso directo.'
    }
    $listener = Get-NetTCPConnection -LocalPort 5212 -State Listen -LocalAddress '127.0.0.1'
    if ($listener.OwningProcess -ne $service.ProcessId) { throw 'Puerto de otro proceso.' }
    $ping = Invoke-RestMethod -Uri 'http://127.0.0.1:5212/api/v4/site/ping' -TimeoutSec 5
    if (-not $ping.setup) { throw 'El asistente no esta disponible.' }
    $acl = Get-Acl -LiteralPath $storage
    $allowed = @('S-1-5-32-544', 'S-1-5-18',
        'S-1-5-80-167686568-2637535387-3329171187-3113528141-895186205')
    $sids = $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]).IdentityReference.Value
    if (-not $acl.AreAccessRulesProtected -or (Compare-Object $allowed $sids)) {
        throw 'Permisos inesperados en el directorio de datos.'
    }
}

$initial = if ($PreviousMsi) { (Resolve-Path -LiteralPath $PreviousMsi).Path } else { $package }
Invoke-TGVaultMsi '/i' $initial
Test-TGVaultService
$marker = Join-Path $storage 'state\test-preserved'
$id = [Guid]::NewGuid().ToString()
Set-Content -LiteralPath $marker -Value $id
Restart-Service -Name TGVault
Test-TGVaultService
if ($PreviousMsi) {
    Invoke-TGVaultMsi '/i' $package
    Test-TGVaultService
}
Invoke-TGVaultMsi '/fa' $package
Test-TGVaultService
Invoke-TGVaultMsi '/x' $package
if ((Get-Service TGVault -ErrorAction SilentlyContinue) -or
    (Test-Path -LiteralPath $shortcut) -or (Test-Path -LiteralPath "$app\runtime\pythonw.exe") -or
    (Get-Content -LiteralPath $marker) -ne $id) {
    throw 'La desinstalacion no conservo los datos o dejo componentes instalados.'
}
