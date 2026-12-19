"""Price calculations for the shop."""


def discounted(price: float, percent: float) -> float:
    """Return ``price`` after a discount, e.g. ``percent=15`` for 15 % off."""
    return price - price * percent / 100


def average_price(prices: list[float]) -> float:
    """Return the average of ``prices``."""
    return sum(prices) / len(prices)
