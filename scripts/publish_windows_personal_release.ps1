[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$ReleaseDirectory,
    [string]$Repository = "w2386411651-lang/windows-release-channel",
    [switch]$Publish
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest
Add-Type -AssemblyName System.Net.Http
Import-Module -Name (Join-Path $PSHOME "Modules\Microsoft.PowerShell.Security") `
    -ErrorAction Stop

$ApprovedRepository = "w2386411651-lang/windows-release-channel"
$PersonalAppId = "{F5DF6A23-2608-4797-B2C2-5EE390B37445}"
$SourceRoot = Split-Path -Parent $PSScriptRoot
$ReceiptValidatorPython = Join-Path $SourceRoot ".venv\Scripts\python.exe"
$ReceiptValidator = Join-Path `
    $PSScriptRoot `
    "validate_windows_personal_installer_receipt.py"
$SmartScreenDisclosure = (
    "Unsigned personal-research distribution; Windows SmartScreen may warn " +
    "on first install or update."
)

function Get-Sha256([string]$Path) {
    $stream = [System.IO.File]::Open(
        $Path,
        [System.IO.FileMode]::Open,
        [System.IO.FileAccess]::Read,
        [System.IO.FileShare]::Read
    )
    $algorithm = [System.Security.Cryptography.SHA256]::Create()
    try {
        return ([System.BitConverter]::ToString(
            $algorithm.ComputeHash($stream)
        ) -replace '-', '').ToLowerInvariant()
    }
    finally {
        $algorithm.Dispose()
        $stream.Dispose()
    }
}

function Write-Utf8NoBom([string]$Path, [string]$Content) {
    $utf8NoBom = [System.Text.UTF8Encoding]::new($false)
    [System.IO.File]::WriteAllText($Path, $Content, $utf8NoBom)
}

function Invoke-GitHub([string[]]$Arguments) {
    $readOnlyRequest = (
        $Arguments.Count -ge 2 -and
        $Arguments[0] -ceq "api" -and
        $Arguments -cnotcontains "--method" -and
        $Arguments -cnotcontains "--input" -and
        $Arguments -cnotcontains "-f" -and
        $Arguments -cnotcontains "--field" -and
        $Arguments -cnotcontains "-F" -and
        $Arguments -cnotcontains "--raw-field"
    )
    $maximumAttempts = if ($readOnlyRequest) { 3 } else { 1 }
    for ($attempt = 1; $attempt -le $maximumAttempts; $attempt++) {
        $output = & gh.exe @Arguments
        if ($LASTEXITCODE -eq 0) {
            return $output
        }
        if ($attempt -lt $maximumAttempts) {
            Start-Sleep -Seconds $attempt
        }
    }
    throw "GitHub CLI failed: gh $($Arguments -join ' ')"
}

function Test-GitHubReleaseExists([string]$Repository, [string]$Tag) {
    $token = ""
    $handler = $null
    $client = $null
    $request = $null
    $response = $null
    try {
        $tokenLines = @(& gh.exe auth token --hostname github.com 2>$null)
        if ($LASTEXITCODE -ne 0 -or $tokenLines.Count -ne 1) {
            throw "GitHub CLI could not provide one authenticated publication token."
        }
        $token = ([string]$tokenLines[0]).Trim()
        if ([string]::IsNullOrWhiteSpace($token)) {
            throw "GitHub CLI returned an empty publication token."
        }
        $escapedTag = [System.Uri]::EscapeDataString($Tag)
        $uri = "https://api.github.com/repos/$Repository/releases/tags/$escapedTag"
        $handler = [System.Net.Http.HttpClientHandler]::new()
        $handler.AllowAutoRedirect = $false
        $client = [System.Net.Http.HttpClient]::new($handler)
        $client.Timeout = [TimeSpan]::FromSeconds(30)
        $request = [System.Net.Http.HttpRequestMessage]::new(
            [System.Net.Http.HttpMethod]::Get,
            $uri
        )
        $request.Headers.TryAddWithoutValidation(
            "Accept", "application/vnd.github+json"
        ) | Out-Null
        $request.Headers.TryAddWithoutValidation(
            "Authorization", "Bearer $token"
        ) | Out-Null
        $request.Headers.TryAddWithoutValidation(
            "User-Agent", "KYNO-personal-release-publisher"
        ) | Out-Null
        $request.Headers.TryAddWithoutValidation(
            "X-GitHub-Api-Version", "2022-11-28"
        ) | Out-Null
        $response = $client.SendAsync(
            $request,
            [System.Net.Http.HttpCompletionOption]::ResponseHeadersRead
        ).GetAwaiter().GetResult()
        if ($response.StatusCode -eq [System.Net.HttpStatusCode]::OK) {
            return $true
        }
        if ($response.StatusCode -eq [System.Net.HttpStatusCode]::NotFound) {
            return $false
        }
        throw (
            "GitHub release existence probe returned HTTP " +
            "$([int]$response.StatusCode); external state is unknown."
        )
    }
    finally {
        if ($null -ne $response) { $response.Dispose() }
        if ($null -ne $request) { $request.Dispose() }
        if ($null -ne $client) { $client.Dispose() }
        if ($null -ne $handler) { $handler.Dispose() }
        $token = ""
        Remove-Variable -Name tokenLines -ErrorAction SilentlyContinue
    }
}

function Get-PersonalAssetMediaType([string]$Name) {
    switch ([System.IO.Path]::GetExtension($Name).ToLowerInvariant()) {
        ".exe" { return "application/vnd.microsoft.portable-executable" }
        ".txt" { return "text/plain" }
        ".json" { return "application/json" }
        default { throw "No approved media type exists for personal release asset: $Name" }
    }
}

function Invoke-GitHubAssetUpload(
    [string]$Repository,
    [long]$ReleaseId,
    [string]$Path,
    [string]$MediaType
) {
    $token = ""
    try {
        $tokenLines = @(& gh.exe auth token --hostname github.com 2>$null)
        if ($LASTEXITCODE -ne 0 -or $tokenLines.Count -ne 1) {
            throw "GitHub CLI could not provide one authenticated publication token."
        }
        $token = ([string]$tokenLines[0]).Trim()
        if ([string]::IsNullOrWhiteSpace($token)) {
            throw "GitHub CLI returned an empty publication token."
        }
        $name = [System.IO.Path]::GetFileName($Path)
        $escapedName = [System.Uri]::EscapeDataString($name)
        $uploadUri = (
            "https://uploads.github.com/repos/$Repository/releases/" +
            "$ReleaseId/assets?name=$escapedName"
        )
        $headers = @{
            "Accept" = "application/vnd.github+json"
            "Authorization" = "Bearer $token"
            "User-Agent" = "KYNO-personal-release-publisher"
            "X-GitHub-Api-Version" = "2022-11-28"
        }
        $uploaded = Invoke-RestMethod `
            -Method Post `
            -Uri $uploadUri `
            -Headers $headers `
            -ContentType $MediaType `
            -InFile $Path
        if ([string]$uploaded.name -cne $name -or
            [string]$uploaded.content_type -cne $MediaType -or
            [long]$uploaded.size -ne (Get-Item -LiteralPath $Path).Length) {
            throw "GitHub did not retain the approved asset identity or media type: $name"
        }
    }
    finally {
        $token = ""
        Remove-Variable -Name tokenLines -ErrorAction SilentlyContinue
    }
}

