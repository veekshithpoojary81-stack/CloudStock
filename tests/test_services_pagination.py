import base64
import gzip
import json
import os
import sys
import tempfile
import unittest
from contextlib import nullcontext
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from botocore.exceptions import ClientError

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from main import handler
from models.order import OrderRequest
from models.product import Product
from services import inventory_service, order_service
from services.errors import (
    ProductNotFoundError,
    ProductVersionConflictError,
    StockChangedError,
)
from services.pagination import InvalidPageToken, decode_page_token, encode_page_token


class CloudStockRegressionTests(unittest.TestCase):
    def test_gsi_cursor_round_trip_preserves_all_index_keys(self):
        token = encode_page_token({"id": Decimal("42"), "owner_id": "account-a"})
        self.assertEqual(decode_page_token(token), {"id": 42, "owner_id": "account-a"})

    def test_empty_or_invalid_cursor(self):
        self.assertIsNone(encode_page_token(None))
        with self.assertRaises(InvalidPageToken):
            decode_page_token("not-a-valid-cursor")

    def test_inventory_uses_owner_index_query_and_returns_cursor(self):
        class QueryTable:
            def __init__(self):
                self.calls = []

            def query(self, **kwargs):
                self.calls.append(kwargs)
                if len(self.calls) == 1:
                    return {
                        "Items": [{"id": Decimal("3"), "owner_id": "account-a", "name": "Mouse", "price": Decimal("4"), "quantity": 2, "record_type": "product"}],
                        "LastEvaluatedKey": {"id": Decimal("3"), "owner_id": "account-a"},
                    }
                return {"Items": [], "LastEvaluatedKey": None}

        table = QueryTable()
        with patch.object(inventory_service, "STORAGE_MODE", "dynamodb"), patch.object(
            inventory_service, "_get_dynamodb_table", return_value=table
        ):
            first = inventory_service.list_products("account-a", limit=1)
            second = inventory_service.list_products(
                "account-a", limit=1, next_token=first["next_token"]
            )
        self.assertEqual(first["items"][0]["name"], "Mouse")
        self.assertIsNotNone(first["next_token"])
        self.assertEqual(table.calls[0]["IndexName"], "OwnerIdIndex")
        self.assertIn("KeyConditionExpression", table.calls[0])
        self.assertEqual(len(table.calls), 2)
        self.assertEqual(table.calls[1]["ExclusiveStartKey"], {"id": 3, "owner_id": "account-a"})
        self.assertIsNone(second["next_token"])

    def test_orders_query_owner_index_newest_first(self):
        class QueryTable:
            def __init__(self):
                self.call = None

            def query(self, **kwargs):
                self.call = kwargs
                return {
                    "Items": [{"id": Decimal("12"), "owner_id": "account-a", "record_type": "order", "product_name": "Pen"}],
                    "LastEvaluatedKey": {"id": Decimal("12"), "owner_id": "account-a"},
                }

        table = QueryTable()
        with patch.object(inventory_service, "STORAGE_MODE", "dynamodb"), patch.object(
            inventory_service, "_get_dynamodb_table", return_value=table
        ):
            page = order_service.list_orders("account-a", limit=20)
        self.assertEqual(page["items"][0]["id"], 12)
        self.assertFalse(table.call["ScanIndexForward"])
        self.assertEqual(table.call["IndexName"], "OwnerIdIndex")
        self.assertIsNotNone(page["next_token"])

    def test_local_inventory_returns_pages(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            data_path = Path(temp_dir) / "inventory.json"
            with patch.object(inventory_service, "STORAGE_MODE", "json"), patch.object(
                inventory_service, "DATA_FILE", data_path
            ):
                first = inventory_service.list_products("test-account", limit=2)
                second = inventory_service.list_products(
                    "test-account", limit=2, next_token=first["next_token"]
                )
        self.assertEqual(len(first["items"]), 2)
        self.assertIsNotNone(first["next_token"])
        self.assertEqual(len(second["items"]), 1)
        self.assertIsNone(second["next_token"])

    def test_local_orders_return_descending_pages(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            orders_path = Path(temp_dir) / "orders.json"
            orders_path.write_text(
                json.dumps({"test-account": [{"id": number} for number in range(1, 6)]}),
                encoding="utf-8",
            )
            with patch.object(order_service, "ORDERS_FILE", orders_path), patch.object(
                inventory_service, "STORAGE_MODE", "json"
            ):
                first = order_service.list_orders("test-account", limit=2)
                second = order_service.list_orders(
                    "test-account", limit=2, next_token=first["next_token"]
                )
        self.assertEqual([item["id"] for item in first["items"]], [5, 4])
        self.assertEqual([item["id"] for item in second["items"]], [3, 2])

    def test_bulk_import_reserves_one_id_block_and_batches_writes(self):
        class BatchWriter:
            def __init__(self):
                self.items = []

            def put_item(self, **kwargs):
                self.items.append(kwargs["Item"])

        class Table:
            name = "CloudStockInventory"

            def __init__(self):
                self.batch = BatchWriter()
                self.increment = None

            def update_item(self, **kwargs):
                self.increment = kwargs["ExpressionAttributeValues"][":increment"]
                return {"Attributes": {"last_id": Decimal("33")}}

            def batch_writer(self):
                return nullcontext(self.batch)

        table = Table()
        products = [Product(name=f"Item {index}", price=index, quantity=1) for index in range(3)]
        with patch.object(inventory_service, "STORAGE_MODE", "dynamodb"), patch.object(
            inventory_service, "_get_dynamodb_table", return_value=table
        ):
            result = inventory_service.add_products(products, "account-a")
        self.assertEqual(table.increment, 3)
        self.assertEqual([item["id"] for item in result], [31, 32, 33])
        self.assertEqual(len(table.batch.items), 3)
        self.assertTrue(all(item["version"] == 1 for item in result))

    def test_local_product_version_prevents_stale_quantity_overwrite(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            data_path = Path(temp_dir) / "inventory.json"
            data_path.write_text(
                json.dumps({"account-a": [{"id": 1, "name": "Pen", "price": 2, "quantity": 8, "version": 2}]}),
                encoding="utf-8",
            )
            with patch.object(inventory_service, "STORAGE_MODE", "json"), patch.object(
                inventory_service, "DATA_FILE", data_path
            ):
                with self.assertRaises(ProductVersionConflictError):
                    inventory_service.update_product(
                        1, {"name": "Pen", "price": 2, "quantity": 10}, "account-a", expected_version=1
                    )
                updated = inventory_service.update_product(
                    1, {"name": "Blue pen", "price": 3, "quantity": 7}, "account-a", expected_version=2
                )
        self.assertEqual(updated["quantity"], 7)
        self.assertEqual(updated["version"], 3)

    def test_create_order_reads_one_product_and_writes_atomically(self):
        class TransactionClient:
            def __init__(self):
                self.request = None

            def transact_write_items(self, **kwargs):
                self.request = kwargs

        class Table:
            name = "CloudStockInventory"

            def __init__(self):
                self.meta = SimpleNamespace(client=TransactionClient())
                self.read = None

            def get_item(self, **kwargs):
                self.read = kwargs
                return {"Item": {"id": 5, "owner_id": "account-a", "record_type": "product", "name": "Pen", "price": Decimal("2.5"), "quantity": 4, "version": 2}}

            def update_item(self, **kwargs):
                return {"Attributes": {"last_id": Decimal("8")}}

        table = Table()
        with patch.object(inventory_service, "STORAGE_MODE", "dynamodb"), patch.object(
            inventory_service, "_get_dynamodb_table", return_value=table
        ):
            order = order_service.create_order(
                OrderRequest(product_id=5, quantity=2, customer_name="Test"), "account-a"
            )
        self.assertEqual(table.read, {"Key": {"id": 5}, "ConsistentRead": True})
        self.assertEqual(order["id"], 8)
        transaction = table.meta.client.request["TransactItems"]
        self.assertEqual(len(transaction), 2)
        self.assertIn("Update", transaction[0])
        self.assertIn("Put", transaction[1])

    def test_order_transaction_stock_conflict_is_typed(self):
        class TransactionClient:
            def transact_write_items(self, **kwargs):
                raise ClientError(
                    {
                        "Error": {"Code": "TransactionCanceledException", "Message": "condition"},
                        "CancellationReasons": [
                            {"Code": "ConditionalCheckFailed"},
                            {"Code": "None"},
                        ],
                    },
                    "TransactWriteItems",
                )

        class Table:
            name = "CloudStockInventory"
            meta = SimpleNamespace(client=TransactionClient())

            def get_item(self, **kwargs):
                return {"Item": {"id": 5, "owner_id": "account-a", "record_type": "product", "name": "Pen", "price": 2, "quantity": 4, "version": 1}}

            def update_item(self, **kwargs):
                return {"Attributes": {"last_id": Decimal("8")}}

        with patch.object(inventory_service, "STORAGE_MODE", "dynamodb"), patch.object(
            inventory_service, "_get_dynamodb_table", return_value=Table()
        ):
            with self.assertRaises(StockChangedError):
                order_service.create_order(OrderRequest(product_id=5, quantity=2), "account-a")

    def test_missing_order_product_raises_typed_error_without_list_read(self):
        request = OrderRequest(product_id=999, quantity=1)
        with patch.object(inventory_service, "STORAGE_MODE", "json"), patch.object(
            inventory_service, "get_product", return_value=None
        ), patch.object(inventory_service, "get_all_products", side_effect=AssertionError("must not list inventory")):
            with self.assertRaises(ProductNotFoundError):
                order_service.create_order(request, "test-account")

    def test_production_id_uses_atomic_dynamodb_counter(self):
        class CounterTable:
            def __init__(self):
                self.calls = []

            def update_item(self, **kwargs):
                self.calls.append(kwargs)
                return {"Attributes": {"last_id": Decimal("73")}}

        table = CounterTable()
        self.assertEqual(inventory_service._next_dynamodb_product_id(table), 73)
        self.assertEqual(len(table.calls), 1)
        self.assertEqual(table.calls[0]["ExpressionAttributeValues"][":increment"], 1)

    def test_mangum_encodes_gzip_response_for_api_gateway(self):
        event = {
            "version": "2.0",
            "routeKey": "GET /openapi.json",
            "rawPath": "/openapi.json",
            "rawQueryString": "",
            "headers": {"accept-encoding": "gzip", "host": "local"},
            "requestContext": {
                "accountId": "local",
                "apiId": "local",
                "domainName": "local",
                "domainPrefix": "local",
                "http": {
                    "method": "GET",
                    "path": "/openapi.json",
                    "protocol": "HTTP/1.1",
                    "sourceIp": "127.0.0.1",
                    "userAgent": "test",
                },
                "requestId": "local",
                "routeKey": "GET /openapi.json",
                "stage": "$default",
                "timeEpoch": 0,
            },
            "isBase64Encoded": False,
        }
        with patch.dict(os.environ):
            os.environ.pop("AWS_LAMBDA_FUNCTION_NAME", None)
            response = handler(event, None)
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(response["headers"].get("content-encoding"), "gzip")
        self.assertTrue(response["isBase64Encoded"])
        payload = gzip.decompress(base64.b64decode(response["body"]))
        self.assertIn(b'"/inventory"', payload)


if __name__ == "__main__":
    unittest.main()
