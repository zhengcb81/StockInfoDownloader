# SID-G07 local adaptation of C:/Temp/s6a/p3-win-private-tree-v2.ps1.
# This machine has no pwsh.exe (Windows PowerShell 5.1 / .NET Framework only),
# where ProcessStartInfo.ArgumentList does not exist. Three deltas, all
# documented: (1) private-console bootstrap host = $PSHOME\powershell.exe;
# (2)+(3) ArgumentList usage replaced by the Arguments string with
# space-aware quoting.  Everything else, including the private-console
# allocation/verification and the receipt protocol, is byte-identical.
# The shared original is left untouched.
param(
 [Parameter(Mandatory)][string]$Executable,
 [string[]]$Arguments=@(),
 [Parameter(Mandatory)][string]$WorkDir,
 [ValidateRange(2,900)][int]$TimeoutSeconds=30
)
$ErrorActionPreference='Stop'
if(!(Test-Path -LiteralPath $Executable -PathType Leaf)){throw 'exact executable not found'}
if(!(Test-Path -LiteralPath $WorkDir -PathType Container)){throw 'exact working directory not found'}
$interop=@'
using System;
using System.Runtime.InteropServices;
public static class QuietConsoleOwnership {
   [StructLayout(LayoutKind.Sequential)]
   public struct Options {
       public int Mode, UseShowWindow;
       public ushort ShowWindow;
   }
   [DllImport("kernel32.dll", ExactSpelling=true)]
   public static extern int AllocConsoleWithOptions(ref Options options, out int result);
   [DllImport("kernel32.dll", ExactSpelling=true)]
   public static extern IntPtr GetConsoleWindow();
   [DllImport("user32.dll", ExactSpelling=true)]
   public static extern bool IsWindowVisible(IntPtr window);
   [DllImport("kernel32.dll", ExactSpelling=true)]
   public static extern uint GetConsoleProcessList([Out] uint[] list, uint capacity);
}
'@
$bootScript="Add-Type -Language CSharp -TypeDefinition @'`n"+$interop+"`n'@`n"+@'
$ErrorActionPreference='Stop'
$payload=[Console]::In.ReadToEnd()|ConvertFrom-Json
$options=[QuietConsoleOwnership+Options]::new()
$options.Mode=2
$result=0
$hr=[QuietConsoleOwnership]::AllocConsoleWithOptions([ref]$options,[ref]$result)
if($hr -ne 0 -or $result -notin 1,2){throw ("no invisible console allocation, HRESULT "+$hr)}
$members=[uint32[]]::new(16)
$count=[QuietConsoleOwnership]::GetConsoleProcessList($members,$members.Length)
if([QuietConsoleOwnership]::IsWindowVisible([QuietConsoleOwnership]::GetConsoleWindow()) -or $count -ne 1 -or $members[0] -ne $PID){
 throw 'will not launch into an unverified private console'
}
$start=[Diagnostics.ProcessStartInfo]::new([string]$payload.executable)
$start.UseShellExecute=$false
$start.CreateNoWindow=$false
$start.WorkingDirectory=[string]$payload.workdir
$start.RedirectStandardOutput=$true
$start.RedirectStandardError=$true
$start.RedirectStandardInput=$true
# delta (3): ArgumentList is .NET Core only; quote arguments containing spaces.
$start.Arguments=($payload.arguments|ForEach-Object{ if($_ -match '\s'){ '"'+($_ -replace '"','\"')+'"' } else { $_ } })-join ' '
$child=[Diagnostics.Process]::Start($start)
try {
 $child.StandardInput.Close()
 $out=$child.StandardOutput.ReadToEndAsync()
 $err=$child.StandardError.ReadToEndAsync()
 if(!$child.WaitForExit([int]$payload.timeout*1000)){
  $child.Kill()
  $null=$child.WaitForExit(2500)
  throw 'isolated process command timed out'
 }
 $evidence=[pscustomobject]@{bootstrap_pid=$PID;child_pid=$child.Id;private_console_verified=$true;exit_code=$child.ExitCode;stdout=$out.GetAwaiter().GetResult();stderr=$err.GetAwaiter().GetResult()}
 [IO.File]::WriteAllText([string]$payload.receipt,($evidence|ConvertTo-Json -Depth 5 -Compress),[Text.UTF8Encoding]::new($false))
} finally {$child.Dispose()}
'@
# delta (1): powershell.exe instead of pwsh.exe (absent on this machine).
$cfg=[Diagnostics.ProcessStartInfo]::new((Join-Path $PSHOME 'powershell.exe'))
$cfg.UseShellExecute=$false
$cfg.CreateNoWindow=$true
$cfg.WorkingDirectory=$WorkDir
$cfg.RedirectStandardInput=$true
$cfg.RedirectStandardOutput=$true
$cfg.RedirectStandardError=$true
# delta (2): ArgumentList is .NET Core only; encoded command contains no spaces.
$cfg.Arguments=('-NoProfile -NoLogo -NonInteractive -EncodedCommand '+[Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($bootScript)))
$receiptPath=Join-Path ([IO.Path]::GetTempPath()) ("s6-quiet-"+[Guid]::NewGuid().ToString("N")+".json")
$hostProcess=[Diagnostics.Process]::Start($cfg)
try {
 $request=[pscustomobject]@{executable=$Executable;arguments=$Arguments;workdir=$WorkDir;timeout=$TimeoutSeconds;receipt=$receiptPath}|ConvertTo-Json -Depth 4 -Compress
 $hostProcess.StandardInput.Write($request)
 $hostProcess.StandardInput.Close()
 $out=$hostProcess.StandardOutput.ReadToEndAsync()
 $err=$hostProcess.StandardError.ReadToEndAsync()
 if(!$hostProcess.WaitForExit(($TimeoutSeconds+7)*1000)){
  $hostProcess.Kill()
  $null=$hostProcess.WaitForExit(2500)
  throw 'private console bootstrap timed out'
 }
 if($hostProcess.ExitCode -ne 0){throw $err.GetAwaiter().GetResult()}
 $null=$out.GetAwaiter().GetResult()
 if(!(Test-Path -LiteralPath $receiptPath -PathType Leaf)){throw "private console command produced no durable receipt"}
 [IO.File]::ReadAllText($receiptPath)|ConvertFrom-Json
} finally {
 $hostProcess.Dispose()
 if(Test-Path -LiteralPath $receiptPath -PathType Leaf){Remove-Item -LiteralPath $receiptPath}
}
