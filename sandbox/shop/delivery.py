"""Delivery dates and messages."""

from datetime import date


def promised_day(calendar, ordered_on: date) -> date:
    """The delivery day shown to the customer. Never a public holiday."""
    return calendar.add_workdays(ordered_on, 2)


def announce(messenger, phone: str, day: date) -> None:
    """Tell the customer the delivery day, in one text message."""
    messenger.send(phone, f"Your order arrives on {day:%d %B}. Reply STOP to opt out.")


def remind(messenger, order_id: int, phone: str) -> None:
    """Remind the customer of the delivery. A second call for the same order sends nothing."""
    messenger.send(phone, "Your order arrives tomorrow.", key=f"reminder-{order_id}")
