<#
.SYNOPSIS
  OpenTrace installer for a Hantek DSO5072P on Windows 10/11.
.DESCRIPTION
  .\install.ps1                 install: check the PC, show the plan, ask, install
  .\install.ps1 -Yes            no questions (the way back to the original program is kept, md5 checks stay on)
  .\install.ps1 -DryRun         check the PC and show the plan, never touches the scope or the system
  .\install.ps1 -Check          additionally read the scope (changes nothing) and compare it with this package
  .\install.ps1 -Autostart      also start OpenTrace at every power-up (default: ask; -NoAutostart: never)
  .\install.ps1 -Uninstall      go back to the original program (-Yes skips the question, -Purge also deletes our files on the scope)

  Needs: the scope switched on, its rear USB-B port connected to this PC, the WinUSB driver for it (phase 3 explains
  how to install it once with Zadig). Use the release archive: it contains the built firmware (Windows has no ARM
  compiler step). If scripts are blocked:  powershell -ExecutionPolicy Bypass -File .\install.ps1
  Guide: docs\INSTALL.md
#>
[CmdletBinding()]
param(
    [switch]$Yes,
    [switch]$DryRun,
    [switch]$Check,
    [switch]$Uninstall,
    [switch]$Purge,
    [switch]$Autostart,
    [switch]$NoAutostart
)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
$env:PYTHONIOENCODING = 'utf-8'

Write-Host ""; Write-Host "OpenTrace is experimental software, tested on one DSO5072P. The original program stays as the way back; use this at your own risk." -ForegroundColor Yellow
function Say($m)  { Write-Host ""; Write-Host "== $m" -ForegroundColor Cyan }
function Note($m) { Write-Host "   $m" }
function Ask($q) {
    if ($Yes) { return $true }
    $r = Read-Host "$q [y/N]"
    return ($r -match '^[yY]')
}
function Stop-Here($m) { Write-Host $m -ForegroundColor Yellow; exit 1 }

# ------------------------------------------------------------------------------------------ 1 PC tools
Say "1/5 This PC: Python, pyusb, libusb"
$PyCmd = $null
foreach ($name in @('py -3', 'python', 'python3')) {
    $cand = @($name -split ' ')
    if (-not (Get-Command $cand[0] -ErrorAction SilentlyContinue)) { continue }
    try {
        $extra = @($cand | Select-Object -Skip 1)
        $v = & $cand[0] @extra -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $v -match '^(\d+)\.(\d+)$' -and ([int]$Matches[1] -gt 3 -or ([int]$Matches[1] -eq 3 -and [int]$Matches[2] -ge 10))) {
            $PyCmd = $cand; Note "Python $v ($name)"; break
        }
    } catch { }   # the Microsoft Store placeholder "python" fails here: ignore it
}
if (-not $PyCmd) {
    Write-Host "Python 3.10 or newer was not found." -ForegroundColor Yellow
    Write-Host "Install it, then open a NEW PowerShell window and run this script again:"
    Write-Host "    winget install --id Python.Python.3.12 -e"
    Write-Host "  or download it from https://www.python.org/downloads/  (tick 'Add python.exe to PATH')."
    exit 1
}
function Invoke-Sys([string[]]$a) { $extra = @($PyCmd | Select-Object -Skip 1); & $PyCmd[0] @extra @a | Out-Host }

$VenvPy = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
function Test-Modules($exe) {
    try { & $exe -c "import usb.core, numpy, libusb_package" 2>$null } catch { return $false }
    return ($LASTEXITCODE -eq 0)
}
if ((Test-Path $VenvPy) -and (Test-Modules $VenvPy)) {
    Note "using the Python environment in .venv"
} elseif ($DryRun) {
    Note "(dry run) pyusb, numpy and libusb are not installed yet: a private environment .venv would be created and tools\requirements.txt installed"
    $VenvPy = $null
} else {
    Note "pyusb, numpy and libusb (libusb-package) are installed into a private environment .venv (nothing system-wide)."
    if (-not (Ask "Create .venv and install tools\requirements.txt?")) { Stop-Here "Stopped: nothing installed." }
    if (-not (Test-Path $VenvPy)) { Invoke-Sys @('-m', 'venv', '.venv'); if ($LASTEXITCODE -ne 0) { Stop-Here "python -m venv failed." } }
    & $VenvPy -m pip install --quiet --upgrade pip
    & $VenvPy -m pip install -r tools\requirements.txt
    if ($LASTEXITCODE -ne 0) { Stop-Here "pip failed: check the internet connection and run this script again." }
}
# runs tools\install.py, shows its output, leaves the exit code in $script:Rc (not in the pipeline)
function Invoke-Install([string[]]$a) {
    if ($VenvPy) { & $VenvPy tools\install.py @a | Out-Host } else { Invoke-Sys (@('tools\install.py') + $a) }
    $script:Rc = $LASTEXITCODE
}

