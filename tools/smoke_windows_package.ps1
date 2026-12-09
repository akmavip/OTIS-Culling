# Native Windows UI Automation smoke for a one-file build and six verified RAW fixtures.
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $Exe,
    [Parameter(Mandatory)] [string] $RawFixtures,
    [Parameter(Mandatory)] [string] $Output,
    [Parameter(Mandatory)] [string] $Python,
    [ValidateSet('1', '1.25')] [string] $QtScaleFactor = '1'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Windows.Forms, System.Drawing
Add-Type -ReferencedAssemblies System.Drawing -TypeDefinition @'
using System;
using System.Drawing;
using System.Drawing.Imaging;
using System.Text;
using System.Runtime.InteropServices;

public static class OtisCullingSmokeInput {
    private delegate bool EnumCallback(IntPtr window, IntPtr value);
    [StructLayout(LayoutKind.Sequential)] private struct Point { public int X, Y; }
    [StructLayout(LayoutKind.Sequential)] private struct Rect { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")] private static extern bool EnumWindows(EnumCallback callback, IntPtr value);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")] private static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] private static extern IntPtr WindowFromPoint(Point point);
    [DllImport("user32.dll")] private static extern bool GetCursorPos(out Point point);
    [DllImport("user32.dll")] private static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] private static extern void mouse_event(uint flags, uint x, uint y, uint data, UIntPtr extra);
    [DllImport("user32.dll")] private static extern bool SetWindowPos(IntPtr window, IntPtr after, int x, int y, int width, int height, uint flags);
    [DllImport("user32.dll")] private static extern int GetWindowLong(IntPtr window, int index);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out int process);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] private static extern int GetWindowText(IntPtr window, StringBuilder text, int max);
    [DllImport("user32.dll")] private static extern bool ScreenToClient(IntPtr window, ref Point point);
    [DllImport("user32.dll")] private static extern bool GetClientRect(IntPtr window, out Rect rect);
    [DllImport("user32.dll")] private static extern bool GetWindowRect(IntPtr window, out Rect rect);
    [DllImport("user32.dll")] private static extern bool PrintWindow(IntPtr window, IntPtr dc, uint flags);
    [DllImport("user32.dll")] private static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
    [DllImport("user32.dll")] private static extern bool PostMessage(IntPtr window, uint message, IntPtr w, IntPtr l);
    [DllImport("user32.dll")] private static extern uint MapVirtualKey(uint code, uint mode);

    public static IntPtr Window(int process, string prefix) {
        IntPtr found = IntPtr.Zero;
        EnumWindows((window, unused) => {
            int pid;
            GetWindowThreadProcessId(window, out pid);
            if (pid != process || !IsWindowVisible(window)) return true;
            var title = new StringBuilder(512);
            GetWindowText(window, title, title.Capacity);
            if (!title.ToString().StartsWith(prefix, StringComparison.Ordinal)) return true;
            found = window;
            return false;
        }, IntPtr.Zero);
        return found;
    }

    public static bool OwnsForeground(int expectedProcess) {
        int process;
        GetWindowThreadProcessId(GetForegroundWindow(), out process);
        return process == expectedProcess;
    }

    public static int Owner(IntPtr window) {
        int process;
        GetWindowThreadProcessId(window, out process);
        return process;
    }

    public static int[] PrepareCaptionClick(IntPtr window, int expectedProcess) {
        var previous = SetThreadDpiAwarenessContext(new IntPtr(-4));
        try {
            if (Owner(window) != expectedProcess || !IsWindowVisible(window))
                throw new InvalidOperationException("The candidate window identity changed");
            int wasTopmost = (GetWindowLong(window, -20) & 8) != 0 ? 1 : 0;
            // Bring only this owned candidate above other windows without
            // pretending that SetForegroundWindow granted keyboard focus.
            if (!SetWindowPos(window, new IntPtr(-1), 0, 0, 0, 0, 0x0013))
                throw new InvalidOperationException("Could not reveal the candidate titlebar");
            Rect bounds;
            if (!GetWindowRect(window, out bounds) || bounds.Right - bounds.Left < 200
                || bounds.Bottom - bounds.Top < 200) {
                RestoreTopmost(window, expectedProcess, wasTopmost);
                throw new InvalidOperationException("Candidate titlebar bounds unavailable");
            }
            int x = bounds.Left + Math.Min(160, (bounds.Right - bounds.Left) / 2);
            int y = bounds.Top + 16;
            if (Owner(WindowFromPoint(new Point { X = x, Y = y })) != expectedProcess) {
                RestoreTopmost(window, expectedProcess, wasTopmost);
                throw new InvalidOperationException("Candidate does not own the titlebar click point");
            }
            return new int[] { x, y, wasTopmost };
        } finally {
            if (previous != IntPtr.Zero) SetThreadDpiAwarenessContext(previous);
        }
    }

    public static void ClickCaption(IntPtr window, int expectedProcess, int x, int y) {
        var previous = SetThreadDpiAwarenessContext(new IntPtr(-4));
        Point original;
        bool captured = GetCursorPos(out original);
        try {
            if (Owner(window) != expectedProcess
                || Owner(WindowFromPoint(new Point { X = x, Y = y })) != expectedProcess)
                throw new InvalidOperationException("Candidate or titlebar point changed before activation");
            if (!SetCursorPos(x, y))
                throw new InvalidOperationException("Could not move to the verified candidate titlebar");
            mouse_event(0x0002, 0, 0, 0, UIntPtr.Zero);
            mouse_event(0x0004, 0, 0, 0, UIntPtr.Zero);
            System.Threading.Thread.Sleep(100);
        } finally {
            if (captured) SetCursorPos(original.X, original.Y);
            if (previous != IntPtr.Zero) SetThreadDpiAwarenessContext(previous);
        }
    }

    public static void RestoreTopmost(IntPtr window, int expectedProcess, int wasTopmost) {
        if (Owner(window) == expectedProcess)
            SetWindowPos(window, new IntPtr(wasTopmost != 0 ? -1 : -2), 0, 0, 0, 0, 0x0013);
    }

    public static void Click(IntPtr window, int left, int top, int right, int bottom) {
        // UI Automation rectangles are physical pixels. Match that coordinate
        // system while converting to the target window's client coordinates.
        var previous = SetThreadDpiAwarenessContext(new IntPtr(-4));
        try {
            var first = new Point { X = left, Y = top };
            var last = new Point { X = right, Y = bottom };
            Rect rect;
            if (!ScreenToClient(window, ref first) || !ScreenToClient(window, ref last)
                || !GetClientRect(window, out rect))
                throw new InvalidOperationException("Could not locate the candidate control");
            first.X = Math.Max(first.X, 0);
            first.Y = Math.Max(first.Y, 0);
            last.X = Math.Min(last.X, rect.Right);
            last.Y = Math.Min(last.Y, rect.Bottom);
            if (last.X <= first.X || last.Y <= first.Y)
                throw new InvalidOperationException("UIA control has no visible area in its own window");
            int x = first.X + (last.X - first.X) / 2;
            int y = first.Y + (last.Y - first.Y) / 2;
            var packed = new IntPtr((y << 16) | (x & 0xffff));
            if (!PostMessage(window, 0x0200, IntPtr.Zero, packed)
                || !PostMessage(window, 0x0201, new IntPtr(1), packed)
                || !PostMessage(window, 0x0202, IntPtr.Zero, packed))
                throw new InvalidOperationException("Could not post targeted mouse click");
        } finally {
            if (previous != IntPtr.Zero) SetThreadDpiAwarenessContext(previous);
        }
    }

    public static void Key(IntPtr window, int key) {
        int scan = (int)MapVirtualKey((uint)key, 0);
        int bits = (scan << 16) | 1;
        if (!PostMessage(window, 0x0100, new IntPtr(key), new IntPtr(bits))
            || !PostMessage(window, 0x0101, new IntPtr(key), new IntPtr(unchecked(bits | (int)0xc0000000))))
            throw new InvalidOperationException("Could not post targeted keystroke");
    }

    public static int[] Screenshot(IntPtr window, string file) {
        var previous = SetThreadDpiAwarenessContext(new IntPtr(-4));
        try {
            Rect bounds;
            if (!GetWindowRect(window, out bounds)) throw new InvalidOperationException("Window bounds unavailable");
            int width = bounds.Right - bounds.Left;
            int height = bounds.Bottom - bounds.Top;
            if (width < 100 || height < 100 || width > 8192 || height > 8192)
                throw new InvalidOperationException("Unexpected screenshot dimensions");
            using (var pixels = new Bitmap(width, height, PixelFormat.Format24bppRgb)) {
                using (var graphics = Graphics.FromImage(pixels)) {
                    var dc = graphics.GetHdc();
                    try {
                        if (!PrintWindow(window, dc, 2))
                            throw new InvalidOperationException("Native candidate window capture failed");
                    } finally {
                        graphics.ReleaseHdc(dc);
                    }
                }
                pixels.Save(file, ImageFormat.Png);
            }
            return new int[] { width, height };
        } finally {
            if (previous != IntPtr.Zero) SetThreadDpiAwarenessContext(previous);
        }
    }

    public static void Close(IntPtr window) {
        if (!PostMessage(window, 0x0010, IntPtr.Zero, IntPtr.Zero))
            throw new InvalidOperationException("Could not send close to the smoke window");
    }
}
'@

