"""The daily sales report."""

from sandbox.shop.pricing import average_price


def price_line(orders: list[dict]) -> str:
    """One line about the paid orders of the day."""
    paid = [order["total"] for order in orders if order["status"] == "paid"]
    if not paid:
        return "No paid orders today"
    return f"{len(paid)} paid orders, {average_price(paid):.2f} on average"
