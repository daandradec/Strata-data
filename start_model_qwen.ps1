# Context: at least 131072 tokens (128K); a run config below that is raised to 131072, more (e.g. 262144) is kept.
# Starts the API/model of an installed model (its run-*.bat must exist) without opening a browser.
# -Model picks the model: qwen4-ud (Qwen4 UD-Q4_K_XL, default: best measured quality and long-prompt speed,
# reads pictures) or qwen4-compact (Qwen4 Compact, fastest short replies). qwen38 (Qwen3.8 IQ3_XXS) is hidden:
# its model was removed from this PC; it works again after reinstalling it.
# Run: powershell -NoProfile -ExecutionPolicy Bypass -File E:\Strata-data\start_model_qwen.ps1 -Model qwen4-compact
# Right click > Run with PowerShell, Iniciar-Strata.bat or -Choose show a window to pick the model instead.
[CmdletBinding()]
param([string]$StrataRoot,
      [ValidateSet('qwen38', 'qwen4-compact', 'qwen4-ud')][string]$Model = 'qwen4-ud',
      [switch]$Choose,
      [Parameter(DontShow=$true)][switch]$FunctionsOnly)
$ErrorActionPreference = 'Stop'
if (-not $StrataRoot) { $StrataRoot = Join-Path (Split-Path $PSScriptRoot -Parent) 'Strata' }
# Embedded support: this script needs no other PowerShell file.
Set-StrictMode -Version Latest

if (-not ('StrataLauncher.OwnedProcess' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Text;

namespace StrataLauncher {
    public sealed class OwnedProcess : IDisposable {
        [StructLayout(LayoutKind.Sequential)]
        struct BasicLimits {
            public long ProcessTime, JobTime;
            public uint Flags;
            public UIntPtr MinWorkingSet, MaxWorkingSet;
            public uint ActiveProcessLimit;
            public UIntPtr Affinity;
            public uint PriorityClass, SchedulingClass;
        }
        [StructLayout(LayoutKind.Sequential)]
        struct IoCounters { public ulong ReadOps, WriteOps, OtherOps, ReadBytes, WriteBytes, OtherBytes; }
        [StructLayout(LayoutKind.Sequential)]
        struct ExtendedLimits {
            public BasicLimits Basic;
            public IoCounters Io;
            public UIntPtr ProcessMemory, JobMemory, PeakProcessMemory, PeakJobMemory;
        }
        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        struct StartupInfo {
            public uint Size;
            public string Reserved, Desktop, Title;
            public uint X, Y, Width, Height, XChars, YChars, Fill, Flags;
            public ushort ShowWindow, ReservedSize;
            public IntPtr ReservedBytes, Stdin, Stdout, Stderr;
        }
        [StructLayout(LayoutKind.Sequential)]
        struct ProcessInfo { public IntPtr Process, Thread; public uint ProcessId, ThreadId; }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern IntPtr CreateJobObjectW(IntPtr attributes, string name);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool SetInformationJobObject(IntPtr job, int infoClass, ref ExtendedLimits info, uint size);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool CreateProcessW(string application, StringBuilder command, IntPtr processAttributes,
            IntPtr threadAttributes, bool inheritHandles, uint flags, IntPtr environment, string directory,
            ref StartupInfo startup, out ProcessInfo process);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern uint ResumeThread(IntPtr thread);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool TerminateProcess(IntPtr process, uint code);
        [DllImport("kernel32.dll")]
        static extern uint WaitForSingleObject(IntPtr handle, uint milliseconds);
        [DllImport("kernel32.dll")]
        static extern bool GetExitCodeProcess(IntPtr process, out uint code);
        [DllImport("kernel32.dll")]
        static extern bool CloseHandle(IntPtr handle);

        IntPtr job, process;
        public uint ProcessId { get; private set; }
        public bool HasExited { get { return process == IntPtr.Zero || WaitForSingleObject(process, 0) == 0; } }
        public uint ExitCode { get { uint code; return GetExitCodeProcess(process, out code) ? code : 1; } }

        public OwnedProcess(string commandLine, string directory) {
            ProcessInfo child = new ProcessInfo();
            try {
                job = CreateJobObjectW(IntPtr.Zero, null);
                if (job == IntPtr.Zero) throw new Win32Exception(Marshal.GetLastWin32Error());
                ExtendedLimits limits = new ExtendedLimits();
                limits.Basic.Flags = 0x2000; // KILL_ON_JOB_CLOSE; the child never inherits this handle.
                if (!SetInformationJobObject(job, 9, ref limits, (uint)Marshal.SizeOf(typeof(ExtendedLimits))))
                    throw new Win32Exception(Marshal.GetLastWin32Error());
                StartupInfo startup = new StartupInfo();
                startup.Size = (uint)Marshal.SizeOf(typeof(StartupInfo));
                // Suspend before assignment so neither Python nor the engine can escape containment.
                if (!CreateProcessW(null, new StringBuilder(commandLine), IntPtr.Zero, IntPtr.Zero,
                    false, 0x08000004, IntPtr.Zero, directory, ref startup, out child))
                    throw new Win32Exception(Marshal.GetLastWin32Error());
                process = child.Process;
                ProcessId = child.ProcessId;
                if (!AssignProcessToJobObject(job, process))
                    throw new Win32Exception(Marshal.GetLastWin32Error());
                if (ResumeThread(child.Thread) == UInt32.MaxValue)
                    throw new Win32Exception(Marshal.GetLastWin32Error());
            } catch {
                if (process != IntPtr.Zero) TerminateProcess(process, 1);
                Dispose();
                throw;
            } finally {
                if (child.Thread != IntPtr.Zero) CloseHandle(child.Thread);
            }
        }

        public void Dispose() {
            if (job != IntPtr.Zero) { CloseHandle(job); job = IntPtr.Zero; }
            if (process != IntPtr.Zero) { CloseHandle(process); process = IntPtr.Zero; }
            GC.SuppressFinalize(this);
        }
        ~OwnedProcess() { Dispose(); }
    }
}
'@
}

function Test-StrataPortAvailable {
    param([int]$Port)
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, $Port)
    try {
        $listener.Server.ExclusiveAddressUse = $true
        $listener.Start()
        return $true
    } catch { return $false } finally { $listener.Stop() }
}

