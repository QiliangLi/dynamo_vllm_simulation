"""Select the earliest eligible heavy request in an empty V1 batch."""


def oldest_heavy(batch, candidates):
    return min((r for r in candidates if batch.is_heavy(r, batch.profile(r).demand_Bps)),
               key=lambda r: r.arrival_time, default=None)
