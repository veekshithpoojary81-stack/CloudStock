"""Opaque cursors for table and secondary-index pagination."""

import base64
import json
from decimal import Decimal

from boto3.dynamodb.types import TypeDeserializer, TypeSerializer


class InvalidPageToken(ValueError):
    """Raised when a client supplies a malformed pagination cursor."""


_SERIALIZER = TypeSerializer()
_DESERIALIZER = TypeDeserializer()


def encode_page_token(last_evaluated_key):
    if not last_evaluated_key:
        return None
    encoded_key = {
        name: _SERIALIZER.serialize(value)
        for name, value in last_evaluated_key.items()
    }
    payload = json.dumps(encoded_key, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(payload).decode().rstrip("=")


def decode_page_token(token):
    if not token:
        return None
    try:
        padded = token + "=" * (-len(token) % 4)
        raw_key = json.loads(base64.urlsafe_b64decode(padded.encode()).decode())
        if not isinstance(raw_key, dict) or "id" not in raw_key:
            raise ValueError("missing table key")
        if not set(raw_key).issubset({"id", "owner_id"}):
            raise ValueError("unexpected key")
        key = {name: _DESERIALIZER.deserialize(value) for name, value in raw_key.items()}
        key_id = key["id"]
        if isinstance(key_id, bool) or not isinstance(key_id, (int, Decimal)) or key_id < 0:
            raise ValueError("invalid table key")
        if isinstance(key_id, Decimal) and key_id == key_id.to_integral_value():
            key["id"] = int(key_id)
        if "owner_id" in key and not isinstance(key["owner_id"], str):
            raise ValueError("invalid owner key")
        return key
    except (ValueError, TypeError, KeyError, UnicodeError, json.JSONDecodeError) as error:
        raise InvalidPageToken("Invalid next_token.") from error
