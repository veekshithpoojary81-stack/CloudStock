# CloudStock

CloudStock is an inventory and order management app with a FastAPI backend and an HTML, CSS, and JavaScript frontend. Run it locally, in a local Kubernetes cluster, or deploy it on AWS.

## Screenshots

### CloudStock welcome screen

![CloudStock welcome screen](docs/screenshots/welcome.jpg)

### Cognito sign-in

![CloudStock sign-in page hosted by Amazon Cognito](docs/screenshots/cognito-sign-in.jpg)

## Architecture

### Live AWS deployment

API Gateway serves the app and routes API requests to FastAPI on Lambda. Cognito handles sign-in, and DynamoDB stores inventory and orders.

```mermaid
flowchart TD
    Browser["Web browser"] -->|"App and API requests"| Gateway["API Gateway HTTP API"]
    Browser <-->|"Sign-in and tokens"| Cognito["Amazon Cognito"]
    Gateway -->|"Invoke FastAPI"| Lambda["AWS Lambda"]
    Lambda <-->|"Read and write records"| DynamoDB["Amazon DynamoDB"]
```

### S3 and CloudFront deployment

The AWS deployment template adds CloudFront as the public entry point. It serves frontend files from a private S3 bucket and forwards API requests to API Gateway. This hosting setup is pending AWS account verification.

```mermaid
flowchart TD
    Browser["Web browser"] --> CDN["Amazon CloudFront"]
    Browser <-->|"Sign-in and tokens"| Cognito["Amazon Cognito"]
    CDN -->|"Frontend files"| S3["Private Amazon S3 bucket"]
    CDN -->|"API requests"| Gateway["API Gateway HTTP API"]
    Gateway --> Lambda["FastAPI on AWS Lambda"]
    Lambda <--> DynamoDB["Amazon DynamoDB"]
```

### Local Kubernetes

```mermaid
flowchart TD
    Browser["Web browser"] -->|"kubectl port-forward"| Service["Kubernetes Service"]
    Service --> Pod["FastAPI pod in kind"]
    Pod <-->|"Inventory and order records"| Volume["Persistent volume"]
    Browser <-->|"Sign-in and tokens"| Cognito["Amazon Cognito"]
```

## Features

- View, add, edit, and delete products
- Import up to 100 products from a CSV file up to 2 MB. A ready-to-import [100-product sample CSV](docs/cloudstock-inventory-template.csv) is included in `docs/`.
- View and open order details for daily and monthly sales and best-selling products on the dashboard
- Mark orders as paid or unpaid and track collected totals separately from sales totals
- Print a bill for any order from order history
- Download inventory and order history as CSV files
- Keep inventory in a local JSON file between restarts
- Use the web page at /app or API docs at /docs

## Run locally

From PowerShell at D:\cloudStock:

    .\.venv\Scripts\Activate.ps1
    python -m pip install -r backend\requirements.txt
    cd backend
    python -m uvicorn main:app --reload

Open http://127.0.0.1:8000/app for the inventory page.
Open http://127.0.0.1:8000/docs for API documentation.
Press Ctrl+C in PowerShell to stop the server.

## Run with Docker

From PowerShell at `D:\cloudStock`, with Docker Desktop running:

    docker build -t cloudstock:local .
    docker volume create cloudstock-data
    docker run --name cloudstock --rm -p 127.0.0.1:8000:8000 -v cloudstock-data:/data cloudstock:local

Open http://127.0.0.1:8000/app. The named Docker volume keeps local inventory when the container is restarted. This local container has sign-in disabled and is bound only to your computer; do not expose it to the internet. Stop it with Ctrl+C.

## Run with local Kubernetes

With Docker Desktop and `kind` installed, create a local cluster once with `kind create cluster --name cloudstock`. From `D:\cloudStock`, build and load the image, then start the app:

    docker build -t cloudstock:local .
    kind load docker-image cloudstock:local --name cloudstock
    kubectl apply -f k8s/local.yaml
    kubectl rollout status deployment/cloudstock -n cloudstock-dev
    kubectl port-forward -n cloudstock-dev service/cloudstock 8002:80

To build and update the local cluster with one command instead, run `.\scripts\deploy-local.ps1` from `D:\cloudStock`. It creates the kind cluster if needed, builds and loads the image, applies the manifests, and waits for the app to be ready.

