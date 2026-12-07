param(
    [string]$AppDir = "d:\ClassIsland_app_windows_x64_full_folder\app-2.1.0.1-0"
)

$ErrorActionPreference = "Stop"

# Ensure UTF-8 I/O for JSON lines
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

Add-Type -Path "$AppDir\ClassIsland.Shared.dll"
Add-Type -Path "$AppDir\dotnetCampus.Ipc.dll"
Add-Type -Path "$AppDir\ClassIsland.Shared.IPC.dll"

$script:Client = $null
$script:Lessons = $null
$script:ProfileSvc = $null
$script:NavSvc = $null

function Test-ClassIslandRunning {
    $proc = Get-Process -Name "ClassIsland.Desktop" -ErrorAction SilentlyContinue
    if ($null -eq $proc) {
        $proc = Get-Process -Name "ClassIsland" -ErrorAction SilentlyContinue
    }
    return ($null -ne $proc)
}

function Ensure-Connected {
    if (-not (Test-ClassIslandRunning)) {
        $script:Client = $null
        $script:Lessons = $null
        $script:ProfileSvc = $null
        $script:NavSvc = $null
        return $false
    }

    if ($null -ne $script:Client -and $null -ne $script:Client.PeerProxy) {
        return $true
    }

    try {
        $client = [ClassIsland.Shared.IPC.IpcClient]::new()
        $null = $client.Connect().GetAwaiter().GetResult()
        $script:Client = $client
        $script:Lessons = [dotnetCampus.Ipc.CompilerServices.GeneratedProxies.GeneratedIpcFactory]::CreateIpcProxy[ClassIsland.Shared.IPC.Abstractions.Services.IPublicLessonsService]($client.Provider, $client.PeerProxy)
        $script:ProfileSvc = [dotnetCampus.Ipc.CompilerServices.GeneratedProxies.GeneratedIpcFactory]::CreateIpcProxy[ClassIsland.Shared.IPC.Abstractions.Services.IPublicProfileService]($client.Provider, $client.PeerProxy)
        $script:NavSvc = [dotnetCampus.Ipc.CompilerServices.GeneratedProxies.GeneratedIpcFactory]::CreateIpcProxy[ClassIsland.Shared.IPC.Abstractions.Services.IPublicUriNavigationService]($client.Provider, $client.PeerProxy)
        return $true
    }
    catch {
        $script:Client = $null
        $script:Lessons = $null
        $script:ProfileSvc = $null
        $script:NavSvc = $null
        return $false
    }
}

