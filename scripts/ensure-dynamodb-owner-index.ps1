param(
    [string]$Region = "us-east-1",
    [string]$TableName = "CloudStockInventory",
    [string]$IndexName = "OwnerIdIndex"
)

$ErrorActionPreference = "Stop"

function Get-TableDescription {
    $raw = aws dynamodb describe-table --region $Region --table-name $TableName --output json
    if ($LASTEXITCODE -ne 0) { throw "Could not describe DynamoDB table '$TableName'." }
    return ($raw | ConvertFrom-Json).Table
}

$table = Get-TableDescription
$index = $table.GlobalSecondaryIndexes | Where-Object { $_.IndexName -eq $IndexName }
if (-not $index) {
    if ($table.TableStatus -ne "ACTIVE") {
        throw "DynamoDB table '$TableName' is $($table.TableStatus); wait until it is ACTIVE before creating the owner index."
    }

    Write-Host "Creating DynamoDB index '$IndexName' on '$TableName'..."
    aws dynamodb update-table `
        --region $Region `
        --table-name $TableName `
        --attribute-definitions AttributeName=id,AttributeType=N AttributeName=owner_id,AttributeType=S `
        --global-secondary-index-updates "Create={IndexName=$IndexName,KeySchema=[{AttributeName=owner_id,KeyType=HASH},{AttributeName=id,KeyType=RANGE}],Projection={ProjectionType=ALL}}" `
        --output json | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not create DynamoDB index '$IndexName'." }
}
else {
    $hashKey = $index.KeySchema | Where-Object { $_.KeyType -eq "HASH" }
    $rangeKey = $index.KeySchema | Where-Object { $_.KeyType -eq "RANGE" }
    if ($hashKey.AttributeName -ne "owner_id" -or $rangeKey.AttributeName -ne "id") {
        throw "Existing index '$IndexName' has an unexpected key schema; expected owner_id (partition) and id (sort)."
    }
}

for ($attempt = 1; $attempt -le 360; $attempt++) {
    $table = Get-TableDescription
    $index = $table.GlobalSecondaryIndexes | Where-Object { $_.IndexName -eq $IndexName }
    if ($index -and $index.IndexStatus -eq "ACTIVE") {
        Write-Host "DynamoDB index '$IndexName' is ACTIVE."
        return
    }
    if ($attempt -eq 360) { throw "Timed out waiting for DynamoDB index '$IndexName' to become ACTIVE." }
    Write-Host "Waiting for '$IndexName' to become ACTIVE (status: $($index.IndexStatus))..."
    Start-Sleep -Seconds 10
}
