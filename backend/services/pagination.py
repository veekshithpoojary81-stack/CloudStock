"""Small opaque cursors for DynamoDB's numeric partition key."""

import base64
import json


class InvalidPageToken(ValueError):
    """Raised when a client supplies a malformed pagination cursor."""


def encode_page_token(last_evaluated_key):
    if not last_evaluated_key:
        return None
    key_id = last_evaluated_key.get("id")
    if key_id is None:
        raise ValueError("DynamoDB returned an unexpected pagination key.")
    payload = json.dumps({"id": int(key_id)}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(payload).decode().rstrip("=")


def decode_page_token(token):
    if not token:
        return None
    try:
        padded = token + "=" * (-len(token) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode()).decode())
        key_id = payload["id"]
        if isinstance(key_id, bool) or not isinstance(key_id, int) or key_id < 0:
            raise ValueError("invalid key")
        return {"id": key_id}
    except (ValueError, TypeError, KeyError, UnicodeError, json.JSONDecodeError) as error:
        raise InvalidPageToken("Invalid next_token.") from error