function Get-StrataHealth {
    param([int]$Port)
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2 -ErrorAction Stop
        if ($health.PSObject.Properties['service'] -and $health.service -eq 'strata' -and $health.status -eq 'ok') {
            return $health
        }
    } catch { }
    return $null
}

function Get-StrataFreePort {
    param([int]$PreferredPort = 8080, [int]$MaxPort = 8099)
    for ($candidate = $PreferredPort; $candidate -le $MaxPort; $candidate++) {
        if (Test-StrataPortAvailable -Port $candidate) { return $candidate }
    }
    throw "No hay un puerto libre entre $PreferredPort y $MaxPort."
}

function ConvertTo-StrataCmdPath {
    param([string]$Path)
    # CMD expands percent signs even inside quotes; disallow shell metacharacters in configurable paths.
    if ($Path -match '[%"!&|<>\r\n]') { throw "La ruta contiene caracteres no admitidos: $Path" }
    return '"' + $Path + '"'
}

function Resolve-StrataModelProfile {
    # Strata 0.2.x keeps its configs, start scripts and .venv in <Strata>\terminal; older checkouts in <Strata>.
    param([string]$StrataRoot, [string]$Model)
    $install = Join-Path $StrataRoot 'terminal'
    if (-not (Test-Path -LiteralPath (Join-Path $install 'serve\server.py'))) { $install = $StrataRoot }
    $profiles = @{
        'qwen38'         = @('Qwen3.8 IQ3_XXS', 'iq3_xxs')
        'qwen4-compact'  = @('Qwen4 Compact', 'qwen4-35b-a3b-compact')
        'qwen4-ud'       = @('Qwen4 UD-Q4_K_XL', 'qwen4-35b-a3b-ud-q4_k_xl')
    }
    $label, $stem = $profiles[$Model]
    return [pscustomobject]@{
        Root = $install; Label = $label
        Batch = (Join-Path $install ('run-' + $stem + '.bat'))
        Config = (Join-Path $install ('strata-' + $stem + '.json'))
        Python = (Join-Path $install '.venv\Scripts\python.exe')
    }
}

