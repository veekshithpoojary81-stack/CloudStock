import json
import os
from decimal import Decimal
from pathlib import Path

import boto3
from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError
from services.pagination import decode_page_token, encode_page_token


DEFAULT_DATA_FILE = Path(__file__).resolve().parent.parent / "inventory.json"
DATA_FILE = Path(os.getenv("CLOUDSTOCK_DATA_FILE", str(DEFAULT_DATA_FILE)))
TABLE_NAME = os.getenv("DYNAMODB_TABLE_NAME", "CloudStockInventory")

# Keep JSON storage for local development. Lambda automatically uses DynamoDB,
# while CLOUDSTOCK_STORAGE=dynamodb can opt a local run into DynamoDB as well.
STORAGE_MODE = os.getenv(
    "CLOUDSTOCK_STORAGE",
    "dynamodb" if os.getenv("AWS_LAMBDA_FUNCTION_NAME") else "json",
).lower()

DEFAULT_INVENTORY = [
    {"id": 1, "name": "Laptop", "price": 55000, "quantity": 10},
    {"id": 2, "name": "Keyboard", "price": 1500, "quantity": 25},
    {"id": 3, "name": "Mouse", "price": 800, "quantity": 40},
]

_dynamodb_table = None


def _save_inventory(products):
    DATA_FILE.write_text(
        json.dumps(products, indent=2),
        encoding="utf-8",
    )


def _load_inventory():
    if not DATA_FILE.exists():
        _save_inventory({"local": DEFAULT_INVENTORY})

    return json.loads(DATA_FILE.read_text(encoding="utf-8"))


def _inventory_for_owner(owner_id):
    data = _load_inventory()
    # Migrate the previous single-user list into an explicitly local partition.
    if isinstance(data, list):
        data = {"local": data}
        _save_inventory(data)
    if owner_id not in data:
        data[owner_id] = [dict(item) for item in DEFAULT_INVENTORY]
        _save_inventory(data)
    return data, data[owner_id]


def _get_dynamodb_table():
    global _dynamodb_table

    if _dynamodb_table is None:
        _dynamodb_table = boto3.resource("dynamodb").Table(TABLE_NAME)

    return _dynamodb_table


def _to_dynamodb_item(product):
    return {
        key: Decimal(str(value)) if isinstance(value, float) else value
        for key, value in product.items()
    }


def _from_dynamodb_item(product):
    if product is None:
        return None

    result = {}
    for key, value in product.items():
        if key in {"owner_id", "record_type"}:
            continue
        if isinstance(value, Decimal):
            value = (
                int(value)
                if value == value.to_integral_value()
                else float(value)
            )
        result[key] = value

    return result


def _get_all_dynamodb_products(table, owner_id):
    products = []
    scan_args = {
        "FilterExpression": (
            Attr("id").gt(0)
            & Attr("owner_id").eq(owner_id)
            & (Attr("record_type").not_exists() | Attr("record_type").eq("product"))
        )
    }

    while True:
        response = table.scan(**scan_args)
        products.extend(
            _from_dynamodb_item(item) for item in response.get("Items", [])
        )

        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            return products

        scan_args["ExclusiveStartKey"] = last_key


def _list_dynamodb_products(table, owner_id, limit, next_token):
    scan_args = {
        "FilterExpression": (
            Attr("id").gt(0)
            & Attr("owner_id").eq(owner_id)
            & (Attr("record_type").not_exists() | Attr("record_type").eq("product"))
        ),
        "Limit": limit,
    }
    start_key = decode_page_token(next_token)
    if start_key:
        scan_args["ExclusiveStartKey"] = start_key
    response = table.scan(**scan_args)
    return {
        "items": [_from_dynamodb_item(item) for item in response.get("Items", [])],
        "next_token": encode_page_token(response.get("LastEvaluatedKey")),
    }


def _next_dynamodb_product_id(table):
    response = table.update_item(
        Key={"id": 0},
        UpdateExpression="ADD #last_id :increment",
        ExpressionAttributeNames={"#last_id": "last_id"},
        ExpressionAttributeValues={":increment": 1},
        ReturnValues="UPDATED_NEW",
    )
    return int(response["Attributes"]["last_id"])


