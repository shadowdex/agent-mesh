def with_tax(net: float, rate_percent: float) -> float:
    return round(net * rate_percent / 100, 2)
