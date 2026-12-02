# CloudStock

CloudStock is a local inventory management MVP built with FastAPI and a simple web page.

## Features

- View, add, edit, and delete products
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

## API endpoints

- GET /inventory - list products
- POST /inventory - add a product
- PUT /inventory/{product_id} - update a product
- DELETE /inventory/{product_id} - delete a product

Products have a name, price, and quantity. The API assigns each product an ID.

## Storage

When run locally, the backend uses backend/inventory.json and creates it with sample products on its first run. Changes remain after a backend restart. Git ignores this file so local data is not included in commits.

When running in AWS Lambda, the backend uses the DynamoDB table named CloudStockInventory by default. Set the DYNAMODB_TABLE_NAME environment variable to use a different table. Local JSON data is not copied into DynamoDB automatically. The Lambda execution role needs access to the table.

## Planned AWS work

DynamoDB storage support is in the backend, while deployment of the updated code to AWS Lambda and API Gateway, sign-in, order management, notifications, monitoring, and automated deployment remain planned. No AWS resources are created by running this project locally. Before deploying, set a budget alert, use least-privilege permissions, and keep credentials out of Git.

## Technology

- Python, FastAPI, and Uvicorn
- HTML, CSS, and JavaScript
- AWS services are planned for a later stage

## Author

Veekshith Poojary
