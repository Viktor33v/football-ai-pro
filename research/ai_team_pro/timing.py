"""Offline sensitivity analysis only. No estimates of provider throughput."""
import json
from math import isfinite
from coordinator import OUTPUT_LIMITS
from benchmark import STAGES


def scenario(tokens, rate, setup, receipt=5, deadline=120):
    # setup covers catalog, CAS, handshake, queue and time to first token.
    if (type(tokens) is not int or tokens <= 0 or
            any(type(x) not in (float, int) or not isfinite(x) for x in (rate, setup, receipt, deadline))
            or rate <= 0 or min(setup, receipt) < 0 or not 0 < deadline <= 120):
        raise ValueError("timing_input")
    usable = deadline - setup - receipt
    return dict(tokens=tokens, tokens_per_second=rate, overhead_seconds=setup,
                required_rate=round(tokens/usable,3) if usable > 0 else None,
                total_seconds=round(setup+tokens/rate+receipt,3), fits=tokens/rate < usable)


def report():
    return dict(synthetic=True, deadline_seconds=120, receipt_seconds=5,
                reference_json_bytes={name:len(json.dumps(fields, separators=(",",":")).encode())
                                      for name,_,fields in STAGES},
                scenarios=[scenario(limit, rate, setup) for limit in (8192, *OUTPUT_LIMITS)
                           for setup in (10,30,60) for rate in (10,20,40,80,120)])


if __name__ == "__main__":
    print(json.dumps(report(), separators=(",",":")))