$Exe = (Resolve-Path -LiteralPath $Exe).ProviderPath
$RawFixtures = (Resolve-Path -LiteralPath $RawFixtures).ProviderPath
$Python = (Resolve-Path -LiteralPath $Python).ProviderPath
$Output = [IO.Path]::GetFullPath($Output)
if (Test-Path -LiteralPath $Output) { throw 'Choose a new smoke report path' }
$null = New-Item -ItemType Directory -Path (Split-Path -Parent $Output) -Force
$visualName = [IO.Path]::GetFileNameWithoutExtension($Output) + '-visual'
$visualDir = Join-Path (Split-Path -Parent $Output) $visualName
$null = New-Item -ItemType Directory -Path $visualDir
$buildPath = Join-Path (Split-Path -Parent $Exe) 'build-report.json'
$build = Get-Content -LiteralPath $buildPath -Raw -Encoding UTF8 | ConvertFrom-Json
$exeHash = (Get-FileHash -LiteralPath $Exe -Algorithm SHA256).Hash.ToLowerInvariant()
if ($build.status -ne 'PACKAGE_CONTENTS_VERIFIED' -or $build.exe_sha256 -cne $exeHash) {
    throw 'The executable SHA-256 does not match its verified package report'
}
$referencePath = Join-Path $PSScriptRoot 'reference/cc0_raw_reference.json'
$reference = Get-Content -LiteralPath $referencePath -Raw -Encoding UTF8 | ConvertFrom-Json
$referenceNames = @($reference.records.camera_file)
$expected = @{}
foreach ($record in $reference.records) {
    $path = Join-Path $RawFixtures $record.camera_file
    if ((Get-Item -LiteralPath $path).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'Smoke source must contain regular files'
    }
    $hash = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($hash -cne $record.source_sha256) { throw "RAW fixture checksum differs: $($record.camera_file)" }
    $expected[$record.camera_file] = $hash
}
if ($expected.Count -ne 6) { throw 'Six verified RAW fixtures are required' }

