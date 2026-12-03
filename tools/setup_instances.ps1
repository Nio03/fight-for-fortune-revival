# Builds two isolated Vita3K instances (A and B) on one Windows PC, to play Uncharted: Fight for
# Fortune online against yourself (or to test the servers).
#
#   .\setup_instances.ps1 -Source D:\Vita3K -Build D:\Vita3K-online
#
# -Source is your Vita3K install, with the firmware and the game (PCSA00088, patch 1.01) installed;
# -Build is a folder with the fork's Vita3K.exe (an extracted release or a build output).
#
# Each instance is a portable Vita3K: instances\<X>\bin holds the fork's build, and
# instances\<X>\bin\portable holds its own config, log, cache and Vita file system. Firmware and
# the installed game are junctions to the source install (only read); ux0\user\00 (user name
# = online ID, savedata, trophies) is a copy per instance, so the two never share writable data.
#
# Nothing in the source install is changed. Re-running refreshes the binaries and config, and keeps
# each instance's ux0\user unless -ResetUsers is given.

param(
    [Parameter(Mandatory)][string]$Source,
    [Parameter(Mandatory)][string]$Build,
    [string]$Root = "$PSScriptRoot\..\instances",
    [string]$NameA = '',            # Default: the source user's name
    [string]$NameB = 'FffRival',
    [string]$Server = '127.0.0.1:31313',      # NP server (vita-np-server): Settings > Network > NP Server
    [string]$HttpServer = '127.0.0.1:31380',  # Game server (uga_server.py): Settings > Network > HTTP Redirect
    [switch]$ResetUsers
)
$ErrorActionPreference = 'Stop'
$Build = (Resolve-Path $Build).Path
New-Item -ItemType Directory -Force $Root | Out-Null
$Root = (Resolve-Path $Root).Path
$titleId = 'PCSA00088'
$commId = 'NPWR03973_00'

[xml]$userXml = Get-Content "$Source\ux0\user\00\user.xml"
if (-not $NameA) { $NameA = $userXml.user.name }

function Set-Junction($link, $target) {
    if (Test-Path $link) { return }
    New-Item -ItemType Directory -Force (Split-Path $link) | Out-Null
    New-Item -ItemType Junction -Path $link -Target $target | Out-Null
}

foreach ($inst in @(@{ Id = 'A'; Name = $NameA; Win = 0 }, @{ Id = 'B'; Name = $NameB; Win = 1 })) {
    $dir = Join-Path $Root $inst.Id
    $bin = Join-Path $dir 'bin'
    $port = Join-Path $bin 'portable'
    $fs = Join-Path $port 'fs'

    # Binaries: the fork's Release output (copied so a rebuild never runs under a live instance)
    New-Item -ItemType Directory -Force $bin | Out-Null
    robocopy $Build $bin /E /XD portable /NFL /NDL /NJH /NJS /NP | Out-Null

    # Read-only parts of the Vita file system
    foreach ($p in 'os0', 'pd0', 'sa0', 'vs0') { Set-Junction "$fs\$p" "$Source\$p" }
    foreach ($p in 'app', 'license', 'addcont', 'patch') { Set-Junction "$fs\ux0\$p" "$Source\ux0\$p" }
    foreach ($p in 'ur0\user\00', 'ux0\data', 'tm0', 'ud0') { New-Item -ItemType Directory -Force "$fs\$p" | Out-Null }

    # The user: user.xml with this instance's name, the game's savedata and trophy data
    $user = "$fs\ux0\user\00"
    if ($ResetUsers -and (Test-Path $user)) { Remove-Item -Recurse -Force $user }
    if (-not (Test-Path "$user\user.xml")) {
        New-Item -ItemType Directory -Force $user | Out-Null
        robocopy "$Source\ux0\user\00\savedata\$titleId" "$user\savedata\$titleId" /E /NFL /NDL /NJH /NJS /NP | Out-Null
        foreach ($t in 'conf', 'data') {
            if (Test-Path "$Source\ux0\user\00\trophy\$t\$commId") {
                robocopy "$Source\ux0\user\00\trophy\$t\$commId" "$user\trophy\$t\$commId" /E /NFL /NDL /NJH /NJS /NP | Out-Null
            }
        }
        $x = [xml]$userXml.OuterXml
        $x.user.name = $inst.Name
        $avatar = $x.user.SelectSingleNode('avatar')
        if ($avatar) { $avatar.InnerText = '' }
        $x.Save("$user\user.xml")
    }

    # Config: the source's, pointed at this instance and at the servers. Discord presence is off so
    # the two instances do not compete for it. (log-level: 0 shows the game's own debug output.)
    $cfg = Get-Content "$Source\config.yml" -Raw
    $set = @{
        'pref-path'           = "$fs\"
        'user-id'             = '00'
        'user-auto-connect'   = 'true'
        'psn-signed-in'       = '1'
        'np-server'           = $Server
        'http-redirect'       = $HttpServer
        'discord-rich-presence' = 'false'
    }
    foreach ($k in $set.Keys) {
        $line = "${k}: $($set[$k])"
        if ($cfg -match "(?m)^$([regex]::Escape($k)):") { $cfg = $cfg -replace "(?m)^$([regex]::Escape($k)):.*?(\r?)$", "$line`$1" }
        # A new key goes before the YAML document end ("..."): after it, Vita3K would not read it
        elseif ($cfg -match '(?m)^\.\.\.\r?$') { $cfg = $cfg -replace '(?m)^\.\.\.(\r?)$', "$line`$1`n...`$1" }
        else { $cfg = $cfg.TrimEnd() + "`n$line`n" }
    }
    Set-Content -Path "$port\config.yml" -Value $cfg -NoNewline

    # Launcher: straight into the game
    @"
@echo off
cd /d "%~dp0bin"
start "Vita3K $($inst.Id) ($($inst.Name))" Vita3K.exe -r $titleId
"@ | Set-Content -Encoding ascii "$dir\run.bat"
    "instance $($inst.Id): user '$($inst.Name)' -> $dir"
}

# robocopy exit codes 1-3 mean "copied" or "extra files", not errors
exit 0
