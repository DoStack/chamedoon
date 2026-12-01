"""«سنجش قیمت»: where a listing's asking rent sits among similar listings of its neighbourhood, or its metro.

Method (backtested on production data 2026-11-30, median error 13.6%; see the hub's
projects/chamedoon/PRICE-FAIRNESS-PROPOSAL-2026-11-30.md):

1. Comparable listings: same metro (city channel), same property type, first seen in the last 90 days,
   not from the same poster, price present and not an outlier.
2. Each comparable gets a similarity weight: rooms, distance between area centres, age, furnished, bills, size.
3. Typical price = weighted median of log prices, pulled toward the metro x type x rooms median when there are
   few comparables (empirical-Bayes shrinkage). Fewer than MIN_NEFF effective comparables: no verdict.
   Neighbourhood first: the same with a 1 km distance kernel around the listing's area centre, when that leaves at
   least MIN_NEFF_NEAR effective comparables (scope "area"); otherwise the metro estimate with a 3 km kernel (scope
   "metro"). Backtest 2026-12-01 (2,220 out-of-sample listings): median error 13.6% -> 13.4%, same coverage, ~92% at
   neighbourhood level. A strict same-area pool did worse (13.6-13.9%), so neighbours across an area border count.
4. d = ln(price) - ln(typical). The cut points for the labels are the 5/20/80/95% quantiles of d measured
   out of sample on the last 90 days (split conformal, per country x room/unit), refreshed daily.

Pure Python on purpose: the server has no numpy, and a few thousand listings take a few seconds.
"""

from __future__ import annotations

import logging
import math
import time
from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.db.models import Q
from django.utils import timezone

from home.models import HomeListing, HomeSettings, ListingKind, ListingStatus, PostStatus

logger = logging.getLogger(__name__)

MODEL = "comps-v2"
WINDOW_DAYS = 90
MIN_NEFF = 8.0
NOISE = 0.10  # never call a price low or high when it is within 10% of typical: below the method's error
SHRINK_LOCAL = 3.0
SHRINK_SEGMENT = 5.0
HALF_LIFE_DAYS = 45.0
DIST_KM = 3.0
NEAR_KM = 1.0  # neighbourhood kernel
MIN_NEFF_NEAR = 8.0  # flat 3..16 in the backtest; 8 keeps the metro rule and the lowest mean error
OUTLIER_LOW, OUTLIER_HIGH = 0.4, 2.5
CALIBRATION_MIN = 40
CALIBRATION_HOURS = 20
TYPES = {"room", "studio", "apartment", "basement", "house"}
WEEK = 4.33
# Used until a group has CALIBRATION_MIN out-of-sample residuals (the 2026-11-30 backtest, pooled).
DEFAULT_CUTS = {"q05": -0.52, "q20": -0.19, "q80": 0.16, "q95": 0.36}


@dataclass
class Row:
    id: int
    metro: int
    country: str
    type: str
    rooms: str
    price: float  # monthly
    t: datetime
    lat: float | None = None
    lng: float | None = None
    furnished: str = "unknown"
    bills: str = "unknown"
    size: float | None = None
    poster: tuple = field(default_factory=tuple)

    @property
    def y(self) -> float:
        return math.log(self.price)

    @property
    def seg(self) -> str:
        return f"{self.type}_{self.rooms}" if self.type in {"apartment", "basement", "house"} else self.type

    @property
    def group(self) -> str:
        return f"{self.country}|{'room' if self.type == 'room' else 'unit'}"


def rooms_bucket(rooms) -> str:
    if rooms is None:
        return "u"
    value = float(rooms)
    return "3" if value >= 3 else str(max(1, int(value)))


def monthly(amount, period: str) -> float | None:
    if amount is None or period == "night":
        return None
    value = float(amount) * (WEEK if period == "week" else 1.0)
    return value if value > 0 else None


# ---------------------------------------------------------------- statistics


