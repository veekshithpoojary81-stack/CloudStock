from pydantic import BaseModel, Field
from typing import Literal


class OrderRequest(BaseModel):
    product_id: int = Field(gt=0)
    quantity: int = Field(gt=0)
    customer_name: str = Field(default="Walk-in customer", min_length=1, max_length=120)


class PaymentStatusUpdate(BaseModel):
    payment_status: Literal["paid", "unpaid"]
