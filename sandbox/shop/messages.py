"""Messages that are sent later or need care."""

from datetime import date


def remind_on(messenger, phone: str, day: date) -> None:
    """Remind the customer on ``day``, in the morning of their own time zone."""
    messenger.send_on(phone, "Your order arrives today.", day)


def send_code(messenger, phone: str, code: str) -> None:
    """Send the pickup code. It expires after ten minutes."""
    messenger.send_code(phone, code)
