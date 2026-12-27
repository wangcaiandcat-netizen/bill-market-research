"""Comparable rolling and monthly averages for the preset market reports."""

from calendar import monthrange
from collections import defaultdict
from datetime import date
from decimal import Decimal

from bill_series import shift_month
from runtime import number

DAILY_WORKDAYS = 10


def _average(rows, key, required=None):
    values = [Decimal(str(r["values"][key])) for r in rows if number(r["values"].get(key))]
    n = len(values)
    if not n or (required is not None and n != required):
        return None, n
    return sum(values) / n, n


def _compare(metrics, current, previous, required=None):
    items = []
    for metric in metrics:
        key = metric["id"]
        x, n = _average(current, key, required)
        y, k = _average(previous, key, required)
        change = x - y if x is not None and y is not None else None
        item = dict(id=key, label=metric["label"], count=n, previous_count=k,
                    mean=float(x) if x is not None else None,
                    previous_mean=float(y) if y is not None else None)
        if metric["kind"] == "rate":
            item.update(tenor=key.rsplit("_", 1)[-1].upper(),
                        change_bp=float(change * 100) if change is not None else None)
        else:
            item.update(change=float(change) if change is not None else None,
                        change_pct=float(change * 100 / y) if change is not None and y else None)
        items.append(item)
    return items


def moving_averages(working, rates, volumes):
    """Twenty workdays give ten MA10 points and the preceding value for each."""
    size = DAILY_WORKDAYS
    result = []
    for i in range(size, len(working)):
        current = working[i - size + 1:i + 1]
        previous = working[i - size:i]
        result.append(dict(
            start=current[0]["date"], end=current[-1]["date"],
            previous_start=previous[0]["date"], previous_end=previous[-1]["date"],
            bill_rate=_compare(rates, current, previous, size),
            volumes=_compare(volumes, current, previous, size),
        ))
    return result


def monthly_averages(rows, rates, start, end):
    """Month-to-date is compared to the same cutoff last month. Calendar months use all quotes."""
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["date"][:7]].append(row)
    first, cutoff = date.fromisoformat(start).replace(day=1), date.fromisoformat(end)
    result = []
    while first <= cutoff:
        prior = shift_month(first, -1)
        last = first.replace(day=monthrange(first.year, first.month)[1])
        prior_last = prior.replace(day=monthrange(prior.year, prior.month)[1])
        partial = last > cutoff
        if partial:
            last = cutoff
            prior_last = prior.replace(day=min(prior_last.day, cutoff.day))
        current = [r for r in grouped[str(first)[:7]] if r["date"] <= str(last)]
        previous = [r for r in grouped[str(prior)[:7]] if r["date"] <= str(prior_last)]
        result.append(dict(
            start=str(first), end=str(last), previous_start=str(prior), previous_end=str(prior_last),
            partial=partial, bill_rate=_compare(rates, current, previous),
        ))
        if last == cutoff:
            break
        first = shift_month(first, 1)
    return result
