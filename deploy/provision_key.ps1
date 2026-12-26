#Requires -Version 7.2
# Optional Windows provisioning for a new, dedicated Docker key volume.
# Key material is never placed in arguments, environment variables or standard output.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet("New","Verify","Restore")][string]$Operation,
    [Parameter(Mandatory)][ValidateSet("collector","console","agent")][string]$Service,
    [Parameter(Mandatory)][ValidatePattern('^[a-z0-9][a-z0-9_.-]*-keys$')][string]$Volume,
    [Parameter(Mandatory)][string]$RecoveryFile,
    [Parameter(Mandatory)][ValidatePattern('^keepwork-cloudops-agent:([a-z0-9._-]+)$')][string]$Image,
    [ValidateSet("desktop-linux","default")][string]$DockerContext="desktop-linux"
)
$ErrorActionPreference="Stop"
if (-not $IsWindows) { throw "This optional tool uses Windows DPAPI." }
$target = [IO.Path]::GetFullPath($RecoveryFile, $PWD.Path)
if (-not $target.EndsWith(".dpapi")) { throw "Use a private .dpapi recovery file." }
$Service = $Service.ToLowerInvariant()
$volumes = docker --context $DockerContext volume ls --format '{{.Name}}'
if ($LASTEXITCODE -ne 0) { throw "Docker volume inventory unavailable." }
if ($Operation -eq "Verify" -and $Volume -notin $volumes) { throw "Key volume missing." }
if ($Operation -ne "Verify" -and $Volume -in $volumes) { throw "Choose a new key volume." }
$imageId = docker --context $DockerContext image inspect $Image --format '{{.Id}}'
if ($LASTEXITCODE -ne 0 -or $imageId -notmatch '^sha256:[a-f0-9]{64}$') { throw "Load a trusted local image first." }
$entropy = [Text.Encoding]::UTF8.GetBytes("keepwork-cloudops/$Service/v1")
$scope = [Security.Cryptography.DataProtectionScope]::CurrentUser
$material = $null
$check = $null
$process = $null
try {
    if ($Operation -eq "New") {
        $material = [Security.Cryptography.RandomNumberGenerator]::GetBytes(32)
        $wrapped = [Security.Cryptography.ProtectedData]::Protect($material, $entropy, $scope)
        $file = [IO.File]::Open($target,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
        try {
            $file.Write($wrapped)
            $file.Flush($true)
        } finally { $file.Dispose() }
    }
    $check = [Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes($target), $entropy, $scope)
    if ($check.Length -ne 32 -or ($material -and -not [Security.Cryptography.CryptographicOperations]::FixedTimeEquals($material,$check))) {
        throw "Key recovery verification failed."
    }

    $handler = @'
import secrets, sys
from pathlib import Path
from cloudops.vault import _atomic

target = Path("vault-keys") / (sys.argv[1]+".key")
key = sys.stdin.buffer.read(33)
if len(key)!=32:
    raise SystemExit(1)
if sys.argv[2]!="verify":
    _atomic(target, key, create=True)
if target.is_symlink() or not secrets.compare_digest(target.read_bytes(), key):
    raise SystemExit(1)
'@
    $mount = "type=volume,source=$Volume,target=/app/vault-keys"
    if ($Operation -eq "Verify") { $mount += ",readonly" }
    $launch = [Diagnostics.ProcessStartInfo]::new("docker")
    $launch.UseShellExecute = $false
    $launch.CreateNoWindow = $true
    $launch.RedirectStandardInput = $true
    $launch.RedirectStandardOutput = $true
    $launch.RedirectStandardError = $true
    foreach ($arg in @("--context",$DockerContext,"run","--rm","-i","--pull=never","--network","none",
        "--log-driver","none","--read-only","--cap-drop=ALL","--security-opt=no-new-privileges:true",
        "--mount",$mount,"--entrypoint","python",$imageId,"-B","-c",$handler,$Service,$Operation.ToLowerInvariant())) {
        $launch.ArgumentList.Add($arg)
    }
    $process = [Diagnostics.Process]::Start($launch)
    $process.StandardInput.BaseStream.Write($check)
    $process.StandardInput.Close()
    if (-not $process.WaitForExit(60000)) {
        $process.Kill($true)
        throw "Key operation timed out. Use Verify before retrying."
    }
    if ($process.ExitCode -ne 0) {
        throw "Key operation failed. Check the trusted image, volume and recovery file. Existing keys are never replaced."
    }
    Write-Output "$Service key verified for $Volume."
} finally {
    if ($null -ne $material) { [Array]::Clear($material, 0, $material.Length) }
    if ($null -ne $check) { [Array]::Clear($check, 0, $check.Length) }
    if ($null -ne $process) { $process.Dispose() }
}