def weighted_quantile(values: list[float], weights: list[float], q: float) -> float:
    pairs = sorted(zip(values, weights))
    total = sum(w for _, w in pairs)
    acc = 0.0
    points = []
    for value, weight in pairs:
        points.append(((acc + weight / 2) / total, value))
        acc += weight
    if q <= points[0][0]:
        return points[0][1]
    for (p0, v0), (p1, v1) in zip(points, points[1:]):
        if q <= p1:
            return v0 + (v1 - v0) * (q - p0) / (p1 - p0) if p1 > p0 else v1
    return points[-1][1]


def median(values: list[float]) -> float:
    s = sorted(values)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def quantile(values: list[float], q: float) -> float:
    s = sorted(values)
    pos = q * (len(s) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def km(a_lat, a_lng, b_lat, b_lng) -> float:
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(b_lng - a_lng) / 2) ** 2
    return 12742 * math.asin(math.sqrt(min(1.0, h)))


def _match(a: str, b: str) -> float:
    return 0.7 if a != "unknown" and b != "unknown" and a != b else 1.0


def weight(target: Row, comp: Row, dist_km: float = DIST_KM) -> float:
    w = 1.0 if comp.seg == target.seg else 0.25
    if target.lat is not None and comp.lat is not None:
        w *= math.exp(-0.5 * (km(target.lat, target.lng, comp.lat, comp.lng) / dist_km) ** 2)
    else:
        w *= 0.5
    age = max(0.0, (target.t - comp.t).total_seconds() / 86400)
    w *= 0.5 ** (age / HALF_LIFE_DAYS)
    w *= _match(target.furnished, comp.furnished) * _match(target.bills, comp.bills)
    if target.size and comp.size:
        w *= math.exp(-abs(math.log(target.size / comp.size)) / 0.35)
    return w


@dataclass
class Estimate:
    typical: float  # log
    n_eff: float
    n: int
    pct: float  # share of comparables (weighted) priced below the target


def estimate(target: Row, comps: list[Row], dist_km: float = DIST_KM) -> Estimate | None:
    """Typical log price of `target` from `comps` (already same metro and type, target excluded)."""
    if not comps:
        return None
    same_type = [c.y for c in comps]
    segment = [c.y for c in comps if c.seg == target.seg]
    m_type = median(same_type)
    m_seg = (len(segment) * median(segment) + SHRINK_SEGMENT * m_type) / (len(segment) + SHRINK_SEGMENT) if segment else m_type
    ys, ws = [], []
    for comp in comps:
        w = weight(target, comp, dist_km)
        if w > 1e-3:
            ys.append(comp.y)
            ws.append(w)
    if not ws:
        return None
    total = sum(ws)
    n_eff = total**2 / sum(w * w for w in ws)
    local = weighted_quantile(ys, ws, 0.5)
    typical = (n_eff * local + SHRINK_LOCAL * m_seg) / (n_eff + SHRINK_LOCAL)
    below = sum(w for y, w in zip(ys, ws) if y < target.y) + 0.5 * sum(w for y, w in zip(ys, ws) if y == target.y)
    return Estimate(typical=typical, n_eff=n_eff, n=len(ws), pct=below / total)


def best_estimate(target: Row, comps: list[Row]) -> tuple[Estimate | None, str]:
    """Neighbourhood estimate when it has enough comparables, else the metro one. Scope: "area" or "metro"."""
    if target.lat is not None:
        near = estimate(target, comps, NEAR_KM)
        if near is not None and near.n_eff >= MIN_NEFF_NEAR:
            return near, "area"
    return estimate(target, comps), "metro"


# ---------------------------------------------------------------- pools


