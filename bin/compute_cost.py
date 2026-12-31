"""Cost to run, exposure until expiry and posted charges are different numbers.

No credentials, launches, state or provider clients here. The caller supplies live
quotes, a single inventory snapshot, or pages of provider usage (not deposits).
"""

import math
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone


def amount(value):
    if isinstance(value, bool) or not math.isfinite(float(value)):
        raise ValueError("invalid dollar amount")
    return float(value)


def quote(rate, hours, gb, down):
    """Fixed run time and one input transfer. Unknown traffic cost is not free."""
    if gb and (down is None or not math.isfinite(down) or down < 0):
        return None
    total = rate * hours + (gb * down if gb else 0)
    if not math.isfinite(total):
        raise ValueError("run cost overflow; check the price, duration and download size")
    return total


def bid_comparison(rows, hours, gb, relative_yield):
    """Compare one-card offers. Yield is saved work per billed hour relative
    to on-demand, including failed starts. There is no hardware-wide default.
    Solve bid * hours / yield + transfer < on_demand_cost for the actual bid.
    """

    def best(tier):
        return next((r for r in rows if r["tier"] == tier and r.get("run_usd", 0) is not None), None)

    od, bid = best("on-demand"), best("interruptible")
    if not od or not bid:
        return None
    transfer = gb * bid["usd_per_gb_down"] if gb else 0
    available = od.get("run_usd", od["usd_per_gpu_hour"]) - transfer
    floor = bid["usd_per_gpu_hour"]
    needed = floor * hours / available if available > 0 else None
    ceiling = max(0, available * relative_yield / hours)
    if not math.isfinite(ceiling) or (needed is not None and not math.isfinite(needed)):
        return None  # the offers are still usable; their ratio isn't representable
    return {
        "on_demand_offer": od["offer"],
        "bid_offer": bid["offer"],
        "min_relative_yield_at_floor": needed,
        "break_even_usd_per_hour": ceiling,
    }


def exposure(rows, vast_names, now):
    """Project only priced machines with a future end, never a stopped card's compute rate."""
    groups = defaultdict(
        lambda: {
            "priced": 0,
            "unpriced": 0,
            "not_running": 0,
            "without_future_expiry": 0,
            "usd_per_hour": 0,
            "usd_to_expiry": 0,
        }
    )
    for r in rows:
        item = groups[r["venue"], r["owner"]]
        if r["venue"] in vast_names and r["state"] != "running":
            item["not_running"] += 1
            continue
        rate = r["usd_per_hour"]
        if rate is None or not math.isfinite(rate) or rate < 0:
            item["unpriced"] += 1
            continue
        item["priced"] += 1
        item["usd_per_hour"] += rate
        if r["expires"] is None or r["expires"] <= now:
            item["without_future_expiry"] += 1
        else:
            item["usd_to_expiry"] += rate * (r["expires"] - now) / 3600
    return sorted((dict(item, venue=v, owner=o) for (v, o), item in groups.items()), key=lambda x: -x["usd_per_hour"])


def scale_checks(rows, vast_names):
    """Break-even throughput, not a prediction. Compare only like rentals.

    Price the cheapest half from the same snapshot rather than extrapolating
    one offer across a fleet. The job owner knows whether the work is fungible.
    """
    cohorts = defaultdict(list)
    for r in rows:
        if r["venue"] not in vast_names or not r["owner"] or r["state"] != "running":
            continue
        threads = r.get("cpu_cores_effective")
        if not threads or not math.isfinite(threads) or threads < 0 or not r["session"] or not r.get("num_gpus"):
            continue
        cohorts[r["venue"], r["owner"], r["session"], r["what"], threads].append(r["usd_per_hour"])
    checks = []
    for (venue, owner, session, shape, threads), rates in cohorts.items():
        if len(rates) < 2 or any(p is None or not math.isfinite(p) or p <= 0 for p in rates):
            continue
        half = (len(rates) + 1) // 2
        baseline = sum(sorted(rates)[:half])
        full = sum(rates)
        checks.append(
            {
                "venue": venue,
                "owner": owner,
                "session": session,
                "shape": shape,
                "threads": threads,
                "workers": len(rates),
                "baseline_workers": half,
                "baseline_usd_per_hour": baseline,
                "extra_usd_per_hour": full - baseline,
                "break_even_speedup": full / baseline,
            }
        )
    return sorted(checks, key=lambda c: -c["extra_usd_per_hour"])


