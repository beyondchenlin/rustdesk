[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f]{64}$')][string]$InputManifestSha256,
    [Parameter(Mandatory=$true)][string]$InputManifest,
    [switch]$Inspect,
    [switch]$SignExistingKey
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1') -ErrorAction Stop
$ExpectedRoot = 'D:\demo2\rustdesk\scripts\bk-remote'
$Worker = Join-Path $ExpectedRoot 'sign-android-candidate-existing78.py'
$ExpectedWorker = '5bedcb293688cfc9d63ab7af7f7543367f3e0fec03e7be3dce11ac0ace23d569'
$Manifest = $InputManifest
if ($Manifest -notmatch '^D:\\demo2\\bk-remote-toolchains\\logs\\android-signing78-[0-9]{8}-[0-9]{6}-[0-9a-f]{8}\\release-input\.json$') { throw 'Unexpected reviewed signing manifest path.' }
$Vault = 'D:\demo2\bk-remote-signing'
$Recovery = Join-Path $Vault 'recovery'
$Backup = Join-Path $Recovery 'bk-remote-android-release-v1.p12'
$Cache = Join-Path $Vault 'android-release-password.dpapi'
$ExpectedContainer = 'aa52466053de468d05cb5b80c0c16cb40feb5f2f7dfdcacb6e239b8b652084a4'
$UserSid = [Security.Principal.WindowsIdentity]::GetCurrent().User
if ($env:COMPUTERNAME -ne 'DESKTOP-C0GEQDQ' -or $PSVersionTable.PSVersion.Major -ne 5) { throw 'Run only on the authorized 64 GB host with Windows PowerShell 5.1.' }
if ($PSScriptRoot -cne $ExpectedRoot) { throw 'Unexpected reviewed script directory.' }
if ($Inspect -eq $SignExistingKey) { throw 'Select exactly one mode: Inspect or SignExistingKey.' }