class Pools:
    """Comparables by (metro, type), sorted by time, with each poster's ids for exclusion."""

    def __init__(self, rows: list[Row]):
        self.by_key: dict[tuple, list[Row]] = defaultdict(list)
        for row in rows:
            self.by_key[(row.metro, row.type)].append(row)
        for key in self.by_key:
            self.by_key[key].sort(key=lambda r: r.t)
        self.times = {key: [r.t for r in rows] for key, rows in self.by_key.items()}
        self.medians = {key: median([r.price for r in rows]) for key, rows in self.by_key.items()}

    def comps(self, target: Row, *, before: datetime | None = None, window: int = WINDOW_DAYS) -> list[Row]:
        rows = self.by_key.get((target.metro, target.type), [])
        end = before or target.t
        start = end - timedelta(days=window)
        times = self.times.get((target.metro, target.type), [])
        lo = bisect_left(times, start)
        hi = bisect_left(times, end) if before is not None else len(rows)
        poster = set(target.poster)
        return [r for r in rows[lo:hi] if r.id != target.id and not (poster and poster & set(r.poster))]

    def outlier(self, row: Row) -> bool:
        typical = self.medians.get((row.metro, row.type))
        if not typical:
            return True
        ratio = row.price / typical
        return ratio < OUTLIER_LOW or ratio > OUTLIER_HIGH


def clean(rows: list[Row]) -> list[Row]:
    pools = Pools(rows)
    return [r for r in rows if not pools.outlier(r)]


# ---------------------------------------------------------------- calibration


def calibrate(rows: list[Row], now: datetime) -> dict:
    """Out-of-sample residual quantiles per group: each listing of the last WINDOW_DAYS against only older ones."""
    rows = clean(rows)
    pools = Pools(rows)
    residuals: dict[str, list[float]] = defaultdict(list)
    errors = []
    for row in rows:
        if row.t < now - timedelta(days=WINDOW_DAYS):
            continue
        est, _ = best_estimate(row, pools.comps(row, before=row.t))
        if est is None or est.n_eff < MIN_NEFF:
            continue
        d = row.y - est.typical
        residuals[row.group].append(d)
        errors.append(abs(math.expm1(d)))
    groups = {}
    for name, values in residuals.items():
        if len(values) >= CALIBRATION_MIN:
            groups[name] = {key: round(quantile(values, q), 4) for key, q in (("q05", 0.05), ("q20", 0.2), ("q80", 0.8), ("q95", 0.95))}
            groups[name]["n"] = len(values)
    return {
        "model": MODEL,
        "computed_at": now.isoformat(),
        "groups": groups,
        "mdape": round(median(errors), 4) if errors else None,
        "n": len(errors),
    }


def cuts_for(calibration: dict | None, group: str) -> dict:
    return ((calibration or {}).get("groups") or {}).get(group) or DEFAULT_CUTS


# ---------------------------------------------------------------- verdict


def _round(value: float) -> int:
    step = 50 if value >= 1000 else 10
    return int(round(value / step) * step)


def evaluate(target: Row, pools: Pools, calibration: dict | None) -> dict | None:
    """The public verdict, or None when we cannot judge fairly."""
    if pools.outlier(target):
        return None
    est, scope = best_estimate(target, pools.comps(target))
    if est is None or est.n_eff < MIN_NEFF:
        return None
    cuts = cuts_for(calibration, target.group)
    d = target.y - est.typical
    if d < cuts["q05"]:
        label = "very_low"
    elif d < cuts["q20"] and d <= -NOISE:
        label = "low"
    elif d > cuts["q80"] and d >= NOISE:
        label = "high"
    else:
        label = "fair"
    typical = math.exp(est.typical)
    fair_lo = typical * math.exp(min(cuts["q20"], -NOISE))
    fair_hi = typical * math.exp(max(cuts["q80"], NOISE))
    return {
        "label": label,
        "typical": _round(typical),
        "lo": _round(fair_lo),
        "hi": _round(fair_hi),
        "min": _round(typical * math.exp(cuts["q05"])),
        "max": _round(typical * math.exp(cuts["q95"])),
        "pct": int(round(100 * est.pct)),
        "n": est.n,
        "scope": scope,
    }


