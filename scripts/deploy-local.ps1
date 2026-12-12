$ErrorActionPreference = "Stop"

foreach ($tool in @("docker", "kind", "kubectl")) {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        throw "Required command '$tool' was not found. Install it, then run this script again."
    }
}

docker info *> $null
if ($LASTEXITCODE -ne 0) {
    throw "Docker is not available. Start Docker Desktop, then run this script again."
}

$clusters = kind get clusters
if ($LASTEXITCODE -ne 0) { throw "Could not check local kind clusters." }
if ($clusters -notcontains "cloudstock") {
    kind create cluster --name cloudstock --wait 5m
    if ($LASTEXITCODE -ne 0) { throw "Could not create the local CloudStock cluster." }
}

kubectl config use-context kind-cloudstock
if ($LASTEXITCODE -ne 0) { throw "Could not select the local CloudStock cluster." }

$projectRoot = Split-Path $PSScriptRoot -Parent
Push-Location $projectRoot
try {
    docker build -t cloudstock:local .
    if ($LASTEXITCODE -ne 0) { throw "Docker image build failed." }

    kind load docker-image cloudstock:local --name cloudstock
    if ($LASTEXITCODE -ne 0) { throw "Could not load the image into kind." }

    $existingNamespace = kubectl get namespace cloudstock-dev --ignore-not-found -o name
    if ($LASTEXITCODE -ne 0) { throw "Could not check the CloudStock namespace." }
    $hadDeployment = $false
    if ($existingNamespace) {
        $existingDeployment = kubectl get deployment cloudstock -n cloudstock-dev --ignore-not-found -o name
        if ($LASTEXITCODE -ne 0) { throw "Could not check the existing CloudStock deployment." }
        $hadDeployment = -not [string]::IsNullOrWhiteSpace(($existingDeployment -join ""))
    }

    kubectl apply -f (Join-Path $projectRoot "k8s\local.yaml")
    if ($LASTEXITCODE -ne 0) { throw "Could not apply the Kubernetes configuration." }

    if ($hadDeployment) {
        kubectl rollout restart deployment/cloudstock -n cloudstock-dev
        if ($LASTEXITCODE -ne 0) { throw "Could not restart the CloudStock deployment." }
    }

    kubectl rollout status deployment/cloudstock -n cloudstock-dev --timeout=120s
    if ($LASTEXITCODE -ne 0) { throw "CloudStock did not become ready." }

    kubectl get pods,svc,pvc -n cloudstock-dev
    Write-Host ""
    Write-Host "To open CloudStock, run: kubectl port-forward -n cloudstock-dev service/cloudstock 8002:80"
}
finally {
    Pop-Location
}
