import json
import os
from datetime import datetime, timezone
from pathlib import Path

from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError

from models.order import OrderRequest
from services import inventory_service
from services.errors import ProductNotFoundError, InsufficientStockError, StockChangedError
from services.pagination import decode_page_token, encode_page_token


DEFAULT_ORDERS_FILE = Path(__file__).resolve().parent.parent / "orders.json"
ORDERS_FILE = Path(os.getenv("CLOUDSTOCK_ORDERS_FILE", str(DEFAULT_ORDERS_FILE)))


def _load_orders():
    if not ORDERS_FILE.exists():
        return {"local": []}
    return json.loads(ORDERS_FILE.read_text(encoding="utf-8"))


def _save_orders(orders):
    ORDERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    ORDERS_FILE.write_text(json.dumps(orders, indent=2), encoding="utf-8")


def list_orders(owner_id, limit=100, next_token=None):
    if not owner_id:
        raise ValueError("An account ID is required to read orders.")
    if inventory_service.STORAGE_MODE == "dynamodb":
        table = inventory_service._get_dynamodb_table()
        args = {
            "FilterExpression": Attr("record_type").eq("order") & Attr("owner_id").eq(owner_id),
            "Limit": limit,
        }
        start_key = decode_page_token(next_token)
        if start_key:
            args["ExclusiveStartKey"] = start_key
        response = table.scan(**args)
        orders = [inventory_service._from_dynamodb_item(item) for item in response.get("Items", [])]
        for order in orders:
            order.setdefault("payment_status", "unrecorded")
        return {
            # DynamoDB Scan cursors advance in key order; keep each page in that order.
            "items": sorted(orders, key=lambda order: order["id"]),
            "next_token": encode_page_token(response.get("LastEvaluatedKey")),
        }
    data = _load_orders()
    if isinstance(data, list):
        data = {"local": data}
        _save_orders(data)
    orders = data.get(owner_id, [])
    for order in orders:
        order.setdefault("payment_status", "unrecorded")
    orders = sorted(orders, key=lambda order: order["id"], reverse=True)
    start_key = decode_page_token(next_token)
    if start_key:
        orders = [order for order in orders if order["id"] < start_key["id"]]
    page = orders[:limit]
    has_more = len(orders) > limit
    return {
        "items": page,
        "next_token": encode_page_token({"id": page[-1]["id"]}) if has_more and page else None,
    }


def create_order(request: OrderRequest, owner_id):
    if not owner_id:
        raise ValueError("An account ID is required to create an order.")
    products = inventory_service.get_all_products(owner_id)
    product = next((item for item in products if item["id"] == request.product_id), None)
    if product is None:
        raise ProductNotFoundError
    if product["quantity"] < request.quantity:
        raise InsufficientStockError

    order = {
        "product_id": product["id"],
        "product_name": product["name"],
        "quantity": request.quantity,
        "unit_price": product["price"],
        "total": round(float(product["price"]) * request.quantity, 2),
        "customer_name": request.customer_name.strip() or "Walk-in customer",
        "payment_status": "unpaid",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }

    if inventory_service.STORAGE_MODE == "dynamodb":
        table = inventory_service._get_dynamodb_table()
        try:
            table.update_item(
                Key={"id": product["id"]},
                UpdateExpression="SET #quantity = #quantity - :amount",
                ConditionExpression=(
                    Attr("owner_id").eq(owner_id)
                    & Attr("quantity").gte(request.quantity)
                    & (Attr("record_type").not_exists() | Attr("record_type").eq("product"))
                ),
                ExpressionAttributeNames={"#quantity": "quantity"},
                ExpressionAttributeValues={":amount": request.quantity},
            )
        except ClientError as error:
            if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise StockChangedError from error
            raise
        order["id"] = inventory_service._next_dynamodb_product_id(table)
        item = inventory_service._to_dynamodb_item({**order, "owner_id": owner_id, "record_type": "order"})
        try:
            table.put_item(Item=item, ConditionExpression=Attr("id").not_exists())
        except Exception:
            table.update_item(
                Key={"id": product["id"]},
                UpdateExpression="SET #quantity = #quantity + :amount",
                ConditionExpression=Attr("owner_id").eq(owner_id),
                ExpressionAttributeNames={"#quantity": "quantity"},
                ExpressionAttributeValues={":amount": request.quantity},
            )
            raise
        return order

    inventory_service.update_product(
        product["id"], {"quantity": product["quantity"] - request.quantity}, owner_id
    )
    data = _load_orders()
    if isinstance(data, list):
        data = {"local": data}
    orders = data.setdefault(owner_id, [])
    order["id"] = max((item["id"] for item in orders), default=0) + 1
    orders.append(order)
    try:
        data[owner_id] = orders
        _save_orders(data)
    except OSError:
        inventory_service.update_product(
            product["id"], {"quantity": product["quantity"]}, owner_id
        )
        raise
    return order


def update_payment_status(order_id, payment_status, owner_id):
    if not owner_id:
        raise ValueError("An account ID is required to update orders.")
    if inventory_service.STORAGE_MODE == "dynamodb":
        table = inventory_service._get_dynamodb_table()
        try:
            response = table.update_item(
                Key={"id": order_id},
                UpdateExpression="SET #payment_status = :payment_status",
                ConditionExpression=Attr("owner_id").eq(owner_id) & Attr("record_type").eq("order"),
                ExpressionAttributeNames={"#payment_status": "payment_status"},
                ExpressionAttributeValues={":payment_status": payment_status},
                ReturnValues="ALL_NEW",
            )
        except ClientError as error:
            if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return None
            raise
        return inventory_service._from_dynamodb_item(response.get("Attributes"))

    data = _load_orders()
    if isinstance(data, list):
        data = {"local": data}
    order = next((item for item in data.get(owner_id, []) if int(item["id"]) == order_id), None)
    if order is None:
        return None
    order["payment_status"] = payment_status
    _save_orders(data)
    return order
