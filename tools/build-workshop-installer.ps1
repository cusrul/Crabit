param(
    [Parameter(Mandatory=$true)][string]$Compiler,
    [Parameter(Mandatory=$true)][string]$Bundle,
    [Parameter(Mandatory=$true)][string]$Output,
    [Parameter(Mandatory=$true)][ValidatePattern('^\d+\.\d+\.\d+(?:-[a-z0-9.]+)?$')][string]$Version,
    [Parameter(Mandatory=$true)][string]$SourceStage,
    [Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f]{40}$')][string]$Revision,
    [Parameter(Mandatory=$true)][ValidatePattern('^14\.\d{1,2}\.\d{1,5}\.\d{1,5}$')][string]$VCRuntimeMinimum,
    [string]$OfflineImagePins,
    [string]$ProgrammerRoot
)
$ErrorActionPreference = 'Stop'
if ([version]$VCRuntimeMinimum -gt [version]'14.52.37029.0') {
    throw 'The pinned VC++ redistributable is older than the app toolset. Update and verify the pin before building.'
}
$VCRedistSHA256 = '9c02c9ed120f671b900e6b9471d890e3b2414117a7e53f4ae2e855466fa2b7c9'
$offline = -not [string]::IsNullOrWhiteSpace($OfflineImagePins)
$bundlePath = (Resolve-Path -LiteralPath $Bundle).Path
$compilerPath = (Resolve-Path -LiteralPath $Compiler).Path
$outputPath = [IO.Path]::GetFullPath($Output)
$runtime = 'workshop-runtime'
$programmerBundleDir = 'workshop-programmer'
$ProgrammerVersion = '2.22.0'
$ProgrammerCLISHA256 = 'cc267da2541d0d9402cebca4513cdd4886a647e3c10130fc82c5f95ac7f768a8'
$ProgrammerInventory = Join-Path $PSScriptRoot 'workshop_programmer_inventory.json'

function Find-PinnedProgrammer {
    $relative = 'STMicroelectronics\STM32Cube\STM32CubeProgrammer'
    foreach ($variable in @('ProgramW6432', 'ProgramFiles', 'ProgramFiles(x86)')) {
        $root = [Environment]::GetEnvironmentVariable($variable)
        if ([string]::IsNullOrWhiteSpace($root)) { continue }
        $candidate = Join-Path $root $relative
        $cli = Join-Path $candidate 'bin\STM32_Programmer_CLI.exe'
        if ((Test-Path -LiteralPath $cli -PathType Leaf) -and
            (Get-FileHash -Algorithm SHA256 -LiteralPath $cli).Hash -eq $ProgrammerCLISHA256) {
            return $candidate
        }
    }
    return $null
}

function Read-OfflinePin($Pins, [string]$Name) {
    $property = $Pins.PSObject.Properties[$Name]
    if ($null -eq $property -or $property.Value -isnot [string] -or
        [string]::IsNullOrWhiteSpace($property.Value)) {
        throw "Offline image pin $Name must be a non-empty string."
    }
    return $property.Value
}

