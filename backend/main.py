from fastapi import FastAPI, HTTPException
from models.product import Product
from services.inventory_service import (
    get_all_products,
    add_product as add_product_service,
    update_product as update_product_service,
    delete_product as delete_product_service
)
from mangum import Mangum
from pathlib import Path
from fastapi.responses import FileResponse

# Create the CloudStock application
app = FastAPI(
    title="CloudStock API",
    description="Serverless Inventory and Order Management System",
    version="1.0.0"
)

@app.get("/app", include_in_schema=False)
def frontend():
    page = Path(__file__).resolve().parent.parent / "frontend" / "index.html"
    return FileResponse(page)

# First API endpoint
@app.get("/")
def home():
    return {
        "message": "Welcome to CloudStock API!",
        "status": "Running successfully"
    }



# Get all inventory products
@app.get("/inventory")
def get_inventory():
    return get_all_products()


@app.post("/inventory")
def add_product(product: Product):

    new_product = add_product_service(product)

    return {
        "message": "Product added successfully",
        "product": new_product
    }



@app.put("/inventory/{product_id}")
def update_product(product_id: int, updated_product: Product):

    updated_data = updated_product.model_dump(exclude={"id"})

    product = update_product_service(product_id, updated_data)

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
def delete_product(product_id: int):
    deleted_product = delete_product_service(product_id)

    if deleted_product is None:
        raise HTTPException(
            status_code=404,
            detail="Product not found"
        )

    return {
        "message": "Product deleted successfully",
        "product": deleted_product
    }

handler = Mangum(app)