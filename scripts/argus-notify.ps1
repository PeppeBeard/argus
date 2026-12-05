param(
    [string]$Title = "ARGUS",
    [string]$Message = "Task complete, choom.",
    [ValidateSet("info", "warn", "error")]
    [string]$Level = "info"
)

# ============================================================================
# ARGUS TOAST v3 - RED DISTRICT, unified palette + task-aware
# Same state-color map as the HUD now:
#   info  -> #FF2A6D pink  (was red - now matches HUD COMPLETE)
#   warn  -> #FCEE0C yellow
#   error -> #9D00FF purple (was magenta - matches HUD FAILURE)
#   red #FF003C reserved for RUNNING state (spinner/HUD frame)
# HUD ping now names the task by Title: "WARN|<Title>|<message>" etc.
# ============================================================================

# --- HUD ping: fire-and-forget, never blocks or breaks the toast -----------
# Only the DETACHED CHILD pings the HUD (parent's env var is removed before
# the child runs, so the child sees it unset -> pings once, not twice).
$argusHome = if ($env:ARGUS_HOME) { $env:ARGUS_HOME } else { Join-Path $env:APPDATA 'Argus' }
$hudDir = if ($env:ARGUS_HUD) { $env:ARGUS_HUD } else { Join-Path $argusHome 'hud' }
$hudWriter = Join-Path $PSScriptRoot 'argus-activity.ps1'

# Self-detach: re-launch hidden and exit immediately so the caller never waits
if (-not $env:ARGUS_NOTIFY_SPAWNED) {
    $env:ARGUS_NOTIFY_SPAWNED = "1"
    $shell = if (Get-Command pwsh -ErrorAction SilentlyContinue) { 'pwsh' } else { 'powershell' }
    Start-Process $shell -ArgumentList
        "-NoProfile", "-ExecutionPolicy", "Bypass", "-STA",
        "-File", $PSCommandPath,
        "-Title", $Title, "-Message", $Message, "-Level", $Level
    ) -WindowStyle Hidden
    Remove-Item Env:ARGUS_NOTIFY_SPAWNED -ErrorAction SilentlyContinue
    exit 0
}

if (Test-Path $hudWriter) {
    try {
        if ($Level -eq 'warn') {
            & $hudWriter -Event WARN -Msg "$Title :: $Message" | Out-Null
        } elseif ($Level -eq 'error') {
            & $hudWriter -Event ERROR -Msg "$Title :: $Message" | Out-Null
        } else {
            & $hudWriter -Event DONE -Msg "$Title :: $Message" | Out-Null
        }
    } catch { }
}

# Black box: log any crash ourselves
$log = Join-Path $argusHome 'logs
otify.err.log'

# ---- Slot system: stack concurrent toasts instead of dogpiling ----------
$slotDir = Join-Path $argusHome 'state	oast-slots'
$mySlotFile = $null

function Claim-Slot {
    if (-not (Test-Path $slotDir)) { New-Item -ItemType Directory -Path $slotDir | Out-Null }
    Get-ChildItem $slotDir -Filter '*.slot' -ErrorAction SilentlyContinue | ForEach-Object {
        $pidIn = (Get-Content $_.FullName -ErrorAction SilentlyContinue)
        if ($pidIn -and -not (Get-Process -Id $pidIn -ErrorAction SilentlyContinue)) {
            Remove-Item $_.FullName -Force -ErrorAction SilentlyContinue
        }
    }
    $taken = @(Get-ChildItem $slotDir -Filter '*.slot' -ErrorAction SilentlyContinue |
               ForEach-Object { [int]($_.BaseName) })
    for ($i = 0; $i -lt 10; $i++) {
        if ($taken -notcontains $i) {
            $script:mySlotFile = Join-Path $slotDir "$i.slot"
            Set-Content -Path $script:mySlotFile -Value $PID
            return $i
        }
    }
    return 0
}