$processName = [IO.Path]::GetFileName($Exe).Replace("'", "''")
$report = [ordered]@{
    status = 'FAIL'
    captured_at_utc = [DateTime]::UtcNow.ToString('o')
    source_git_commit = $build.source_git_commit
    exe_sha256 = $exeHash
    authenticode_status = $build.authenticode_status
    windows_version = [Environment]::OSVersion.VersionString
    requested_qt_scale_factor = $QtScaleFactor
    fixture_sha256 = $expected
    cases = @()
}

function Wait-Observed([string] $Label, [scriptblock] $Check, [int] $Timeout = 90) {
    $watch = [Diagnostics.Stopwatch]::StartNew()
    do {
        $value = & $Check
        if ($null -ne $value -and $value -ne $false) { return $value }
        Start-Sleep -Milliseconds 200
    } while ($watch.Elapsed.TotalSeconds -lt $Timeout)
    throw "Timed out waiting for $Label"
}

function Update-Family($Run) {
    $items = @(Get-CimInstance Win32_Process -Filter "Name='$processName'")
    do {
        $added = $false
        foreach ($item in $items) {
            $idText = [string]$item.ProcessId
            if ($Run.Processes.ContainsKey($idText) -or -not $Run.Processes.ContainsKey([string]$item.ParentProcessId)) {
                continue
            }
            if (-not $item.ExecutablePath -or $item.ExecutablePath -ine $Exe) { continue }
            $found = Get-Process -Id $item.ProcessId -ErrorAction SilentlyContinue
            if ($null -eq $found) { continue }
            try {
                # Hold the real process handle to prevent PID reuse from changing observations.
                $null = $found.Handle
                $Run.Processes[$idText] = @{
                    Process = $found
                    Parent = $item.ParentProcessId
                    ModelSpawn = [string]$item.CommandLine -match '--multiprocessing-fork'
                }
                $added = $true
            } catch [InvalidOperationException] {}
        }
    } while ($added)
}

