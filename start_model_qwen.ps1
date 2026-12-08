# Context: at least 131072 tokens (128K); a run config below that is raised to 131072, more (e.g. 262144) is kept.
# Auto-fit: before a Qwen4 start it measures free VRAM/RAM and starts with the largest context and conversations
# that fit (a temp copy of the run config, never an edit of it); below 131072 tokens with 1 conversation it
# refuses to start and says what to close.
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

# ---- auto-fit begin (S18, S19). The same block is in start_model_qwen.ps1 and start_web_strata.ps1 (a test checks it).
# Before a Qwen4 start, measure free VRAM and available RAM and start with the largest context and conversations
# that fit, through a temp copy of the run config (the person's config is never edited for this). Qwen3.8 has no
# measurements and starts as configured. Sizes in GiB unless the name says MiB; sources: odd/tasks/qwen4-upgrade.md
# T27 and L14-L17 (T20 start logs on the RTX 5070 Ti 16 GB).
# RAM kept free for Windows and other programs while the model runs (T27).
$StrataAutoFitRamHeadroomGiB = 6.0
# VRAM kept free for other programs on a shared card (1.5 GiB): UD then gets this --vram-reserve-mib (its config has
# 512; Compact already reserves 1536 or more).
$StrataAutoFitVramHeadroomMiB = 1536
# A card is shared when its free VRAM is below its total minus this.
$StrataAutoFitSharedCardGiB = 1.0
# KV host copy pinned at start per 131072 tokens (UD, and each Compact slot): measured UD 1.29 GiB at 128K and 2.58
# at 256K; Compact "experts pinned 5.0 GiB" at 2 slots x 262144.
$StrataAutoFitKvGiBPer128K = 1.29
# Engine working memory besides the pinned parts (T27 estimate).
$StrataAutoFitWorkGiB = 2.0
# UD expert arena locked in RAM (measured "loaded 19.92 GiB").
$StrataAutoFitUdArenaGiB = 19.9
# Optional PLE tables: the engine locks them only when RAM allows, else reads them from the SSD (L17).
$StrataAutoFitUdPleGiB = 10.7
$StrataAutoFitCompactPleGiB = 20.3
# Free VRAM needed to start. UD: trunk 1.77 + MTP 0.93 + KV window + work, plus a usable expert cache.
# Compact: trunk 2.11 + drafter reserve 1.87 + some experts.
$StrataAutoFitUdMinVramGiB = 8.0
$StrataAutoFitCompactMinVramGiB = 6.0
# Contexts tried below the configured one, largest first; never below 131072 (S4, S19).
$StrataAutoFitContexts = @(262144, 196608, 131072)
$StrataAutoFitMinContext = 131072
# Compact's q4-lite engine budgets pinned RAM as physical RAM - 2 GiB, ignoring other programs (L17); this flag caps
# it (engine/src/q4lite/q4_main.cpp). UD's engine reads the VRAM reserve flag (engine/src/program/generate.cpp).
$StrataAutoFitRamBudgetFlag = '--ram-budget-mib'
$StrataAutoFitVramReserveFlag = '--vram-reserve-mib'
# Context flags (UD, Compact) and the slot flags serve reads (serve/qwen4_kind.py).
$StrataAutoFitContextFlags = @('--max-context', '--max-ctx')
$StrataAutoFitSlotFlags = @('--parallel', '--batch', '--slots')

function Format-StrataGiB {
    param([double]$Value)
    return $Value.ToString('0.0', [Globalization.CultureInfo]::InvariantCulture)
}

function Get-StrataAutoFitRamNeedGiB {
    param([string]$Model, [long]$Context, [int]$Slots)
    $kv = $StrataAutoFitKvGiBPer128K * $Context / 131072
    if ($Model -eq 'qwen4-ud') { return $StrataAutoFitUdArenaGiB + $kv + $StrataAutoFitWorkGiB + $StrataAutoFitRamHeadroomGiB }
    return $Slots * $kv + $StrataAutoFitWorkGiB + $StrataAutoFitRamHeadroomGiB
}

