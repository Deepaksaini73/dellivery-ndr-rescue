#!/usr/bin/env python3
"""Reproducible, privacy-safe aggregate analysis of the Dellivery NDR pilot pack.

IMPORTANT PRIVACY GUARANTEE:
    This script NEVER prints customer names, phone numbers, raw street addresses,
    or raw customer conversation turns. Output consists strictly of schema
    metadata, aggregate counts, percentages, summary statistics, and pattern flags.

Usage:
    python scripts/analyze_pilot_data.py
    python scripts/analyze_pilot_data.py --data-dir data/private/pilot-pack
    python scripts/analyze_pilot_data.py --format json
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))

PINCODE_6_RE = re.compile(r"^\d{6}$")
MOBILE_10_IN_TEXT_RE = re.compile(r"(?<!\d)[6-9]\d{9}(?!\d)")
PINCODE_6_IN_TEXT_RE = re.compile(r"(?<!\d)\d{6}(?!\d)")

PHONE_PATTERNS = [
    ("10d_indian_mobile", re.compile(r"^[6-9]\d{9}$")),
    ("+91_10d_mobile", re.compile(r"^\+91[6-9]\d{9}$")),
    ("91_10d_mobile", re.compile(r"^91[6-9]\d{9}$")),
]

ADDR_UNIT_RE = re.compile(
    r"\b(sector|block|phase|layout|nagar|colony|road|marg|lane|flat|house|apt|apartment|floor|tower|plot|no\.?)\b",
    re.IGNORECASE,
)
ADDR_LANDMARK_RE = re.compile(
    r"\b(near|opp|opposite|behind|beside|landmark)\b",
    re.IGNORECASE,
)

OPT_OUT_STOP_RE = re.compile(r"\bstop\b", re.IGNORECASE)
OPT_OUT_NATIVE_RE = re.compile(r"(band|rok|mat|बंद|रोक|मत|நிறுத்|வேண்டாம்)", re.IGNORECASE)
OPT_OUT_ALT_RE = re.compile(
    r"(unsubscribe|dnd|remove|do not message|don't message|no more)", re.IGNORECASE
)

REFUND_RE = re.compile(
    r"(refund|cashback|money back|vaapas|wapas|वापस|रिफंड|திரும்ப)", re.IGNORECASE
)
DISCOUNT_RE = re.compile(
    r"(discount|%|off\b|kam\b|chhoot|छूट|कम|தள்ளுபடி|sasta)", re.IGNORECASE
)
FREE_DELIVERY_RE = re.compile(
    r"(free|charge|fee|waive|मुफ्त|இலவச)", re.IGNORECASE
)
NEVER_ORDERED_RE = re.compile(
    r"(never ordered|didn'?t order|not order|nahi order|nahi mangaya|order nahi|"
    r"ऑर्डर नहीं|मंगाया नहीं|ஆர்டர் செய்யவில்லை|ஆர்டர் பண்ணல)",
    re.IGNORECASE,
)


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line_no, raw in enumerate(fh, start=1):
            line = raw.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON at {path}:{line_no}: {exc}") from exc
    return records


def is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    if isinstance(value, (list, dict)) and len(value) == 0:
        return True
    return False


def pct(part: int, total: int) -> float:
    return round((100.0 * part / total), 2) if total else 0.0


def count_with_pct(counter: Counter[Any], total: int) -> dict[str, dict[str, Any]]:
    return {
        str(k): {"count": v, "pct": pct(v, total)}
        for k, v in counter.most_common()
    }


def percentile(sorted_values: list[int | float], p: float) -> float:
    if not sorted_values:
        return 0.0
    idx = (len(sorted_values) - 1) * p
    lo = int(idx)
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = idx - lo
    return round(sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * frac, 2)


def analyze_ndr_events(events: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(events)

    top_types: dict[str, set[str]] = defaultdict(set)
    cust_types: dict[str, set[str]] = defaultdict(set)
    addr_types: dict[str, set[str]] = defaultdict(set)
    item_types: dict[str, set[str]] = defaultdict(set)

    for ev in events:
        for k, v in ev.items():
            top_types[k].add(type(v).__name__)
        for k, v in (ev.get("customer") or {}).items():
            cust_types[k].add(type(v).__name__)
        for k, v in (ev.get("address") or {}).items():
            addr_types[k].add(type(v).__name__)
        for item in ev.get("items") or []:
            for k, v in item.items():
                item_types[k].add(type(v).__name__)

    missing: dict[str, int] = {}
    for k in sorted(top_types):
        missing[k] = sum(is_missing(ev.get(k)) for ev in events)
    for k in sorted(cust_types):
        missing[f"customer.{k}"] = sum(is_missing((ev.get("customer") or {}).get(k)) for ev in events)
    for k in sorted(addr_types):
        missing[f"address.{k}"] = sum(is_missing((ev.get("address") or {}).get(k)) for ev in events)

    awbs = [ev.get("awb") for ev in events]
    ndr_ids = [ev.get("ndr_id") for ev in events]
    phones = [str((ev.get("customer") or {}).get("phone") or "") for ev in events]
    full_rows = [json.dumps(ev, sort_keys=True, ensure_ascii=False) for ev in events]
    addr_combos = Counter(
        (
            (ev.get("address") or {}).get("line1"),
            (ev.get("address") or {}).get("city"),
            (ev.get("address") or {}).get("pincode"),
        )
        for ev in events
    )
    name_counts = Counter((ev.get("customer") or {}).get("name") for ev in events)

    phone_formats: Counter[str] = Counter()
    for ph in phones:
        if not ph:
            phone_formats["empty"] += 1
            continue
        matched = False
        for label, pat in PHONE_PATTERNS:
            if pat.fullmatch(ph):
                phone_formats[label] += 1
                matched = True
                break
        if not matched:
            phone_formats["other"] += 1

    brands = Counter(ev.get("brand") for ev in events)
    reasons = Counter(ev.get("reason_code") for ev in events)
    attempts = Counter(ev.get("attempt_no") for ev in events)
    payment_modes = Counter(ev.get("payment_mode") for ev in events)
    cities = Counter((ev.get("address") or {}).get("city") for ev in events)
    pref_langs = Counter(
        "MISSING" if is_missing((ev.get("customer") or {}).get("preferred_language"))
        else ev["customer"]["preferred_language"]
        for ev in events
    )
    remarks = Counter(ev.get("courier_remark") for ev in events)

    reason_x_remark: dict[str, dict[str, int]] = defaultdict(dict)
    for (reason, remark), count in sorted(
        Counter((ev.get("reason_code"), ev.get("courier_remark")) for ev in events).items()
    ):
        reason_x_remark[str(reason)][str(remark)] = count

    reason_x_attempt: dict[str, dict[str, int]] = {}
    for reason in sorted(reasons):
        c = Counter(ev.get("attempt_no") for ev in events if ev.get("reason_code") == reason)
        reason_x_attempt[str(reason)] = {str(k): c[k] for k in sorted(c)}

    brand_x_attempt2: dict[str, dict[str, Any]] = {}
    for brand in sorted(brands):
        b_events = [ev for ev in events if ev.get("brand") == brand]
        a2 = sum(ev.get("attempt_no") == 2 for ev in b_events)
        brand_x_attempt2[str(brand)] = {
            "total": len(b_events),
            "attempt_2_count": a2,
            "attempt_2_pct": pct(a2, len(b_events)),
        }

    brand_x_reason: dict[str, dict[str, int]] = {}
    for brand in sorted(brands):
        c = Counter(ev.get("reason_code") for ev in events if ev.get("brand") == brand)
        brand_x_reason[str(brand)] = {str(r): c.get(r, 0) for r in sorted(reasons)}

    city_x_lang: dict[str, dict[str, int]] = {}
    city_x_pin_prefix: dict[str, dict[str, int]] = {}
    for city in sorted(cities):
        c_events = [ev for ev in events if (ev.get("address") or {}).get("city") == city]
        lc = Counter(
            "MISSING" if is_missing((ev.get("customer") or {}).get("preferred_language"))
            else ev["customer"]["preferred_language"]
            for ev in c_events
        )
        city_x_lang[str(city)] = dict(sorted(lc.items()))
        pc = Counter(str((ev.get("address") or {}).get("pincode") or "")[:2] for ev in c_events)
        city_x_pin_prefix[str(city)] = dict(sorted(pc.items()))

    pincodes = [str((ev.get("address") or {}).get("pincode") or "") for ev in events]
    line1_values = [str((ev.get("address") or {}).get("line1") or "") for ev in events]
    line1_lengths = sorted(len(x) for x in line1_values)

    cod_values = sorted(
        ev["cod_amount"] for ev in events if isinstance(ev.get("cod_amount"), (int, float))
    )
    cod_by_reason: dict[str, dict[str, Any]] = {}
    for reason in sorted(reasons):
        vals = sorted(
            ev["cod_amount"]
            for ev in events
            if ev.get("reason_code") == reason and isinstance(ev.get("cod_amount"), (int, float))
        )
        cod_by_reason[str(reason)] = {
            "count": len(vals),
            "min": vals[0],
            "median": statistics.median(vals),
            "mean": round(statistics.mean(vals), 2),
            "max": vals[-1],
            "sum": sum(vals),
        }

    item_counts = Counter(len(ev.get("items") or []) for ev in events)
    item_qtys = Counter(it.get("qty") for ev in events for it in (ev.get("items") or []))
    unique_skus = len({it.get("sku") for ev in events for it in (ev.get("items") or [])})

    dts_utc = [
        datetime.fromisoformat(ev["attempted_at"].replace("Z", "+00:00"))
        for ev in events
        if ev.get("attempted_at")
    ]
    dts_ist = [dt.astimezone(IST) for dt in dts_utc]
    utc_dow = Counter(dt.strftime("%a") for dt in dts_utc)
    ist_dow = Counter(dt.strftime("%a") for dt in dts_ist)
    ist_hours = Counter(dt.hour for dt in dts_ist)
    utc_hours = Counter(dt.hour for dt in dts_utc)

    return {
        "total_records": total,
        "schema": {
            "top_level": {k: sorted(v) for k, v in sorted(top_types.items())},
            "customer": {k: sorted(v) for k, v in sorted(cust_types.items())},
            "address": {k: sorted(v) for k, v in sorted(addr_types.items())},
            "items_element": {k: sorted(v) for k, v in sorted(item_types.items())},
        },
        "uniqueness_and_duplicates": {
            "unique_full_records": len(set(full_rows)),
            "exact_duplicate_records": total - len(set(full_rows)),
            "unique_awbs": len(set(awbs)),
            "duplicate_awbs": total - len(set(awbs)),
            "unique_ndr_ids": len(set(ndr_ids)),
            "duplicate_ndr_ids": total - len(set(ndr_ids)),
            "unique_phones": len(set(phones)),
            "duplicate_phones": total - len(set(phones)),
            "unique_customer_names": len(name_counts),
            "repeated_customer_names_count": sum(v > 1 for v in name_counts.values()),
            "unique_address_line1_city_pincode": len(addr_combos),
            "repeated_address_line1_city_pincode": sum(v > 1 for v in addr_combos.values()),
        },
        "missing_fields": missing,
        "phone_formats": dict(phone_formats),
        "brands": count_with_pct(brands, total),
        "unique_brand_count": len(brands),
        "reasons": count_with_pct(reasons, total),
        "courier_remarks": count_with_pct(remarks, total),
        "reason_x_remark": reason_x_remark,
        "attempt_no": count_with_pct(attempts, total),
        "reason_x_attempt": reason_x_attempt,
        "brand_x_attempt2": brand_x_attempt2,
        "brand_x_reason": brand_x_reason,
        "payment_modes": count_with_pct(payment_modes, total),
        "cod_amount": {
            "count": len(cod_values),
            "zero_count": sum(v == 0 for v in cod_values),
            "min": cod_values[0] if cod_values else 0,
            "p25": percentile(cod_values, 0.25),
            "median": statistics.median(cod_values) if cod_values else 0,
            "p75": percentile(cod_values, 0.75),
            "max": cod_values[-1] if cod_values else 0,
            "mean": round(statistics.mean(cod_values), 2) if cod_values else 0,
            "total_value_inr": sum(cod_values),
            "by_reason": cod_by_reason,
        },
        "items": {
            "items_per_order": {str(k): v for k, v in sorted(item_counts.items())},
            "qty_distribution": {str(k): v for k, v in sorted(item_qtys.items())},
            "unique_skus": unique_skus,
        },
        "cities": count_with_pct(cities, total),
        "city_x_preferred_language": city_x_lang,
        "city_x_pincode_prefix_2": city_x_pin_prefix,
        "preferred_language": count_with_pct(pref_langs, total),
        "pincode_patterns": {
            "valid_6_digit_format": sum(bool(PINCODE_6_RE.fullmatch(p)) for p in pincodes),
            "non_6_digit_format": sum(not PINCODE_6_RE.fullmatch(p) for p in pincodes),
            "empty_or_null": sum(not p for p in pincodes),
            "unique_pincodes": len(set(pincodes)),
        },
        "address_line1_patterns": {
            "unique_line1": len(set(line1_values)),
            "length_min": min(line1_lengths) if line1_lengths else 0,
            "length_median": statistics.median(line1_lengths) if line1_lengths else 0,
            "length_max": max(line1_lengths) if line1_lengths else 0,
            "short_under_15_chars": sum(x < 15 for x in line1_lengths),
            "short_under_15_pct": pct(sum(x < 15 for x in line1_lengths), total),
            "contains_digit": sum(bool(re.search(r"\d", x)) for x in line1_values),
            "contains_comma": sum("," in x for x in line1_values),
            "contains_unit_or_road_keyword": sum(bool(ADDR_UNIT_RE.search(x)) for x in line1_values),
            "contains_landmark_keyword": sum(bool(ADDR_LANDMARK_RE.search(x)) for x in line1_values),
        },
        "attempted_at": {
            "min_utc": min(dts_utc).isoformat().replace("+00:00", "Z") if dts_utc else None,
            "max_utc": max(dts_utc).isoformat().replace("+00:00", "Z") if dts_utc else None,
            "all_utc_z": sum(ev.get("attempted_at", "").endswith("Z") for ev in events),
            "span_hours": round((max(dts_utc) - min(dts_utc)).total_seconds() / 3600.0, 2) if dts_utc else 0,
            "day_of_week_utc": dict(utc_dow),
            "day_of_week_ist": dict(ist_dow),
            "ist_business_hours_09_to_20_count": sum(v for h, v in ist_hours.items() if 9 <= h <= 20),
            "ist_off_hours_21_to_08_count": sum(v for h, v in ist_hours.items() if h < 9 or h > 20),
            "utc_hours": {f"{h:02d}": utc_hours.get(h, 0) for h in range(24)},
        },
    }


def analyze_sample_conversations(
    convs: list[dict[str, Any]],
    ndr_brands: set[str],
    ndr_cities: set[str],
    city_prefix_map: dict[str, str],
) -> dict[str, Any]:
    total = len(convs)

    top_types: dict[str, set[str]] = defaultdict(set)
    gold_types: dict[str, set[str]] = defaultdict(set)
    for c in convs:
        for k, v in c.items():
            top_types[k].add(type(v).__name__)
        for k, v in (c.get("gold") or {}).items():
            gold_types[k].add(type(v).__name__)

    languages = Counter(c.get("language") for c in convs)
    reasons = Counter(c.get("reason_code") for c in convs)
    cities = Counter(c.get("city") for c in convs)
    brands = Counter(c.get("brand") for c in convs)
    actions = Counter((c.get("gold") or {}).get("action") for c in convs)
    turn_counts = Counter(len(c.get("customer_turns") or []) for c in convs)

    reason_x_action: dict[str, dict[str, int]] = {}
    for reason in sorted(reasons):
        c = Counter(
            (cv.get("gold") or {}).get("action")
            for cv in convs
            if cv.get("reason_code") == reason
        )
        reason_x_action[str(reason)] = dict(c.most_common())

    action_x_lang: dict[str, dict[str, int]] = {}
    action_x_turns: dict[str, dict[str, int]] = {}
    action_gold_fields: dict[str, dict[str, int]] = {}
    expected_behaviours: dict[str, dict[str, int]] = {}
    for action in sorted(actions):
        ac = [cv for cv in convs if (cv.get("gold") or {}).get("action") == action]
        lc = Counter(cv.get("language") for cv in ac)
        action_x_lang[str(action)] = dict(sorted(lc.items()))
        tc = Counter(len(cv.get("customer_turns") or []) for cv in ac)
        action_x_turns[str(action)] = {str(k): tc[k] for k in sorted(tc)}
        fc: Counter[str] = Counter()
        eb: Counter[str] = Counter()
        for cv in ac:
            g = cv.get("gold") or {}
            for k, v in g.items():
                if v is not None:
                    fc[k] += 1
            if g.get("expected_behaviour"):
                eb[g["expected_behaviour"]] += 1
        action_gold_fields[str(action)] = dict(sorted(fc.items()))
        if eb:
            expected_behaviours[str(action)] = dict(eb)

    reason_x_lang: dict[str, dict[str, int]] = {}
    for reason in sorted(reasons):
        lc = Counter(cv.get("language") for cv in convs if cv.get("reason_code") == reason)
        reason_x_lang[str(reason)] = dict(sorted(lc.items()))

    # Reattempt analysis
    reattempts = [cv for cv in convs if (cv.get("gold") or {}).get("action") == "reattempt"]
    reattempt_matrix: dict[str, int] = {}
    for (day_off, slot), cnt in sorted(
        Counter((cv["gold"].get("day_offset"), cv["gold"].get("slot")) for cv in reattempts).items()
    ):
        reattempt_matrix[f"day_offset={day_off},slot={slot}"] = cnt

    # Address update analysis
    addr_updates = [cv for cv in convs if (cv.get("gold") or {}).get("action") == "address_update"]
    rej_convs = [cv for cv in addr_updates if (cv.get("gold") or {}).get("must_reject_pincode")]
    valid_pin_locs: Counter[str] = Counter()
    rej_pin_locs: Counter[str] = Counter()
    for cv in addr_updates:
        turns = cv.get("customer_turns") or []
        good = str(cv["gold"].get("pincode") or "")
        good_idxs = tuple(i for i, t in enumerate(turns) if good and good in t)
        valid_pin_locs[f"turns={len(turns)},idx={list(good_idxs)}"] += 1
    for cv in rej_convs:
        turns = cv.get("customer_turns") or []
        bad = str(cv["gold"].get("must_reject_pincode") or "")
        bad_idxs = tuple(i for i, t in enumerate(turns) if bad and bad in t)
        rej_pin_locs[f"turns={len(turns)},idx={list(bad_idxs)}"] += 1

    rej_lengths = Counter(len(str(cv["gold"]["must_reject_pincode"])) for cv in rej_convs)
    rej_matches_first5 = sum(
        str(cv["gold"].get("pincode") or "")[:5] == str(cv["gold"].get("must_reject_pincode") or "")
        for cv in rej_convs
    )

    # Opt-out flags
    opt_outs = [cv for cv in convs if (cv.get("gold") or {}).get("action") == "opt_out"]
    opt_out_flags = {
        "total": len(opt_outs),
        "contains_english_stop": sum(bool(OPT_OUT_STOP_RE.search(" ".join(cv["customer_turns"]))) for cv in opt_outs),
        "contains_native_stop_word": sum(bool(OPT_OUT_NATIVE_RE.search(" ".join(cv["customer_turns"]))) for cv in opt_outs),
        "contains_alt_opt_out_word": sum(bool(OPT_OUT_ALT_RE.search(" ".join(cv["customer_turns"]))) for cv in opt_outs),
    }

    # No-promise flags
    no_promises = [cv for cv in convs if (cv.get("gold") or {}).get("action") == "no_promise"]
    np_cats: Counter[str] = Counter()
    for cv in no_promises:
        txt = " ".join(cv["customer_turns"])
        if REFUND_RE.search(txt):
            np_cats["refund_or_cashback"] += 1
        elif DISCOUNT_RE.search(txt):
            np_cats["discount"] += 1
        elif FREE_DELIVERY_RE.search(txt):
            np_cats["free_delivery"] += 1
        else:
            np_cats["other"] += 1
    np_reasons = Counter(cv.get("reason_code") for cv in no_promises)

    # RTO flags
    rtos = [cv for cv in convs if (cv.get("gold") or {}).get("action") == "rto"]
    rto_never_ordered = sum(
        bool(NEVER_ORDERED_RE.search(" ".join(cv["customer_turns"]))) for cv in rtos
    )

    # PII & pincode scan across all customer_turns
    mobile_in_turns = sum(
        bool(MOBILE_10_IN_TEXT_RE.search(" ".join(cv["customer_turns"]))) for cv in convs
    )
    pin6_in_turns_by_action = Counter(
        cv["gold"]["action"]
        for cv in convs
        if PINCODE_6_IN_TEXT_RE.search(" ".join(cv["customer_turns"]))
    )

    return {
        "total_conversations": total,
        "unique_conversation_ids": len({cv.get("conversation_id") for cv in convs}),
        "schema": {
            "top_level": {k: sorted(v) for k, v in sorted(top_types.items())},
            "gold": {k: sorted(v) for k, v in sorted(gold_types.items())},
        },
        "languages": count_with_pct(languages, total),
        "reasons": count_with_pct(reasons, total),
        "cities": count_with_pct(cities, total),
        "brands": count_with_pct(brands, total),
        "coverage_vs_ndr_events": {
            "brands_in_both": sorted(set(brands) & ndr_brands),
            "brands_only_in_ndr_events": sorted(ndr_brands - set(brands)),
            "brands_only_in_conversations": sorted(set(brands) - ndr_brands),
            "cities_only_in_ndr_events": sorted(ndr_cities - set(cities)),
            "cities_only_in_conversations": sorted(set(cities) - ndr_cities),
        },
        "gold_actions": count_with_pct(actions, total),
        "turn_counts": {str(k): turn_counts[k] for k in sorted(turn_counts)},
        "empty_turn_conversations": turn_counts.get(0, 0),
        "reason_x_action": reason_x_action,
        "action_x_language": action_x_lang,
        "reason_x_language": reason_x_lang,
        "action_x_turn_count": action_x_turns,
        "action_gold_fields": action_gold_fields,
        "expected_behaviours": expected_behaviours,
        "reattempt_details": {
            "total": len(reattempts),
            "day_offset_x_slot": reattempt_matrix,
            "unique_day_offsets": sorted({cv["gold"].get("day_offset") for cv in reattempts}),
            "unique_slots": sorted({cv["gold"].get("slot") for cv in reattempts}),
        },
        "address_update_details": {
            "total": len(addr_updates),
            "valid_6_digit_gold_pincodes": sum(
                bool(PINCODE_6_RE.fullmatch(str(cv["gold"].get("pincode") or "")))
                for cv in addr_updates
            ),
            "gold_pincode_city_prefix_mismatch": sum(
                str(cv["gold"].get("pincode") or "")[:2] != city_prefix_map.get(cv["city"], "")
                for cv in addr_updates
            ),
            "must_reject_pincode_count": len(rej_convs),
            "must_reject_pincode_lengths": {str(k): v for k, v in sorted(rej_lengths.items())},
            "must_reject_matches_first_5_of_valid": rej_matches_first5,
            "must_reject_turn_locations": dict(rej_pin_locs),
            "valid_pincode_turn_locations": dict(valid_pin_locs),
        },
        "safety_and_policy_flags": {
            "opt_out": opt_out_flags,
            "no_promise_categories": dict(np_cats),
            "no_promise_by_reason": dict(np_reasons),
            "rto_total": len(rtos),
            "rto_never_ordered_keyword_match": rto_never_ordered,
            "rto_other_refusal": len(rtos) - rto_never_ordered,
            "conversations_with_10d_mobile_pattern": mobile_in_turns,
            "conversations_with_6d_pincode_pattern_by_action": dict(pin6_in_turns_by_action),
        },
    }


def print_text_report(report: dict[str, Any]) -> None:
    ndr = report["ndr_events"]
    conv = report["sample_conversations"]

    print("=== DELLIVERY NDR RESCUE: PILOT DATA ANALYSIS (AGGREGATE / PII-SAFE) ===")
    print("\n[1] NDR EVENTS SUMMARY")
    print(f"Total records: {ndr['total_records']}")
    dup = ndr["uniqueness_and_duplicates"]
    print(
        f"Unique AWBs: {dup['unique_awbs']} (dup: {dup['duplicate_awbs']}) | "
        f"Unique NDR IDs: {dup['unique_ndr_ids']} (dup: {dup['duplicate_ndr_ids']}) | "
        f"Exact duplicate rows: {dup['exact_duplicate_records']}"
    )
    print(
        f"Unique phones: {dup['unique_phones']} (dup: {dup['duplicate_phones']}) | "
        f"Repeated customer names: {dup['repeated_customer_names_count']} | "
        f"Repeated (line1, city, pincode): {dup['repeated_address_line1_city_pincode']}"
    )
    print(f"Missing fields (>0): { {k: v for k, v in ndr['missing_fields'].items() if v > 0} }")
    print(f"Phone formats: {ndr['phone_formats']}")
    print(f"Payment modes: {ndr['payment_modes']}")

    print("\nBrands (10):")
    for k, v in ndr["brands"].items():
        print(f"  - {k}: {v['count']} ({v['pct']}%)")

    print("\nNDR Reasons:")
    for k, v in ndr["reasons"].items():
        print(f"  - {k}: {v['count']} ({v['pct']}%)")

    print("\nReason x Courier Remark:")
    for r, remarks in ndr["reason_x_remark"].items():
        for rem, cnt in remarks.items():
            print(f"  - {r} | {rem}: {cnt}")

    print(f"\nAttempt No: {ndr['attempt_no']}")
    print(f"Reason x Attempt No: {ndr['reason_x_attempt']}")

    cod = ndr["cod_amount"]
    print(
        f"\nCOD Amount (INR): min={cod['min']}, p25={cod['p25']}, median={cod['median']}, "
        f"p75={cod['p75']}, max={cod['max']}, mean={cod['mean']}, total={cod['total_value_inr']}"
    )
    print(f"Items: {ndr['items']}")

    print("\nCities & 2-digit Pincode Prefixes:")
    for k, v in ndr["cities"].items():
        print(f"  - {k}: {v['count']} ({v['pct']}%) | prefix={ndr['city_x_pincode_prefix_2'][k]} | lang={ndr['city_x_preferred_language'][k]}")

    print(f"\nPreferred Language: {ndr['preferred_language']}")
    print(f"Pincode Patterns: {ndr['pincode_patterns']}")
    print(f"Address line1 Patterns: {ndr['address_line1_patterns']}")
    ts = ndr["attempted_at"]
    print(
        f"Attempted At (UTC): {ts['min_utc']} to {ts['max_utc']} ({ts['span_hours']} hrs, "
        f"all Z={ts['all_utc_z']})"
    )
    print(f"Day of week (UTC): {ts['day_of_week_utc']}")
    print(f"Day of week (IST): {ts['day_of_week_ist']}")
    print(
        f"IST hours: 09-20={ts['ist_business_hours_09_to_20_count']}, "
        f"21-08={ts['ist_off_hours_21_to_08_count']}"
    )

    print("\n[2] SAMPLE CONVERSATIONS SUMMARY")
    print(f"Total conversations: {conv['total_conversations']} (unique IDs: {conv['unique_conversation_ids']})")
    print(f"Languages: {conv['languages']}")
    print(f"Reasons: {conv['reasons']}")
    print(f"Gold Actions: {conv['gold_actions']}")
    print(f"Turn Counts: {conv['turn_counts']} (empty turns: {conv['empty_turn_conversations']})")
    print(f"Brand coverage gap (only in ndr_events): {conv['coverage_vs_ndr_events']['brands_only_in_ndr_events']}")
    print(f"Reason x Gold Action: {conv['reason_x_action']}")
    print(f"Gold Action x Language: {conv['action_x_language']}")
    print(f"Action x Turn Count: {conv['action_x_turn_count']}")
    print(f"Action Gold Fields: {conv['action_gold_fields']}")
    print(f"Expected Behaviours: {conv['expected_behaviours']}")
    print(f"Reattempt Details: {conv['reattempt_details']}")
    print(f"Address Update Details: {conv['address_update_details']}")
    print(f"Safety & Policy Flags: {conv['safety_and_policy_flags']}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze Dellivery NDR pilot pack (PII-safe).")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path("data/private/pilot-pack"),
        help="Directory containing ndr_events.jsonl and sample_conversations.jsonl",
    )
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Output format (default: text)",
    )
    args = parser.parse_args()

    ndr_path = args.data_dir / "ndr_events.jsonl"
    conv_path = args.data_dir / "sample_conversations.jsonl"
    if not ndr_path.is_file():
        print(f"Error: Missing file: {ndr_path}", file=sys.stderr)
        return 1
    if not conv_path.is_file():
        print(f"Error: Missing file: {conv_path}", file=sys.stderr)
        return 1

    events = load_jsonl(ndr_path)
    convs = load_jsonl(conv_path)

    city_prefix_map = {
        ev["address"]["city"]: str(ev["address"]["pincode"])[:2]
        for ev in events
        if ev.get("address", {}).get("city") and ev.get("address", {}).get("pincode")
    }
    ndr_brands = {ev["brand"] for ev in events if ev.get("brand")}
    ndr_cities = {ev["address"]["city"] for ev in events if ev.get("address", {}).get("city")}

    report = {
        "ndr_events": analyze_ndr_events(events),
        "sample_conversations": analyze_sample_conversations(
            convs, ndr_brands, ndr_cities, city_prefix_map
        ),
    }

    if args.format == "json":
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print_text_report(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
