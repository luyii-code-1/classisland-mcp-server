param(
    [string]$ClassIslandDir = $env:CLASSISLAND_DIR,
    [string]$CscPath = "",
    [string]$Net8RuntimeDir = ""
)

$ErrorActionPreference = "Stop"

if (-not $ClassIslandDir) {
    $ClassIslandDir = Split-Path -Parent $PSScriptRoot
}

$appDir = Get-ChildItem -Path $ClassIslandDir -Directory -Filter "app-*" | Sort-Object Name -Descending | Select-Object -First 1 -ExpandProperty FullName
if (-not $appDir -or -not (Test-Path "$appDir\ClassIsland.Core.dll")) {
    throw "Could not find ClassIsland app-* directory under: $ClassIslandDir. Pass -ClassIslandDir <path>."
}

if (-not $CscPath) {
    $cscCandidate = Get-ChildItem "C:\Program Files\dotnet\sdk\*\Roslyn\bincore\csc.dll" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | Select-Object -First 1
    if (-not $cscCandidate) { throw "Could not find Roslyn csc.dll under C:\Program Files\dotnet\sdk" }
    $CscPath = $cscCandidate.FullName
}

if (-not $Net8RuntimeDir) {
    $rtCandidate = Get-ChildItem "C:\Program Files\dotnet\shared\Microsoft.NETCore.App\8.*" -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending | Select-Object -First 1
    if (-not $rtCandidate) { throw "Could not find .NET 8 runtime under C:\Program Files\dotnet\shared\Microsoft.NETCore.App" }
    $Net8RuntimeDir = $rtCandidate.FullName
}

$src = Join-Path $PSScriptRoot "McpPlugin.cs"
$manifest = Join-Path $PSScriptRoot "manifest.yml"
$outDir = Join-Path $ClassIslandDir "data\Plugins\classisland.mcp.plugin"
$outDll = Join-Path $outDir "ClassIsland.McpPlugin.dll"

New-Item -ItemType Directory -Force -Path $outDir | Out-Null
Copy-Item $manifest (Join-Path $outDir "manifest.yml") -Force

$refs = @()
Get-ChildItem $Net8RuntimeDir -Filter "*.dll" | ForEach-Object {
    if ($_.Name -notmatch "^(mscordaccore|mscordbi|mscorrc|clrjit|clrgc|clretwrc|coreclr|hostpolicy|msquic|Microsoft\.DiaSymReader\.Native|System\..*\.Native)") {
        $refs += "/r:$($_.FullName)"
    }
}

$appRefs = @(
    "ClassIsland.Core.dll",
    "ClassIsland.Shared.dll",
    "ClassIsland.Shared.IPC.dll",
    "Avalonia.Base.dll",
    "CommunityToolkit.Mvvm.dll",
    "Microsoft.Extensions.DependencyInjection.Abstractions.dll",
    "Microsoft.Extensions.Hosting.Abstractions.dll"
)
foreach ($r in $appRefs) {
    $refs += "/r:$appDir\$r"
}

$argsList = @(
    $CscPath,
    "/target:library",
    "/langversion:10",
    "/nullable:enable",
    "/optimize+",
    "/out:$outDll",
    $src
) + $refs

& dotnet @argsList
if ($LASTEXITCODE -ne 0) {
    throw "csc compilation failed with exit code $LASTEXITCODE"
}
Write-Host "Built and deployed plugin successfully: $outDll"