def get_all_products(owner_id):
    if not owner_id:
        raise ValueError("An account ID is required to read inventory.")
    if STORAGE_MODE == "dynamodb":
        return _get_all_dynamodb_products(_get_dynamodb_table(), owner_id)

    return _inventory_for_owner(owner_id)[1]


def list_products(owner_id, limit=100, next_token=None):
    if not owner_id:
        raise ValueError("An account ID is required to read inventory.")
    if STORAGE_MODE == "dynamodb":
        return _list_dynamodb_products(_get_dynamodb_table(), owner_id, limit, next_token)

    products = sorted(_inventory_for_owner(owner_id)[1], key=lambda item: item["id"])
    start_key = decode_page_token(next_token)
    if start_key:
        products = [item for item in products if item["id"] > start_key["id"]]
    page = products[:limit]
    has_more = len(products) > limit
    return {
        "items": page,
        "next_token": encode_page_token({"id": page[-1]["id"]}) if has_more and page else None,
    }


def add_product(product, owner_id):
    if not owner_id:
        raise ValueError("An account ID is required to add inventory.")
    if STORAGE_MODE == "dynamodb":
        table = _get_dynamodb_table()
        new_product = product.model_dump(exclude={"id"})
        new_product["id"] = _next_dynamodb_product_id(table)
        new_product["owner_id"] = owner_id
        new_product["record_type"] = "product"
        new_product = _to_dynamodb_item(new_product)
        table.put_item(Item=new_product)
        return _from_dynamodb_item(new_product)

    data, inventory = _inventory_for_owner(owner_id)
    new_product = product.model_dump(exclude={"id"})

    new_product["id"] = max(
        (item["id"] for item in inventory),
        default=0,
    ) + 1

    inventory.append(new_product)
    data[owner_id] = inventory
    _save_inventory(data)
    return new_product


def update_product(product_id, product_data, owner_id):
    if not owner_id:
        raise ValueError("An account ID is required to update inventory.")
    if STORAGE_MODE == "dynamodb":
        table = _get_dynamodb_table()
        try:
            response = table.update_item(
                Key={"id": product_id},
                UpdateExpression=(
                    "SET #product_name = :name, "
                    "#price = :price, #quantity = :quantity"
                ),
                ConditionExpression=(
                    Attr("id").exists()
                    & Attr("owner_id").eq(owner_id)
                    & (Attr("record_type").not_exists() | Attr("record_type").eq("product"))
                ),
                ExpressionAttributeNames={
                    "#product_name": "name",
                    "#price": "price",
                    "#quantity": "quantity",
                },
                ExpressionAttributeValues={
                    ":name": product_data["name"],
                    ":price": Decimal(str(product_data["price"])),
                    ":quantity": product_data["quantity"],
                },
                ReturnValues="ALL_NEW",
            )
        except ClientError as error:
            if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return None
            raise

        return _from_dynamodb_item(response.get("Attributes"))

    data, inventory = _inventory_for_owner(owner_id)

    for product in inventory:
        if product["id"] == product_id:
            product.update(product_data)
            data[owner_id] = inventory
            _save_inventory(data)
            return product

    return None


def delete_product(product_id, owner_id):
    if not owner_id:
        raise ValueError("An account ID is required to delete inventory.")
    if STORAGE_MODE == "dynamodb":
        table = _get_dynamodb_table()
        try:
            response = table.delete_item(
                Key={"id": product_id},
                ConditionExpression=(
                    Attr("id").exists()
                    & Attr("owner_id").eq(owner_id)
                    & (Attr("record_type").not_exists() | Attr("record_type").eq("product"))
                ),
                ReturnValues="ALL_OLD",
            )
        except ClientError as error:
            if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return None
            raise

        return _from_dynamodb_item(response.get("Attributes"))

    data, inventory = _inventory_for_owner(owner_id)

    for index, product in enumerate(inventory):
        if product["id"] == product_id:
            deleted_product = inventory.pop(index)
            data[owner_id] = inventory
            _save_inventory(data)
            return deleted_product

    return None