# ---------------------------------------------------------------- database


def _base():
    return HomeListing.objects.filter(
        kind=ListingKind.OFFER,
        canonical__isnull=True,
        needs_review=False,
        post__status=PostStatus.ACCEPTED,
        price_amount__isnull=False,
        property_type__in=TYPES,
    ).exclude(status=ListingStatus.DUPLICATE)


def _eligible(listing: HomeListing) -> bool:
    if listing.rental_mode == "short_term" or listing.price_period == "night":
        return False
    if listing.price_max is not None and listing.price_amount and float(listing.price_max) > 1.3 * float(listing.price_amount):
        return False
    # Cold rent with bills on top must not look cheap next to warm rents.
    if listing.country == "DE" and listing.price_basis == "cold" and listing.bills_included != "yes":
        return False
    return True


def _row(listing: HomeListing, metro: int) -> Row | None:
    price = monthly(listing.price_amount, listing.price_period)
    if price is None:
        return None
    area = listing.home_area
    lat = float(area.lat) if area is not None and area.lat is not None else None
    lng = float(area.lng) if area is not None and area.lng is not None else None
    poster = tuple(x for x in (f"a{listing.post.author_id}" if listing.post.author_id else "", f"p{listing.contact_phone}" if listing.contact_phone else "") if x)
    return Row(
        id=listing.pk,
        metro=metro,
        country=listing.country,
        type=listing.property_type,
        rooms=rooms_bucket(listing.rooms),
        price=price,
        t=listing.first_seen,
        lat=lat,
        lng=lng if lat is not None else None,
        furnished=listing.furnished,
        bills=listing.bills_included,
        size=float(listing.size_m2) if listing.size_m2 else None,
        poster=poster,
    )


def load(now: datetime, days: int) -> tuple[list[Row], dict[int, HomeListing]]:
    from home.publish import city_channels, route

    channels = city_channels()
    qs = (
        _base()
        .filter(Q(first_seen__gte=now - timedelta(days=days)) | Q(status=ListingStatus.ACTIVE))
        .select_related("post", "home_area")
        .only(
            "id", "country", "city", "area", "property_type", "rooms", "price_amount", "price_max", "price_period", "price_basis",
            "rental_mode", "furnished", "bills_included", "size_m2", "first_seen", "status", "contact_phone", "price_eval",
            "home_area__lat", "home_area__lng", "post__author_id",
        )
    )
    rows, listings = [], {}
    for listing in qs.iterator(chunk_size=500):
        if not _eligible(listing):
            continue
        metro = route(listing, channels)
        if metro is None:
            continue
        row = _row(listing, metro.pk)
        if row is not None:
            rows.append(row)
            listings[row.id] = listing
    return rows, listings


def calibration_due(calibration: dict | None, now: datetime) -> bool:
    if not calibration or calibration.get("model") != MODEL:
        return True
    try:
        at = datetime.fromisoformat(calibration["computed_at"])
    except (KeyError, ValueError):
        return True
    return now - at > timedelta(hours=CALIBRATION_HOURS)