if ($offline) {
    $pinPath = (Resolve-Path -LiteralPath $OfflineImagePins).Path
    $pins = Get-Content -LiteralPath $pinPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $expectedPins = @(
        'CRABIT_WORKSHOP_OFFLINE_SDK_SHA256',
        'CRABIT_WORKSHOP_OFFLINE_SDK_IMAGE',
        'CRABIT_WORKSHOP_OFFLINE_AUTHOR_BASE_SHA256',
        'CRABIT_WORKSHOP_OFFLINE_AUTHOR_BASE_IMAGE',
        'CRABIT_WORKSHOP_OFFLINE_AUTHOR_SHA256',
        'CRABIT_WORKSHOP_OFFLINE_AUTHOR_IMAGE'
    )
    if ($null -eq $pins -or $pins -is [array] -or
        (Compare-Object -ReferenceObject ($expectedPins | Sort-Object) `
            -DifferenceObject (@($pins.PSObject.Properties.Name) | Sort-Object))) {
        throw "Offline image pins must contain exactly: $($expectedPins -join ', ')."
    }
    $images = @(
        @{ File = 'workshop-sdk.tar.gz'; ImagePin = 'CRABIT_WORKSHOP_OFFLINE_SDK_IMAGE'; HashPin = 'CRABIT_WORKSHOP_OFFLINE_SDK_SHA256' },
        @{ File = 'workshop-author-base.tar.gz'; ImagePin = 'CRABIT_WORKSHOP_OFFLINE_AUTHOR_BASE_IMAGE'; HashPin = 'CRABIT_WORKSHOP_OFFLINE_AUTHOR_BASE_SHA256' },
        @{ File = 'workshop-author.tar.gz'; ImagePin = 'CRABIT_WORKSHOP_OFFLINE_AUTHOR_IMAGE'; HashPin = 'CRABIT_WORKSHOP_OFFLINE_AUTHOR_SHA256' }
    )
    $imagesDir = Join-Path $bundlePath 'workshop-images'
    if (!(Test-Path -LiteralPath $imagesDir -PathType Container)) {
        throw 'Offline builds require workshop-images with the three pinned image archives.'
    }
    $imageFiles = @(Get-ChildItem -LiteralPath $imagesDir -Force)
    if (@($imageFiles | Where-Object { $_.PSIsContainer }).Count -ne 0 -or
        (Compare-Object -ReferenceObject (@($images | ForEach-Object { $_.File }) | Sort-Object) `
            -DifferenceObject (@($imageFiles.Name) | Sort-Object))) {
        throw "Offline builds require exactly: $(($images | ForEach-Object { $_.File }) -join ', ')."
    }
    foreach ($image in $images) {
        $digest = Read-OfflinePin $pins $image.HashPin
        if ($digest -notmatch '^[0-9a-fA-F]{64}$') {
            throw "Offline image pin $($image.HashPin) must be a SHA-256 digest."
        }
        $imageId = Read-OfflinePin $pins $image.ImagePin
        if ($imageId -cnotmatch '\Asha256:[0-9a-f]{64}\z') {
            throw "Offline image pin $($image.ImagePin) must be a full SHA-256 image ID."
        }
        $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $imagesDir $image.File)).Hash
        if ($actual -ne $digest) {
            throw "workshop-images/$($image.File) does not match $($image.HashPin)."
        }
    }
    if (!(Test-Path -LiteralPath $ProgrammerInventory -PathType Leaf)) {
        throw 'Offline builds require tools/workshop_programmer_inventory.json.'
    }
    $inventory = Get-Content -LiteralPath $ProgrammerInventory -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($null -eq $inventory -or $inventory -is [array] -or
        $inventory.version -ne $ProgrammerVersion -or $inventory.root -ne $programmerBundleDir -or
        $inventory.files.'bin/STM32_Programmer_CLI.exe' -ne $ProgrammerCLISHA256) {
        throw "The programmer inventory must pin STM32CubeProgrammer $ProgrammerVersion and the trusted CLI hash."
    }
    $redistPath = Join-Path $bundlePath 'workshop-prereqs/VC_redist.x64.exe'
    if (!(Test-Path -LiteralPath $redistPath -PathType Leaf)) {
        throw 'Offline builds require workshop-prereqs/VC_redist.x64.exe.'
    }
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $redistPath).Hash -ne $VCRedistSHA256) {
        throw 'workshop-prereqs/VC_redist.x64.exe does not match the pinned Microsoft redistributable.'
    }
    if ([string]::IsNullOrWhiteSpace($ProgrammerRoot)) {
        $ProgrammerRoot = Find-PinnedProgrammer
    }
    if ([string]::IsNullOrWhiteSpace($ProgrammerRoot) -or
        !(Test-Path -LiteralPath $ProgrammerRoot -PathType Container)) {
        throw "Offline builds require the pinned STM32CubeProgrammer $ProgrammerVersion installation; pass -ProgrammerRoot."
    }
    $ProgrammerRoot = (Resolve-Path -LiteralPath $ProgrammerRoot).Path
    $programmerCLI = Join-Path $ProgrammerRoot 'bin\STM32_Programmer_CLI.exe'
    if (!(Test-Path -LiteralPath $programmerCLI -PathType Leaf)) {
        throw 'STM32CubeProgrammer is missing bin\STM32_Programmer_CLI.exe.'
    }
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $programmerCLI).Hash -ne $ProgrammerCLISHA256) {
        throw 'STM32CubeProgrammer executable does not match the pinned 2.22.0 build.'
    }
} elseif (Test-Path -LiteralPath (Join-Path $bundlePath 'workshop-images')) {
    throw 'Workshop image archives require -OfflineImagePins.'
} elseif (Test-Path -LiteralPath (Join-Path $bundlePath $programmerBundleDir)) {
    throw 'Bundled STM32CubeProgrammer requires -OfflineImagePins.'
}
if (Test-Path -LiteralPath (Join-Path $bundlePath 'workshop-dfu-driver')) {
    throw 'The bundle must not already contain a DFU driver.'
}