function Invoke-StrataOwnedServer {
    param([string]$Command, [string]$WorkingDirectory, [int]$Port, [string]$LogPath,
          [switch]$OpenBrowser, [int]$StartupTimeoutSeconds = 900, [string]$Label = 'IQ3_XXS')
    $cmdPath = ConvertTo-StrataCmdPath -Path $env:ComSpec
    $quotedLog = ConvertTo-StrataCmdPath -Path $LogPath
    $commandLine = "$cmdPath /d /s /c `"$Command > $quotedLog 2>&1`""
    $owned = $null
    try {
        $owned = [StrataLauncher.OwnedProcess]::new($commandLine, $WorkingDirectory)
        Write-Host "Cargando $Label. URL: http://127.0.0.1:$Port"
        Write-Host "Registro: $LogPath"
        Write-Host 'Ctrl+C o cerrar esta consola detiene este servidor y su modelo.'
        $deadline = [DateTime]::UtcNow.AddSeconds($StartupTimeoutSeconds)
        $ready = $false
        $nextProbe = [DateTime]::UtcNow
        while (-not $owned.HasExited) {
            if (-not $ready -and [DateTime]::UtcNow -ge $nextProbe) {
                $health = Get-StrataHealth -Port $Port
                if ($null -ne $health -and $health.loaded) {
                    $ready = $true
                    Write-Host "Listo: http://127.0.0.1:$Port (API: http://127.0.0.1:$Port/v1)" -ForegroundColor Green
                    if ($OpenBrowser) { Start-Process -FilePath "http://127.0.0.1:$Port" | Out-Null }
                }
                $nextProbe = [DateTime]::UtcNow.AddSeconds(3)
            }
            if (-not $ready -and [DateTime]::UtcNow -gt $deadline) {
                throw "El servidor no estuvo listo en $StartupTimeoutSeconds segundos. Revisa $LogPath"
            }
            Start-Sleep -Milliseconds 250
        }
        if (-not $ready -or $owned.ExitCode -ne 0) {
            if (Test-Path -LiteralPath $LogPath) { Get-Content -LiteralPath $LogPath -Tail 12 | Out-Host }
            throw "El servidor termino antes de lo esperado. Revisa $LogPath"
        }
    } finally {
        # Ctrl+C runs finally; closing/killing PowerShell makes Windows close the same job handle.
        if ($null -ne $owned) { $owned.Dispose() }
    }
}

function Set-StrataDefaultContext {
    param([string]$ConfigPath)
    $config = Get-Content -LiteralPath $ConfigPath -Raw | ConvertFrom-Json
    # Qwen3.8 (strata.exe) reads --max-context; the Qwen4 q4-lite engine reads --max-ctx.
    $index = [Array]::IndexOf([object[]]$config.args, '--max-context')
    if ($index -lt 0) { $index = [Array]::IndexOf([object[]]$config.args, '--max-ctx') }
    if ($index -lt 0) { throw "Falta --max-context o --max-ctx en $ConfigPath" }
    # At least 131072: a smaller (or non-numeric) value is raised to 131072 with a backup; 131072 or more
    # (e.g. 262144) is kept and the file is not rewritten.
    $current = [long]0
    $isNumber = [long]::TryParse([string]$config.args[$index + 1], [Globalization.NumberStyles]::None,
        [Globalization.CultureInfo]::InvariantCulture, [ref]$current)
    if (-not $isNumber -or $current -lt 131072) {
        $backup = $ConfigPath + '.before-launcher-128k.bak'
        if (-not (Test-Path -LiteralPath $backup)) { Copy-Item -LiteralPath $ConfigPath -Destination $backup }
        $config.args[$index + 1] = '131072'
        $temporary = $ConfigPath + '.launcher-' + $PID + '.tmp'
        [IO.File]::WriteAllText($temporary, (($config | ConvertTo-Json -Depth 50) + "`n"), [Text.UTF8Encoding]::new($false))
        Move-Item -LiteralPath $temporary -Destination $ConfigPath -Force
    }
}

function Test-StrataPickerLaunch {
    # True only for Explorer's "Run with PowerShell": started by explorer, with this script on the command line.
    # A shell opened from Start also has explorer as parent, but its command line names no script.
    param([string]$CommandLine, [string]$ParentName, [string]$ScriptPath, [switch]$ModelGiven)
    if ($ModelGiven -or $ParentName -ne 'explorer' -or -not $ScriptPath) { return $false }
    return $CommandLine.IndexOf($ScriptPath, [StringComparison]::OrdinalIgnoreCase) -ge 0
}

function Get-StrataModelChoices {
    # The picker's buttons, in order; the first is the default (Enter).
    # qwen38 is not offered (its model was removed); -Model qwen38 still works after reinstalling it.
    return @(
        [pscustomobject]@{ Model = 'qwen4-ud'; Text = 'Qwen4 UD-Q4_K_XL - calidad, lee imagenes (por defecto)' },
        [pscustomobject]@{ Model = 'qwen4-compact'; Text = 'Qwen4 Compact - respuestas cortas al instante' })
}

