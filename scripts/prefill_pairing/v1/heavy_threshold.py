"""Classify positive demand using the local P75 and the worker fair share."""


def heavy_threshold(demands, fair_share):
    positive = sorted(demand for demand in demands if demand > 0)
    if not positive:
        return float("inf")
    return max(fair_share, positive[3 * (len(positive) - 1) // 4])
