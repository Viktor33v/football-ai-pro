"""Finite real inputs for bounded, offline football calculations."""
import math
from decimal import (Context, DivisionByZero, InvalidOperation, Overflow,
                     ROUND_HALF_EVEN, localcontext)


def decimal_scope(precision):
    """A fresh context independent of both the caller and mutable DefaultContext."""
    return localcontext(Context(prec=precision, rounding=ROUND_HALF_EVEN,
                                Emin=-999999, Emax=999999, capitals=1, clamp=0,
                                flags=[], traps=[InvalidOperation, DivisionByZero, Overflow]))


def finite(value, label):
    if type(value) not in (int, float):
        raise ValueError(label)
    try:
        result = float(value)
    except OverflowError:
        raise ValueError(label) from None
    if not math.isfinite(result):
        raise ValueError(label)
    return result if result else 0.0


def distribution_inputs(rate, count):
    # Two synthetic teams can each supply at most 30 expected goals.
    rate = finite(rate, "invalid_rate")
    if not 0 <= rate <= 60 or type(count) is not int or not 0 <= count <= 10000:
        raise ValueError("invalid_distribution")
    return rate