function Find-Window($Run, [string] $Title) {
    Update-Family $Run
    foreach ($entry in $Run.Processes.Values) {
        if ($entry.Process.HasExited) { continue }
        $window = [OtisCullingSmokeInput]::Window($entry.Process.Id, $Title)
        if ($window -ne [IntPtr]::Zero) { return $window }
    }
}

function Find-Control([IntPtr] $Window, $Kind, [string] $Text, [switch] $Enabled, $Within) {
    $top = if ($null -eq $Within) {
        [System.Windows.Automation.AutomationElement]::FromHandle($Window)
    } else { $Within }
    $all = $top.FindAll(
        [System.Windows.Automation.TreeScope]::Descendants,
        [System.Windows.Automation.Condition]::TrueCondition
    )
    foreach ($item in $all) {
        $info = $item.Current
        if ($info.IsOffscreen -or ($Enabled -and -not $info.IsEnabled)) { continue }
        if (($null -eq $Kind -or $info.ControlType -eq $Kind) -and $info.Name -match $Text) {
            return $item
        }
    }
}

function Click-Control([IntPtr] $Window, $Control) {
    $rect = $Control.Current.BoundingRectangle
    if ($rect.IsEmpty) { throw "Control has no visible area: $($Control.Current.Name)" }
    try {
        [OtisCullingSmokeInput]::Click($Window, [int]$rect.Left, [int]$rect.Top, [int]$rect.Right, [int]$rect.Bottom)
    } catch {
        throw "Could not click control '$($Control.Current.Name)': $($_.Exception.Message)"
    }
}

function Focus-GridWithTab($Grid) {
    $automation = [System.Windows.Automation.AutomationElement]
    $walker = [System.Windows.Automation.TreeWalker]::RawViewWalker
    $owner = $Grid.Current.ProcessId
    for ($index = 0; $index -lt 48; $index++) {
        if (-not [OtisCullingSmokeInput]::OwnsForeground($owner)) {
            throw 'Review grid is not in the candidate foreground window'
        }
        $focus = $automation::FocusedElement
        while ($null -ne $focus -and $focus.Current.ProcessId -eq $owner) {
            if ($focus.Current.Name -ceq $Grid.Current.Name) { return }
            $focus = $walker.GetParent($focus)
        }
        [System.Windows.Forms.SendKeys]::SendWait('{TAB}')
        Start-Sleep -Milliseconds 35
    }
    throw 'Tab navigation did not reach the accessible review grid'
}

function Save-Screenshot($Run, [IntPtr] $Window, [string] $Stage) {
    $name = $Stage + '.png'
    $path = Join-Path $visualDir $name
    $dimensions = [OtisCullingSmokeInput]::Screenshot($Window, $path)
    $Run.Evidence.screenshots += @{
        stage = $Stage
        relative_path = "$visualName/$name"
        sha256 = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
        width_px = $dimensions[0]
        height_px = $dimensions[1]
    }
}