function Get-StrataAutoFit {
    # Pure decision: the settings to start with for the given free memory; reads and writes nothing.
    # Slots, VramReserveMiB and RamBudgetMiB are $null to keep the config's; Refuse is the explanation when even
    # 131072 tokens with 1 conversation do not fit (S19).
    param([ValidateSet('qwen4-ud', 'qwen4-compact')][string]$Model, [long]$ConfigContext, [int]$DefaultSlots = 1,
          [double]$FreeVramGiB, [double]$TotalVramGiB, [double]$AvailRamGiB, [int]$ConfigVramReserveMiB = 0)
    $ud = $Model -eq 'qwen4-ud'
    $label = if ($ud) { 'Qwen4 UD-Q4_K_XL' } else { 'Qwen4 Compact' }
    $minVram = if ($ud) { $StrataAutoFitUdMinVramGiB } else { $StrataAutoFitCompactMinVramGiB }
    $ple = if ($ud) { $StrataAutoFitUdPleGiB } else { $StrataAutoFitCompactPleGiB }
    if ($ud -or $DefaultSlots -lt 1) { $DefaultSlots = 1 }
    if ($ConfigContext -lt $StrataAutoFitMinContext) { $ConfigContext = $StrataAutoFitMinContext }
    # As configured first, then 1 conversation, then smaller contexts with 1 conversation; never above the config.
    $candidates = @([pscustomobject]@{ Context = $ConfigContext; Slots = $DefaultSlots })
    if ($DefaultSlots -gt 1) { $candidates += [pscustomobject]@{ Context = $ConfigContext; Slots = 1 } }
    foreach ($context in $StrataAutoFitContexts) {
        if ($context -lt $ConfigContext) { $candidates += [pscustomobject]@{ Context = [long]$context; Slots = 1 } }
    }
    $free = 'libres: ' + (Format-StrataGiB $FreeVramGiB) + ' GB VRAM, ' + (Format-StrataGiB $AvailRamGiB) + ' GB RAM'
    $vramShort = $minVram - $FreeVramGiB
    $chosen = -1
    if ($vramShort -le 0) {
        for ($i = 0; $i -lt $candidates.Count; $i++) {
            $need = Get-StrataAutoFitRamNeedGiB $Model $candidates[$i].Context $candidates[$i].Slots
            if ($need -le $AvailRamGiB) { $chosen = $i; break }
        }
    }
    if ($chosen -lt 0) {
        $ramShort = (Get-StrataAutoFitRamNeedGiB $Model $StrataAutoFitMinContext 1) - $AvailRamGiB
        $missing = @()
        foreach ($short in @(@($ramShort, 'RAM'), @($vramShort, 'VRAM'))) {
            if ($short[0] -gt 0) {
                $up = [Math]::Ceiling([Math]::Round($short[0] * 10, 6)) / 10
                $missing += (Format-StrataGiB $up) + ' GB de ' + $short[1]
            }
        }
        $text = 'No arranco ' + $label + ': no cabe ni con ' + $StrataAutoFitMinContext + ' tokens y 1 conversacion (' +
                $free + '). Faltan ' + ($missing -join ' y ') + '.'
        if ($ramShort -gt 0) { $text += ' Para liberar RAM cierra Docker Desktop/WSL, navegadores u otros programas grandes.' }
        if ($vramShort -gt 0) {
            $text += ' Para liberar VRAM cierra los programas que usan la tarjeta grafica (juegos, editores de video, otros modelos).'
        }
        if ($ud -and $FreeVramGiB -ge $StrataAutoFitCompactMinVramGiB -and
            (Get-StrataAutoFitRamNeedGiB 'qwen4-compact' $StrataAutoFitMinContext 1) -le $AvailRamGiB) {
            $text += ' Qwen4 Compact si cabe ahora: eligelo en la ventana o usa -Model qwen4-compact.'
        }
        return [pscustomobject]@{ Context = $null; Slots = $null; VramReserveMiB = $null; RamBudgetMiB = $null
                                  Refuse = $text + ' Luego vuelve a ejecutar este script.'; Changed = $false
                                  Message = $null; Notes = @() }
    }
    $pick = $candidates[$chosen]
    $notes = @()
    $budget = $null
    if ($AvailRamGiB -lt (Get-StrataAutoFitRamNeedGiB $Model $pick.Context $pick.Slots) + $ple) {
        $notes += 'La tabla PLE (' + (Format-StrataGiB $ple) + ' GB) no cabe en la RAM libre: el motor la leera del SSD (algo mas lento).'
        # Only then can Compact's own budget (physical RAM - 2 GiB) lock RAM that other programs are using.
        if (-not $ud) { $budget = [int][Math]::Floor(($AvailRamGiB - $StrataAutoFitRamHeadroomGiB) * 1024) }
    }
    $reserve = $null
    if ($ud -and $FreeVramGiB -lt $TotalVramGiB - $StrataAutoFitSharedCardGiB -and
        $ConfigVramReserveMiB -lt $StrataAutoFitVramHeadroomMiB) {
        $reserve = $StrataAutoFitVramHeadroomMiB
        $notes += 'La tarjeta grafica ya la usan otros programas: reservo ' + $reserve + ' MiB de VRAM para ellos.'
    }
    $word = if ($pick.Slots -eq 1) { 'conversacion' } else { 'conversaciones' }
    $head = if ($chosen -eq 0) { 'Memoria suficiente' } else { 'Memoria justa' }
    return [pscustomobject]@{
        Context = $pick.Context
        Slots = $(if ($ud -or $chosen -eq 0) { $null } else { $pick.Slots })
        VramReserveMiB = $reserve; RamBudgetMiB = $budget; Refuse = $null
        Changed = ($chosen -ne 0 -or $null -ne $reserve -or $null -ne $budget)
        Message = $head + ' (' + $free + '): arranco con ' + $pick.Context + ' tokens y ' + $pick.Slots + ' ' + $word + '.'
        Notes = $notes
    }
}