function Get-BkSha256([string]$Path) {
    $sha = [Security.Cryptography.SHA256]::Create()
    $stream = [IO.File]::OpenRead($Path)
    try { return ([BitConverter]::ToString($sha.ComputeHash($stream))).Replace('-','').ToLowerInvariant() }
    finally { $stream.Dispose(); $sha.Dispose() }
}
function Assert-NoRedirect([string]$Path) {
    $current = $Path
    while (-not [string]::IsNullOrEmpty($current)) {
        if (([IO.File]::Exists($current) -or [IO.Directory]::Exists($current)) -and
            (([IO.File]::GetAttributes($current) -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
            throw 'A signing path is redirected.'
        }
        $parent = [IO.Directory]::GetParent($current)
        $current = if ($null -eq $parent) { $null } else { $parent.FullName }
    }
}
function Assert-PrivateAcl([string]$Path, [bool]$ProtectedRoot) {
    Assert-NoRedirect $Path
    $acl = Get-Acl -LiteralPath $Path
    if ($ProtectedRoot -and -not $acl.AreAccessRulesProtected) { throw 'Private directory inherits permissions.' }
    if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $UserSid.Value) { throw 'Unexpected private file owner.' }
    $rules = @($acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]))
    if ($rules.Count -ne 2) { throw 'Unexpected private permission count.' }
    foreach ($rule in $rules) {
        if ($rule.IdentityReference.Value -notin @($UserSid.Value,'S-1-5-18') -or
            $rule.AccessControlType -ne 'Allow' -or
            ($rule.FileSystemRights -band [Security.AccessControl.FileSystemRights]::FullControl) -ne [Security.AccessControl.FileSystemRights]::FullControl) {
            throw 'Unexpected private access rule.'
        }
    }
    if (@($rules | ForEach-Object { $_.IdentityReference.Value } | Select-Object -Unique).Count -ne 2) { throw 'Private access subjects differ.' }
}
function Invoke-BkWorker([string]$ModeArguments, [Security.SecureString]$Password) {
    $workerLinux = $Worker.Replace('\','/').Replace('D:','/mnt/d')
    $manifestLinux = $Manifest.Replace('\','/').Replace('D:','/mnt/d')
    $psi = [Diagnostics.ProcessStartInfo]::new()
    $psi.FileName = "$env:SystemRoot\System32\wsl.exe"
    $psi.Arguments = '-d Ubuntu -- /usr/bin/python3 -B ' + $workerLinux + ' --manifest ' + $manifestLinux + ' --manifest-sha256 ' + $InputManifestSha256 + ' ' + $ModeArguments
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardInput = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    if ($psi.PSObject.Properties.Name -contains 'StandardInputEncoding') { $psi.StandardInputEncoding = [Text.UTF8Encoding]::new($false) }
    $psi.StandardOutputEncoding = [Text.UTF8Encoding]::new($false)
    $psi.StandardErrorEncoding = [Text.UTF8Encoding]::new($false)
    $process = [Diagnostics.Process]::new()
    $process.StartInfo = $psi
    $pointer = [IntPtr]::Zero
    $plain = $null
    try {
        [void]$process.Start()
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        if ($null -ne $Password) {
            $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Password)
            $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
            $process.StandardInput.Write($plain + [char]10)
        }
        $process.StandardInput.Close()
        if (-not $process.WaitForExit(600000)) { throw 'Signing worker exceeded its time budget. Inspect the existing child process before any retry.' }
        $output = $stdout.GetAwaiter().GetResult()
        $errors = $stderr.GetAwaiter().GetResult()
        if ($null -ne $plain) {
            $output = $output.Replace($plain,'[REDACTED]')
            $errors = $errors.Replace($plain,'[REDACTED]')
        }
        return [pscustomobject]@{ exit_code=$process.ExitCode; stdout=$output; stderr=$errors }
    } finally {
        if ($pointer -ne [IntPtr]::Zero) { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer) }
        $plain = $null
        $process.Dispose()
    }
}
$mutex = [Threading.Mutex]::new($false,'Local\BKRemote.AndroidReleaseSigning')
$held = $false
$password = $null
try {
    $held = $mutex.WaitOne(0)
    if (-not $held) { throw 'Another BK Remote signing session is active.' }
    foreach ($path in @($ExpectedRoot,$Worker,$Manifest,$Vault,$Recovery,$Backup,$Cache)) { Assert-NoRedirect $path }
    if ($ExpectedWorker -notmatch '^[0-9a-f]{64}$' -or (Get-BkSha256 $Worker) -ne $ExpectedWorker) { throw 'Reviewed signing worker hash differs or is not frozen.' }
    if ((Get-BkSha256 $Manifest) -ne $InputManifestSha256) { throw 'Signing input manifest hash differs.' }
    Assert-PrivateAcl $Vault $true
    # Recovery inherits the same two private principals from the protected vault.
    # Verify its exact parent and effective ACL; do not change the existing ACL.
    if ([IO.Directory]::GetParent($Recovery).FullName -cne $Vault) { throw 'Recovery must be a direct child of the protected private vault.' }
    Assert-PrivateAcl $Recovery $false
    Assert-PrivateAcl $Backup $false
    Assert-PrivateAcl $Cache $false
    if ((Get-BkSha256 $Backup) -ne $ExpectedContainer) { throw 'Existing encrypted signing identity differs.' }
    $cacheBefore = Get-BkSha256 $Cache
    $preflight = Invoke-BkWorker '--preflight' $null
    if ($preflight.exit_code -ne 0 -or -not ($preflight.stdout | ConvertFrom-Json).passed) { throw 'Read-only package and identity preflight failed.' }
    if ($Inspect) { $preflight.stdout; exit 0 }

    # Existing CurrentUser DPAPI cache only. Never log or persist the restored value.
    $password = ConvertTo-SecureString ([IO.File]::ReadAllText($Cache,[Text.Encoding]::UTF8))
    if ($password.Length -lt 20 -or $password.Length -gt 128) { throw 'Existing password cache is invalid.' }
    $run = 'D:\demo2\bk-remote-toolchains\android-release-signed-native78-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [Guid]::NewGuid().ToString('N').Substring(0,8)
    if ([IO.Directory]::Exists($run) -or [IO.File]::Exists($run)) { throw 'New signing output already exists.' }
    [void][IO.Directory]::CreateDirectory($run)
    $linuxRun = $run.Replace('\','/').Replace('D:','/mnt/d')
    $result = Invoke-BkWorker ('--sign-existing ' + $linuxRun) $password
    [IO.File]::WriteAllText((Join-Path $run 'entry-output.json'),$result.stdout,[Text.UTF8Encoding]::new($false))
    [IO.File]::WriteAllText((Join-Path $run 'entry-error.txt'),$result.stderr,[Text.UTF8Encoding]::new($false))
    if ((Get-BkSha256 $Cache) -ne $cacheBefore -or (Get-BkSha256 $Backup) -ne $ExpectedContainer -or
        (Get-BkSha256 $Manifest) -ne $InputManifestSha256 -or (Get-BkSha256 $Worker) -ne $ExpectedWorker) {
        throw 'A protected signing input changed during execution.'
    }
    if ($result.exit_code -ne 0 -or -not ($result.stdout | ConvertFrom-Json).passed) {
        [IO.File]::WriteAllText((Join-Path $run 'exit-code.txt'),'1')
        throw 'Existing-key signing failed. Preserve identity files; inspect sanitized output in the new run.'
    }
    [IO.File]::WriteAllText((Join-Path $run 'exit-code.txt'),'0')
    $result.stdout
} finally {
    if ($null -ne $password) { $password.Dispose() }
    if ($held) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