function Invoke-GitHubAssetDownload(
    [string]$Repository,
    [long]$AssetId,
    [string]$Path
) {
    $token = ""
    $handler = $null
    $client = $null
    $request = $null
    $response = $null
    try {
        $tokenLines = @(& gh.exe auth token --hostname github.com 2>$null)
        if ($LASTEXITCODE -ne 0 -or $tokenLines.Count -ne 1) {
            throw "GitHub CLI could not provide one authenticated publication token."
        }
        $token = ([string]$tokenLines[0]).Trim()
        if ([string]::IsNullOrWhiteSpace($token)) {
            throw "GitHub CLI returned an empty publication token."
        }
        $uri = "https://api.github.com/repos/$Repository/releases/assets/$AssetId"
        $handler = [System.Net.Http.HttpClientHandler]::new()
        $handler.AllowAutoRedirect = $true
        $handler.MaxAutomaticRedirections = 10
        $client = [System.Net.Http.HttpClient]::new($handler)
        $client.Timeout = [TimeSpan]::FromMinutes(15)
        $request = [System.Net.Http.HttpRequestMessage]::new(
            [System.Net.Http.HttpMethod]::Get,
            $uri
        )
        $request.Headers.TryAddWithoutValidation(
            "Accept", "application/octet-stream"
        ) | Out-Null
        $request.Headers.TryAddWithoutValidation(
            "Authorization", "Bearer $token"
        ) | Out-Null
        $request.Headers.TryAddWithoutValidation(
            "User-Agent", "KYNO-personal-release-publisher"
        ) | Out-Null
        $request.Headers.TryAddWithoutValidation(
            "X-GitHub-Api-Version", "2022-11-28"
        ) | Out-Null
        $response = $client.SendAsync(
            $request,
            [System.Net.Http.HttpCompletionOption]::ResponseHeadersRead
        ).GetAwaiter().GetResult()
        if (-not $response.IsSuccessStatusCode -or
            $null -eq $response.RequestMessage -or
            $response.RequestMessage.RequestUri.Scheme -cne "https") {
            throw "Authenticated draft asset download failed or left HTTPS."
        }
        $inputStream = $response.Content.ReadAsStreamAsync().GetAwaiter().GetResult()
        try {
            $outputStream = [System.IO.File]::Open(
                $Path,
                [System.IO.FileMode]::CreateNew,
                [System.IO.FileAccess]::Write,
                [System.IO.FileShare]::None
            )
            try {
                $inputStream.CopyTo($outputStream)
                $outputStream.Flush()
            }
            finally {
                $outputStream.Dispose()
            }
        }
        finally {
            $inputStream.Dispose()
        }
    }
    finally {
        if ($null -ne $response) { $response.Dispose() }
        if ($null -ne $request) { $request.Dispose() }
        if ($null -ne $client) { $client.Dispose() }
        if ($null -ne $handler) { $handler.Dispose() }
        $token = ""
        Remove-Variable -Name tokenLines -ErrorAction SilentlyContinue
    }
}

function New-KynoTemporaryDirectory([string]$Prefix) {
    if ($Prefix -notmatch '^kyno-[a-z-]+-$') {
        throw "The personal release temporary directory prefix is invalid."
    }
    $path = Join-Path ([System.IO.Path]::GetTempPath()) (
        $Prefix + [Guid]::NewGuid().ToString("N")
    )
    New-Item -ItemType Directory -Path $path | Out-Null
    return [System.IO.Path]::GetFullPath($path)
}

