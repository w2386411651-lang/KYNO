[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Executable,
    [Parameter(Mandatory = $true)]
    [string]$ExpectedExecutableSha256,
    [Parameter(Mandatory = $true)]
    [string]$UpdateBridge,
    [Parameter(Mandatory = $true)]
    [string]$ExpectedUpdateBridgeSha256,
    [Parameter(Mandatory = $true)]
    [string]$Version,
    [Parameter(Mandatory = $true)]
    [string]$ExpectedInnoCompilerSha256,
    [Parameter(Mandatory = $true)]
    [string]$ExpectedInnoCompilerVersion,
    [string]$InnoCompilerPath = "",
    [string]$OutputDirectory = ""
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$utilityModule = Join-Path $PSHOME (
    "Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1"
)
$securityModule = Join-Path $PSHOME (
    "Modules\Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1"
)
Import-Module -Name $utilityModule -Force -ErrorAction Stop
Import-Module -Name $securityModule -Force -ErrorAction Stop

$appId = "{F5DF6A23-2608-4797-B2C2-5EE390B37445}"
$receiptKind = "kyno_windows_personal_installer_release"
$smartScreenDisclosure = (
    "Unsigned personal-research distribution; Windows SmartScreen may warn on " +
    "first install or update."
)
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Normalize-Sha256([string]$Value, [string]$Label) {
    $normalized = ($Value -replace '\s', '').ToLowerInvariant()
    if ($normalized -notmatch '^[0-9a-f]{64}$') {
        throw "$Label must be exactly 64 hexadecimal characters."
    }
    return $normalized
}

function ConvertTo-WindowsVersionParts([string]$Version) {
    if ($Version -notmatch '^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$') {
        throw "Version must use canonical MAJOR.MINOR.PATCH notation."
    }
    return @(
        [int]$Matches[1],
        [int]$Matches[2],
        [int]$Matches[3],
        0
    )
}

function Assert-ExecutableWindowsVersion([string]$Path, [string]$Version) {
    $expected = @(ConvertTo-WindowsVersionParts -Version $Version)
    $info = (Get-Item -LiteralPath $Path -Force).VersionInfo
    $fileVersion = @(
        [int]$info.FileMajorPart,
        [int]$info.FileMinorPart,
        [int]$info.FileBuildPart,
        [int]$info.FilePrivatePart
    )
    $productVersion = @(
        [int]$info.ProductMajorPart,
        [int]$info.ProductMinorPart,
        [int]$info.ProductBuildPart,
        [int]$info.ProductPrivatePart
    )
    $expectedText = $expected -join "."
    if (($fileVersion -join ".") -cne $expectedText -or
        ($productVersion -join ".") -cne $expectedText) {
        throw (
            "KYNO.exe Windows FileVersion and ProductVersion must both equal " +
            "$expectedText; found FileVersion=$($fileVersion -join '.') and " +
            "ProductVersion=$($productVersion -join '.')."
        )
    }
}

function Assert-RegularFile([string]$Path, [string]$Label) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "$Label was not found: $Path"
    }
    $item = Get-Item -LiteralPath $Path -Force
    if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw "$Label must not be a symbolic link or reparse point."
    }
}

