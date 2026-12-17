"""Client for our external payment provider.

In a real shop this would be the provider's SDK (like Stripe's), talking to
their servers over the internet. Here it's a pretend version, so break
switches can make it fail or go slow on purpose.
"""
import time

from break_switches import is_on


class PaymentProviderError(Exception):
    """The payment provider returned an error."""
    pass


def charge(amount_cents):
    """Ask the payment provider to charge the customer's card. Returns True if it worked."""
    if is_on("payment_provider_down"):
        raise PaymentProviderError("Payment provider returned 503 Service Unavailable")

    if is_on("slow_payments"):
        time.sleep(8)

    return True