function Get-StrataAutoFitArgValue {
    # The value after the first of $Flags; the person's "user_args" win over "args" as in serve (user_args.merge).
    param($Config, [string[]]$Flags)
    foreach ($key in @('user_args', 'args')) {
        if (-not $Config.PSObject.Properties[$key] -or $null -eq $Config.$key) { continue }
        $list = @($Config.$key)
        for ($i = 0; $i -lt $list.Count - 1; $i++) {
            if ($Flags -contains [string]$list[$i]) { return [string]$list[$i + 1] }
        }
    }
    return $null
}

function ConvertTo-StrataAutoFitNumber {
    param([string]$Text)
    $value = [double]0
    if ([double]::TryParse($Text, [Globalization.NumberStyles]::Float, [Globalization.CultureInfo]::InvariantCulture,
        [ref]$value)) { return $value }
    return $null
}

function Get-StrataAutoFitInput {
    # What the config asks for: context, conversations (what serve would choose for Compact when nobody did:
    # 2 at 256K, 3 at 128K on this 16 GB card, serve/qwen4_kind.py parallel_for), VRAM reserve and GPU index.
    param($Config, [string]$Model)
    $context = ConvertTo-StrataAutoFitNumber (Get-StrataAutoFitArgValue $Config $StrataAutoFitContextFlags)
    if ($null -eq $context -or $context -lt $StrataAutoFitMinContext) { $context = $StrataAutoFitMinContext }
    $slots = 1
    if ($Model -eq 'qwen4-compact') {
        $asked = ConvertTo-StrataAutoFitNumber (Get-StrataAutoFitArgValue $Config $StrataAutoFitSlotFlags)
        if ($null -ne $asked) { $slots = [int]$asked }
        elseif ($Config.PSObject.Properties['parallel'] -and ($Config.parallel -is [int] -or $Config.parallel -is [long])) {
            $slots = [int]$Config.parallel
        } elseif ($context -gt 131072) { $slots = 2 } else { $slots = 3 }
    }
    $reserve = ConvertTo-StrataAutoFitNumber (Get-StrataAutoFitArgValue $Config @($StrataAutoFitVramReserveFlag))
    $gpu = 0
    if ($Config.PSObject.Properties['gpu'] -and $null -ne $Config.gpu) {
        $first = ConvertTo-StrataAutoFitNumber (([string](@($Config.gpu)[0]) -split ',')[0])
        if ($null -ne $first) { $gpu = [int]$first }
    }
    return [pscustomobject]@{
        ConfigContext = [long]$context; DefaultSlots = [Math]::Max(1, $slots)
        ConfigVramReserveMiB = $(if ($null -eq $reserve) { 0 } else { [int]$reserve }); GpuIndex = $gpu
    }
}