def window(now, days):
    today = datetime.fromtimestamp(now, timezone.utc).date()
    return [(today - timedelta(days=i)).isoformat() for i in reversed(range(days))]


def vast_charges(fetch, dates, parse_label):
    """One UTC day per query: a range can put an entire rental on its end date.
    Reject a shifting/incomplete page set instead of reporting a smaller bill.
    """
    for day in dates:
        tokens, seen, total, token = set(), set(), None, None
        while True:
            page = fetch(day, token)
            if page.get("success") is not True or not isinstance(page.get("results"), list):
                raise ValueError("invalid Vast charge page")
            if total is None:
                total = page["total"]
            if page["total"] != total or page["count"] != len(page["results"]):
                raise ValueError("Vast charge count changed; retry")
            for row in page["results"]:
                source = row["source"]
                if not source or source in seen:
                    raise ValueError("missing or repeated Vast charge ID; retry")
                seen.add(source)
                owner, _ = parse_label((row.get("metadata") or {}).get("label"))
                instance = re.fullmatch(r"instance-([0-9]+)", str(source)) if row["type"] == "instance" else None
                yield owner, row["type"], amount(row["amount"]), instance[1] if instance else None
            token = page.get("next_token")
            if not token:
                if len(seen) != total:
                    raise ValueError("incomplete Vast charge pages; retry")
                break
            if token in tokens or not page["results"] or len(seen) >= total:
                raise ValueError("Vast charge pagination stalled; retry")
            tokens.add(token)


def validate_azure_report(props):
    if not isinstance(props, dict) or not isinstance(props.get("rows"), list):
        raise TypeError("invalid Azure cost report: expected a list of rows")
    if props.get("nextLink"):
        raise ValueError("incomplete Azure cost report; request fewer days")
    columns = props.get("columns")
    if not isinstance(columns, list) or any(not isinstance(row, list) or len(row) != len(columns) for row in props["rows"]):
        raise ValueError("invalid Azure cost report: rows do not match columns")


def azure_charges(props):
    """Use only stamped group names. Never assign an arbitrary group to a campaign."""
    validate_azure_report(props)
    names = [col["name"] for col in props["columns"]]
    fields = [names.index(k) for k in ("Cost", "Currency", "ResourceGroup", "ServiceName")]
    for row in props["rows"]:
        cost, currency, group, service = (row[i] for i in fields)
        if currency != "USD":
            raise ValueError("Azure usage is not in USD")
        match = re.fullmatch(r"pool-([a-z0-9-]+)-\d{10}-[a-f0-9]{6}(?:-[a-z0-9-]+)?", (group or "").lower())
        yield match[1] if match else None, service, amount(cost), None


def aws_charges(report):
    """A bill by service. AWS names no campaign there, so none is guessed."""
    if report.get("NextPageToken"):
        raise ValueError("incomplete AWS cost report; request fewer days")
    for period in report["ResultsByTime"]:
        for group in period["Groups"]:
            cost = group["Metrics"]["UnblendedCost"]
            if cost["Unit"] != "USD":
                raise ValueError("AWS usage is not in USD")
            if amount(cost["Amount"]):
                yield None, group["Keys"][0], amount(cost["Amount"]), None


def rollup(charges):
    by_owner = defaultdict(lambda: defaultdict(float))
    instances = defaultdict(lambda: defaultdict(float))
    for owner, service, usd, instance in charges:
        by_owner[owner][service] += usd
        if instance is not None:
            instances[owner][instance] += usd
    return sorted(
        (
            {
                "owner": owner,
                "usd": round(sum(parts.values()), 6),
                "services": {s: round(c, 6) for s, c in parts.items()},
                **({"instance_usd": {i: round(c, 6) for i, c in instances[owner].items()}} if owner in instances else {}),
            }
            for owner, parts in by_owner.items()
        ),
        key=lambda r: -r["usd"],
    )
