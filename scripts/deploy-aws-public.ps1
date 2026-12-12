$ErrorActionPreference = "Stop"

$projectRoot = Split-Path $PSScriptRoot -Parent
$backendPath = Join-Path $projectRoot "backend"
$stagePath = Join-Path $projectRoot ".aws-sam\lambda-source"
$region = "us-east-1"
$stackName = "cloudstock-public"
$poolId = "us-east-1_Hbn7k7I7v"
$domainPrefix = "cloudstock-k8s-68799ca5"
$tableName = "CloudStockInventory"
$roleArn = "arn:aws:iam::495209412463:role/CloudStockLambdaExecutionRole"
$localCallback = "http://127.0.0.1:8002/app"

foreach ($tool in @("sam", "aws", "docker")) {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        throw "Required command '$tool' was not found."
    }
}

aws sts get-caller-identity --query Account --output text | Out-Null
if ($LASTEXITCODE -ne 0) { throw "AWS sign-in is not available. Run .\scripts\aws-login-chrome.ps1 first." }
docker info *> $null
if ($LASTEXITCODE -ne 0) { throw "Docker Desktop is not ready. Start it, then run this script again." }

$null = New-Item -ItemType Directory -Path $stagePath -Force
Copy-Item -LiteralPath (Join-Path $backendPath "main.py") -Destination $stagePath -Force
Copy-Item -LiteralPath (Join-Path $backendPath "requirements.txt") -Destination $stagePath -Force
foreach ($folderName in @("models", "services")) {
    $sourceFolder = Join-Path $backendPath $folderName
    $targetFolder = Join-Path $stagePath $folderName
    $null = New-Item -ItemType Directory -Path $targetFolder -Force
    Get-ChildItem -LiteralPath $sourceFolder -Recurse -File |
        Where-Object { $_.FullName -notmatch "\\(__pycache__|venv)\\" } |
        ForEach-Object {
            $relativePath = $_.FullName.Substring($sourceFolder.Length).TrimStart('\')
            $targetFile = Join-Path $targetFolder $relativePath
            $null = New-Item -ItemType Directory -Path (Split-Path $targetFile -Parent) -Force
            Copy-Item -LiteralPath $_.FullName -Destination $targetFile -Force
        }
}
$frontendTarget = Join-Path $stagePath "frontend"
$null = New-Item -ItemType Directory -Path $frontendTarget -Force
Copy-Item -LiteralPath (Join-Path $projectRoot "frontend\index.html") -Destination $frontendTarget -Force

Push-Location $projectRoot
try {
    $env:SAM_CLI_TELEMETRY = "0"
    sam validate --lint --template-file template.yaml
    if ($LASTEXITCODE -ne 0) { throw "SAM template validation failed." }

    sam build --use-container --template-file template.yaml
    if ($LASTEXITCODE -ne 0) { throw "Lambda package build failed." }

    $parameterOverrides = @(
        "CognitoDomainPrefix=$domainPrefix",
        "CognitoUserPoolId=$poolId",
        "DynamoDBTableName=$tableName",
        "LambdaExecutionRoleArn=$roleArn",
        "CognitoCallbackUrl=$localCallback"
    )
    sam deploy --template-file .aws-sam\build\template.yaml --stack-name $stackName --region $region --resolve-s3 --no-confirm-changeset --parameter-overrides $parameterOverrides
    if ($LASTEXITCODE -ne 0) { throw "Initial CloudStock AWS deployment failed." }

    $apiUrl = aws cloudformation describe-stacks --region $region --stack-name $stackName --query "Stacks[0].Outputs[?OutputKey=='ApiUrl'].OutputValue | [0]" --output text
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($apiUrl)) { throw "Could not read the deployed API URL." }
    $siteUrl = "$apiUrl/app"
    $parameterOverrides[4] = "CognitoCallbackUrl=$siteUrl"
    sam deploy --template-file .aws-sam\build\template.yaml --stack-name $stackName --region $region --resolve-s3 --no-confirm-changeset --parameter-overrides $parameterOverrides
    if ($LASTEXITCODE -ne 0) { throw "CloudStock callback URL update failed." }

    Write-Host "CloudStock is deployed at: $siteUrl"
    $authConfig = $null
    for ($attempt = 1; $attempt -le 12; $attempt++) {
        try {
            $authConfig = Invoke-RestMethod -Uri "$apiUrl/auth/config" -TimeoutSec 30
            if (-not $authConfig.enabled) { throw "Cognito configuration is not ready yet." }
            break
        }
        catch {
            if ($attempt -eq 12) {
                throw "The stack deployed, but this computer could not reach the public API after retries: $($_.Exception.Message)"
            }
            Start-Sleep -Seconds 5
        }
    }
    $page = Invoke-WebRequest -Uri $siteUrl -TimeoutSec 30
    if ([int]$page.StatusCode -ne 200) { throw "The public CloudStock page did not return HTTP 200." }
    $inventoryDenied = $false
    try {
        Invoke-WebRequest -Uri "$apiUrl/inventory" -TimeoutSec 30 | Out-Null
    }
    catch {
        $statusCode = [int]$_.Exception.Response.StatusCode
        if ($statusCode -eq 401 -or $statusCode -eq 403) {
            $inventoryDenied = $true
        }
        else {
            throw
        }
    }
    if (-not $inventoryDenied) { throw "The inventory API did not reject an unsigned request." }

    Write-Host "CloudStock is public at: $siteUrl"
    Write-Host "Backend data table: $tableName (us-east-1)"
    Write-Host "The /inventory and /orders APIs require a valid Cognito sign-in token."
}
finally {
    Pop-Location
}