function Assert-InstallerNoticeIdentity($Notice, [string]$Path) {
    Assert-RegularFile -Path $Path -Label "Installer notice"
    $item = Get-Item -LiteralPath $Path -Force
    $ancestor = $item.Directory
    while ($null -ne $ancestor) {
        if (($ancestor.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "Installer notice must not traverse a reparse point."
        }
        $ancestor = $ancestor.Parent
    }
    if ($item.Length -ne $Notice.SizeBytes -or
        (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() `
            -cne $Notice.Sha256) {
        throw "Installer notice identity changed: $($Notice.InstalledPath)"
    }
}

function Get-InstallerNoticeFiles([string]$SourceRoot) {
    $manifestPath = Join-Path $SourceRoot "assets\third_party_licenses\manifest.json"
    $sourceNames = [ordered]@{
        "LICENSE" = "LICENSE"
        "THIRD_PARTY_TOOLS.md" = "THIRD_PARTY_TOOLS.md"
        "docs/opensource/THIRD_PARTY_NOTICES.md" = "THIRD_PARTY_NOTICES.md"
        "assets/third_party_licenses/manifest.json" = "licenses/manifest.json"
    }
    $files = @(
        foreach ($relative in $sourceNames.Keys) {
            $path = Join-Path $SourceRoot $relative
            Assert-RegularFile -Path $path -Label "Installer notice"
            [pscustomobject]@{
                SourcePath = $path
                InstalledPath = $sourceNames[$relative]
                Sha256 = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
                SizeBytes = (Get-Item -LiteralPath $path -Force).Length
                FrozenPath = ""
            }
        }
    )
    $manifest = Get-Content -Raw -LiteralPath $manifestPath | ConvertFrom-Json
    if ([int]$manifest.schema_version -ne 1 -or @($manifest.files).Count -eq 0) {
        throw "Installer notice manifest must contain a schema-1 file closure."
    }
    $installedNames = @{}
    foreach ($notice in $files) {
        $installedNames[$notice.InstalledPath] = $true
    }
    foreach ($entry in $manifest.files) {
        $relative = [string]$entry.path
        $parts = $relative.Split('/')
        if ([string]::IsNullOrWhiteSpace($relative) -or
            $relative -match '[\\:*?"<>|{}\x00-\x1f]' -or
            @($parts | Where-Object {
                $_ -eq "" -or $_ -eq "." -or $_ -eq ".." -or $_ -match '[. ]$'
            }).Count -ne 0 -or
            [string]$entry.sha256 -cnotmatch '^[0-9a-f]{64}$' -or
            [long]$entry.size_bytes -le 0) {
            throw "Installer notice manifest contains an invalid relative path or identity."
        }
        $installedPath = "licenses/$relative"
        if ($installedNames.ContainsKey($installedPath)) {
            throw "Installer notice manifest contains a duplicate installed path."
        }
        $installedNames[$installedPath] = $true
        $files += [pscustomobject]@{
            SourcePath = Join-Path (Split-Path -Parent $manifestPath) $relative
            InstalledPath = $installedPath
            Sha256 = [string]$entry.sha256
            SizeBytes = [long]$entry.size_bytes
            FrozenPath = ""
        }
    }
    Assert-InstallerNoticeFiles -Files $files
    return $files
}

function Assert-InstallerNoticeFiles([object[]]$Files) {
    foreach ($notice in $Files) {
        Assert-InstallerNoticeIdentity -Notice $notice -Path $notice.SourcePath
        if (-not [string]::IsNullOrWhiteSpace($notice.FrozenPath)) {
            Assert-InstallerNoticeIdentity -Notice $notice -Path $notice.FrozenPath
        }
    }
}

function Copy-InstallerNoticeFiles([object[]]$Files, [string]$WorkRoot) {
    $index = 0
    foreach ($notice in $Files) {
        Assert-InstallerNoticeIdentity -Notice $notice -Path $notice.SourcePath
        $frozenPath = Join-Path $WorkRoot "notice-$index.txt"
        if (Test-Path -LiteralPath $frozenPath) {
            throw "Installer notice staging path already exists."
        }
        $notice.FrozenPath = $frozenPath
        Copy-Item -LiteralPath $notice.SourcePath -Destination $frozenPath
        $index++
    }
    Assert-InstallerNoticeFiles -Files $Files
    return $Files
}

function Resolve-InnoCompiler([string]$RequestedPath) {
    if (-not [string]::IsNullOrWhiteSpace($RequestedPath)) {
        return [System.IO.Path]::GetFullPath($RequestedPath)
    }
    $candidatePaths = @(
        (Join-Path ([Environment]::GetFolderPath("ProgramFilesX86")) "Inno Setup 6\ISCC.exe"),
        (Join-Path ([Environment]::GetFolderPath("ProgramFiles")) "Inno Setup 6\ISCC.exe"),
        (Join-Path ([Environment]::GetFolderPath("LocalApplicationData")) (
            "Programs\Inno Setup 6\ISCC.exe"
        ))
    )
    $matches = @($candidatePaths | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf })
    if ($matches.Count -ne 1) {
        throw (
            "The Inno Setup compiler was not found. Install Inno Setup 6 separately, " +
            "or supply -InnoCompilerPath and its independently verified SHA-256. " +
            "This build script does not download or install system software."
        )
    }
    return [System.IO.Path]::GetFullPath($matches[0])
}

function Assert-InnoCompilerVersion([string]$CompilerPath, [string]$ExpectedVersion) {
    if ($ExpectedVersion -notmatch '^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$') {
        throw "ExpectedInnoCompilerVersion must use canonical MAJOR.MINOR.PATCH notation."
    }
    $parsed = [Version]$ExpectedVersion
    if ($parsed -lt [Version]"6.3.0") {
        throw "Inno Setup 6.3.0 or newer is required by the x64 installer contract."
    }
    $compilerDirectory = [System.IO.Path]::GetFullPath(
        (Split-Path -Parent $CompilerPath)
    ).TrimEnd('\')
    $registeredVersions = @(
        @(
            foreach ($root in @(
                "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall",
                "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall",
                "HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"
            )) {
                if (-not (Test-Path -LiteralPath $root)) {
                    continue
                }
                foreach ($key in Get-ChildItem -LiteralPath $root -ErrorAction Stop) {
                    $record = Get-ItemProperty -LiteralPath $key.PSPath -ErrorAction Stop
                    $locationProperty = $record.PSObject.Properties["InstallLocation"]
                    $versionProperty = $record.PSObject.Properties["DisplayVersion"]
                    if ($null -eq $locationProperty -or $null -eq $versionProperty -or
                        [string]::IsNullOrWhiteSpace([string]$locationProperty.Value) -or
                        [string]::IsNullOrWhiteSpace([string]$versionProperty.Value)) {
                        continue
                    }
                    try {
                        $registeredPath = [System.IO.Path]::GetFullPath(
                            [string]$locationProperty.Value
                        ).TrimEnd('\')
                    }
                    catch [System.ArgumentException] {
                        continue
                    }
                    if ($registeredPath.Equals(
                            $compilerDirectory,
                            [System.StringComparison]::OrdinalIgnoreCase
                        )) {
                        [string]$versionProperty.Value
                    }
                }
            }
        ) | Sort-Object -Unique
    )
    if ($registeredVersions.Count -gt 0 -and
        ($registeredVersions.Count -ne 1 -or $registeredVersions[0] -cne $ExpectedVersion)) {
        throw "The registered Inno Setup version does not match the approved tool version."
    }
    return $ExpectedVersion
}

function Escape-InnoString([string]$Value, [string]$Label) {
    if ($Value.IndexOfAny(@([char]0, [char]10, [char]13)) -ge 0) {
        throw "$Label contains unsupported control characters."
    }
    return $Value.Replace('"', '""')
}

function Get-ClosedRegularFiles([string]$Root) {
    $items = @(Get-ChildItem -LiteralPath $Root -Force)
    foreach ($item in $items) {
        if ($item.PSIsContainer -or
            (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)) {
            throw "The personal installer output contains a directory or reparse point."
        }
    }
    return @($items | Sort-Object -Property Name)
}

function Remove-OwnedFile([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) {
        return
    }
    Assert-RegularFile -Path $Path -Label "Temporary build file"
    Remove-Item -LiteralPath $Path -Force
}

if ($Version -notmatch '^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$') {
    throw "Version must use canonical MAJOR.MINOR.PATCH notation."
}
$expectedMarkerText = ([ordered]@{
    distribution_mode = "per-user-installer"
    schema_version = 2
    version = $Version
} | ConvertTo-Json -Compress)

$sourceRoot = Split-Path -Parent $PSScriptRoot
$projectRoot = Split-Path -Parent (Split-Path -Parent $sourceRoot)
$templatePath = Join-Path $sourceRoot "packaging\windows_personal_installer.iss.in"
$selectedExecutable = [System.IO.Path]::GetFullPath($Executable)
Assert-RegularFile -Path $selectedExecutable -Label "KYNO executable"
if (-not [System.IO.Path]::GetFileName($selectedExecutable).Equals(
        "KYNO.exe",
        [System.StringComparison]::OrdinalIgnoreCase
    )) {
    throw "Executable must be a frozen KYNO.exe artifact."
}
Assert-RegularFile -Path $templatePath -Label "Personal installer template"

$expectedExecutableHash = Normalize-Sha256 `
    -Value $ExpectedExecutableSha256 `
    -Label "ExpectedExecutableSha256"
$selectedUpdateBridge = [System.IO.Path]::GetFullPath($UpdateBridge)
Assert-RegularFile -Path $selectedUpdateBridge -Label "KYNO update bridge"
if (-not [System.IO.Path]::GetFileName($selectedUpdateBridge).Equals(
        "KYNO-update-bridge.exe",
        [System.StringComparison]::OrdinalIgnoreCase
    )) {
    throw "UpdateBridge must identify KYNO-update-bridge.exe."
}
$expectedUpdateBridgeHash = Normalize-Sha256 `
    -Value $ExpectedUpdateBridgeSha256 `
    -Label "ExpectedUpdateBridgeSha256"
$expectedCompilerHash = Normalize-Sha256 `
    -Value $ExpectedInnoCompilerSha256 `
    -Label "ExpectedInnoCompilerSha256"
$inputExecutableHash = (
    Get-FileHash -LiteralPath $selectedExecutable -Algorithm SHA256
).Hash.ToLowerInvariant()
if ($inputExecutableHash -cne $expectedExecutableHash) {
    throw "The KYNO executable SHA-256 does not match the approved input identity."
}
$inputUpdateBridgeHash = (
    Get-FileHash -LiteralPath $selectedUpdateBridge -Algorithm SHA256
).Hash.ToLowerInvariant()
if ($inputUpdateBridgeHash -cne $expectedUpdateBridgeHash) {
    throw "The KYNO update bridge SHA-256 does not match the approved input identity."
}

$noticeFiles = @(Get-InstallerNoticeFiles -SourceRoot $sourceRoot)

$innoCompiler = Resolve-InnoCompiler -RequestedPath $InnoCompilerPath
Assert-RegularFile -Path $innoCompiler -Label "Inno Setup compiler"
if (-not [System.IO.Path]::GetFileName($innoCompiler).Equals(
        "ISCC.exe",
        [System.StringComparison]::OrdinalIgnoreCase
    )) {
    throw "InnoCompilerPath must identify ISCC.exe."
}
Assert-ExecutableWindowsVersion -Path $selectedExecutable -Version $Version
$compilerHash = (
    Get-FileHash -LiteralPath $innoCompiler -Algorithm SHA256
).Hash.ToLowerInvariant()
if ($compilerHash -cne $expectedCompilerHash) {
    throw "The Inno Setup compiler SHA-256 does not match the approved tool identity."
}
$compilerInfo = (Get-Item -LiteralPath $innoCompiler).VersionInfo
if (([string]$compilerInfo.ProductName).IndexOf(
        "Inno Setup", [System.StringComparison]::OrdinalIgnoreCase
    ) -lt 0) {
    throw "The selected compiler does not have an Inno Setup product identity."
}
$compilerVersion = Assert-InnoCompilerVersion `
    -CompilerPath $innoCompiler `
    -ExpectedVersion $ExpectedInnoCompilerVersion
$compilerSignature = Get-AuthenticodeSignature -LiteralPath $innoCompiler
if ($compilerSignature.Status -cne "Valid") {
    throw "The Inno Setup compiler must have a valid Authenticode signature."
}

if ([string]::IsNullOrWhiteSpace($OutputDirectory)) {
    $OutputDirectory = Join-Path $projectRoot (
        "build\release_candidates\KYNO_${Version}_windows_personal_installer"
    )
}
$finalOutput = [System.IO.Path]::GetFullPath($OutputDirectory)
if (Test-Path -LiteralPath $finalOutput) {
    throw "The personal installer output is create-only and already exists: $finalOutput"
}
$outputParent = Split-Path -Parent $finalOutput
New-Item -ItemType Directory -Path $outputParent -Force | Out-Null

$buildToken = [Guid]::NewGuid().ToString("N")
$releaseStaging = Join-Path $outputParent (
    "." + [System.IO.Path]::GetFileName($finalOutput) + ".staging-" + $buildToken
)
$workRoot = Join-Path ([System.IO.Path]::GetTempPath()) (
    "kyno-personal-installer-" + $buildToken
)
$frozenExecutable = Join-Path $workRoot "KYNO.exe"
$frozenUpdateBridge = Join-Path $workRoot "KYNO-update-bridge.exe"
$markerPath = Join-Path $workRoot "kyno_installation.json"
$renderedTemplate = Join-Path $workRoot "windows_personal_installer.iss"
$installerName = "KYNO-Setup-$Version-x64.exe"
$installerPath = Join-Path $releaseStaging $installerName
$shaSumsPath = Join-Path $releaseStaging "SHA256SUMS.txt"
$receiptPath = Join-Path $releaseStaging "release_receipt.json"

New-Item -ItemType Directory -Path $workRoot, $releaseStaging | Out-Null
$committed = $false
try {
    $noticeFiles = @(Copy-InstallerNoticeFiles -Files $noticeFiles -WorkRoot $workRoot)
    $noticeFileLines = @(
        foreach ($notice in $noticeFiles) {
            $destination = $notice.InstalledPath.Replace('/', '\')
            $directory = [System.IO.Path]::GetDirectoryName($destination)
            $destinationDirectory = "{app}"
            if (-not [string]::IsNullOrWhiteSpace($directory)) {
                $destinationDirectory += "\$directory"
            }
            $source = Escape-InnoString -Value $notice.FrozenPath -Label "Notice source path"
            $destinationDirectory = Escape-InnoString `
                -Value $destinationDirectory -Label "Notice install directory"
            $name = Escape-InnoString `
                -Value ([System.IO.Path]::GetFileName($destination)) -Label "Notice file name"
            'Source: "' + $source + '"; DestDir: "' + $destinationDirectory +
                '"; DestName: "' + $name + '"; Flags: ignoreversion'
        }
    )
    Copy-Item -LiteralPath $selectedExecutable -Destination $frozenExecutable
    $frozenExecutableHash = (
        Get-FileHash -LiteralPath $frozenExecutable -Algorithm SHA256
    ).Hash.ToLowerInvariant()
    if ($frozenExecutableHash -cne $expectedExecutableHash) {
        throw "The frozen KYNO executable changed while entering the build workspace."
    }
    $sourceHashAfterFreeze = (
        Get-FileHash -LiteralPath $selectedExecutable -Algorithm SHA256
    ).Hash.ToLowerInvariant()
    if ($sourceHashAfterFreeze -cne $expectedExecutableHash) {
        throw "The KYNO executable source changed while entering the build workspace."
    }
    Copy-Item -LiteralPath $selectedUpdateBridge -Destination $frozenUpdateBridge
    $frozenUpdateBridgeHash = (
        Get-FileHash -LiteralPath $frozenUpdateBridge -Algorithm SHA256
    ).Hash.ToLowerInvariant()
    if ($frozenUpdateBridgeHash -cne $expectedUpdateBridgeHash) {
        throw "The frozen KYNO update bridge changed while entering the build workspace."
    }
    $sourceUpdateBridgeHashAfterFreeze = (
        Get-FileHash -LiteralPath $selectedUpdateBridge -Algorithm SHA256
    ).Hash.ToLowerInvariant()
    if ($sourceUpdateBridgeHashAfterFreeze -cne $expectedUpdateBridgeHash) {
        throw "The KYNO update bridge source changed while entering the build workspace."
    }

    [System.IO.File]::WriteAllText($markerPath, $expectedMarkerText, $utf8NoBom)
    $markerHash = (
        Get-FileHash -LiteralPath $markerPath -Algorithm SHA256
    ).Hash.ToLowerInvariant()
    $templateHash = (
        Get-FileHash -LiteralPath $templatePath -Algorithm SHA256
    ).Hash.ToLowerInvariant()
    $template = [System.IO.File]::ReadAllText($templatePath)
    $rendered = $template.Replace("@@KYNO_VERSION@@", (
        Escape-InnoString -Value $Version -Label "Version"
    )).Replace("@@KYNO_EXECUTABLE@@", (
        Escape-InnoString -Value $frozenExecutable -Label "Executable path"
    )).Replace("@@KYNO_INSTALLATION_MARKER@@", (
        Escape-InnoString -Value $markerPath -Label "Installation marker path"
    )).Replace("@@KYNO_UPDATE_BRIDGE@@", (
        Escape-InnoString -Value $frozenUpdateBridge -Label "Update bridge path"
    )).Replace("@@KYNO_OUTPUT_DIRECTORY@@", (
        Escape-InnoString -Value $releaseStaging -Label "Output directory"
    )).Replace("@@KYNO_NOTICE_FILES@@", (
        $noticeFileLines -join "`n"
    ))
    if ($rendered.Contains("@@KYNO_")) {
        throw "The personal installer template contains an unresolved placeholder."
    }
    [System.IO.File]::WriteAllText($renderedTemplate, $rendered, $utf8NoBom)

    $compilerOutput = @(& $innoCompiler "/Qp" $renderedTemplate 2>&1)
    $compilerExitCode = $LASTEXITCODE
    if ($compilerExitCode -ne 0) {
        throw "Inno Setup failed to compile the personal installer."
    }
    Assert-InstallerNoticeFiles -Files $noticeFiles
    Assert-RegularFile -Path $installerPath -Label "Compiled KYNO installer"
    $compiledFiles = @(Get-ClosedRegularFiles -Root $releaseStaging)
    if ($compiledFiles.Count -ne 1 -or $compiledFiles[0].Name -cne $installerName) {
        throw "Inno Setup emitted assets outside the approved one-installer closure."
    }

    $sourceHashAfterBuild = (
        Get-FileHash -LiteralPath $selectedExecutable -Algorithm SHA256
    ).Hash.ToLowerInvariant()
    if ($sourceHashAfterBuild -cne $expectedExecutableHash) {
        throw "The KYNO executable source changed during the installer build."
    }
    $sourceUpdateBridgeHashAfterBuild = (
        Get-FileHash -LiteralPath $selectedUpdateBridge -Algorithm SHA256
    ).Hash.ToLowerInvariant()
    if ($sourceUpdateBridgeHashAfterBuild -cne $expectedUpdateBridgeHash) {
        throw "The KYNO update bridge source changed during the installer build."
    }
    if ((Get-FileHash -LiteralPath $frozenUpdateBridge -Algorithm SHA256).Hash.ToLowerInvariant() `
            -cne $expectedUpdateBridgeHash) {
        throw "The frozen KYNO update bridge changed during the installer build."
    }
    $installerHash = (
        Get-FileHash -LiteralPath $installerPath -Algorithm SHA256
    ).Hash.ToLowerInvariant()
    $installerSignature = Get-AuthenticodeSignature -LiteralPath $installerPath
    if ($installerSignature.Status -cne "NotSigned" -or
        $null -ne $installerSignature.SignerCertificate -or
        $null -ne $installerSignature.TimeStamperCertificate) {
        throw "The personal installer is not the approved unsigned distribution artifact."
    }
    $inputSignature = Get-AuthenticodeSignature -LiteralPath $frozenExecutable

    $shaSumsText = "$installerHash  $installerName`n"
    [System.IO.File]::WriteAllText($shaSumsPath, $shaSumsText, $utf8NoBom)
    $shaSumsHash = (
        Get-FileHash -LiteralPath $shaSumsPath -Algorithm SHA256
    ).Hash.ToLowerInvariant()
    $receipt = [ordered]@{
        schema_version = 1
        receipt_kind = $receiptKind
        product = "KYNO"
        version = $Version
        architecture = "x64"
        app_id = $appId
        install_scope = "current_user"
        install_location = "%LOCALAPPDATA%\Programs\KYNO"
        input_executable_name = "KYNO.exe"
        input_executable_sha256 = $expectedExecutableHash
        input_executable_size_bytes = (Get-Item -LiteralPath $frozenExecutable).Length
        input_executable_authenticode_status = [string]$inputSignature.Status
        installation_marker_sha256 = $markerHash
        installer_file = $installerName
        installer_sha256 = $installerHash
        installer_size_bytes = (Get-Item -LiteralPath $installerPath).Length
        installer_authenticode_status = [string]$installerSignature.Status
        signed = $false
        timestamp_present = $false
        inno_setup_version = $compilerVersion
        inno_compiler_sha256 = $compilerHash
        source_template_sha256 = $templateHash
        sha256sums_sha256 = $shaSumsHash
        smartscreen_disclosure = $smartScreenDisclosure
        created_utc = [DateTime]::UtcNow.ToString("o")
    }
    $receiptText = $receipt | ConvertTo-Json -Depth 4
    [System.IO.File]::WriteAllText(
        $receiptPath,
        $receiptText + "`n",
        $utf8NoBom
    )

    $expectedNames = @($installerName, "release_receipt.json", "SHA256SUMS.txt") |
        Sort-Object
    $stagedFiles = @(Get-ClosedRegularFiles -Root $releaseStaging)
    $stagedNames = @($stagedFiles | ForEach-Object { $_.Name })
    if ($stagedNames.Count -ne $expectedNames.Count -or
        (Compare-Object -ReferenceObject $expectedNames -DifferenceObject $stagedNames)) {
        throw "The personal installer release does not match its exact three-asset closure."
    }
    if ((Get-FileHash -LiteralPath $installerPath -Algorithm SHA256).Hash.ToLowerInvariant() `
            -cne $installerHash -or
        (Get-FileHash -LiteralPath $shaSumsPath -Algorithm SHA256).Hash.ToLowerInvariant() `
            -cne $shaSumsHash) {
        throw "The personal installer release changed before commit."
    }

    [System.IO.Directory]::Move($releaseStaging, $finalOutput)
    $committed = $true
    $committedFiles = @(Get-ClosedRegularFiles -Root $finalOutput)
    $committedNames = @($committedFiles | ForEach-Object { $_.Name })
    if ($committedNames.Count -ne $expectedNames.Count -or
        (Compare-Object -ReferenceObject $expectedNames -DifferenceObject $committedNames) -or
        (Get-FileHash -LiteralPath (Join-Path $finalOutput $installerName) `
            -Algorithm SHA256).Hash.ToLowerInvariant() -cne $installerHash -or
        (Get-FileHash -LiteralPath (Join-Path $finalOutput "SHA256SUMS.txt") `
            -Algorithm SHA256).Hash.ToLowerInvariant() -cne $shaSumsHash) {
        throw "The committed personal installer release failed closed-set verification."
    }

    [pscustomobject]@{
        status = "KYNO_WINDOWS_PERSONAL_INSTALLER_BUILD_OK"
        output_directory = $finalOutput
        installer = (Join-Path $finalOutput $installerName)
        installer_sha256 = $installerHash
        receipt = (Join-Path $finalOutput "release_receipt.json")
    } | ConvertTo-Json -Depth 3
}
finally {
    foreach ($notice in $noticeFiles) {
        if (-not [string]::IsNullOrWhiteSpace($notice.FrozenPath)) {
            Remove-OwnedFile -Path $notice.FrozenPath
        }
    }
    foreach ($path in @(
        $renderedTemplate,
        $markerPath,
        $frozenExecutable,
        $frozenUpdateBridge
    )) {
        Remove-OwnedFile -Path $path
    }
    if ((Test-Path -LiteralPath $workRoot -PathType Container) -and
        @(Get-ChildItem -LiteralPath $workRoot -Force).Count -eq 0) {
        Remove-Item -LiteralPath $workRoot -Force
    }
    if (-not $committed -and (Test-Path -LiteralPath $releaseStaging -PathType Container)) {
        foreach ($path in @($receiptPath, $shaSumsPath, $installerPath)) {
            Remove-OwnedFile -Path $path
        }
        if (@(Get-ChildItem -LiteralPath $releaseStaging -Force).Count -eq 0) {
            Remove-Item -LiteralPath $releaseStaging -Force
        }
    }
}
