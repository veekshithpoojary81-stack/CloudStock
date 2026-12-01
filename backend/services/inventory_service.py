import json
from pathlib import Path

DATA_FILE = Path(__file__).resolve().parent.parent / "inventory.json"

DEFAULT_INVENTORY = [
    {"id": 1, "name": "Laptop", "price": 55000, "quantity": 10},
    {"id": 2, "name": "Keyboard", "price": 1500, "quantity": 25},
    {"id": 3, "name": "Mouse", "price": 800, "quantity": 40},
]


def _save_inventory(products):
    DATA_FILE.write_text(
        json.dumps(products, indent=2),
        encoding="utf-8",
    )


def _load_inventory():
    if not DATA_FILE.exists():
        _save_inventory(DEFAULT_INVENTORY)

    return json.loads(DATA_FILE.read_text(encoding="utf-8"))


def get_all_products():
    return _load_inventory()


def add_product(product):
    inventory = _load_inventory()
    new_product = product.model_dump(exclude={"id"})

    new_product["id"] = max(
        (item["id"] for item in inventory),
        default=0,
    ) + 1

    inventory.append(new_product)
    _save_inventory(inventory)
    return new_product


def update_product(product_id, product_data):
    inventory = _load_inventory()

    for product in inventory:
        if product["id"] == product_id:
            product.update(product_data)
            _save_inventory(inventory)
            return product

    return None


def delete_product(product_id):
    inventory = _load_inventory()

    for index, product in enumerate(inventory):
        if product["id"] == product_id:
            deleted_product = inventory.pop(index)
            _save_inventory(inventory)
            return deleted_product

    return None