function Activate-Candidate($Run) {
    $owner = [OtisCullingSmokeInput]::Owner($Run.Main)
    if (-not $Run.Processes.ContainsKey([string]$owner) -or $Run.Processes[[string]$owner].Process.HasExited) {
        throw 'The candidate window is outside the held one-file process family'
    }
    if ([OtisCullingSmokeInput]::OwnsForeground($owner)) {
        $Run.Evidence.activation = @{ method = 'already_foreground'; gui_pid = $owner; foreground_verified = $true }
        return
    }
    $point = [OtisCullingSmokeInput]::PrepareCaptionClick($Run.Main, $owner)
    try {
        # Retain fresh visual evidence before ordinary mouse activation. The
        # native helper rechecks WindowFromPoint ownership immediately at click.
        Save-Screenshot $Run $Run.Main ($Run.Name + '-before-activation')
        [OtisCullingSmokeInput]::ClickCaption($Run.Main, $owner, $point[0], $point[1])
        $null = Wait-Observed 'candidate foreground after verified titlebar click' {
            [OtisCullingSmokeInput]::OwnsForeground($owner)
        } 5
        $Run.Evidence.activation = @{
            method = 'verified_titlebar_click'; gui_pid = $owner
            window_handle = $Run.Main.ToInt64(); point = @($point[0], $point[1])
            window_from_point_verified = $true; foreground_verified = $true
        }
    } finally {
        [OtisCullingSmokeInput]::RestoreTopmost($Run.Main, $owner, $point[2])
    }
}

function Set-Edit($Control, [string] $Value) {
    $pattern = $Control.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
    $pattern.SetValue($Value)
}

function Select-ComboOption([IntPtr] $Window, $Combo, [string] $Name) {
    $appProcessId = $Combo.Current.ProcessId
    $value = $Combo.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
    if ($value.Current.Value -ceq $Name) { return }
    Click-Control $Window $Combo
    $nameQuery = '^' + [regex]::Escape($Name) + '$'
    $option = Wait-Observed "combo option $Name" {
        $match = Find-Control $Window ([System.Windows.Automation.ControlType]::ListItem) $nameQuery -Enabled
        if ($null -ne $match) { return $match }
        $automation = [System.Windows.Automation.AutomationElement]
        $condition = [System.Windows.Automation.PropertyCondition]::new($automation::ProcessIdProperty, $appProcessId)
        foreach ($top in $automation::RootElement.FindAll([System.Windows.Automation.TreeScope]::Children, $condition)) {
            $match = Find-Control $Window ([System.Windows.Automation.ControlType]::ListItem) $nameQuery -Enabled -Within $top
            if ($null -ne $match) { return $match }
        }
    } 8
    if ($option.Current.ProcessId -ne $appProcessId -or -not [OtisCullingSmokeInput]::OwnsForeground($appProcessId)) {
        throw 'Mode popup is not the foreground of the candidate process'
    }
    # Qt popup selection uses the foreground popup's keyboard focus. Both mode
    # lists put the requested choice last, as verified through UI Automation.
    [System.Windows.Forms.SendKeys]::SendWait('{END}{ENTER}')
    $null = Wait-Observed "combo value $Name" { $value.Current.Value -ceq $Name } 5
}

function Start-FixtureCase([string] $CaseName) {
    $scope = Join-Path ([IO.Path]::GetTempPath()) ("otis-culling-smoke-" + [Guid]::NewGuid().ToString('N'))
    $source = Join-Path $scope 'source'
    $state = Join-Path $scope 'state'
    $export = Join-Path $scope 'export'
    $null = New-Item -ItemType Directory -Path $source, $state, $export
    foreach ($name in $referenceNames) {
        Copy-Item -LiteralPath (Join-Path $RawFixtures $name) -Destination (Join-Path $source $name)
    }

    $start = [Diagnostics.ProcessStartInfo]::new($Exe)
    $start.UseShellExecute = $false
    $start.WorkingDirectory = Split-Path -Parent $Exe
    $start.EnvironmentVariables['LOCALAPPDATA'] = $state
    $start.EnvironmentVariables['USERPROFILE'] = $scope
    $start.EnvironmentVariables['QT_QPA_PLATFORM'] = 'windows'
    $start.EnvironmentVariables['QT_SCALE_FACTOR'] = $QtScaleFactor
    foreach ($name in @('OTIS_CULLING_FACE_LANDMARKER','OTIS_CULLING_BLINKCNN','OTIS_CULLING_ENABLE_FACE_RESEARCH','QT_SCREEN_SCALE_FACTORS')) {
        $start.EnvironmentVariables.Remove($name)
    }
    $process = [Diagnostics.Process]::Start($start)
    $null = $process.Handle
    $family = @{}
    $family[[string]$process.Id] = @{ Process = $process; Parent = $null; ModelSpawn = $false }
    return @{
        Source = $source; State = $state; Export = $export; Processes = $family
        Parent = $process; Name = $CaseName; Main = [IntPtr]::Zero
        Evidence = [ordered]@{ case = $CaseName; parent_pid = $process.Id; forced_cleanup = $false; screenshots = @() }
    }
}

