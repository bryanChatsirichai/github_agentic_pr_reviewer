"""Refund orders through the payment gateway."""


def refund_order(gateway, order: dict, amount: float) -> str:
    """Refund part of an order, or all of it, and return the refund ID."""
    if amount > order["total"]:
        raise ValueError("cannot refund more than the order's total")
    return gateway.refund(order["payment_id"], amount)