def refresh_price_checks(*, stop_at: float | None = None, force_calibration: bool = False) -> dict:
    """Recompute every active listing's verdict. Runs in each housing job; cheap (seconds)."""
    started = time.monotonic()
    now = timezone.now()
    settings_row = HomeSettings.load()
    rows, listings = load(now, 2 * WINDOW_DAYS)
    calibration = settings_row.price_calibration
    if force_calibration or calibration_due(calibration, now):
        if stop_at is None or time.monotonic() < stop_at - 30:
            calibration = calibrate(rows, now)
            HomeSettings.objects.filter(pk=settings_row.pk).update(price_calibration=calibration)
    recent = clean([r for r in rows if r.t >= now - timedelta(days=WINDOW_DAYS)])
    pools = Pools(recent)
    changed = labelled = 0
    active_ids = set(
        _base().filter(status=ListingStatus.ACTIVE, id__in=list(listings)).values_list("id", flat=True)
    )
    by_id = {r.id: r for r in rows}
    updates = []
    for listing_id in active_ids:
        if stop_at is not None and time.monotonic() > stop_at:
            break
        row = by_id[listing_id]
        verdict = evaluate(row, pools, calibration)
        if verdict is not None:
            labelled += 1
        listing = listings[listing_id]
        if listing.price_eval != verdict:
            listing.price_eval = verdict
            updates.append(listing)
    clear_quote_cache()
    if updates:
        HomeListing.objects.bulk_update(updates, ["price_eval"], batch_size=500)
        changed = len(updates)
    # Listings that stopped being eligible (price edited away, now short term, needs review) lose their verdict.
    cleared = (
        HomeListing.objects.filter(status=ListingStatus.ACTIVE, price_eval__isnull=False)
        .exclude(id__in=active_ids)
        .update(price_eval=None)
    )
    return {
        "ok": True,
        "active": len(active_ids),
        "labelled": labelled,
        "changed": changed,
        "cleared": cleared,
        "seconds": round(time.monotonic() - started, 1),
        "mdape": (calibration or {}).get("mdape"),
    }


# ---------------------------------------------------------------- quote for a price being typed

QUOTE_CACHE_SECONDS = 15 * 60
_quote_state: dict = {"at": 0.0, "pools": None, "calibration": None}


def clear_quote_cache() -> None:
    _quote_state.update(at=0.0, pools=None, calibration=None)


def _quote_pools() -> tuple[Pools, dict | None]:
    """The last WINDOW_DAYS of comparables, kept in the process for a quarter of an hour."""
    if _quote_state["pools"] is None or time.monotonic() - _quote_state["at"] > QUOTE_CACHE_SECONDS:
        now = timezone.now()
        rows, _listings = load(now, WINDOW_DAYS)
        _quote_state.update(
            at=time.monotonic(),
            pools=Pools(clean([r for r in rows if r.t >= now - timedelta(days=WINDOW_DAYS)])),
            calibration=HomeSettings.load().price_calibration,
        )
    return _quote_state["pools"], _quote_state["calibration"]


def quote(
    *,
    metro: int,
    country: str,
    property_type: str,
    price: float,
    period: str = "month",
    rooms=None,
    area=None,
    furnished: str = "unknown",
    bills: str = "unknown",
    size=None,
    basis: str = "unknown",
    rental_mode: str = "",
) -> dict | None:
    """«سنجش قیمت» for a listing that is not posted yet (the post forms). Informational: None when we cannot judge."""
    if property_type not in TYPES or rental_mode == "short_term":
        return None
    if country == "DE" and basis == "cold" and bills != "yes":
        return None
    monthly_price = monthly(price, period)
    if monthly_price is None:
        return None
    lat = float(area.lat) if area is not None and area.lat is not None else None
    lng = float(area.lng) if lat is not None and area.lng is not None else None
    target = Row(
        id=0,
        metro=metro,
        country=country,
        type=property_type,
        rooms=rooms_bucket(rooms),
        price=monthly_price,
        t=timezone.now(),
        lat=lat,
        lng=lng if lng is not None else None,
        furnished=furnished or "unknown",
        bills=bills or "unknown",
        size=float(size) if size else None,
    )
    if target.lng is None:
        target.lat = None
    pools, calibration = _quote_pools()
    verdict = evaluate(target, pools, calibration)
    if verdict is None:
        return None
    typical = verdict["typical"]
    verdict["diff_pct"] = int(round(100 * (monthly_price / typical - 1))) if typical else 0
    verdict["area_fa"] = area.fa if area is not None and verdict.get("scope") == "area" else ""
    return verdict
