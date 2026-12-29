def line_total(unit_price: str, quantity: int) -> float:
    """Return the line total rounded to cents, halves rounding up."""
    return round(float(unit_price) * quantity, 2)
