import json
import base64
import gzip
import os
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from models.order import OrderRequest
from main import handler
from services import inventory_service, order_service
from services.errors import ProductNotFoundError
from services.pagination import InvalidPageToken, decode_page_token, encode_page_token


class PaginationTests(unittest.TestCase):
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

    def test_dynamodb_key_cursor_round_trip(self):
        token = encode_page_token({"id": Decimal("42")})
        self.assertEqual(decode_page_token(token), {"id": 42})

    def test_empty_key_has_no_cursor(self):
        self.assertIsNone(encode_page_token(None))

    def test_invalid_cursor_is_rejected(self):
        with self.assertRaises(InvalidPageToken):
            decode_page_token("not-a-valid-cursor")

    def test_local_inventory_returns_pages(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            data_path = os.path.join(temp_dir, "inventory.json")
            with patch.object(inventory_service, "STORAGE_MODE", "json"), patch.object(
                inventory_service, "DATA_FILE", Path(data_path)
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
            orders_path = os.path.join(temp_dir, "orders.json")
            with open(orders_path, "w", encoding="utf-8") as file:
                json.dump({"test-account": [{"id": number} for number in range(1, 6)]}, file)
            with patch.object(order_service, "ORDERS_FILE", Path(orders_path)), patch.object(
                inventory_service, "STORAGE_MODE", "json"
            ):
                first = order_service.list_orders("test-account", limit=2)
                second = order_service.list_orders(
                    "test-account", limit=2, next_token=first["next_token"]
                )
            self.assertEqual([item["id"] for item in first["items"]], [5, 4])
            self.assertEqual([item["id"] for item in second["items"]], [3, 2])

    def test_missing_order_product_raises_typed_error(self):
        request = OrderRequest(product_id=999, quantity=1)
        with patch.object(inventory_service, "STORAGE_MODE", "json"), patch.object(
            inventory_service, "get_all_products", return_value=[]
        ):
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
        self.assertIn("ADD", table.calls[0]["UpdateExpression"])


if __name__ == "__main__":
    unittest.main()