Open http://127.0.0.1:8002/app or http://127.0.0.1:8002/docs. The Kubernetes service is private to the cluster; port forwarding exposes it only on your computer. Inventory and order history are kept in a 1 GiB local persistent volume. Kubernetes checks the `/health` endpoint and restarts the app if it stops responding. This local setup uses Cognito sign-in and is for development only. Stop port forwarding with Ctrl+C; remove the local cluster with `kind delete cluster --name cloudstock` when you no longer need it.

## API endpoints

- GET /inventory - list products; accepts `limit` (1-200, default 100) and an optional `next_token`
- POST /inventory - add a product
- PUT /inventory/{product_id} - update a product
- DELETE /inventory/{product_id} - delete a product
- GET /orders - list orders for the signed-in account; accepts `limit` (1-200, default 100) and an optional `next_token`
- POST /orders - record a sale and reduce available stock
- PATCH /orders/{order_id}/payment - mark an order paid or unpaid

Products have a name, price, and quantity. The API assigns each product an ID. New orders start as unpaid. Orders created before payment tracking show **Not recorded** until you set a status; this avoids assuming old sales were paid or unpaid. Sales totals include all orders, while collected totals include only orders marked paid. The dashboard flags products with 5 or fewer units and marks zero quantity as out of stock. The Monitoring page refreshes API health, response time, inventory count, and order count every 30 seconds while open.

The two list endpoints return `{ "items": [...], "next_token": "..." }`. Send the returned token on the next request to continue. A missing or `null` token means there are no more pages. Production IDs come from an atomic DynamoDB counter, so concurrent requests do not assign the same integer ID.

## Storage

When run locally, the backend uses backend/inventory.json and creates it with sample products on its first run. Set `CLOUDSTOCK_DATA_FILE` to change the JSON file path; the Docker image uses this setting to store data in its mounted `/data` volume. Git ignores the local inventory file so it is not included in commits.

When running in AWS Lambda, the backend uses the DynamoDB table named CloudStockInventory by default. Set the DYNAMODB_TABLE_NAME environment variable to use a different table. Local JSON data is not copied into DynamoDB automatically. The Lambda execution role needs access to the table.

## Public AWS deployment

Current live app: [CloudStock](https://z0h6xwyc35.execute-api.us-east-1.amazonaws.com/app). After the S3 and CloudFront hosting update is deployed, use the website URL printed by `scripts/deploy-aws-public.ps1` (the `SiteUrl` CloudFormation output).

To sign in to the AWS CLI using Chrome, open PowerShell at `D:\cloudStock` and run `.\scripts\aws-login-chrome.ps1`. Complete sign-in in Chrome, then enter the displayed authorization code in that same terminal. This signs in the CLI and verifies the session; it does not create AWS resources.

With Docker Desktop running, deploy the public app by running `.\scripts\deploy-aws-public.ps1` from `D:\cloudStock`. It builds the FastAPI Lambda API, publishes the static website to a private S3 bucket behind CloudFront, and reuses the existing Cognito user pool and DynamoDB table. The API remains on API Gateway behind CloudFront. New accounts can self-register with a verified email. Inventory and order routes require a Cognito access token and have request-rate limits.

AWS currently rejects CloudFront distribution creation for this account until the account is verified. If deployment reports **“Your account must be verified before you can add new CloudFront resources”**, contact AWS Support to verify the account, then rerun the deployment script. The existing website remains available while that account-level restriction is unresolved.

After deployment, the script prints the public site URL. To view backend inventory records, open the AWS Console in `us-east-1`, choose **DynamoDB**, open **Tables**, select `CloudStockInventory`, then choose **Explore table items**. Each item includes an `owner_id` for the signed-in account. The table is private to AWS credentials and the Lambda role; do not share AWS account access or export customer records publicly.

The database uses pay-per-request billing. Lambda, API Gateway, S3 storage/requests, and CloudFront traffic can also incur charges; check AWS Billing and Budgets after launch. The public URL uses CloudFront's HTTPS domain; a custom domain is not configured.

## Technology

- **Backend:** Python, FastAPI, Uvicorn, and Mangum
- **Frontend:** HTML, CSS, and JavaScript
- **Containers:** Docker and Docker Desktop
- **Local orchestration:** Kubernetes with kind
- **AWS:** Lambda, API Gateway HTTP API, Cognito, DynamoDB, private S3, CloudFront, and CloudFormation through AWS SAM CLI
- **Command-line and source control:** AWS CLI, Git, and GitHub
- **API documentation:** Swagger UI, available at `/docs`

## Author

Veekshith Poojary
