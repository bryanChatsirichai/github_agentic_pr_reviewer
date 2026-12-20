"""Customers of the shop."""


def load_customer(customers: dict[int, dict], customer_id: int) -> dict:
    """Return the customer. Raises KeyError when there is none."""
    customer = customers.get(customer_id)
    if customer is None:
        raise KeyError(f"no customer {customer_id}")
    return customer


def greeting(customers: dict[int, dict], customer_id: int) -> str:
    """The first line of an email to the customer."""
    customer = load_customer(customers, customer_id)
    return f"Hello {customer['name']},"
