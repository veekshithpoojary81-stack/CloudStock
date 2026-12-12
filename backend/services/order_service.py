import json
import os
from datetime import datetime, timezone
from pathlib import Path

from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError

from models.order import OrderRequest
from services import inventory_service


DEFAULT_ORDERS_FILE = Path(__file__).resolve().parent.parent / "orders.json"
ORDERS_FILE = Path(os.getenv("CLOUDSTOCK_ORDERS_FILE", str(DEFAULT_ORDERS_FILE)))


def _load_orders():
    if not ORDERS_FILE.exists():
        return {"local": []}
    return json.loads(ORDERS_FILE.read_text(encoding="utf-8"))


def _save_orders(orders):
    ORDERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    ORDERS_FILE.write_text(json.dumps(orders, indent=2), encoding="utf-8")


def list_orders(owner_id):
    if not owner_id:
        raise ValueError("An account ID is required to read orders.")
    if inventory_service.STORAGE_MODE == "dynamodb":
        table = inventory_service._get_dynamodb_table()
        args = {"FilterExpression": Attr("record_type").eq("order") & Attr("owner_id").eq(owner_id)}
        orders = []
        while True:
            response = table.scan(**args)
            orders.extend(inventory_service._from_dynamodb_item(item) for item in response.get("Items", []))
            key = response.get("LastEvaluatedKey")
            if not key:
                for order in orders:
                    order.setdefault("payment_status", "unrecorded")
                return sorted(orders, key=lambda order: order["id"], reverse=True)
            args["ExclusiveStartKey"] = key
    data = _load_orders()
    if isinstance(data, list):
        data = {"local": data}
        _save_orders(data)
    orders = data.get(owner_id, [])
    for order in orders:
        order.setdefault("payment_status", "unrecorded")
    return sorted(orders, key=lambda order: order["id"], reverse=True)


def create_order(request: OrderRequest, owner_id):
    if not owner_id:
        raise ValueError("An account ID is required to create an order.")
    products = inventory_service.get_all_products(owner_id)
    product = next((item for item in products if item["id"] == request.product_id), None)
    if product is None:
        return None, "Product not found."
    if product["quantity"] < request.quantity:
        return None, "There is not enough stock for that order."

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
                return None, "Stock changed or is insufficient. Refresh inventory and try again."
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
        return order, None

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
    return order, None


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
