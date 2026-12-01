inventory = [
    {
        "id": 1,
        "name": "Laptop",
        "price": 55000,
        "quantity": 10
    },
    {
        "id": 2,
        "name": "Keyboard",
        "price": 1500,
        "quantity": 25
    },
    {
        "id": 3,
        "name": "Mouse",
        "price": 800,
        "quantity": 40
    }
]
def get_all_products():
    return inventory


def add_product(product):
    new_product = product.model_dump(exclude={"id"})

    new_product["id"] = max(
        (item["id"] for item in inventory),
        default=0
    ) + 1

    inventory.append(new_product)

    return new_product


def update_product(product_id, product_data):
    for product in inventory:
        if product["id"] == product_id:
            product.update(product_data)
            return product
    return None


def delete_product(product_id):
    for index, product in enumerate(inventory):
        if product["id"] == product_id:
            deleted_product = inventory.pop(index)
            return deleted_product

    return None


   
