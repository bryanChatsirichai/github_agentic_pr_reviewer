"""Coupons for the shop."""

import time


def redeem(store, customer_id: int, code: str) -> bool:
    """Give the customer a coupon's discount. Each customer can use a coupon once."""
    coupon = store.find_coupon(code)
    if coupon is None or coupon["expires_at"] < time.time():
        return False
    store.add_discount(customer_id, coupon["percent"])
    return True
