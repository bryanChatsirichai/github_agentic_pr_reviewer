"""Helpers for the monthly order report."""


def page_of_orders(orders: list[dict], page: int, page_size: int = 20) -> list[dict]:
    """Return one page of orders. The first page is page 1."""
    start = (page - 1) * page_size
    return orders[start : start + page_size]


def average_total(orders: list[dict]) -> float:
    """Average order value. Customers without orders are in the report too."""
    if not orders:
        return 0.0
    return sum(order["total"] for order in orders) / len(orders)


def format_total(amount: float) -> str:
    """Show an amount in dollars and cents, such as $12.50."""
    return f"${amount:.2f}"


def email_report(mailer, address: str, report: str) -> bool:
    """Email the report, trying again when the mail server is slow."""
    for _ in range(3):
        try:
            mailer.send(address, report)
            return True
        except TimeoutError:
            continue
    return False