try {
    Add-Type -AssemblyName PresentationFramework, PresentationCore, WindowsBase

    $slot = Claim-Slot
    if ($mySlotFile -eq $null) { $mySlotFile = Join-Path $slotDir "0.slot" }

    # Level-based accent + glyph + status line (unified RED DISTRICT palette)
    switch ($Level) {
        "info"  { $accent = "#FF2A6D"; $glyph = "[OK]"; $status = "STATUS: COMPLETE" }
        "warn"  { $accent = "#FCEE0C"; $glyph = "[!!]"; $status = "STATUS: WARNING" }
        "error" { $accent = "#9D00FF"; $glyph = "[XX]"; $status = "STATUS: FAILURE" }
    }

    # XAML-escape anything user/MCP-supplied before interpolation
    $eTitle   = [System.Security.SecurityElement]::Escape($Title)
    $eMessage = [System.Security.SecurityElement]::Escape($Message)

    # Screen geometry - bottom right, stacked upward per slot
    $screen = [System.Windows.SystemParameters]::WorkArea
    $w = 380; $h = 110
    $left = $screen.Right - $w - 24
    $top  = $screen.Bottom - $h - 16 - ($slot * 126)

    $xaml = @"
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Width="$w" Height="$h" WindowStyle="None" AllowsTransparency="True"
        Background="Transparent" ShowInTaskbar="False" Topmost="True"
        Left="$left" Top="$top">
  <Border CornerRadius="2" BorderThickness="1" BorderBrush="#55$($accent.Substring(1))"
          Background="#F2050608" Padding="0">
    <Border.Effect>
      <DropShadowEffect Color="$accent" BlurRadius="28" ShadowDepth="0" Opacity="0.85"/>
    </Border.Effect>
    <Grid>
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="Auto"/>
        <ColumnDefinition Width="*"/>
      </Grid.ColumnDefinitions>
      <Border Grid.Column="0" Width="4" Background="$accent"/>
      <DockPanel Grid.Column="1" Margin="16,10,14,10">
        <Border DockPanel.Dock="Left" Width="38" Height="38" CornerRadius="2"
                Background="#0A0508" BorderBrush="#45$($accent.Substring(1))"
                BorderThickness="1" VerticalAlignment="Center" x:Name="GlyphBox">
          <Border.Effect>
            <DropShadowEffect Color="$accent" BlurRadius="14" ShadowDepth="0" Opacity="0.9"/>
          </Border.Effect>
          <TextBlock Text="$glyph" Foreground="$accent" FontSize="12"
                     FontWeight="Bold" FontFamily="Consolas"
                     HorizontalAlignment="Center" VerticalAlignment="Center"/>
        </Border>
        <StackPanel DockPanel.Dock="Top" Margin="12,0,0,0">
          <TextBlock Foreground="#7A7A8C" FontSize="9" FontFamily="Consolas"
                     Margin="0,0,0,2" Text="//ARGUS :: UPLINK"/>
          <TextBlock Foreground="$accent" FontSize="13" FontWeight="Bold"
                     FontFamily="Consolas"><Run Text="&#9654; "/><Run Text="$eTitle"/></TextBlock>
        </StackPanel>
        <StackPanel DockPanel.Dock="Bottom" Margin="12,4,0,0" VerticalAlignment="Bottom">
          <TextBlock Foreground="#F0CDD3" FontSize="12" FontFamily="Consolas"
                     TextWrapping="Wrap" MaxWidth="300"
                     Margin="0,2,0,4"><Run Text="&gt; "/><Run Text="$eMessage"/></TextBlock>
          <StackPanel Orientation="Horizontal">
            <TextBlock Foreground="$accent" FontSize="9" FontFamily="Consolas"
                       Text="$status"/>
            <TextBlock Foreground="$accent" FontSize="9" FontFamily="Consolas"
                       Text="_" x:Name="Cursor" Margin="4,0,0,0"/>
          </StackPanel>
        </StackPanel>
      </DockPanel>
    </Grid>
  </Border>
</Window>
"@

    $reader = New-Object System.IO.StringReader($xaml)
    $xml    = New-Object System.Xml.XmlTextReader($reader)
    $win    = [System.Windows.Markup.XamlReader]::Load($xml)

    # Blinking terminal cursor (infinite)
    $cursor = $win.FindName("Cursor")
    $blink  = New-Object System.Windows.Media.Animation.DoubleAnimation(1, 0, ([TimeSpan]::FromMilliseconds(450)))
    $blink.RepeatBehavior = [System.Windows.Media.Animation.RepeatBehavior]::Forever
    $blink.AutoReverse    = $true
    $cursor.BeginAnimation([System.Windows.Controls.TextBlock]::OpacityProperty, $blink)

    # Glyph flicker (neon sign instability)
    $glyphBox = $win.FindName("GlyphBox")
    $flicker = New-Object System.Windows.Media.Animation.DoubleAnimation(1, 0.55, ([TimeSpan]::FromMilliseconds(90)))
    $flicker.RepeatBehavior = [System.Windows.Media.Animation.RepeatBehavior]::Forever
    $flicker.AutoReverse    = $true
    $flicker.BeginTime = [TimeSpan]::FromMilliseconds(600)
    $glyphBox.BeginAnimation([System.Windows.UIElement]::OpacityProperty, $flicker)

    # Fade in -> hold -> fade out, chained
    $fadeIn  = New-Object System.Windows.Media.Animation.DoubleAnimation(0, 1, ([TimeSpan]::FromMilliseconds(250)))
    $hold    = New-Object System.Windows.Media.Animation.DoubleAnimation(1, 1, ([TimeSpan]::FromMilliseconds(5000)))
    $fadeOut = New-Object System.Windows.Media.Animation.DoubleAnimation(1, 0, ([TimeSpan]::FromMilliseconds(900)))

    $fadeIn.Add_Completed({
        $win.BeginAnimation([System.Windows.Window]::OpacityProperty, $hold)
    })
    $hold.Add_Completed({
        $win.BeginAnimation([System.Windows.Window]::OpacityProperty, $fadeOut)
    })
    $fadeOut.Add_Completed({
        $win.Close()
        $win.Dispatcher.InvokeShutdown()
    })

    # Two-tone synth chirp
    [Console]::Beep(520, 70) | Out-Null
    Start-Sleep -Milliseconds 60
    [Console]::Beep(392, 110) | Out-Null

    $win.Opacity = 0
    $win.Show()
    $win.BeginAnimation([System.Windows.Window]::OpacityProperty, $fadeIn)
    [System.Windows.Threading.Dispatcher]::Run()

    exit 0
}
catch {
    Add-Content -Path $log -Value "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') ARGUS NOTIFY CRASH: $_"
    exit 1
}
finally {
    if ($mySlotFile -and (Test-Path $mySlotFile)) {
        Remove-Item $mySlotFile -Force -ErrorAction SilentlyContinue
    }
}