function Handle-Command($req) {
    $cmd = $req.cmd
    $argsObj = $req.args

    if ($cmd -eq "ping") {
        $running = Test-ClassIslandRunning
        $connected = $false
        if ($running) {
            $connected = Ensure-Connected
        }
        return @{
            ok = $true
            running = $running
            connected = $connected
        }
    }

    if (-not (Ensure-Connected)) {
        return @{
            ok = $false
            running = (Test-ClassIslandRunning)
            error = "ClassIsland is not running or IPC pipe is unavailable."
        }
    }

    try {
        switch ($cmd) {
            "get_live_status" {
                $curSubj = $script:Lessons.CurrentSubject
                $nextSubj = $script:Lessons.NextClassSubject
                $curItem = $script:Lessons.CurrentTimeLayoutItem
                $nextClassItem = $script:Lessons.NextClassTimeLayoutItem
                $nextBreakItem = $script:Lessons.NextBreakingTimeLayoutItem
                $curPlan = $script:Lessons.CurrentClassPlan

                return @{
                    ok = $true
                    running = $true
                    IsTimerRunning = $script:Lessons.IsTimerRunning
                    IsClassPlanEnabled = $script:Lessons.IsClassPlanEnabled
                    IsClassPlanLoaded = $script:Lessons.IsClassPlanLoaded
                    IsLessonConfirmed = $script:Lessons.IsLessonConfirmed
                    CurrentState = [string]$script:Lessons.CurrentState
                    CurrentSelectedIndex = $script:Lessons.CurrentSelectedIndex
                    OnClassLeftTime = [string]$script:Lessons.OnClassLeftTime
                    OnBreakingTimeLeftTime = [string]$script:Lessons.OnBreakingTimeLeftTime
                    CurrentSubject = if ($curSubj) { @{ Name = $curSubj.Name; Initial = $curSubj.Initial; TeacherName = $curSubj.TeacherName; IsOutDoor = $curSubj.IsOutDoor } } else { $null }
                    NextClassSubject = if ($nextSubj) { @{ Name = $nextSubj.Name; Initial = $nextSubj.Initial; TeacherName = $nextSubj.TeacherName; IsOutDoor = $nextSubj.IsOutDoor } } else { $null }
                    CurrentTimeLayoutItem = if ($curItem) { @{ StartTime = [string]$curItem.StartTime; EndTime = [string]$curItem.EndTime; TimeType = [int]$curItem.TimeType; BreakName = $curItem.BreakName } } else { $null }
                    NextClassTimeLayoutItem = if ($nextClassItem) { @{ StartTime = [string]$nextClassItem.StartTime; EndTime = [string]$nextClassItem.EndTime; TimeType = [int]$nextClassItem.TimeType } } else { $null }
                    NextBreakingTimeLayoutItem = if ($nextBreakItem) { @{ StartTime = [string]$nextBreakItem.StartTime; EndTime = [string]$nextBreakItem.EndTime; BreakName = $nextBreakItem.BreakName } } else { $null }
                    CurrentClassPlanName = if ($curPlan) { $curPlan.Name } else { $null }
                    CurrentClassPlanTimeLayoutId = if ($curPlan) { [string]$curPlan.TimeLayoutId } else { $null }
                }
            }
            "get_live_profile_info" {
                return @{
                    ok = $true
                    CurrentProfilePath = $script:ProfileSvc.CurrentProfilePath
                    IsCurrentProfileTrusted = $script:ProfileSvc.IsCurrentProfileTrusted
                }
            }
            "create_temp_class_plan" {
                $cpId = [System.Guid]::Parse([string]$argsObj.class_plan_id)
                $tlId = $null
                if ($argsObj.time_layout_id) {
                    $tlId = [System.Guid]::Parse([string]$argsObj.time_layout_id)
                }
                $enableDt = $null
                if ($argsObj.enable_datetime) {
                    $enableDt = [System.DateTime]::Parse([string]$argsObj.enable_datetime)
                }
                $createTempTl = [bool]($argsObj.create_temp_time_layout)
                $method = [ClassIsland.Shared.IPC.Abstractions.Services.IPublicProfileService].GetMethod(
                    "CreateTempClassPlan",
                    [Type[]]@([System.Guid], [System.Nullable[System.Guid]], [System.Nullable[System.DateTime]], [bool])
                )
                $res = $method.Invoke($script:ProfileSvc, [object[]]@($cpId, $tlId, $enableDt, $createTempTl))
                return @{
                    ok = ($null -ne $res)
                    temp_class_plan_id = if ($null -ne $res) { [string]$res } else { $null }
                }
            }
            "clear_temp_class_plan" {
                $script:ProfileSvc.ClearTempClassPlan()
                return @{ ok = $true }
            }
            "convert_temp_to_std" {
                if ($argsObj.class_plan_id) {
                    $cpId = [System.Guid]::Parse([string]$argsObj.class_plan_id)
                    $m = [ClassIsland.Shared.IPC.Abstractions.Services.IPublicProfileService].GetMethod("ConvertToStdClassPlan", [Type[]]@([System.Guid]))
                    $null = $m.Invoke($script:ProfileSvc, [object[]]@($cpId))
                } else {
                    $m = [ClassIsland.Shared.IPC.Abstractions.Services.IPublicProfileService].GetMethod("ConvertToStdClassPlan", [Type[]]@())
                    $null = $m.Invoke($script:ProfileSvc, @())
                }
                return @{ ok = $true }
            }
            "setup_temp_class_plan_group" {
                $groupId = [System.Guid]::Parse([string]$argsObj.group_id)
                $expireDt = $null
                if ($argsObj.expire_datetime) {
                    $expireDt = [System.DateTime]::Parse([string]$argsObj.expire_datetime)
                }
                $m = [ClassIsland.Shared.IPC.Abstractions.Services.IPublicProfileService].GetMethod("SetupTempClassPlanGroup", [Type[]]@([System.Guid], [System.Nullable[System.DateTime]]))
                $null = $m.Invoke($script:ProfileSvc, [object[]]@($groupId, $expireDt))
                return @{ ok = $true }
            }
            "clear_temp_class_plan_group" {
                $script:ProfileSvc.ClearTempClassPlanGroup()
                return @{ ok = $true }
            }
            "save_live_profile" {
                $m = [ClassIsland.Shared.IPC.Abstractions.Services.IPublicProfileService].GetMethod("SaveProfile", [Type[]]@())
                $null = $m.Invoke($script:ProfileSvc, @())
                return @{ ok = $true }
            }
            "navigate_uri" {
                $uri = [System.Uri]::new([string]$argsObj.uri)
                $script:NavSvc.NavigateWrapped($uri)
                return @{ ok = $true; uri = [string]$uri }
            }
            default {
                return @{ ok = $false; error = "Unknown command: $cmd" }
            }
        }
    }
    catch {
        # Reset connection on IPC error so next call reconnects
        $script:Client = $null
        return @{
            ok = $false
            error = $_.Exception.Message
        }
    }
}

while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    if ([string]::IsNullOrWhiteSpace($line)) { continue }

    try {
        $req = $line | ConvertFrom-Json
        $resp = Handle-Command $req
    }
    catch {
        $resp = @{ ok = $false; error = "Invalid request: $($_.Exception.Message)" }
    }

    $json = $resp | ConvertTo-Json -Depth 6 -Compress
    [Console]::Out.WriteLine($json)
    [Console]::Out.Flush()
}