function Remove-KynoTemporaryDirectory([string]$Path, [string]$Prefix) {
    if ([string]::IsNullOrWhiteSpace($Path) -or
        -not (Test-Path -LiteralPath $Path -PathType Container)) {
        return
    }
    $resolved = [System.IO.Path]::GetFullPath($Path).TrimEnd('\')
    $temporaryRoot = [System.IO.Path]::GetFullPath(
        [System.IO.Path]::GetTempPath()
    ).TrimEnd('\')
    $leaf = [System.IO.Path]::GetFileName($resolved)
    $expectedPattern = '^' + [regex]::Escape($Prefix) + '[0-9a-f]{32}$'
    if (-not [System.IO.Path]::GetDirectoryName($resolved).Equals(
            $temporaryRoot,
            [System.StringComparison]::OrdinalIgnoreCase
        ) -or $leaf -notmatch $expectedPattern) {
        throw "Refusing to remove a directory outside the personal release temporary boundary."
    }
    $reparsePoints = @(
        Get-ChildItem -LiteralPath $resolved -Force -Recurse |
            Where-Object {
                $_.Attributes -band [System.IO.FileAttributes]::ReparsePoint
            }
    )
    if ($reparsePoints.Count -ne 0) {
        throw "Refusing to remove a personal release temporary directory containing reparse points."
    }
    Remove-Item -LiteralPath $resolved -Recurse -Force
}

function Assert-PersonalAssetSet([string]$Root, [string[]]$AllowedAssets) {
    $entries = @(Get-ChildItem -LiteralPath $Root -Force)
    $unexpected = @(
        $entries | Where-Object {
            $_.PSIsContainer -or $_.Name -cnotin $AllowedAssets -or
            ($_.Attributes -band [System.IO.FileAttributes]::ReparsePoint)
        }
    )
    if ($unexpected.Count -ne 0 -or $entries.Count -ne $AllowedAssets.Count) {
        throw "The release directory must contain only the three approved regular assets."
    }
}

function Assert-HttpAssetResponse(
    [System.Net.Http.HttpResponseMessage]$Response,
    [string]$ExpectedMediaType,
    [long]$ExpectedLength,
    [string]$MethodName
) {
    if (-not $Response.IsSuccessStatusCode) {
        throw "$MethodName returned HTTP $([int]$Response.StatusCode)."
    }
    if ($null -eq $Response.RequestMessage -or
        $Response.RequestMessage.RequestUri.Scheme -cne "https" -or
        $Response.RequestMessage.RequestUri.Host -cne
            "release-assets.githubusercontent.com") {
        throw "$MethodName left the approved GitHub HTTPS asset host."
    }
    $actualMediaType = if ($null -eq $Response.Content.Headers.ContentType) {
        ""
    }
    else {
        [string]$Response.Content.Headers.ContentType.MediaType
    }
    if ($actualMediaType.ToLowerInvariant() -cne $ExpectedMediaType) {
        throw (
            "$MethodName returned Content-Type '$actualMediaType'; " +
            "expected '$ExpectedMediaType'."
        )
    }
    $actualLength = $Response.Content.Headers.ContentLength
    if ($null -eq $actualLength -or [long]$actualLength -ne $ExpectedLength) {
        throw (
            "$MethodName returned Content-Length '$actualLength'; " +
            "expected '$ExpectedLength'."
        )
    }
}

function Assert-AnonymousAssetHttpContract(
    [string]$Url,
    [string]$ExpectedMediaType,
    [long]$ExpectedLength,
    [string]$ExpectedSha256,
    [string]$DownloadPath
) {
    $handler = [System.Net.Http.HttpClientHandler]::new()
    $handler.AllowAutoRedirect = $true
    $handler.MaxAutomaticRedirections = 10
    $client = [System.Net.Http.HttpClient]::new($handler)
    $client.Timeout = [TimeSpan]::FromMinutes(15)
    try {
        $getRequest = [System.Net.Http.HttpRequestMessage]::new(
            [System.Net.Http.HttpMethod]::Get,
            $Url
        )
        $getResponse = $client.SendAsync(
            $getRequest,
            [System.Net.Http.HttpCompletionOption]::ResponseHeadersRead
        ).GetAwaiter().GetResult()
        try {
            Assert-HttpAssetResponse `
                -Response $getResponse `
                -ExpectedMediaType $ExpectedMediaType `
                -ExpectedLength $ExpectedLength `
                -MethodName "Anonymous GET"
            $inputStream = $getResponse.Content.ReadAsStreamAsync().GetAwaiter().GetResult()
            try {
                $outputStream = [System.IO.File]::Open(
                    $DownloadPath,
                    [System.IO.FileMode]::CreateNew,
                    [System.IO.FileAccess]::Write,
                    [System.IO.FileShare]::None
                )
                try {
                    $inputStream.CopyTo($outputStream)
                    $outputStream.Flush()
                }
                finally {
                    $outputStream.Dispose()
                }
            }
            finally {
                $inputStream.Dispose()
            }
        }
        finally {
            $getResponse.Dispose()
            $getRequest.Dispose()
        }
    }
    finally {
        $client.Dispose()
        $handler.Dispose()
    }
    if ((Get-Item -LiteralPath $DownloadPath).Length -ne $ExpectedLength -or
        (Get-Sha256 -Path $DownloadPath) -cne $ExpectedSha256) {
        throw "The anonymous HTTPS asset differs from the frozen personal release asset."
    }
}

function Assert-PublishedPersonalRelease(
    [string]$Repository,
    [string]$Tag,
    [long]$ReleaseId,
    [string]$PublicationId,
    [string[]]$AllowedAssets,
    [hashtable]$FrozenHashes,
    [hashtable]$FrozenLengths,
    [string]$VerificationRoot,
    [string]$InstallerName
) {
    $remote = ((@(
        Invoke-GitHub -Arguments @(
            "api", "repos/$Repository/releases/$ReleaseId"
        )
    ) -join "`n") | ConvertFrom-Json)
    $remoteNames = @($remote.assets | ForEach-Object { $_.name } | Sort-Object)
    if ($remote.draft -or [string]$remote.tag_name -cne $Tag -or
        -not ([string]$remote.body).Contains(
            "KYNO_PERSONAL_PUBLICATION_ID=$PublicationId"
        ) -or
        ($remoteNames -join "`n") -cne
            (($AllowedAssets | Sort-Object) -join "`n")) {
        throw "The published personal release identity or asset set is not final."
    }
    $latestTag = (
        Invoke-GitHub -Arguments @(
            "api", "repos/$Repository/releases/latest", "--jq", ".tag_name"
        ) | Select-Object -First 1
    )
    if ([string]$latestTag -cne $Tag) {
        throw "The published personal release is not the GitHub latest release."
    }
    foreach ($name in $AllowedAssets) {
        $url = if ($name -ceq $InstallerName) {
            "https://github.com/$Repository/releases/latest/download/$name"
        }
        else {
            "https://github.com/$Repository/releases/download/$Tag/$name"
        }
        $download = Join-Path $VerificationRoot (
            "anonymous-$([Guid]::NewGuid().ToString('N'))-$name"
        )
        $verified = $false
        for ($attempt = 1; $attempt -le 3; $attempt++) {
            try {
                Assert-AnonymousAssetHttpContract `
                    -Url $url `
                    -ExpectedMediaType "application/octet-stream" `
                    -ExpectedLength $FrozenLengths[$name] `
                    -ExpectedSha256 $FrozenHashes[$name] `
                    -DownloadPath $download
                $verified = $true
                break
            }
            catch {
                if (Test-Path -LiteralPath $download -PathType Leaf) {
                    Remove-Item -LiteralPath $download -Force
                }
                if ($attempt -eq 3) {
                    throw
                }
                Start-Sleep -Seconds 2
            }
        }
        if (-not $verified) {
            throw "Anonymous HTTPS verification did not complete for $name"
        }
    }
    return [pscustomobject]@{
        release_url = [string]$remote.html_url
        anonymous_https_verified_at_utc = (
            Get-Date
        ).ToUniversalTime().ToString("o")
    }
}

function Complete-PublicationReceipt(
    [string]$PendingPath,
    [string]$FinalPath,
    [pscustomobject]$PublicationProof
) {
    if (-not (Test-Path -LiteralPath $PendingPath -PathType Leaf) -or
        (Test-Path -LiteralPath $FinalPath)) {
        throw "The create-only personal publication receipt state is invalid."
    }
    $record = Get-Content -Raw -LiteralPath $PendingPath | ConvertFrom-Json
    $record | Add-Member `
        -NotePropertyName "published" `
        -NotePropertyValue $true `
        -Force
    $record | Add-Member `
        -NotePropertyName "release_url" `
        -NotePropertyValue $PublicationProof.release_url `
        -Force
    $record | Add-Member `
        -NotePropertyName "anonymous_https_verified_at_utc" `
        -NotePropertyValue $PublicationProof.anonymous_https_verified_at_utc `
        -Force
    $record | ConvertTo-Json -Depth 6 | Set-Content `
        -LiteralPath $PendingPath `
        -Encoding utf8
    [System.IO.File]::Move($PendingPath, $FinalPath)
}

if ($Repository -cne $ApprovedRepository) {
    throw "Only the approved public personal release repository is supported."
}

$releaseRoot = [System.IO.Path]::GetFullPath($ReleaseDirectory)
if (-not (Test-Path -LiteralPath $releaseRoot -PathType Container)) {
    throw "The personal release directory does not exist: $releaseRoot"
}

$entries = @(Get-ChildItem -LiteralPath $releaseRoot -Force)
$files = @($entries | Where-Object { -not $_.PSIsContainer })
$installerFiles = @(
    $files | Where-Object { $_.Name -cmatch '^KYNO-Setup-[0-9]+\.[0-9]+\.[0-9]+-x64\.exe$' }
)
if ($installerFiles.Count -ne 1) {
    throw "The release must contain exactly one canonical personal installer."
}
$installerName = $installerFiles[0].Name
$allowedAssets = @($installerName, "SHA256SUMS.txt", "release_receipt.json")
Assert-PersonalAssetSet -Root $releaseRoot -AllowedAssets $allowedAssets

$freezeRoot = ""
$verificationRoot = ""
$notesPath = ""
$publicationId = ""
$releaseId = 0L
$pendingPublishReceipt = ""
$preservePendingReceipt = $false
$published = $false
$publicationRecovered = $false
$publishReceipt = "$releaseRoot.github-personal-publish-receipt.json"

try {
    $freezeRoot = New-KynoTemporaryDirectory `
        -Prefix "kyno-personal-release-freeze-"
    $frozenHashes = @{}
    $frozenLengths = @{}
    foreach ($name in $allowedAssets) {
        $source = Join-Path $releaseRoot $name
        $before = Get-Sha256 -Path $source
        $frozen = Join-Path $freezeRoot $name
        Copy-Item -LiteralPath $source -Destination $frozen
        $frozenHash = Get-Sha256 -Path $frozen
        $sourceAfter = Get-Sha256 -Path $source
        if ($before -cne $frozenHash -or $before -cne $sourceAfter) {
            throw "A personal release asset changed while it was frozen: $name"
        }
        $frozenHashes[$name] = $frozenHash
        $frozenLengths[$name] = (Get-Item -LiteralPath $frozen).Length
    }
    Assert-PersonalAssetSet -Root $releaseRoot -AllowedAssets $allowedAssets

    $installer = Get-Item -LiteralPath (Join-Path $freezeRoot $installerName)
    $sums = Join-Path $freezeRoot "SHA256SUMS.txt"
    $releaseReceipt = Join-Path $freezeRoot "release_receipt.json"
    $releaseReceiptRaw = Get-Content -Raw -LiteralPath $releaseReceipt
    $receipt = $releaseReceiptRaw | ConvertFrom-Json

    $approvedReceiptFields = @(
        "schema_version",
        "receipt_kind",
        "product",
        "version",
        "architecture",
        "app_id",
        "install_scope",
        "install_location",
        "input_executable_name",
        "input_executable_sha256",
        "input_executable_size_bytes",
        "input_executable_authenticode_status",
        "installation_marker_sha256",
        "installer_file",
        "installer_sha256",
        "installer_size_bytes",
        "installer_authenticode_status",
        "signed",
        "timestamp_present",
        "inno_setup_version",
        "inno_compiler_sha256",
        "source_template_sha256",
        "sha256sums_sha256",
        "smartscreen_disclosure",
        "created_utc"
    )
    $actualReceiptFields = @(
        $receipt.PSObject.Properties.Name | Sort-Object
    )
    if (($actualReceiptFields -join "`n") -cne
        (($approvedReceiptFields | Sort-Object) -join "`n")) {
        throw "The personal installer receipt field set is invalid."
    }
    foreach ($field in $approvedReceiptFields) {
        $fieldOccurrences = [regex]::Matches(
            $releaseReceiptRaw,
            '"' + [regex]::Escape($field) + '"\s*:'
        )
        if ($fieldOccurrences.Count -ne 1) {
            throw "The personal installer receipt contains duplicate fields."
        }
    }

    if ([int]$receipt.schema_version -ne 1 -or
        [string]$receipt.receipt_kind -cne "kyno_windows_personal_installer_release" -or
        [string]$receipt.product -cne "KYNO") {
        throw "The personal installer receipt identity is invalid."
    }
    $version = [string]$receipt.version
    $semverPattern = (
        '^(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)$'
    )
    if ($version -notmatch $semverPattern -or
        $installer.Name -cne "KYNO-Setup-$version-x64.exe") {
        throw "The installer version or canonical file name is invalid."
    }
    if ([string]$receipt.architecture -cne "x64" -or
        [string]$receipt.app_id -cne $PersonalAppId -or
        [string]$receipt.install_scope -cne "current_user" -or
        [string]$receipt.install_location -cne '%LOCALAPPDATA%\Programs\KYNO' -or
        [string]$receipt.input_executable_name -cne "KYNO.exe") {
        throw "The personal installer runtime identity is invalid."
    }
    $shaPattern = '^[0-9a-f]{64}$'
    $createdUtcMatches = [regex]::Matches(
        $releaseReceiptRaw,
        '"created_utc"\s*:\s*"(?<value>[^"]*)"'
    )
    $createdUtcIsCanonical = (
        $createdUtcMatches.Count -eq 1 -and
        $createdUtcMatches[0].Groups["value"].Value -match (
            '^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$'
        )
    )
    if ([string]$receipt.input_executable_sha256 -cnotmatch $shaPattern -or
        [long]$receipt.input_executable_size_bytes -le 0 -or
        [string]$receipt.input_executable_authenticode_status -cne "NotSigned" -or
        [string]$receipt.inno_setup_version -notmatch '^[0-9]+\.[0-9]+\.[0-9]+$' -or
        [string]$receipt.inno_compiler_sha256 -cnotmatch $shaPattern -or
        [string]$receipt.source_template_sha256 -cnotmatch $shaPattern -or
        [string]$receipt.installation_marker_sha256 -cnotmatch $shaPattern -or
        [string]$receipt.sha256sums_sha256 -cnotmatch $shaPattern -or
        -not $createdUtcIsCanonical) {
        throw "The installer build provenance is incomplete or invalid."
    }
    if ([string]$receipt.installer_file -cne $installer.Name -or
        [string]$receipt.installer_sha256 -cne $frozenHashes[$installer.Name] -or
        [long]$receipt.installer_size_bytes -ne $installer.Length -or
        [string]$receipt.installer_authenticode_status -cne "NotSigned" -or
        [bool]$receipt.signed -or
        [bool]$receipt.timestamp_present -or
        [string]$receipt.smartscreen_disclosure -cne $SmartScreenDisclosure) {
        throw "The receipt does not bind the approved unsigned personal installer."
    }

    $signature = Get-AuthenticodeSignature -LiteralPath $installer.FullName
    if ($signature.Status -cne "NotSigned") {
        throw "The personal channel accepts only the declared unsigned installer."
    }

    $sumLines = @(Get-Content -LiteralPath $sums)
    if ($sumLines.Count -ne 1 -or
        $sumLines[0] -notmatch '^([0-9a-f]{64})  (.+)$' -or
        $Matches[1] -cne $frozenHashes[$installer.Name] -or
        $Matches[2] -cne $installer.Name -or
        [string]$receipt.sha256sums_sha256 -cne
            $frozenHashes["SHA256SUMS.txt"]) {
        throw "SHA256SUMS.txt must bind exactly the personal installer."
    }
    if (-not (Test-Path -LiteralPath $ReceiptValidatorPython -PathType Leaf) -or
        -not (Test-Path -LiteralPath $ReceiptValidator -PathType Leaf)) {
        throw "The strict personal installer receipt validator is unavailable."
    }
    $validatorOutput = @(
        & $ReceiptValidatorPython -I -s $ReceiptValidator `
            --receipt $releaseReceipt `
            --checksums $sums `
            --version $version `
            --installer-name $installer.Name `
            --installer-size $installer.Length `
            --installer-sha256 $frozenHashes[$installer.Name]
    )
    if ($LASTEXITCODE -ne 0 -or $validatorOutput.Count -ne 1 -or
        [string]$validatorOutput[0] -cne "KYNO_PERSONAL_INSTALLER_RECEIPT_OK") {
        throw "The strict personal installer receipt validator rejected the release."
    }

    $tag = "v$version"
    $preflight = [ordered]@{
        status = "KYNO_PERSONAL_RELEASE_PREFLIGHT_OK"
        repository = $Repository
        tag = $tag
        installer_name = $installer.Name
    }
    if (-not $Publish) {
        $preflight | ConvertTo-Json -Compress
        return
    }

    if (Test-Path -LiteralPath $publishReceipt) {
        throw "The create-only personal publication receipt already exists: $publishReceipt"
    }
    if ($null -eq (Get-Command gh.exe -ErrorAction SilentlyContinue)) {
        throw "GitHub CLI is required for personal release publication."
    }
    $authenticatedLogin = @(
        Invoke-GitHub -Arguments @("api", "user", "--jq", ".login")
    )
    if ($authenticatedLogin.Count -ne 1 -or
        [string]$authenticatedLogin[0] -cne "w2386411651-lang") {
        throw "GitHub publication account does not match the approved repository owner."
    }
    $repositoryState = (
        Invoke-GitHub -Arguments @(
            "api", "repos/$Repository", "--jq",
            (
                '{visibility: .visibility, nameWithOwner: .full_name, ' +
                'defaultBranch: .default_branch}'
            )
        ) | ConvertFrom-Json
    )
    if ($repositoryState.visibility -cne "public" -or
        $repositoryState.nameWithOwner -cne $Repository -or
        $repositoryState.defaultBranch -cne "main") {
        throw "The personal update repository must be the approved PUBLIC repository."
    }

    $publishReceiptParent = Split-Path -Parent $publishReceipt
    $publishReceiptLeaf = Split-Path -Leaf $publishReceipt
    $pendingCandidates = @(
        Get-ChildItem `
            -LiteralPath $publishReceiptParent `
            -Filter "$publishReceiptLeaf.pending-*" `
            -File `
            -Force
    )
    if ($pendingCandidates.Count -gt 1) {
        throw "Multiple pending personal publication receipts require manual review."
    }
    if ($pendingCandidates.Count -eq 1) {
        if ($pendingCandidates[0].Attributes -band
            [System.IO.FileAttributes]::ReparsePoint) {
            throw "The pending personal publication receipt must not be a reparse point."
        }
        $pendingPublishReceipt = $pendingCandidates[0].FullName
        $pendingRecord = Get-Content -Raw -LiteralPath $pendingPublishReceipt |
            ConvertFrom-Json
        $publicationId = [string]$pendingRecord.publication_id
        $expectedPendingPath = "$publishReceipt.pending-$publicationId"
        $expectedLatestUri = (
            "https://github.com/$Repository/releases/latest/download/" +
            $installer.Name
        )
        if ([int]$pendingRecord.schema_version -ne 1 -or
            [string]$pendingRecord.receipt_kind -cne
                "kyno_github_personal_release_publication" -or
            [string]$pendingRecord.repository -cne $Repository -or
            [string]$pendingRecord.tag -cne $tag -or
            [string]$pendingRecord.installer_name -cne $installer.Name -or
            [string]$pendingRecord.installer_latest_uri -cne $expectedLatestUri -or
            $publicationId -cnotmatch '^[0-9a-f]{32}$' -or
            -not [System.IO.Path]::GetFullPath($pendingPublishReceipt).Equals(
                [System.IO.Path]::GetFullPath($expectedPendingPath),
                [System.StringComparison]::OrdinalIgnoreCase
            )) {
            throw "The pending personal publication receipt identity is invalid."
        }
        $pendingHashProperties = @(
            $pendingRecord.frozen_asset_sha256.PSObject.Properties
        )
        $pendingLengthProperties = @(
            $pendingRecord.frozen_asset_size_bytes.PSObject.Properties
        )
        if ($pendingHashProperties.Count -ne $allowedAssets.Count -or
            $pendingLengthProperties.Count -ne $allowedAssets.Count) {
            throw "The pending personal publication receipt asset set is invalid."
        }
        foreach ($name in $allowedAssets) {
            $pendingHash = $pendingRecord.frozen_asset_sha256.PSObject.Properties[$name]
            $pendingLength = (
                $pendingRecord.frozen_asset_size_bytes.PSObject.Properties[$name]
            )
            if ($null -eq $pendingHash -or $null -eq $pendingLength -or
                [string]$pendingHash.Value -cne $frozenHashes[$name] -or
                [long]$pendingLength.Value -ne $frozenLengths[$name]) {
                throw "The pending personal publication receipt does not bind $name."
            }
        }
        $releaseList = ((@(
            Invoke-GitHub -Arguments @(
                "api", "repos/$Repository/releases?per_page=100"
            )
        ) -join "`n") | ConvertFrom-Json)
        $matchingReleases = @(
            $releaseList | Where-Object { $_.tag_name -ceq $tag }
        )
        if ($matchingReleases.Count -ne 1 -or
            [bool]$matchingReleases[0].draft -or
            -not ([string]$matchingReleases[0].body).Contains(
                "KYNO_PERSONAL_PUBLICATION_ID=$publicationId"
            )) {
            throw "The pending receipt does not identify one final GitHub release."
        }
        $releaseId = [long]$matchingReleases[0].id
        $verificationRoot = New-KynoTemporaryDirectory `
            -Prefix "kyno-personal-release-verify-"
        $publicationProof = Assert-PublishedPersonalRelease `
            -Repository $Repository `
            -Tag $tag `
            -ReleaseId $releaseId `
            -PublicationId $publicationId `
            -AllowedAssets $allowedAssets `
            -FrozenHashes $frozenHashes `
            -FrozenLengths $frozenLengths `
            -VerificationRoot $verificationRoot `
            -InstallerName $installer.Name
        $published = $true
        Complete-PublicationReceipt `
            -PendingPath $pendingPublishReceipt `
            -FinalPath $publishReceipt `
            -PublicationProof $publicationProof
        $pendingPublishReceipt = ""
        [ordered]@{
            status = "KYNO_PERSONAL_RELEASE_PUBLISHED_RECOVERED"
            repository = $Repository
            tag = $tag
            receipt = $publishReceipt
        } | ConvertTo-Json -Compress
        return
    }
    if (Test-GitHubReleaseExists -Repository $Repository -Tag $tag) {
        throw "The create-only personal GitHub release already exists: $tag"
    }

    $publicationId = [Guid]::NewGuid().ToString("N")
    $pendingPublishReceipt = "$publishReceipt.pending-$publicationId"
    if (Test-Path -LiteralPath $pendingPublishReceipt) {
        throw "The personal publication receipt staging path unexpectedly exists."
    }
    [ordered]@{
        schema_version = 1
        receipt_kind = "kyno_github_personal_release_publication"
        repository = $Repository
        tag = $tag
        publication_id = $publicationId
        publication_requested_at_utc = (
            Get-Date
        ).ToUniversalTime().ToString("o")
        installer_name = $installer.Name
        installer_latest_uri = (
            "https://github.com/$Repository/releases/latest/download/$($installer.Name)"
        )
        frozen_asset_sha256 = $frozenHashes
        frozen_asset_size_bytes = $frozenLengths
    } | ConvertTo-Json -Depth 5 | Set-Content `
        -LiteralPath $pendingPublishReceipt `
        -Encoding utf8

    $verificationRoot = New-KynoTemporaryDirectory `
        -Prefix "kyno-personal-release-verify-"
    $notesPath = Join-Path $verificationRoot "release-notes.txt"
    @(
        "KYNO v$version",
        "",
        "Personal Windows installer and verification records only.",
        $SmartScreenDisclosure,
        "KYNO_PERSONAL_PUBLICATION_ID=$publicationId"
    ) | Set-Content -LiteralPath $notesPath -Encoding utf8

    $createRequestPath = Join-Path $verificationRoot "create-release-request.json"
    $createRequest = [ordered]@{
        tag_name = $tag
        target_commitish = "main"
        name = "KYNO v$version"
        body = [System.IO.File]::ReadAllText($notesPath)
        draft = $true
        prerelease = $false
    } | ConvertTo-Json -Depth 4
    Write-Utf8NoBom -Path $createRequestPath -Content $createRequest
    $createdRelease = ((@(
        Invoke-GitHub -Arguments @(
            "api", "--method", "POST", "repos/$Repository/releases",
            "--input", $createRequestPath
        )
    ) -join "`n") | ConvertFrom-Json)
    if (-not [long]::TryParse(
            [string]$createdRelease.id,
            [ref]$releaseId
        ) -or $releaseId -le 0 -or
        -not [bool]$createdRelease.draft -or
        [string]$createdRelease.tag_name -cne $tag -or
        -not ([string]$createdRelease.body).Contains(
            "KYNO_PERSONAL_PUBLICATION_ID=$publicationId"
        )) {
        throw "GitHub did not return the created personal draft release identity."
    }
    foreach ($name in $allowedAssets) {
        Invoke-GitHubAssetUpload `
            -Repository $Repository `
            -ReleaseId $releaseId `
            -Path (Join-Path $freezeRoot $name) `
            -MediaType (Get-PersonalAssetMediaType -Name $name)
    }
    $remoteDraft = ((@(
        Invoke-GitHub -Arguments @(
            "api", "repos/$Repository/releases/$releaseId"
        )
    ) -join "`n") | ConvertFrom-Json)
    $remoteDraftNames = @(
        $remoteDraft.assets | ForEach-Object { $_.name } | Sort-Object
    )
    if (-not [bool]$remoteDraft.draft -or
        [string]$remoteDraft.tag_name -cne $tag -or
        -not ([string]$remoteDraft.body).Contains(
            "KYNO_PERSONAL_PUBLICATION_ID=$publicationId"
        ) -or
        ($remoteDraftNames -join "`n") -cne
            (($allowedAssets | Sort-Object) -join "`n")) {
        throw "The personal release must remain the exact draft until verification finishes."
    }
    foreach ($name in $allowedAssets) {
        $matchingAssets = @(
            $remoteDraft.assets | Where-Object { $_.name -ceq $name }
        )
        if ($matchingAssets.Count -ne 1 -or
            [string]$matchingAssets[0].content_type -cne
                (Get-PersonalAssetMediaType -Name $name) -or
            [long]$matchingAssets[0].size -ne $frozenLengths[$name]) {
            throw "The personal draft asset metadata is invalid: $name"
        }
        $draftDownload = Join-Path $verificationRoot $name
        Invoke-GitHubAssetDownload `
            -Repository $Repository `
            -AssetId ([long]$matchingAssets[0].id) `
            -Path $draftDownload
        if ((Get-Item -LiteralPath $draftDownload).Length -ne
                $frozenLengths[$name] -or
            (Get-Sha256 -Path $draftDownload) -cne $frozenHashes[$name]) {
            throw "The downloaded personal draft asset hash does not match: $name"
        }
    }
    $publishRequestPath = Join-Path $verificationRoot "publish-release-request.json"
    $publishRequest = [ordered]@{
        draft = $false
        make_latest = "true"
    } | ConvertTo-Json
    Write-Utf8NoBom -Path $publishRequestPath -Content $publishRequest
    $publishedRelease = ((@(
        Invoke-GitHub -Arguments @(
            "api", "--method", "PATCH",
            "repos/$Repository/releases/$releaseId",
            "--input", $publishRequestPath
        )
    ) -join "`n") | ConvertFrom-Json)
    if ([bool]$publishedRelease.draft -or
        [string]$publishedRelease.tag_name -cne $tag -or
        [long]$publishedRelease.id -ne $releaseId) {
        throw "GitHub did not confirm the final personal release transition."
    }
    $published = $true
    $publicationProof = Assert-PublishedPersonalRelease `
        -Repository $Repository `
        -Tag $tag `
        -ReleaseId $releaseId `
        -PublicationId $publicationId `
        -AllowedAssets $allowedAssets `
        -FrozenHashes $frozenHashes `
        -FrozenLengths $frozenLengths `
        -VerificationRoot $verificationRoot `
        -InstallerName $installer.Name
    Complete-PublicationReceipt `
        -PendingPath $pendingPublishReceipt `
        -FinalPath $publishReceipt `
        -PublicationProof $publicationProof
    $pendingPublishReceipt = ""
    [ordered]@{
        status = "KYNO_PERSONAL_RELEASE_PUBLISHED"
        repository = $Repository
        tag = $tag
        receipt = $publishReceipt
    } | ConvertTo-Json -Compress
}
catch {
    $primaryFailure = $_.Exception.Message
    $recoveryFailure = ""
    if (-not [string]::IsNullOrWhiteSpace($publicationId)) {
        try {
            $releaseList = ((@(
                Invoke-GitHub -Arguments @(
                    "api", "repos/$Repository/releases?per_page=100"
                )
            ) -join "`n") | ConvertFrom-Json)
            $tagReleases = @(
                $releaseList | Where-Object { $_.tag_name -ceq $tag }
            )
            if ($tagReleases.Count -gt 1) {
                $preservePendingReceipt = $true
                $recoveryFailure = (
                    "GitHub returned multiple releases for the create-only tag."
                )
            }
            elseif ($tagReleases.Count -eq 1) {
                $remote = $tagReleases[0]
                if (-not ([string]$remote.body).Contains(
                        "KYNO_PERSONAL_PUBLICATION_ID=$publicationId"
                    )) {
                    $preservePendingReceipt = $true
                    $recoveryFailure = (
                        "Refused to delete a draft whose publication identity changed."
                    )
                }
                elseif ([bool]$remote.draft) {
                    Invoke-GitHub -Arguments @(
                        "api", "--method", "DELETE",
                        "repos/$Repository/releases/$([long]$remote.id)"
                    ) | Out-Null
                }
                else {
                    $releaseId = [long]$remote.id
                    $published = $true
                    $publicationProof = Assert-PublishedPersonalRelease `
                        -Repository $Repository `
                        -Tag $tag `
                        -ReleaseId $releaseId `
                        -PublicationId $publicationId `
                        -AllowedAssets $allowedAssets `
                        -FrozenHashes $frozenHashes `
                        -FrozenLengths $frozenLengths `
                        -VerificationRoot $verificationRoot `
                        -InstallerName $installerName
                    Complete-PublicationReceipt `
                        -PendingPath $pendingPublishReceipt `
                        -FinalPath $publishReceipt `
                        -PublicationProof $publicationProof
                    $pendingPublishReceipt = ""
                    $publicationRecovered = $true
                }
            }
        }
        catch {
            $preservePendingReceipt = $true
            $recoveryFailure = (
                "GitHub release state is unknown; the pending receipt was preserved. " +
                $_.Exception.Message
            )
        }
    }
    if ($publicationRecovered) {
        [ordered]@{
            status = "KYNO_PERSONAL_RELEASE_PUBLISHED_RECOVERED"
            repository = $Repository
            tag = $tag
            receipt = $publishReceipt
        } | ConvertTo-Json -Compress
        return
    }
    if (-not [string]::IsNullOrWhiteSpace($recoveryFailure)) {
        throw "$primaryFailure Publication recovery also failed: $recoveryFailure"
    }
    throw $primaryFailure
}
finally {
    if (-not [string]::IsNullOrWhiteSpace($pendingPublishReceipt) -and
        -not $published -and
        -not $preservePendingReceipt -and
        (Test-Path -LiteralPath $pendingPublishReceipt -PathType Leaf)) {
        Remove-Item -LiteralPath $pendingPublishReceipt -Force
    }
    Remove-KynoTemporaryDirectory `
        -Path $verificationRoot `
        -Prefix "kyno-personal-release-verify-"
    Remove-KynoTemporaryDirectory `
        -Path $freezeRoot `
        -Prefix "kyno-personal-release-freeze-"
}