function Open-Source($Run) {
    $Run.Main = Wait-Observed 'one-file main window' { Find-Window $Run 'OTIS_CULLING' }
    $Run.Evidence.gui_observed = $true
    Activate-Candidate $Run
    $kind = [System.Windows.Automation.ControlType]
    $mode = Find-Control $Run.Main $kind::ComboBox '^Chế độ nguồn JPG và RAW$'
    if ($null -eq $mode) { throw 'Missing source mode control' }
    Select-ComboOption $Run.Main $mode 'Chỉ RAW'
    $path = Find-Control $Run.Main $kind::Edit '^Đường dẫn thư mục ảnh$' -Enabled
    if ($null -eq $path) { throw 'Missing source path input' }
    Set-Edit $path $Run.Source
    $path.SetFocus()
    [OtisCullingSmokeInput]::Key($Run.Main, 13)
    $analyze = Wait-Observed 'Analyze is available' {
        Find-Control $Run.Main $kind::Button '^Phân tích$' -Enabled
    }
    $Run.Evidence.source_scan_ready = $true
    Click-Control $Run.Main $analyze
}

function Complete-Copy($Run) {
    $kind = [System.Windows.Automation.ControlType]
    $summary = Wait-Observed 'six analyzed camera RAWs with accurate counts' {
        Update-Family $Run
        Find-Control $Run.Main $kind::Text '^Đã lọc 6 ảnh · Lỗi 0 · Đạt 6$'
    } 150
    $rawLabelQuery = '^RAW: ' + [regex]::Escape($Run.Source) + '$'
    $rawLabel = Find-Control $Run.Main $kind::Text $rawLabelQuery
    if ($null -eq $rawLabel) { throw 'RAW-only source label does not identify the effective source' }
    $Run.Evidence.post_analysis_summary = $summary.Current.Name
    $Run.Evidence.raw_source_after_analysis = $rawLabel.Current.Name
    $Run.Evidence.analysis_complete = $true
    Save-Screenshot $Run $Run.Main 'raw-analysis-completed'

    $listView = Find-Control $Run.Main $null '^Danh sách$' -Enabled
    if ($null -eq $listView) {
        $top = [System.Windows.Automation.AutomationElement]::FromHandle($Run.Main)
        $all = $top.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
        $Run.Evidence.review_controls = @($all | Where-Object { $_.Current.ControlType.ProgrammaticName -match 'Button|CheckBox|RadioButton' } | ForEach-Object { $_.Current.Name })
        throw 'List review mode is unavailable'
    }
    Click-Control $Run.Main $listView
    $cardPattern = '^(?:' + (($referenceNames | ForEach-Object { [regex]::Escape($_) }) -join '|') + ')$'
    $grid = Find-Control $Run.Main $kind::List '^Danh sách ảnh để duyệt$'
    if ($null -eq $grid) { throw 'Accessible review grid is unavailable' }
    $card = Wait-Observed 'visible RAW grid card' {
        $item = Find-Control $Run.Main $kind::ListItem $cardPattern -Enabled -Within $grid
        if ($null -ne $item -and $item.Current.BoundingRectangle.Height -lt 180) { $item }
    } 10
    $Run.Evidence.reviewed_card = $card.Current.Name
    Focus-GridWithTab $grid
    [OtisCullingSmokeInput]::Key($Run.Main, 36)
    [OtisCullingSmokeInput]::Key($Run.Main, 32)
    $null = Wait-Observed 'manual reject counter' {
        Find-Control $Run.Main $null '^Lỗi 1$' -Enabled
    } 10
    $summary = Wait-Observed 'terminal counts reflecting the manual reject' {
        Find-Control $Run.Main $kind::Text '^Đã lọc 6 ảnh · Lỗi 1 · Đạt 5$'
    } 10
    $rawLabel = Find-Control $Run.Main $kind::Text $rawLabelQuery
    if ($null -eq $rawLabel) { throw 'RAW-only source label changed after manual review' }
    $Run.Evidence.post_manual_summary = $summary.Current.Name
    $Run.Evidence.raw_source_after_manual_review = $rawLabel.Current.Name
    Save-Screenshot $Run $Run.Main 'manual-review-completed'
    $transfer = Find-Control $Run.Main $kind::Button '^Chuyển ảnh đạt · 5$' -Enabled
    if ($null -eq $transfer) { throw 'Transfer control is unavailable' }
    Click-Control $Run.Main $transfer

    $dialog = Wait-Observed 'COPY transfer dialog' { Find-Window $Run 'Chuyển ảnh đã chọn' }
    $destination = Find-Control $dialog $kind::Edit '^Thư mục đích chuyển ảnh$' -Enabled
    if ($null -eq $destination) { throw 'Missing COPY destination input' }
    Set-Edit $destination $Run.Export
    $mode = Find-Control $dialog $kind::ComboBox '^Phương thức chuyển ảnh$' -Enabled
    if ($null -eq $mode) { throw 'Missing COPY mode control' }
    Select-ComboOption $dialog $mode 'COPY'
    $preview = Find-Control $dialog $kind::Button '^Kiểm tra và lập kế hoạch$' -Enabled
    Click-Control $dialog $preview
    try {
        $confirm = Wait-Observed 'verified COPY dry run' {
            Find-Control $dialog $kind::Button '^Xác nhận COPY$' -Enabled
        } 10
    } catch {
        $diagnostic = Find-Control $dialog $kind::Text '^(?:MOVE bị khóa|Không thể lập|Không có ảnh|Kế hoạch chưa)'
        if ($null -ne $diagnostic) { $Run.Evidence.copy_preview_diagnostic = $diagnostic.Current.Name }
        [OtisCullingSmokeInput]::Close($dialog)
        [OtisCullingSmokeInput]::Close($Run.Main)
        throw
    }
    if (@(Get-ChildItem -LiteralPath $Run.Export -File -Recurse).Count) { throw 'COPY preview wrote files' }
    $Run.Evidence.preview_export_empty = $true
    Save-Screenshot $Run $dialog 'copy-preview-before-confirmation'
    Click-Control $dialog $confirm
    $confirmation = Wait-Observed 'explicit confirmation dialog' { Find-Window $Run 'Xác nhận COPY' }
    $yes = Find-Control $confirmation $kind::Button '^(?:&?Yes|&?Có)$' -Enabled
    if ($null -eq $yes) { throw 'Missing explicit Yes confirmation' }
    Click-Control $confirmation $yes
    $null = Wait-Observed 'COPY committed' {
        Find-Control $dialog $kind::Text '^COPY: COMMITTED'
    } 120
    $Run.Evidence.copy_committed = $true
    Save-Screenshot $Run $dialog 'copy-completed'
    $close = Find-Control $dialog $kind::Button '^Đóng / Hủy kế hoạch$' -Enabled
    Click-Control $dialog $close
}

