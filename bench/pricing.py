"""Snapshot the official, public DeepSeek tariff once per paid battery."""

import hashlib
import re
from datetime import datetime, timezone
from html import unescape
from urllib.parse import urlsplit
from urllib.request import urlopen


def plain(fragment):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def parse_tariff(page, reference, when):
    # Restrict parsing to the documented columns and weekday/billing policy.
    # A redesigned table or holiday policy needs another review.
    schedule = ("Peak hours are 01:00 - 04:00 and 06:00 - 10:00 UTC, Monday through Friday, "
                "excluding Chinese public holidays.")
    if schedule not in plain(page):
        raise ValueError("unrecognised peak schedule")
    table = re.search(r"<table\b[^>]*>(.*?)</table>", page, re.S | re.I)
    if not table:
        raise ValueError("pricing table unavailable")
    rows = [[plain(x) for x in re.findall(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", row, re.S | re.I)]
            for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", table[1], re.S | re.I)]
    names = [re.sub(r"\s*\(\d+\)$", "", s) for s in rows[0][1:]] if rows and rows[0][0] == "MODEL" else []
    versions = next((r[1:] for r in rows if r[:1] == ["MODEL VERSION"]), [])
    if not names or len(names) != len(versions) or len(set(names)) != len(names):
        raise ValueError("unrecognised model columns")
    models = {n: {"version": v.lower(), "peak": {}, "off_peak": {}} for n, v in zip(names, versions)}
    fields = {"1M INPUT TOKENS (CACHE HIT)": "cached_input", "1M INPUT TOKENS (CACHE MISS)": "input",
              "1M OUTPUT TOKENS": "output"}
    field = None
    for row in rows:
        field = next((name for label, name in fields.items() if label in row), field)
        if field is None:
            continue
        for title, bucket in (("PEAK", "peak"), ("OFF-PEAK", "off_peak")):
            if title not in row:
                continue
            values = row[row.index(title) + 1:]
            if len(values) != len(names) or not all(re.fullmatch(r"\$\d+(?:\.\d+)?", s) for s in values):
                raise ValueError("unrecognised USD rates")
            for n, value in zip(names, values):
                if field in models[n][bucket]:
                    raise ValueError("duplicate price")
                models[n][bucket][field] = float(value[1:])
    if any(set(m[tier]) != set(fields.values()) for m in models.values() for tier in ("peak", "off_peak")):
        raise ValueError("incomplete tariff")
    return dict(reference, models=models, verified_on=when.date().isoformat(), fetched_utc=when.isoformat(),
                page_sha256=hashlib.sha256(page.encode("utf-8")).hexdigest())


def refresh_tariff(reference):
    try:
        with urlopen(reference["source"], timeout=12) as r:
            url = urlsplit(r.geturl())
            if (url.scheme, url.hostname) != ("https", "api-docs.deepseek.com"):
                raise ValueError("unexpected price source")
            data = r.read(2_000_001)
        if len(data) > 2_000_000:
            raise ValueError("oversized price page")
        return parse_tariff(data.decode("utf-8"), reference, datetime.now(timezone.utc))
    except (OSError, ValueError, IndexError):
        return dict(reference, refresh_status="public tariff unavailable or format changed; dated snapshot only")


def tariff_tier(card, start, end):
    if start.date() != end.date() or start.date().isoformat() != card["verified_on"]:
        return None
    if start.weekday() >= 5:
        return "off_peak"
    day = start.strftime("%m-%d")
    holidays = card["holidays"].get(str(start.year))
    if holidays and any(a <= day <= b for a, b in holidays):
        return "off_peak"
    for lo, hi in card["peak_windows_utc"]:
        begin = start.replace(hour=lo, minute=0, second=0, microsecond=0)
        finish = begin.replace(hour=hi)
        if end < begin or start >= finish:
            continue
        if begin <= start <= end < finish and holidays is not None:
            return "peak"
        return None
    return "off_peak"