function Show-StrataModelPicker {
    # Returns the chosen -Model value, or $null when the window is closed or cancelled.
    Add-Type -AssemblyName System.Windows.Forms, System.Drawing
    [System.Windows.Forms.Application]::EnableVisualStyles()
    $choices = @(Get-StrataModelChoices)
    $form = New-Object System.Windows.Forms.Form
    $form.Text = 'Strata'; $form.StartPosition = 'CenterScreen'; $form.TopMost = $true
    $form.FormBorderStyle = 'FixedDialog'; $form.MaximizeBox = $false; $form.MinimizeBox = $false
    $form.ClientSize = New-Object System.Drawing.Size(420, (110 + 45 * $choices.Count))
    $form.Font = New-Object System.Drawing.Font('Segoe UI', 10)
    $label = New-Object System.Windows.Forms.Label
    $label.Text = 'Que modelo quieres levantar?'; $label.AutoSize = $true
    $label.Location = New-Object System.Drawing.Point(20, 18); $form.Controls.Add($label)
    $top = 50
    foreach ($choice in $choices) {
        $button = New-Object System.Windows.Forms.Button
        $button.Text = $choice.Text; $button.Tag = $choice.Model
        $button.DialogResult = [System.Windows.Forms.DialogResult]::OK
        $button.Size = New-Object System.Drawing.Size(380, 36)
        $button.Location = New-Object System.Drawing.Point(20, $top)
        $button.Add_Click({ $this.FindForm().Tag = $this.Tag })
        $form.Controls.Add($button)
        if ($top -eq 50) { $form.AcceptButton = $button }
        $top += 45
    }
    $cancel = New-Object System.Windows.Forms.Button
    $cancel.Text = 'Cancelar'; $cancel.DialogResult = [System.Windows.Forms.DialogResult]::Cancel
    $cancel.Size = New-Object System.Drawing.Size(110, 36)
    $cancel.Location = New-Object System.Drawing.Point(290, ($top + 10))
    $form.Controls.Add($cancel); $form.CancelButton = $cancel
    try {
        $answer = $form.ShowDialog()
        if ($answer -eq [System.Windows.Forms.DialogResult]::OK -and $form.Tag) { return [string]$form.Tag }
        return $null
    } finally { $form.Dispose() }
}

if ($FunctionsOnly) { return }
$picked = $false
if (-not $PSBoundParameters.ContainsKey('Model')) {
    $ask = [bool]$Choose
    if (-not $ask) {
        $parentId = (Get-CimInstance Win32_Process -Filter "ProcessId=$PID").ParentProcessId
        $parent = Get-Process -Id $parentId -ErrorAction SilentlyContinue
        $parentName = if ($parent) { $parent.ProcessName } else { '' }
        $ask = Test-StrataPickerLaunch -CommandLine ([Environment]::CommandLine) -ParentName $parentName -ScriptPath $PSCommandPath
    }
    if ($ask) {
        $choice = Show-StrataModelPicker
        if (-not $choice) { Write-Host 'Cancelado: no se inicio ningun modelo.'; return }
        $Model = $choice
        $picked = $true
    }
}
# Run with PowerShell closes its window at once on an error; keep the message readable first
# (Iniciar-Strata.bat pauses on its own).
trap { if ($picked -and -not $Choose) { Write-Host $_ -ForegroundColor Red; [void](Read-Host 'Presiona Enter para cerrar') }; break }
$modelProfile = Resolve-StrataModelProfile -StrataRoot $StrataRoot -Model $Model
$batch = $modelProfile.Batch
foreach ($file in @($batch, $modelProfile.Config)) {
    if (-not (Test-Path -LiteralPath $file)) { throw "No se encontro $file" }
}
$modelConfig = Get-Content -LiteralPath $modelProfile.Config -Raw | ConvertFrom-Json
$modelPort = if ($modelConfig.PSObject.Properties['port']) { [int]$modelConfig.port } else { 8080 }
if (-not (Test-StrataPortAvailable -Port $modelPort)) {
    throw 'El puerto configurado ya esta ocupado. Este script no detiene servidores ajenos. Para abrir Strata existente, usa start_web_strata.ps1.'
}
Set-StrataDefaultContext -ConfigPath $modelProfile.Config
$logDirectory = Join-Path $PSScriptRoot 'logs'
New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
$log = Join-Path $logDirectory ('model-' + $modelPort + '-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.log')
# The run-*.bat that setup writes passes --open; this launcher never opens the browser (start_web_strata.ps1 does),
# so it starts the same server directly. The .bat stays the sign that the model is installed.
$command = (ConvertTo-StrataCmdPath -Path $modelProfile.Python) + ' -u -m serve.server --engine strata --config ' +
           (ConvertTo-StrataCmdPath -Path $modelProfile.Config) + " --host 127.0.0.1 --port $modelPort"
Invoke-StrataOwnedServer -Command $command -WorkingDirectory $modelProfile.Root -Port $modelPort -LogPath $log -Label $modelProfile.Label
