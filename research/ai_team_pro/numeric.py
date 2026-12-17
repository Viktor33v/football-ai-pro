"""Finite real inputs for bounded, offline football calculations."""
import math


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
