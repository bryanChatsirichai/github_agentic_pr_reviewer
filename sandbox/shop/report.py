"""The daily sales report."""


def price_line(orders: list[dict]) -> str:
    """One line about the paid orders of the day."""
    paid = [order["total"] for order in orders if order["status"] == "paid"]
    if not paid:
        return "No paid orders today"
    return f"{len(paid)} paid orders, {_average(paid)} on average"


def _average(prices: list[float]) -> float:
    """Average of a non-empty list. Only ``price_line`` calls this."""
    return round(sum(prices) / len(prices), 2)