$required = @(
    'crabit_watch_app.exe',
    'flutter_windows.dll',
    'data/app.so',
    'data/flutter_assets/NOTICES.Z',
    'LICENSE',
    'LICENSING.md',
    'LICENSE-EXCEPTIONS.md',
    'THIRD_PARTY_NOTICES.md',
    'licenses/Inno-Setup.txt',
    'licenses/WebView2Loader.txt',
    "$runtime/python/python.exe",
    "$runtime/python/LICENSE.txt",
    "$runtime/python/serial/__init__.py",
    "$runtime/python/serial/serialwin32.py",
    "$runtime/python/serial/tools/list_ports_windows.py",
    "$runtime/python/pyserial-3.5.dist-info/LICENSE.txt",
    "$runtime/sdk/workshop/backend.py",
    "$runtime/sdk/workshop/firmware_update.py",
    "$runtime/sdk/workshop/provision_sdk.py",
    "$runtime/tools/crabit_sdk.py",
    "$runtime/tools/flash_stm32_dfu.py",
    "$runtime/sdk-build-context/sdk/container/Dockerfile",
    "$runtime/workshop-starter/stage.json"
)
foreach ($entry in $required) {
    if (!(Test-Path -LiteralPath (Join-Path $bundlePath $entry) -PathType Leaf)) {
        throw "Incomplete workshop bundle: $entry"
    }
}
foreach ($entry in @('LICENSE', 'LICENSING.md', 'LICENSE-EXCEPTIONS.md')) {
    $starterLicense = Join-Path $bundlePath "$runtime/workshop-starter/project/$entry"
    if (!(Test-Path -LiteralPath $starterLicense -PathType Leaf) -or
        (Get-FileHash -Algorithm SHA256 -LiteralPath $starterLicense).Hash -ne
        (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $bundlePath $entry)).Hash) {
        throw "The starter must include the same committed $entry as the installer."
    }
}
$innoLicense = Join-Path (Split-Path -Parent $compilerPath) 'license.txt'
$bundleInnoLicense = Join-Path $bundlePath 'licenses/Inno-Setup.txt'
if ((Get-FileHash -Algorithm SHA256 -LiteralPath $innoLicense).Hash -ne
    (Get-FileHash -Algorithm SHA256 -LiteralPath $bundleInnoLicense).Hash) {
    throw 'The bundled Inno Setup license must match the installer compiler.'
}
if (((Get-Item -LiteralPath $bundlePath -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) -or
    (Get-ChildItem -LiteralPath $bundlePath -Recurse -Force | Where-Object {
        ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $_.Name -match '^(?:\.git|\.ai|\.codex|\.env(?:\..*)?|__pycache__|ble_auth\.local\.h|workshop-images\.tar)$|\.(?:pdb|log|WebView2)$'
    })) {
    throw 'The workshop bundle contains caches, developer inputs, or a prebuilt image archive.'
}
$python = Join-Path $bundlePath "$runtime/python/python.exe"
& python '-B' '-X' 'utf8' (Join-Path $PSScriptRoot 'stage_workshop_release.py') `
    (Resolve-Path -LiteralPath $SourceStage).Path $Revision '--verify-bundle' $bundlePath
if ($LASTEXITCODE -ne 0) { throw 'Bundled workshop sources did not pass release verification.' }
foreach ($entry in @('sdk/workshop/backend.py', 'sdk/workshop/firmware_update.py', 'tools/crabit_sdk.py', 'tools/flash_stm32_dfu.py')) {
    & $python '-I' '-B' '-X' 'utf8' (Join-Path $bundlePath "$runtime/$entry") '--help' > $null
    if ($LASTEXITCODE -ne 0) { throw "Packaged workshop entrypoint failed: $entry" }
}
if ($offline) {
    $programmerDestination = Join-Path $bundlePath $programmerBundleDir
    if (Test-Path -LiteralPath $programmerDestination) {
        throw "The bundle already contains $programmerBundleDir; remove it and rebuild."
    }
    $programmerTool = Join-Path $PSScriptRoot 'stage_workshop_programmer.py'
    & python '-B' '-X' 'utf8' $programmerTool 'stage' $ProgrammerRoot $programmerDestination
    if ($LASTEXITCODE -ne 0) { throw 'Staging the pinned STM32CubeProgrammer failed.' }
    & python '-B' '-X' 'utf8' $programmerTool 'verify' $programmerDestination
    if ($LASTEXITCODE -ne 0) { throw 'The staged STM32CubeProgrammer does not match its inventory.' }
    $stagedCLI = Join-Path $programmerDestination 'bin\STM32_Programmer_CLI.exe'
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $stagedCLI).Hash -ne $ProgrammerCLISHA256) {
        throw 'The staged STM32CubeProgrammer executable does not match the trusted pin.'
    }
    & python '-B' '-X' 'utf8' (Join-Path $PSScriptRoot 'stage_workshop_dfu_driver.py') `
        $ProgrammerRoot (Join-Path $bundlePath 'workshop-dfu-driver')
    if ($LASTEXITCODE -ne 0) { throw 'Staging the pinned STM32 DFU driver failed.' }
}
if (Test-Path -LiteralPath $outputPath) {
    throw 'Choose a new output directory.'
}
if ($outputPath.StartsWith($bundlePath.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
    throw 'The installer output must be outside the bundle.'
}
$bundlePrefix = $bundlePath.TrimEnd('\') + '\'
$maxRelativePath = (Get-ChildItem -LiteralPath $bundlePath -Recurse -Force -File |
    ForEach-Object { $_.FullName.Substring($bundlePrefix.Length).Length } |
    Measure-Object -Maximum).Maximum
New-Item -ItemType Directory -Path $outputPath | Out-Null
$defines = @(
    "/DBundleDir=$bundlePath",
    "/DOutputDir=$outputPath",
    "/DAppVersion=$Version",
    "/DMaxRelativePath=$maxRelativePath",
    "/DVCRuntimeMinimum=$VCRuntimeMinimum"
)
if ($offline) { $defines += '/DOffline=1' }
& $compilerPath '/Q' @defines (Join-Path $PSScriptRoot 'workshop-windows.iss')
if ($LASTEXITCODE -ne 0) { throw "Installer compilation failed ($LASTEXITCODE)." }
Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $outputPath "Crabit-Workshop-Setup-$Version-x64.exe")
