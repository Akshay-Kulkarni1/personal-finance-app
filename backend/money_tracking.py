"""Exact fixed-scale amounts and conservative transaction classification.

Ahead currently supports amounts with up to two fractional base-currency units.
Stored *_x100 fields are integers, not provider floating point or SQL FLOAT sums.
Unknown inflows are deliberately not counted as income until classified.
"""
from decimal import Decimal, InvalidOperation

KINDS = frozenset({"income", "spending", "transfer", "card_payment", "loan_payment", "refund", "unclassified"})


def amount_x100(value, *, positive=False):
    if isinstance(value, bool):
        raise ValueError("Invalid amount")
    try:
        number = Decimal(str(value))
    except (ValueError, InvalidOperation, TypeError) as exc:
        raise ValueError("Invalid amount") from exc
    if not number.is_finite():
        raise ValueError("Invalid amount")
    # Bound magnitude before multiplying or quantizing untrusted exponent input.
    if number.adjusted() > 13:
        raise ValueError("Amount is out of range")
    if number.as_tuple().exponent < -2:
        # Historical trailing zeros (12.000) are exact; fractional cents aren't.
        if number != number.quantize(Decimal("0.01")):
            raise ValueError("Amounts must have no more than two fractional digits")
    cents = number * 100
    if cents != cents.to_integral_value() or abs(cents) > 9_000_000_000_000_000:
        raise ValueError("Amount is out of range")
    if positive and cents <= 0:
        raise ValueError("Amount must be greater than zero")
    return int(cents)


def as_text(cents):
    sign = "-" if cents < 0 else ""
    whole, fraction = divmod(abs(int(cents)), 100)
    return f"{sign}{whole}.{fraction:02d}"


def classify(primary, detailed, amount, name="", account_type="", account_subtype=""):
    """Plaid PFC classification, conservative where payment purpose is unknown.

    Activity is never determined by sign *alone* for inflows. Transfers and
    payments are excluded from income/spend summaries; a positive card payment
    is not a paycheck and a loan principal payment isn't ordinary spending.
    """
    p = (primary or "").upper()
    d = (detailed or "").upper()
    label = (name or "").lower()
    credit = (account_type or "").lower() == "credit"
    if "CREDIT_CARD_PAYMENT" in d or (credit and amount > 0 and "payment" in label):
        return "card_payment"
    if p == "LOAN_PAYMENTS":
        return "loan_payment"
    if "REFUND" in d or "REFUND" in p or (amount > 0 and "refund" in label):
        return "refund"
    if p.startswith("TRANSFER_") or p == "TRANSFER":
        return "transfer"
    if p == "INCOME" or p.startswith("INCOME_"):
        return "income" if amount > 0 else "unclassified"
    if amount < 0:
        return "spending"
    return "unclassified"
