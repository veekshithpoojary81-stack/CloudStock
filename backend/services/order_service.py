import json
import os
from datetime import datetime, timezone
from pathlib import Path

from boto3.dynamodb.conditions import Attr, Key
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError

from models.order import OrderRequest
from services import inventory_service
from services.errors import (
    ProductNotFoundError,
    InsufficientStockError,
    ProductVersionConflictError,
    StockChangedError,
)
from services.pagination import decode_page_token, encode_page_token


DEFAULT_ORDERS_FILE = Path(__file__).resolve().parent.parent / "orders.json"
ORDERS_FILE = Path(os.getenv("CLOUDSTOCK_ORDERS_FILE", str(DEFAULT_ORDERS_FILE)))
OWNER_INDEX_NAME = inventory_service.OWNER_INDEX_NAME
_DYNAMODB_SERIALIZER = TypeSerializer()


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
            "IndexName": OWNER_INDEX_NAME,
            "KeyConditionExpression": Key("owner_id").eq(owner_id),
            "FilterExpression": Attr("record_type").eq("order"),
            "ScanIndexForward": False,
            "Limit": limit,
        }
        start_key = decode_page_token(next_token)
        if start_key:
            args["ExclusiveStartKey"] = start_key
        response = table.query(**args)
        orders = [inventory_service._from_dynamodb_item(item) for item in response.get("Items", [])]
        for order in orders:
            order.setdefault("payment_status", "unrecorded")
        return {
            "items": orders,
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
    product = inventory_service.get_product(request.product_id, owner_id)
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
        product_version = int(product.get("version", 0))
        order["id"] = inventory_service._next_dynamodb_product_id(table)
        item = inventory_service._to_dynamodb_item(
            {**order, "owner_id": owner_id, "record_type": "order"}
        )
        update_condition = (
            "#owner_id = :owner_id AND #quantity >= :amount "
            "AND (#record_type = :product OR attribute_not_exists(#record_type))"
        )
        expression_values = {
            ":owner_id": {"S": owner_id},
            ":amount": {"N": str(request.quantity)},
            ":product": {"S": "product"},
            ":zero": {"N": "0"},
            ":one": {"N": "1"},
        }
        if product_version == 0:
            update_condition += " AND attribute_not_exists(#version)"
        else:
            update_condition += " AND #version = :expected_version"
            expression_values[":expected_version"] = {"N": str(product_version)}

        transaction_items = [
            {
                "Update": {
                    "TableName": table.name,
                    "Key": {"id": {"N": str(product["id"])}},
                    "UpdateExpression": (
                        "SET #quantity = #quantity - :amount, "
                        "#version = if_not_exists(#version, :zero) + :one"
                    ),
                    "ConditionExpression": update_condition,
                    "ExpressionAttributeNames": {
                        "#owner_id": "owner_id",
                        "#quantity": "quantity",
                        "#record_type": "record_type",
                        "#version": "version",
                    },
                    "ExpressionAttributeValues": expression_values,
                }
            },
            {
                "Put": {
                    "TableName": table.name,
                    "Item": {
                        key: _DYNAMODB_SERIALIZER.serialize(value)
                        for key, value in item.items()
                    },
                    "ConditionExpression": "attribute_not_exists(#id)",
                    "ExpressionAttributeNames": {"#id": "id"},
                }
            },
        ]
        try:
            table.meta.client.transact_write_items(TransactItems=transaction_items)
        except ClientError as error:
            if error.response["Error"]["Code"] == "TransactionCanceledException":
                reasons = error.response.get("CancellationReasons") or []
                if reasons and reasons[0].get("Code") == "ConditionalCheckFailed":
                    raise StockChangedError from error
                current_product = inventory_service.get_product(request.product_id, owner_id)
                if (
                    current_product is None
                    or current_product.get("quantity", 0) < request.quantity
                    or int(current_product.get("version", 0)) != product_version
                ):
                    raise StockChangedError from error
            raise
        return order

    product_version = int(product.get("version", 0))
    try:
        inventory_service.update_product(
            product["id"],
            {"name": product["name"], "price": product["price"], "quantity": product["quantity"] - request.quantity},
            owner_id,
            expected_version=product_version,
        )
    except ProductVersionConflictError as error:
        raise StockChangedError from error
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
            product["id"],
            {"name": product["name"], "price": product["price"], "quantity": product["quantity"]},
            owner_id,
            expected_version=product_version + 1,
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
