import json
import os
from decimal import Decimal
from pathlib import Path

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError
from services.pagination import decode_page_token, encode_page_token
from services.errors import ProductVersionConflictError


DEFAULT_DATA_FILE = Path(__file__).resolve().parent.parent / "inventory.json"
DATA_FILE = Path(os.getenv("CLOUDSTOCK_DATA_FILE", str(DEFAULT_DATA_FILE)))
TABLE_NAME = os.getenv("DYNAMODB_TABLE_NAME", "CloudStockInventory")
OWNER_INDEX_NAME = os.getenv("DYNAMODB_OWNER_INDEX_NAME", "OwnerIdIndex")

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
    query_args = {
        "IndexName": OWNER_INDEX_NAME,
        "KeyConditionExpression": Key("owner_id").eq(owner_id),
        "FilterExpression": Attr("record_type").eq("product") | Attr("record_type").not_exists(),
    }

    while True:
        response = table.query(**query_args)
        products.extend(
            _from_dynamodb_item(item) for item in response.get("Items", [])
        )

        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            return products

        query_args["ExclusiveStartKey"] = last_key


def _list_dynamodb_products(table, owner_id, limit, next_token):
    query_args = {
        "IndexName": OWNER_INDEX_NAME,
        "KeyConditionExpression": Key("owner_id").eq(owner_id),
        "FilterExpression": Attr("record_type").eq("product") | Attr("record_type").not_exists(),
        "Limit": limit,
    }
    start_key = decode_page_token(next_token)
    if start_key:
        query_args["ExclusiveStartKey"] = start_key
    response = table.query(**query_args)
    return {
        "items": [_from_dynamodb_item(item) for item in response.get("Items", [])],
        "next_token": encode_page_token(response.get("LastEvaluatedKey")),
    }


def _reserve_dynamodb_product_ids(table, count):
    if count < 1:
        raise ValueError("At least one product ID must be reserved.")
    response = table.update_item(
        Key={"id": 0},
        UpdateExpression="ADD #last_id :increment",
        ExpressionAttributeNames={"#last_id": "last_id"},
        ExpressionAttributeValues={":increment": count},
        ReturnValues="UPDATED_NEW",
    )
    last_id = int(response["Attributes"]["last_id"])
    return range(last_id - count + 1, last_id + 1)


def _next_dynamodb_product_id(table):
    return _reserve_dynamodb_product_ids(table, 1)[0]


def get_all_products(owner_id):
    if not owner_id:
        raise ValueError("An account ID is required to read inventory.")
    if STORAGE_MODE == "dynamodb":
        return _get_all_dynamodb_products(_get_dynamodb_table(), owner_id)

    return [_with_version(product) for product in _inventory_for_owner(owner_id)[1]]


def _with_version(product):
    result = dict(product)
    result.setdefault("version", 0)
    return result


def get_product(product_id, owner_id):
    if not owner_id:
        raise ValueError("An account ID is required to read a product.")
    if STORAGE_MODE == "dynamodb":
        response = _get_dynamodb_table().get_item(
            Key={"id": product_id}, ConsistentRead=True
        )
        item = response.get("Item")
        if (
            not item
            or item.get("owner_id") != owner_id
            or item.get("record_type", "product") != "product"
        ):
            return None
        return _with_version(_from_dynamodb_item(item))
    _, inventory = _inventory_for_owner(owner_id)
    product = next((item for item in inventory if item["id"] == product_id), None)
    return _with_version(product) if product else None


def list_products(owner_id, limit=100, next_token=None):
    if not owner_id:
        raise ValueError("An account ID is required to read inventory.")
    if STORAGE_MODE == "dynamodb":
        return _list_dynamodb_products(_get_dynamodb_table(), owner_id, limit, next_token)

    products = sorted(
        (_with_version(product) for product in _inventory_for_owner(owner_id)[1]),
        key=lambda item: item["id"],
    )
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
    return add_products([product], owner_id)[0]


def add_products(products, owner_id):
    if not owner_id:
        raise ValueError("An account ID is required to add inventory.")
    if not products or len(products) > 100:
        raise ValueError("Import between 1 and 100 products at a time.")
    if STORAGE_MODE == "dynamodb":
        table = _get_dynamodb_table()
        product_ids = _reserve_dynamodb_product_ids(table, len(products))
        new_products = []
        for product_id, product in zip(product_ids, products):
            item = product.model_dump(exclude={"id", "version"})
            item.update({"id": product_id, "version": 1, "owner_id": owner_id, "record_type": "product"})
            item = _to_dynamodb_item(item)
            new_products.append(item)
        with table.batch_writer() as batch:
            for item in new_products:
                batch.put_item(Item=item)
        return [_from_dynamodb_item(item) for item in new_products]

    data, inventory = _inventory_for_owner(owner_id)
    next_id = max((item["id"] for item in inventory), default=0) + 1
    new_products = []
    for offset, product in enumerate(products):
        item = product.model_dump(exclude={"id", "version"})
        item.update({"id": next_id + offset, "version": 1})
        inventory.append(item)
        new_products.append(item)
    data[owner_id] = inventory
    _save_inventory(data)
    return new_products


def update_product(product_id, product_data, owner_id, expected_version=0):
    if not owner_id:
        raise ValueError("An account ID is required to update inventory.")
    if STORAGE_MODE == "dynamodb":
        table = _get_dynamodb_table()
        condition = (
            Attr("owner_id").eq(owner_id)
            & (Attr("record_type").not_exists() | Attr("record_type").eq("product"))
        )
        if expected_version == 0:
            condition &= Attr("version").not_exists()
        else:
            condition &= Attr("version").eq(expected_version)
        try:
            response = table.update_item(
                Key={"id": product_id},
                UpdateExpression=(
                    "SET #product_name = :name, "
                    "#price = :price, #quantity = :quantity, "
                    "#version = if_not_exists(#version, :zero) + :one"
                ),
                ConditionExpression=condition,
                ExpressionAttributeNames={
                    "#product_name": "name",
                    "#price": "price",
                    "#quantity": "quantity",
                    "#version": "version",
                },
                ExpressionAttributeValues={
                    ":name": product_data["name"],
                    ":price": Decimal(str(product_data["price"])),
                    ":quantity": product_data["quantity"],
                    ":zero": 0,
                    ":one": 1,
                },
                ReturnValues="ALL_NEW",
            )
        except ClientError as error:
            if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
                response = table.get_item(Key={"id": product_id}, ConsistentRead=True)
                item = response.get("Item")
                if (
                    item
                    and item.get("owner_id") == owner_id
                    and item.get("record_type", "product") == "product"
                ):
                    raise ProductVersionConflictError from error
                return None
            raise

        return _from_dynamodb_item(response.get("Attributes"))

    data, inventory = _inventory_for_owner(owner_id)

    for product in inventory:
        if product["id"] == product_id:
            current_version = int(product.get("version", 0))
            if current_version != expected_version:
                raise ProductVersionConflictError
            product.update(product_data)
            product["version"] = current_version + 1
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
