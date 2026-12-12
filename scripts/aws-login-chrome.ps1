$ErrorActionPreference = "Stop"

$awsCommand = Get-Command aws.exe -ErrorAction SilentlyContinue
if (-not $awsCommand) {
    throw "AWS CLI was not found. Install AWS CLI v2, then run this script again."
}

$chromeCandidates = @(
    (Join-Path $env:ProgramFiles "Google\Chrome\Application\chrome.exe"),
    (Join-Path ${env:ProgramFiles(x86)} "Google\Chrome\Application\chrome.exe"),
    (Join-Path $env:LOCALAPPDATA "Google\Chrome\Application\chrome.exe")
)
$chromePath = $chromeCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $chromePath) {
    throw "Google Chrome was not found. Install Chrome, then run this script again."
}

$startInfo = New-Object System.Diagnostics.ProcessStartInfo
$startInfo.FileName = $awsCommand.Source
$startInfo.Arguments = "login --remote --region us-east-1"
$startInfo.UseShellExecute = $false
$startInfo.RedirectStandardInput = $true
$startInfo.RedirectStandardOutput = $true
$startInfo.RedirectStandardError = $true

$loginProcess = New-Object System.Diagnostics.Process
$loginProcess.StartInfo = $startInfo

try {
    if (-not $loginProcess.Start()) {
        throw "Could not start AWS CLI sign-in."
    }

    $authUrl = $null
    while ($null -ne ($line = $loginProcess.StandardOutput.ReadLine())) {
        $cleanLine = [regex]::Replace($line, "\x1B\[[0-?]*[ -/]*[@-~]", "")
        Write-Host $cleanLine
        $urlMatch = [regex]::Match($cleanLine, "https://us-east-1\.signin\.aws\.amazon\.com/\S+")
        if ($urlMatch.Success) {
            $authUrl = $urlMatch.Value
            break
        }
    }

    if (-not $authUrl) {
        $loginProcess.WaitForExit()
        $errorText = $loginProcess.StandardError.ReadToEnd()
        throw "AWS CLI did not provide a sign-in link. $errorText"
    }

    Start-Process -FilePath $chromePath -ArgumentList $authUrl
    Write-Host ""
    Write-Host "Finish signing in in Chrome. Enter the authorization code shown there below."
    $authorizationCode = Read-Host "Authorization code"
    if ([string]::IsNullOrWhiteSpace($authorizationCode)) {
        throw "No authorization code was entered."
    }

    $loginProcess.StandardInput.WriteLine($authorizationCode.Trim())
    $loginProcess.StandardInput.Close()
    $loginProcess.WaitForExit()
    $remainingOutput = $loginProcess.StandardOutput.ReadToEnd()
    if ($remainingOutput) { Write-Host $remainingOutput.TrimEnd() }
    $errorText = $loginProcess.StandardError.ReadToEnd()
    if ($errorText) { Write-Host $errorText.TrimEnd() }
    if ($loginProcess.ExitCode -ne 0) {
        throw "AWS CLI sign-in did not complete. Run this script again to retry."
    }

    & $awsCommand.Source sts get-caller-identity --output json *> $null
    if ($LASTEXITCODE -ne 0) {
        throw "Sign-in finished, but AWS CLI credentials could not be verified."
    }
    Write-Host "AWS CLI sign-in succeeded and credentials were verified. No AWS resources were created."
}
finally {
    if ($loginProcess -and -not $loginProcess.HasExited) {
        $loginProcess.Kill()
    }
    if ($loginProcess) { $loginProcess.Dispose() }
}