function Close-FixtureCase($Run, [bool] $Cancelled) {
    if ($Cancelled) {
        $model = Wait-Observed 'live model after at least one completed inference' {
            Update-Family $Run
            $part = Find-Control $Run.Main ([System.Windows.Automation.ControlType]::Text) '^(?:Chấm ảnh [1-5]/6|Đã tìm \d+.*(?:đã phân tích|Đã phân tích) [1-5]\b)'
            if ($null -ne $part) {
                $Run.Processes.Values | Where-Object { $_.ModelSpawn -and -not $_.Process.HasExited } | Select-Object -First 1
            }
        } 70
        $Run.Evidence.active_model_pid_before_close = $model.Process.Id
    }
    [OtisCullingSmokeInput]::Close($Run.Main)
    $null = Wait-Observed 'natural bootloader, GUI and worker shutdown' {
        Update-Family $Run
        @($Run.Processes.Values | Where-Object { -not $_.Process.HasExited }).Count -eq 0
    } 75
    $Run.Evidence.parent_exit_code = $Run.Parent.ExitCode
    if (@($Run.Processes.Values | Where-Object { $_.Process.ExitCode -ne 0 }).Count) {
        throw 'One or more bootloader, GUI or worker processes returned nonzero'
    }

    $catalog = Join-Path $Run.State 'OTIS_CULLING/sessions-v3.db'
    $params = @((Join-Path $PSScriptRoot 'verify_packaged_review.py'), '--catalog', $catalog, '--export', $Run.Export)
    if ($Cancelled) { $params += '--cancelled' }
    $verified = & $Python @params
    if ($LASTEXITCODE -ne 0) { throw 'Packaged SQLite and COPY evidence verification failed' }
    $Run.Evidence.application = $verified | ConvertFrom-Json
    if (-not $Cancelled) {
        if ($Run.Evidence.application.manual_decision.name -cne $Run.Evidence.reviewed_card) {
            throw 'The persisted manual decision does not match the reviewed RAW card'
        }
        foreach ($workerId in $Run.Evidence.application.worker_pids) {
            if (-not $Run.Processes.ContainsKey([string]$workerId)) {
                throw "Persisted native worker was outside the observed one-file process tree: $workerId"
            }
        }
    }
}

