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

## Local data

The backend creates backend/inventory.json with sample products on its first run. Changes are saved there and remain after a backend restart. Git ignores this file so local data is not included in commits. This file storage is for local development and is not durable storage for AWS Lambda.

## Planned AWS work

DynamoDB storage, AWS Lambda and API Gateway deployment, sign-in, order management, notifications, monitoring, and automated deployment are planned and are not part of the current local MVP. No AWS resources are created by running this project locally. Before deploying, set a budget alert, use least-privilege permissions, and keep credentials out of Git.

## Technology

- Python, FastAPI, and Uvicorn
- HTML, CSS, and JavaScript
- AWS services are planned for a later stage

## Author

Veekshith Poojary