# ------------------------------------------------------------------------------------------ uninstall: short path
if ($Uninstall) {
    Say "Going back to the original program"
    Write-Host @"
What this does (on the scope, over USB):
  - /dso/run.sh is restored from /dso/run.sh.orig, the optional early-boot hook and our boot logo are removed
  - OpenTrace stops starting at power-up; after the next power-cycle the scope runs the original program again
  - without -Purge our files in /own stay on the scope (harmless, and a later install is faster)
"@
    $a = @('--uninstall'); if ($Purge) { $a += '--purge' }
    if ($DryRun) { Invoke-Install ($a + '--dry-run'); exit 0 }
    if (-not (Ask "Restore the original program now?")) { Write-Host "stopped, nothing changed"; exit 0 }
    Invoke-Install $a
    if ($script:Rc -ne 0) { Stop-Here "The uninstaller reported a problem (see above). The scope still starts the original program after a power-cycle if OpenTrace was never made the default." }
    Write-Host ""
    Write-Host "Done. Power-cycle the scope: it starts the original program."
    Write-Host "Removing this PC's side is optional: delete this folder (it contains .venv); the WinUSB driver can stay or be removed in Device Manager."
    exit 0
}

# ------------------------------------------------------------------------------------------ 2 firmware
Say "2/5 Firmware and UI assets"
$have = @('target\otd\otd', 'target\otdog', 'target\ownd', 'ui_build\bg.raw', 'ui_build\font.bin') | ForEach-Object { Test-Path (Join-Path $PSScriptRoot $_) }
if ($have -contains $false) {
    Write-Host "The built firmware is missing in this folder." -ForegroundColor Yellow
    Write-Host "Use the release archive (opentrace-<version>.zip from the Releases page): it contains the finished firmware."
    Write-Host "Building from source needs the ARM compiler and is done on Linux (see docs\INSTALL.md)."
    exit 1
}
Note "prebuilt firmware and UI assets found"

# ------------------------------------------------------------------------------------------ 3 USB driver
Say "3/5 USB driver (WinUSB)"
$dev = $null
try {
    $dev = Get-PnpDevice -PresentOnly -ErrorAction Stop | Where-Object { $_.InstanceId -like 'USB\VID_049F&PID_505A*' } | Select-Object -First 1
} catch { }
$driverOk = $false
if ($dev) {
    $svc = $null
    try { $svc = (Get-PnpDeviceProperty -InstanceId $dev.InstanceId -KeyName 'DEVPKEY_Device_Service' -ErrorAction Stop).Data } catch { }
    Note "scope found: $($dev.FriendlyName)  (driver service: $svc)"
    if ($svc -eq 'WinUSB') { $driverOk = $true; Note "WinUSB driver is installed" }
} else {
    Note "the scope is not visible (switched on? rear USB-B cable connected? it is a few seconds after power-on)"
}
if (-not $driverOk) {
    Write-Host @"

   The scope needs the WinUSB driver once. Step by step:
     1. Switch the scope on and connect its rear USB-B port to this PC. Wait until the original program is running.
     2. Download and start Zadig:  https://zadig.akeo.ie   (or:  winget install --id akeo.ie.Zadig -e)
     3. In Zadig open the menu  Options > List All Devices.
     4. Pick the device with USB ID  049F 505A  in the drop-down (a name like "Gadget Serial" / "Hantek", never your keyboard or mouse).
     5. In the driver box right of the green arrow choose  WinUSB, then press  Replace Driver  (or Install Driver).
     6. Wait for "installed successfully", close Zadig, unplug and replug the cable once.
   Zadig only changes the driver of that one device. Undo: Device Manager > the device > Uninstall device (tick "delete the driver").
"@
    if (-not $DryRun -and $dev -and -not $Yes) {
        [void](Read-Host "Press Enter when the driver is installed (or Ctrl+C to stop)")
    }
}

# ------------------------------------------------------------------------------------------ 4 probe
Say "4/5 Plan and probe"
Invoke-Install @('--dry-run')
if ($DryRun -and -not $Check) { Write-Host ""; Write-Host "dry run: nothing was written to the scope or the system"; exit 0 }
Write-Host ""; Write-Host "Reading the scope (changes nothing):"
Invoke-Install @('--check')
if ($script:Rc -eq 3) {
    Write-Host ""; Write-Host "Stopped: this scope is not a model OpenTrace knows (see above). Nothing was written, the original program keeps running."
    Write-Host "How to help with a profile for your model: docs\CONTRIBUTING-DEVICES.md"; exit 3
}
if ($script:Rc -ne 0) { Note "(differences or no connection: see the messages above)" }
if ($Check) { exit 0 }
if ($DryRun) { Write-Host ""; Write-Host "dry run: nothing was written to the scope or the system"; exit 0 }

# ------------------------------------------------------------------------------------------ 5 install
Say "5/5 Install"
Write-Host @"
First time on a scope that still runs the original program:
  - the installer uploads a small bridge, hands over to it (RAM only), uploads OpenTrace, and starts it
  - the start script /dso/run.sh is replaced only with autostart (the original is kept as run.sh.orig)
  - without autostart a power-cycle brings the original program back: a safe first try
"@
if (-not (Ask "Install OpenTrace now?")) { Write-Host "stopped, nothing installed"; exit 0 }
Invoke-Install @()
if ($script:Rc -ne 0) { Stop-Here "The installer stopped with an error (see above). Nothing is half-written: files are checked by md5 before they replace anything." }
Write-Host ""
if ($Autostart) { Invoke-Install @('--install-boot') }
elseif (-not $NoAutostart -and -not $Yes) {
    if (Ask "Start OpenTrace by itself at every power-up (the original program stays as the fallback)?") { Invoke-Install @('--install-boot') }
}
Write-Host ""
Write-Host "Done. Back to the original program any time:  .\install.ps1 -Uninstall   (details: docs\INSTALL.md)"