function Get-StrataMemoryMeasure {
    # Free and total VRAM of the GPU (nvidia-smi, MiB) and available RAM, in GiB; $null when one cannot be read.
    # STRATA_AUTOFIT_FREE_VRAM_GIB, STRATA_AUTOFIT_TOTAL_VRAM_GIB and STRATA_AUTOFIT_AVAIL_RAM_GIB replace a
    # measure only when set (tests); a value that is not a number stands for a measure that is not available.
    param([int]$GpuIndex = 0)
    $free = $null; $total = $null; $ram = $null
    if ($null -ne $env:STRATA_AUTOFIT_FREE_VRAM_GIB) {
        $free = ConvertTo-StrataAutoFitNumber $env:STRATA_AUTOFIT_FREE_VRAM_GIB
        $total = $free
        if ($null -ne $env:STRATA_AUTOFIT_TOTAL_VRAM_GIB) { $total = ConvertTo-StrataAutoFitNumber $env:STRATA_AUTOFIT_TOTAL_VRAM_GIB }
    } else {
        $smi = Get-Command nvidia-smi -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($smi) {
            try {
                # All lines first: stopping the pipe early (Select-Object -First) leaves $LASTEXITCODE at -1.
                $lines = @(& $smi.Source --query-gpu=memory.free,memory.total --format=csv,noheader,nounits "--id=$GpuIndex" 2>$null)
                if ($LASTEXITCODE -eq 0 -and $lines.Count -gt 0 -and [string]$lines[0] -match '^\s*(\d+)\s*,\s*(\d+)\s*$') {
                    $free = [double]$Matches[1] / 1024; $total = [double]$Matches[2] / 1024
                }
            } catch { }
        }
    }
    if ($null -ne $env:STRATA_AUTOFIT_AVAIL_RAM_GIB) {
        $ram = ConvertTo-StrataAutoFitNumber $env:STRATA_AUTOFIT_AVAIL_RAM_GIB
    } else {
        try { $ram = [double](Get-CimInstance Win32_OperatingSystem -ErrorAction Stop).FreePhysicalMemory / 1MB } catch { }
    }
    if ($null -eq $free -or $null -eq $total -or $null -eq $ram) { return $null }
    return [pscustomobject]@{ FreeVramGiB = $free; TotalVramGiB = $total; AvailRamGiB = $ram }
}

function Set-StrataAutoFitArg {
    # $List with the value after each of $Flags set to $Value; with -Add, appended as $Flags[0] when none is there.
    param([object[]]$List, [string[]]$Flags, [string]$Value, [switch]$Add)
    $out = @($List)
    $found = $false
    for ($i = 0; $i -lt $out.Count - 1; $i++) {
        if ($Flags -contains [string]$out[$i]) { $out[$i + 1] = $Value; $found = $true }
    }
    if (-not $found -and $Add) { $out += @($Flags[0], $Value) }
    return ,$out
}

function Get-StrataSharedSettingsPath {
    # serve keeps the Chat settings shared with other apps next to the config it was started with.
    param([string]$ConfigPath)
    return ($ConfigPath -replace '\.[^.\\/]*$', '') + '.shared-settings.json'
}

function Get-StrataAutoFitHash {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    return [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash([IO.File]::ReadAllBytes($Path)))
}

