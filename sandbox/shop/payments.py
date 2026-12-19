"""Charge orders through the payment gateway."""

import logging

logger = logging.getLogger("shop.payments")

MAX_ATTEMPTS = 3


def charge_order(gateway, order: dict) -> str:
    """Charge the order's total and return the payment ID."""
    logger.info("charging order %s to card %s", order["id"], order["card_number"])
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            return gateway.charge(order["card_number"], order["total"])
        except TimeoutError:
            logger.warning("order %s: no reply, attempt %d", order["id"], attempt)
    raise RuntimeError(f"order {order['id']} could not be charged")
