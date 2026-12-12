$ErrorActionPreference = "Stop"

$projectRoot = Split-Path $PSScriptRoot -Parent
$backendPath = Join-Path $projectRoot "backend"
$frontendPath = Join-Path $projectRoot "frontend"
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

$identityResult = aws sts get-caller-identity --region $region --query Account --output text 2>&1
$identityExitCode = $LASTEXITCODE
if ($identityExitCode -ne 0) {
    $identityError = ($identityResult | Out-String).Trim()
    if ($identityError -match "Could not connect to the endpoint URL|Could not resolve|Name or service not known|timed out") {
        throw "Could not connect to AWS STS in $region. Check your internet, DNS, VPN, or proxy connection, then rerun this script. This does not by itself mean your AWS sign-in expired. Details: $identityError"
    }
    if ($identityError -match "ExpiredToken|InvalidClientTokenId|SSO session has expired|Token has expired") {
        throw "AWS credentials are expired or invalid. Run .\scripts\aws-login-chrome.ps1, then retry. Details: $identityError"
    }
    throw "AWS could not verify this CLI session. Details: $identityError"
}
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
if (Test-Path -LiteralPath $frontendTarget) {
    Remove-Item -LiteralPath $frontendTarget -Recurse -Force
}

Push-Location $projectRoot
try {
    $env:SAM_CLI_TELEMETRY = "0"
    sam validate --lint --template-file template.yaml
    if ($LASTEXITCODE -ne 0) { throw "SAM template validation failed." }

    sam build --use-container --template-file template.yaml
    if ($LASTEXITCODE -ne 0) { throw "Lambda package build failed." }

    & (Join-Path $PSScriptRoot "ensure-dynamodb-owner-index.ps1") -Region $region -TableName $tableName -IndexName "OwnerIdIndex"
    if ($LASTEXITCODE -ne 0) { throw "DynamoDB owner-index setup failed." }

    $parameterOverrides = @(
        "CognitoDomainPrefix=$domainPrefix",
        "CognitoUserPoolId=$poolId",
        "DynamoDBTableName=$tableName",
        "LambdaExecutionRoleArn=$roleArn",
        "CognitoCallbackUrl=$localCallback"
    )
    sam deploy --template-file .aws-sam\build\template.yaml --stack-name $stackName --region $region --resolve-s3 --no-confirm-changeset --capabilities CAPABILITY_IAM --parameter-overrides $parameterOverrides
    if ($LASTEXITCODE -ne 0) { throw "Initial CloudStock AWS deployment failed." }

    $siteUrl = aws cloudformation describe-stacks --region $region --stack-name $stackName --query "Stacks[0].Outputs[?OutputKey=='SiteUrl'].OutputValue | [0]" --output text
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($siteUrl)) { throw "Could not read the deployed CloudFront website URL." }
    $parameterOverrides[4] = "CognitoCallbackUrl=$siteUrl"
    sam deploy --template-file .aws-sam\build\template.yaml --stack-name $stackName --region $region --resolve-s3 --no-confirm-changeset --capabilities CAPABILITY_IAM --parameter-overrides $parameterOverrides
    if ($LASTEXITCODE -ne 0) { throw "CloudStock callback URL update failed." }

    $bucketName = aws cloudformation describe-stacks --region $region --stack-name $stackName --query "Stacks[0].Outputs[?OutputKey=='FrontendBucketName'].OutputValue | [0]" --output text
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($bucketName)) { throw "Could not read the frontend bucket output." }
    $distributionId = aws cloudformation describe-stacks --region $region --stack-name $stackName --query "Stacks[0].Outputs[?OutputKey=='CloudFrontDistributionId'].OutputValue | [0]" --output text
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($distributionId)) { throw "Could not read the CloudFront distribution output." }
    aws s3 sync $frontendPath "s3://$bucketName" --region $region --cache-control "no-cache, no-store, must-revalidate"
    if ($LASTEXITCODE -ne 0) { throw "Could not upload the website to its private S3 bucket." }
    $invalidationId = aws cloudfront create-invalidation --distribution-id $distributionId --paths "/*" --query "Invalidation.Id" --output text
    if ($LASTEXITCODE -ne 0) { throw "Could not refresh the CloudFront website cache." }

    Write-Host "CloudStock is deployed at: $siteUrl"
    $authConfig = $null
    for ($attempt = 1; $attempt -le 12; $attempt++) {
        try {
            $authConfig = Invoke-RestMethod -Uri "$($siteUrl -replace '/app$', '')/auth/config" -TimeoutSec 30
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
    $gzipHeaders = curl.exe -sS -D - -o NUL -H "Accept-Encoding: gzip" $siteUrl
    if ($LASTEXITCODE -ne 0 -or ($gzipHeaders -join "`n") -notmatch "(?im)^content-encoding:\s*gzip\s*$") {
        throw "The public website did not return a gzip-compressed response."
    }
    $inventoryDenied = $false
    try {
        Invoke-WebRequest -Uri "$($siteUrl -replace '/app$', '')/inventory" -TimeoutSec 30 | Out-Null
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
    Write-Host "Website files are hosted privately in S3 and served through CloudFront."
    Write-Host "CloudFront cache invalidation created: $invalidationId"
}
finally {
    Pop-Location
}
