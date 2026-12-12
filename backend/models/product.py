
from pydantic import BaseModel, Field

class Product(BaseModel):
    id: int | None = None
    name: str
    price: float
    quantity: int
    version: int = Field(default=0, ge=0)


class BulkProductsRequest(BaseModel):
    products: list[Product] = Field(min_length=1, max_length=100)
