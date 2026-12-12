from fastapi import FastAPI, HTTPException, Request, Depends, Query
from fastapi.middleware.gzip import GZipMiddleware
from models.product import Product, BulkProductsRequest
from models.order import OrderRequest, PaymentStatusUpdate
from services.inventory_service import (
    list_products,
    add_products as add_products_service,
    add_product as add_product_service,
    update_product as update_product_service,
    delete_product as delete_product_service
)
from services.order_service import create_order as create_order_service, list_orders, update_payment_status
from services.errors import (
    ProductNotFoundError,
    InsufficientStockError,
    ProductVersionConflictError,
    StockChangedError,
)
from services.pagination import InvalidPageToken
from mangum import Mangum
from pathlib import Path
import os
from fastapi.responses import FileResponse
from functools import lru_cache
import jwt
from jwt import PyJWKClient

# Create the CloudStock application
app = FastAPI(
    title="CloudStock API",
    description="Serverless Inventory and Order Management System",
    version="1.0.0"
)
app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=6)

def authenticated_account_id(request: Request) -> str:
    """Return the API Gateway-verified Cognito subject for this request."""
    event = request.scope.get("aws.event", {})
    claims = (
        event.get("requestContext", {})
        .get("authorizer", {})
        .get("jwt", {})
        .get("claims", {})
    )
    account_id = claims.get("sub")
    if account_id:
        return str(account_id)

    # Local Kubernetes verifies Cognito access tokens itself. Keep the
    # API Gateway claims path above for the deployed Lambda authorizer.
    if os.getenv("CLOUDSTOCK_REQUIRE_AUTH", "false").lower() == "true":
        region = os.getenv("CLOUDSTOCK_COGNITO_REGION", "")
        pool_id = os.getenv("CLOUDSTOCK_COGNITO_USER_POOL_ID", "")
        client_id = os.getenv("CLOUDSTOCK_COGNITO_CLIENT_ID", "")
        if not all((region, pool_id, client_id)):
            raise HTTPException(status_code=503, detail="Sign-in is not configured.")
        authorization = request.headers.get("Authorization", "")
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(status_code=401, detail="A signed-in account is required.")
        issuer = f"https://cognito-idp.{region}.amazonaws.com/{pool_id}"
        try:
            claims = _cognito_jwks(issuer).get_signing_key_from_jwt(token).key
            payload = jwt.decode(
                token,
                claims,
                algorithms=["RS256"],
                issuer=issuer,
                options={"verify_aud": False},
            )
            if payload.get("token_use") != "access" or payload.get("client_id") != client_id:
                raise jwt.InvalidTokenError("Wrong token type or app client")
            if not payload.get("sub"):
                raise jwt.InvalidTokenError("Missing account identifier")
            return str(payload["sub"])
        except Exception as error:
            # Do not expose token contents or verifier details to callers.
            raise HTTPException(status_code=401, detail="The sign-in token is invalid or expired.") from error

    # Local development has no API Gateway JWT event. Production Lambda must
    # never fall back to a shared account when authorizer claims are missing.
    if os.getenv("AWS_LAMBDA_FUNCTION_NAME"):
        raise HTTPException(status_code=401, detail="A signed-in account is required.")
    return "local"


@lru_cache(maxsize=4)
def _cognito_jwks(issuer: str):
    return PyJWKClient(f"{issuer}/.well-known/jwks.json")


@app.get("/auth/config", include_in_schema=False)
def auth_config():
    client_id = os.getenv("CLOUDSTOCK_COGNITO_CLIENT_ID", "")
    domain = os.getenv("CLOUDSTOCK_COGNITO_DOMAIN", "")
    return {"enabled": bool(client_id and domain), "clientId": client_id, "domain": domain}


@app.get("/app", include_in_schema=False)
def frontend():
    if os.getenv("AWS_LAMBDA_FUNCTION_NAME"):
        raise HTTPException(status_code=404, detail="The website is hosted separately from the API.")
    app_dir = Path(__file__).resolve().parent
    packaged_page = app_dir / "frontend" / "index.html"
    source_tree_page = app_dir.parent / "frontend" / "index.html"
    page = packaged_page if packaged_page.is_file() else source_tree_page
    return FileResponse(page)

# First API endpoint
@app.get("/")
def home():
    return {
        "message": "Welcome to CloudStock API!",
        "status": "Running successfully"
    }


@app.get("/health", include_in_schema=False)
def health():
    return {"status": "ok"}



# Get all inventory products
@app.get("/inventory")
def get_inventory(
    limit: int = Query(default=100, ge=1, le=200),
    next_token: str | None = Query(default=None, max_length=2048),
    account_id: str = Depends(authenticated_account_id),
):
    try:
        return list_products(account_id, limit, next_token)
    except InvalidPageToken as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.post("/inventory")
def add_product(product: Product, account_id: str = Depends(authenticated_account_id)):

    new_product = add_product_service(product, account_id)

    return {
        "message": "Product added successfully",
        "product": new_product
    }


@app.post("/inventory/bulk", status_code=201)
async def add_products_bulk(
    payload: BulkProductsRequest,
    request: Request,
    account_id: str = Depends(authenticated_account_id),
):
    if len(await request.body()) > 2 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Import requests must be 2 MB or smaller.")
    products = add_products_service(payload.products, account_id)
    return {"message": f"Imported {len(products)} products successfully.", "products": products}



@app.put("/inventory/{product_id}")
def update_product(
    product_id: int,
    updated_product: Product,
    account_id: str = Depends(authenticated_account_id),
):

    updated_data = updated_product.model_dump(exclude={"id", "version"})

    try:
        product = update_product_service(
            product_id, updated_data, account_id, expected_version=updated_product.version
        )
    except ProductVersionConflictError as error:
        raise HTTPException(
            status_code=409,
            detail="This product changed after you opened it. Refresh inventory and try again.",
        ) from error

    if product is None:
        raise HTTPException(
            status_code=404,
            detail="Product not found"
        )

    return {
        "message": "Product updated successfully",
        "product": product
    }






@app.delete("/inventory/{product_id}")
def delete_product(
    product_id: int,
    account_id: str = Depends(authenticated_account_id),
):
    deleted_product = delete_product_service(product_id, account_id)

    if deleted_product is None:
        raise HTTPException(
            status_code=404,
            detail="Product not found"
        )

    return {
        "message": "Product deleted successfully",
        "product": deleted_product
    }


@app.get("/orders")
def get_orders(
    limit: int = Query(default=100, ge=1, le=200),
    next_token: str | None = Query(default=None, max_length=2048),
    account_id: str = Depends(authenticated_account_id),
):
    try:
        return list_orders(account_id, limit, next_token)
    except InvalidPageToken as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.post("/orders", status_code=201)
def create_order(order: OrderRequest, account_id: str = Depends(authenticated_account_id)):
    try:
        created_order = create_order_service(order, account_id)
    except ProductNotFoundError as error:
        raise HTTPException(status_code=404, detail="Product not found.") from error
    except InsufficientStockError as error:
        raise HTTPException(status_code=409, detail="There is not enough stock for that order.") from error
    except StockChangedError as error:
        raise HTTPException(status_code=409, detail="Stock changed or is insufficient. Refresh inventory and try again.") from error
    return {"message": "Order recorded and stock updated.", "order": created_order}


@app.patch("/orders/{order_id}/payment")
def update_order_payment(order_id: int, update: PaymentStatusUpdate, account_id: str = Depends(authenticated_account_id)):
    order = update_payment_status(order_id, update.payment_status, account_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found.")
    return {"message": "Payment status updated.", "order": order}

handler = Mangum(app)