function Write-StrataAutoFitConfig {
    # A copy of the run config with the fitted values in %TEMP% (its shared Chat settings too); returns its path.
    param([string]$ConfigPath, [string]$Model, [long]$Context, $Slots = $null, $VramReserveMiB = $null,
          $RamBudgetMiB = $null)
    $config = Get-Content -LiteralPath $ConfigPath -Raw | ConvertFrom-Json
    foreach ($key in @('args', 'user_args')) {
        if (-not $config.PSObject.Properties[$key] -or $null -eq $config.$key) { continue }
        $add = $key -eq 'args'
        $list = Set-StrataAutoFitArg -List $config.$key -Flags $StrataAutoFitContextFlags -Value ([string]$Context)
        if ($null -ne $Slots) { $list = Set-StrataAutoFitArg -List $list -Flags $StrataAutoFitSlotFlags -Value ([string]$Slots) }
        if ($null -ne $VramReserveMiB) {
            $list = Set-StrataAutoFitArg -List $list -Flags @($StrataAutoFitVramReserveFlag) -Value ([string]$VramReserveMiB) -Add:$add
        }
        if ($null -ne $RamBudgetMiB) {
            $list = Set-StrataAutoFitArg -List $list -Flags @($StrataAutoFitRamBudgetFlag) -Value ([string]$RamBudgetMiB) -Add:$add
        }
        $config.$key = $list
    }
    if ($null -ne $Slots) {
        if ($config.PSObject.Properties['parallel']) { $config.parallel = [int]$Slots }
        else { $config | Add-Member -NotePropertyName 'parallel' -NotePropertyValue ([int]$Slots) }
    }
    $copy = Join-Path ([IO.Path]::GetTempPath()) ('strata-autofit-' + $Model + '-' + $PID + '.json')
    [IO.File]::WriteAllText($copy, (($config | ConvertTo-Json -Depth 50) + "`n"), [Text.UTF8Encoding]::new($false))
    $shared = Get-StrataSharedSettingsPath -ConfigPath $ConfigPath
    if (Test-Path -LiteralPath $shared) {
        Copy-Item -LiteralPath $shared -Destination (Get-StrataSharedSettingsPath -ConfigPath $copy) -Force
    }
    # Where the copy's Chat settings go back to, and how that file was at start (Sync-StrataAutoFitChatSettings).
    $origin = [ordered]@{ shared = $shared; hash = (Get-StrataAutoFitHash $shared); owner = $PID }
    [IO.File]::WriteAllText(($copy -replace '\.json$', '.origin.json'), ($origin | ConvertTo-Json), [Text.UTF8Encoding]::new($false))
    return $copy
}

function Sync-StrataAutoFitChatSettings {
    # serve saves Chat settings next to the copy it runs with: carry changes back to the person's file. Never throws.
    param([string]$Path)
    try {
        $marker = $Path -replace '\.json$', '.origin.json'
        if (-not (Test-Path -LiteralPath $marker)) { return }
        $origin = Get-Content -LiteralPath $marker -Raw | ConvertFrom-Json
        $temp = Get-StrataSharedSettingsPath -ConfigPath $Path
        $now = Get-StrataAutoFitHash $temp
        if ($now -eq $origin.hash) { return }
        $real = [string]$origin.shared
        if ((Get-StrataAutoFitHash $real) -ne $origin.hash) {
            if ($null -eq $now) { Write-Host ('Aviso: ' + $real + ' cambio durante este arranque; no lo sobrescribo ni lo borro.'); return }
            $saved = ($real -replace '\.json$', '') + '.autofit-' + $origin.owner + '.json'
            Copy-Item -LiteralPath $temp -Destination $saved -Force -ErrorAction Stop
            Write-Host ('Aviso: ' + $real + ' cambio durante este arranque; no lo sobrescribo. Los ajustes del Chat de este arranque quedan en ' + $saved + '.')
        } elseif ($null -eq $now) {
            # A missing copy is never read as a deletion: the copy may have failed or %TEMP% been cleaned.
            return
        }
        else {
            Copy-Item -LiteralPath $temp -Destination ($real + '.autofit-' + $origin.owner + '.tmp') -Force -ErrorAction Stop
            Move-Item -LiteralPath ($real + '.autofit-' + $origin.owner + '.tmp') -Destination $real -Force -ErrorAction Stop
        }
    } catch { Write-Host ('No pude guardar los ajustes del Chat de este arranque: ' + $_.Exception.Message) }
}

function Remove-StrataAutoFitConfig {
    param([string]$Path)
    Sync-StrataAutoFitChatSettings -Path $Path
    foreach ($file in @($Path, (Get-StrataSharedSettingsPath -ConfigPath $Path), ($Path -replace '\.json$', '.origin.json'))) {
        Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue
    }
}

