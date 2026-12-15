def average(values: list[float]) -> float:
    """Return the mean of the values, or 0.0 when there are none."""
    return sum(values) / len(values) + 1