function Save-FixtureEvidence($Run) {
    Update-Family $Run
    if (-not $Run.Parent.HasExited) {
        foreach ($title in @('Xác nhận COPY', 'Chuyển ảnh đã chọn', 'OTIS_CULLING')) {
            $window = Find-Window $Run $title
            if ($null -ne $window) { [OtisCullingSmokeInput]::Close($window) }
        }
        $null = $Run.Parent.WaitForExit(8000)
    }
    foreach ($entry in $Run.Processes.Values) {
        if (-not $entry.Process.HasExited) {
            $Run.Evidence.forced_cleanup = $true
            $entry.Process.Kill()
            $null = $entry.Process.WaitForExit(8000)
        }
    }
    $Run.Evidence.processes = @(
        foreach ($entry in $Run.Processes.Values) {
            @{
                pid = $entry.Process.Id
                parent_pid = $entry.Parent
                multiprocessing_fork = $entry.ModelSpawn
                exited = $entry.Process.HasExited
                exit_code = $(if ($entry.Process.HasExited) { $entry.Process.ExitCode })
            }
        }
    )
    $published = @(Get-ChildItem -LiteralPath $Run.Source -File -Recurse)
    $Run.Evidence.fixture_copies_unchanged = (
        $published.Count -eq $expected.Count -and
        @($published | Where-Object {
            -not $expected.ContainsKey($_.Name) -or $_.DirectoryName -ine $Run.Source -or
            (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant() -cne $expected[$_.Name]
        }).Count -eq 0
    )
    $report.cases += $Run.Evidence
    if (-not $Run.Evidence.fixture_copies_unchanged -or $Run.Evidence.forced_cleanup) {
        $Run.Evidence.status = 'FAIL'
        $Run.Evidence.cleanup_error = 'Source verification or natural process shutdown failed'
    }
}

try {
    foreach ($caseName in @('analyze_review_copy_close', 'close_during_native_analysis')) {
        $run = Start-FixtureCase $caseName
        try {
            Open-Source $run
            $cancelled = $caseName -eq 'close_during_native_analysis'
            if (-not $cancelled) { Complete-Copy $run }
            Close-FixtureCase $run $cancelled
            $run.Evidence.status = 'PASS'
        } catch {
            $run.Evidence.status = 'FAIL'
            $run.Evidence.error = $_.Exception.Message
            $run.Evidence.error_at = $_.InvocationInfo.PositionMessage.Trim()
        } finally {
            Save-FixtureEvidence $run
        }
    }
    $report.external_fixtures_unchanged = @($referenceNames | Where-Object {
        (Get-FileHash -LiteralPath (Join-Path $RawFixtures $_) -Algorithm SHA256).Hash.ToLowerInvariant() -cne $expected[$_]
    }).Count -eq 0
    if (-not $report.external_fixtures_unchanged) { throw 'External fixture content changed' }
    if (@($report.cases | Where-Object status -ne 'PASS').Count) { throw 'One or more native smoke cases failed' }
    $report.status = 'PACKAGED_NATIVE_SMOKE_PASS'
} catch {
    $report.error = $_.Exception.Message
    $report.error_at = $_.InvocationInfo.PositionMessage.Trim()
} finally {
    $json = $report | ConvertTo-Json -Depth 10
    [IO.File]::WriteAllText($Output, $json + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
    Write-Output $json
}
if ($report.status -ne 'PACKAGED_NATIVE_SMOKE_PASS') { exit 2 }
