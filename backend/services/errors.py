class ProductNotFoundError(Exception):
    """The requested product does not exist for this account."""


class InsufficientStockError(Exception):
    """The product does not have enough units for the requested order."""


class StockChangedError(Exception):
    """Stock changed between reading the product and placing the order."""


class ProductVersionConflictError(Exception):
    """The product changed after the user opened its edit form."""