function Remove-StrataStaleAutoFitConfigs {
    # A start closed by force cannot remove its copy; drop copies (and their chat settings) whose process is gone.
    $files = @(Get-ChildItem -LiteralPath ([IO.Path]::GetTempPath()) -Filter 'strata-autofit-*' -File -ErrorAction SilentlyContinue)
    foreach ($file in @($files | Sort-Object { $_.Name -notlike '*.origin.json' })) {
        if ($file.Name -match '^strata-autofit-.+-(\d+)\.') {
            if ($null -eq (Get-Process -Id ([int]$Matches[1]) -ErrorAction SilentlyContinue)) {
                if ($file.Name -like '*.origin.json') { Sync-StrataAutoFitChatSettings -Path ($file.FullName -replace '\.origin\.json$', '.json') }
                Remove-Item -LiteralPath $file.FullName -Force -ErrorAction SilentlyContinue
            }
        }
    }
}

function Resolve-StrataAutoFitConfig {
    # The run config to start with: the person's own, or a fitted temp copy. Throws the explanation (S19).
    param([string]$Model, [string]$ConfigPath)
    if ($Model -notin @('qwen4-ud', 'qwen4-compact')) { return $ConfigPath }
    Remove-StrataStaleAutoFitConfigs
    $config = Get-Content -LiteralPath $ConfigPath -Raw | ConvertFrom-Json
    $wanted = Get-StrataAutoFitInput -Config $config -Model $Model
    $memory = Get-StrataMemoryMeasure -GpuIndex $wanted.GpuIndex
    if ($null -eq $memory) {
        Write-Host 'No pude medir la memoria libre (nvidia-smi o RAM): arranco con la configuracion tal cual.'
        return $ConfigPath
    }
    $fit = Get-StrataAutoFit -Model $Model -ConfigContext $wanted.ConfigContext -DefaultSlots $wanted.DefaultSlots `
        -FreeVramGiB $memory.FreeVramGiB -TotalVramGiB $memory.TotalVramGiB -AvailRamGiB $memory.AvailRamGiB `
        -ConfigVramReserveMiB $wanted.ConfigVramReserveMiB
    if ($fit.Refuse) { throw $fit.Refuse }
    Write-Host $fit.Message
    foreach ($note in $fit.Notes) { Write-Host $note }
    if (-not $fit.Changed) { return $ConfigPath }
    $copy = Write-StrataAutoFitConfig -ConfigPath $ConfigPath -Model $Model -Context $fit.Context -Slots $fit.Slots `
        -VramReserveMiB $fit.VramReserveMiB -RamBudgetMiB $fit.RamBudgetMiB
    Write-Host ('Ajuste solo para este arranque: ' + $copy + ' (tu configuracion no cambia).')
    Write-Host 'Los ajustes del Chat se guardan en los tuyos al cerrar; los cambios en Settings de la pagina web solo valen para este arranque (editan la copia temporal).'
    return $copy
}
# ---- auto-fit end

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
# The person's config, or a temp copy fitted to the free memory (S18); throws the explanation when nothing fits (S19).
$startConfig = Resolve-StrataAutoFitConfig -Model $Model -ConfigPath $modelProfile.Config
try {
    $logDirectory = Join-Path $PSScriptRoot 'logs'
    New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
    $log = Join-Path $logDirectory ('model-' + $modelPort + '-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.log')
    # The run-*.bat that setup writes passes --open; this launcher never opens the browser (start_web_strata.ps1 does),
    # so it starts the same server directly. The .bat stays the sign that the model is installed.
    $command = (ConvertTo-StrataCmdPath -Path $modelProfile.Python) + ' -u -m serve.server --engine strata --config ' +
               (ConvertTo-StrataCmdPath -Path $startConfig) + " --host 127.0.0.1 --port $modelPort"
    Invoke-StrataOwnedServer -Command $command -WorkingDirectory $modelProfile.Root -Port $modelPort -LogPath $log -Label $modelProfile.Label
} finally {
    if ($startConfig -ne $modelProfile.Config) { Remove-StrataAutoFitConfig -Path $startConfig }
}
