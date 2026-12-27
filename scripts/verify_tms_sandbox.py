"""Opt-in live Dellivery TMS sandbox contract verifier (Phase 1.5).

Safety & privacy guarantees:
  - Requires explicit ``--confirm-live`` CLI flag; never imported by app or pytest.
  - Bootstraps ONE fresh disposable synthetic tenant via ``POST /v1/sandbox/tenants``.
  - Never uses production credentials, existing customer tenants, or pilot-pack data.
  - Operates exclusively on disposable synthetic NDRs/shipments created in that tenant.
  - Uses the shared Phase 1.2 rolling-window rate limiter (26 req / 60s / key) and
    enforces a strict total live request ceiling (30 requests).
  - Outputs **schema shapes only** (field names, value types, HTTP status codes, and
    safe booleans/counts). Never prints, logs, or writes API keys, Authorization
    headers, AWBs, NDR IDs, Idempotency-Keys, URLs, customer values, or raw bodies.

Usage (PowerShell):
    .\\backend\\.venv\\Scripts\\python.exe scripts/verify_tms_sandbox.py --confirm-live
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.tms.config import DEFAULT_TMS_BASE_URL  # noqa: E402
from app.services.tms.rate_limiter import RateLimiterConfig, RollingWindowRateLimiter  # noqa: E402
from app.services.tms.retry import parse_retry_after  # noqa: E402

IST_TZ = timezone(timedelta(hours=5, minutes=30), name="IST")
MAX_LIVE_REQUESTS = 30
RETRYABLE_READ_STATUSES = {429, 500, 502, 503, 504}


def _next_valid_ist_date(offset_days: int = 1) -> date:
    """Return a valid today..+3 day IST calendar date skipping Sunday."""
    today_ist = datetime.now(timezone.utc).astimezone(IST_TZ).date()
    candidate = today_ist + timedelta(days=offset_days)
    if candidate.weekday() == 6:
        candidate = candidate + timedelta(days=1)
    if (candidate - today_ist).days > 3:
        candidate = today_ist
        if candidate.weekday() == 6:
            candidate = today_ist + timedelta(days=1)
    return candidate


def _describe_shape(value: Any, *, depth: int = 0) -> Any:
    """Convert any JSON value into a value-free, PII-free schema shape descriptor."""
    if depth > 5:
        return "<max_depth>"
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        if value == "":
            return "str(empty)"
        if value.startswith(("http://", "https://")):
            return "str(url)"
        return "str"
    if isinstance(value, list):
        if not value:
            return "list(empty)"
        dict_items = [x for x in value if isinstance(x, dict)]
        if dict_items and len(dict_items) == len(value):
            merged: dict[str, Any] = {}
            for item in dict_items:
                for k, v in item.items():
                    s = _describe_shape(v, depth=depth + 1)
                    if k not in merged:
                        merged[k] = s
                    elif merged[k] != s:
                        merged[k] = f"{merged[k]}|{s}" if isinstance(merged[k], str) and isinstance(s, str) else "mixed"
            return {"type": "list[dict]", "len": len(value), "item_shape": dict(sorted(merged.items()))}
        types = sorted({str(type(x).__name__) for x in value})
        return {"type": f"list[{','.join(types)}]", "len": len(value)}
    if isinstance(value, dict):
        return {k: _describe_shape(v, depth=depth + 1) for k, v in sorted(value.items())}
    return type(value).__name__


def _classify_retry_after(header_value: str | None) -> str:
    if not header_value:
        return "absent"
    stripped = header_value.strip()
    if not stripped:
        return "blank"
    try:
        float(stripped)
    except ValueError:
        return "http_date" if parse_retry_after(stripped) is not None else "unparseable"
    return "numeric"


def _find_url_keys(value: Any, prefix: str = "") -> list[str]:
    """Return key paths whose value looks like an HTTP URL without revealing the URL."""
    found: list[str] = []
    if isinstance(value, dict):
        for k, v in sorted(value.items()):
            path = f"{prefix}.{k}" if prefix else k
            if isinstance(v, str) and v.startswith(("http://", "https://")):
                found.append(path)
            elif isinstance(v, (dict, list)):
                found.extend(_find_url_keys(v, path))
    elif isinstance(value, list):
        for idx, item in enumerate(value[:5]):
            found.extend(_find_url_keys(item, f"{prefix}[{idx}]"))
    return found


def _extract_api_key(data: Any) -> str | None:
    if not isinstance(data, dict):
        return None
    for candidate in ("api_key", "key", "token", "tms_api_key", "bearer_token"):
        val = data.get(candidate)
        if isinstance(val, str) and val.strip():
            return val.strip()
    nested = data.get("tenant")
    if isinstance(nested, dict):
        return _extract_api_key(nested)
    return None


def _extract_awb(data: Any) -> str | None:
    if not isinstance(data, dict):
        return None
    val = data.get("awb")
    if isinstance(val, str) and val.strip():
        return val.strip()
    for nested_key in ("shipment", "ndr", "data"):
        nested = data.get(nested_key)
        if isinstance(nested, dict):
            found = _extract_awb(nested)
            if found:
                return found
    return None


def _safe_json(resp: httpx.Response) -> tuple[bool, Any]:
    if resp.status_code == 204 or not resp.content:
        return True, None
    try:
        return True, resp.json()
    except ValueError:
        return False, None


class ProbeRunner:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.limiter = RollingWindowRateLimiter(
            RateLimiterConfig(max_requests=26, window_seconds=60.0)
        )
        self.request_count = 0
        self.rate_limit_events: list[dict[str, Any]] = []
        self.client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(15.0, connect=5.0, read=12.0),
            follow_redirects=False,
        )

    async def aclose(self) -> None:
        await self.client.aclose()

    async def send(
        self,
        method: str,
        path: str,
        *,
        api_key: str | None = None,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        retry_transient: bool = False,
    ) -> tuple[httpx.Response, bool, Any]:
        headers: dict[str, str] = {"Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        max_tries = 3 if retry_transient else 1
        for attempt in range(1, max_tries + 1):
            if self.request_count >= MAX_LIVE_REQUESTS:
                raise RuntimeError(f"Live request cap ({MAX_LIVE_REQUESTS}) reached.")
            await self.limiter.acquire()
            self.request_count += 1
            resp = await self.client.request(
                method,
                path,
                params=params,
                json=json_body,
                headers=headers,
            )
            if resp.status_code == 429:
                ra = resp.headers.get("Retry-After")
                self.rate_limit_events.append(
                    {
                        "retry_after_format": _classify_retry_after(ra),
                        "attempt": attempt,
                    }
                )
            if attempt < max_tries and resp.status_code in RETRYABLE_READ_STATUSES:
                delay = parse_retry_after(resp.headers.get("Retry-After"))
                if delay is None:
                    delay = float(attempt)
                await asyncio.sleep(min(delay, 10.0))
                continue
            is_json, parsed = _safe_json(resp)
            return resp, is_json, parsed
        raise AssertionError("unreachable")


def _record(resp: httpx.Response, is_json: bool, parsed: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "status_code": resp.status_code,
        "content_type": resp.headers.get("content-type", "").split(";")[0].strip() or "absent",
        "is_valid_json": is_json,
        "retry_after_format": _classify_retry_after(resp.headers.get("Retry-After")),
        "shape": _describe_shape(parsed) if is_json else "non_json",
    }
    return out


async def run_verification(base_url: str) -> dict[str, Any]:
    report: dict[str, Any] = {
        "base_url": base_url,
        "verified_at_utc": datetime.now(timezone.utc).isoformat(),
        "tenant_mode": "fresh_disposable_synthetic",
        "checks": {},
        "unverified_notes": [],
    }
    runner = ProbeRunner(base_url)
    try:
        # 1. Bootstrap one disposable synthetic tenant.
        tenant_name = f"ndr-verify-{uuid.uuid4().hex[:8]}"
        t_resp, t_json, t_data = await runner.send(
            "POST",
            "/v1/sandbox/tenants",
            json_body={"name": tenant_name},
        )
        report["checks"]["sandbox_tenant_create"] = _record(t_resp, t_json, t_data)
        api_key = _extract_api_key(t_data)
        if not (200 <= t_resp.status_code < 300) or not api_key:
            report["unverified_notes"].append(
                "Could not bootstrap disposable tenant or locate api_key field; stopped."
            )
            return report

        # 2. Create 3 isolated synthetic NDRs.
        awbs: list[str] = []
        ndr_specs = [
            {"reason_code": "ADDRESS_ISSUE", "language": "en", "customer_name": "Synthetic User A"},
            {"reason_code": "COD_NOT_READY", "language": "hi", "customer_name": "Synthetic User B"},
            {"reason_code": "CUSTOMER_REFUSED", "language": "en", "customer_name": "Synthetic User C"},
        ]
        ndr_create_records: list[dict[str, Any]] = []
        for spec in ndr_specs:
            r, ok, data = await runner.send(
                "POST",
                "/v1/sandbox/ndr",
                api_key=api_key,
                json_body=spec,
                retry_transient=True,
            )
            ndr_create_records.append(_record(r, ok, data))
            awb = _extract_awb(data)
            if awb:
                awbs.append(awb)
        report["checks"]["sandbox_ndr_create"] = ndr_create_records
        if len(awbs) < 3:
            report["unverified_notes"].append(
                f"Expected 3 synthetic AWBs from /v1/sandbox/ndr, extracted {len(awbs)}."
            )
            return report

        awb_1, awb_2, awb_3 = awbs[0], awbs[1], awbs[2]

        # 3. Read checks: GET /v1/ndr (open, per_page=1 pagination, awb filter, closed).
        r, ok, ndr_open = await runner.send(
            "GET",
            "/v1/ndr",
            api_key=api_key,
            params={"status": "open", "page": 1, "per_page": 50},
            retry_transient=True,
        )
        open_rec = _record(r, ok, ndr_open)
        if isinstance(ndr_open, dict):
            open_rec["has_next_page_key"] = "next_page" in ndr_open
            open_rec["next_page_type"] = _describe_shape(ndr_open.get("next_page")) if "next_page" in ndr_open else "absent"
            open_rec["list_keys_present"] = [
                k for k, v in ndr_open.items() if isinstance(v, list)
            ]
        report["checks"]["get_ndr_open"] = open_rec

        r, ok, ndr_pg1 = await runner.send(
            "GET",
            "/v1/ndr",
            api_key=api_key,
            params={"status": "open", "page": 1, "per_page": 1},
            retry_transient=True,
        )
        pg1_rec = _record(r, ok, ndr_pg1)
        if isinstance(ndr_pg1, dict) and "next_page" in ndr_pg1:
            pg1_rec["next_page_type"] = _describe_shape(ndr_pg1.get("next_page"))
            pg1_rec["next_page_is_null"] = ndr_pg1.get("next_page") is None
            pg1_rec["next_page_equals_2"] = ndr_pg1.get("next_page") == 2
        report["checks"]["get_ndr_open_per_page_1"] = pg1_rec

        r, ok, ndr_awb = await runner.send(
            "GET",
            "/v1/ndr",
            api_key=api_key,
            params={"status": "open", "page": 1, "per_page": 50, "awb": awb_1},
            retry_transient=True,
        )
        awb_rec = _record(r, ok, ndr_awb)
        if isinstance(ndr_awb, dict):
            for k, v in ndr_awb.items():
                if isinstance(v, list):
                    awb_rec["filtered_item_count"] = len(v)
                    awb_rec["exact_single_match"] = len(v) == 1 and isinstance(v[0], dict) and v[0].get("awb") == awb_1
                    break
        elif isinstance(ndr_awb, list):
            awb_rec["filtered_item_count"] = len(ndr_awb)
            awb_rec["exact_single_match"] = len(ndr_awb) == 1 and isinstance(ndr_awb[0], dict) and ndr_awb[0].get("awb") == awb_1
        report["checks"]["get_ndr_awb_filter"] = awb_rec

        r, ok, ndr_closed = await runner.send(
            "GET",
            "/v1/ndr",
            api_key=api_key,
            params={"status": "closed", "page": 1, "per_page": 50},
            retry_transient=True,
        )
        report["checks"]["get_ndr_closed"] = _record(r, ok, ndr_closed)

        # 4. Shipment baseline read.
        r, ok, ship_1_before = await runner.send(
            "GET",
            f"/v1/shipments/{awb_1}",
            api_key=api_key,
            retry_transient=True,
        )
        report["checks"]["get_shipment_baseline"] = _record(r, ok, ship_1_before)
        tl_before = len(ship_1_before.get("timeline", [])) if isinstance(ship_1_before, dict) and isinstance(ship_1_before.get("timeline"), list) else None

        # 5. Pincode checks (common serviceable vs unlikely pincode).
        r_p1, ok_p1, pin_valid = await runner.send(
            "GET",
            "/v1/pincodes/400001",
            api_key=api_key,
            retry_transient=True,
        )
        p1_rec = _record(r_p1, ok_p1, pin_valid)
        if isinstance(pin_valid, dict) and isinstance(pin_valid.get("serviceable"), bool):
            p1_rec["serviceable_bool_value"] = pin_valid["serviceable"]
        report["checks"]["get_pincode_400001"] = p1_rec

        r_p2, ok_p2, pin_bad = await runner.send(
            "GET",
            "/v1/pincodes/999999",
            api_key=api_key,
            retry_transient=True,
        )
        p2_rec = _record(r_p2, ok_p2, pin_bad)
        if isinstance(pin_bad, dict) and isinstance(pin_bad.get("serviceable"), bool):
            p2_rec["serviceable_bool_value"] = pin_bad["serviceable"]
        report["checks"]["get_pincode_999999"] = p2_rec

        # 6. Write: reattempt + idempotency replay + idempotency mismatch + reschedule.
        d1 = _next_valid_ist_date(1).isoformat()
        d2 = _next_valid_ist_date(2).isoformat()
        k1 = f"probe-reattempt-{uuid.uuid4().hex[:12]}"
        k2 = f"probe-reschedule-{uuid.uuid4().hex[:12]}"
        body_1 = {"date": d1, "slot": "morning", "note": "Synthetic probe 1"}

        r1, ok1, data1 = await runner.send(
            "POST",
            f"/v1/shipments/{awb_1}/reattempt",
            api_key=api_key,
            json_body=body_1,
            idempotency_key=k1,
        )
        report["checks"]["write_reattempt_initial"] = _record(r1, ok1, data1)

        r_rep, ok_rep, data_rep = await runner.send(
            "POST",
            f"/v1/shipments/{awb_1}/reattempt",
            api_key=api_key,
            json_body=body_1,
            idempotency_key=k1,
        )
        rep_rec = _record(r_rep, ok_rep, data_rep)
        rep_rec["same_status_as_initial"] = r_rep.status_code == r1.status_code
        rep_rec["same_json_as_initial"] = (ok1 and ok_rep and data_rep == data1)
        rep_rec["same_shape_as_initial"] = rep_rec["shape"] == report["checks"]["write_reattempt_initial"]["shape"]
        report["checks"]["write_reattempt_idempotency_replay"] = rep_rec

        r_mis, ok_mis, data_mis = await runner.send(
            "POST",
            f"/v1/shipments/{awb_1}/reattempt",
            api_key=api_key,
            json_body={"date": d1, "slot": "evening", "note": "Synthetic mismatch probe"},
            idempotency_key=k1,
        )
        mis_rec = _record(r_mis, ok_mis, data_mis)
        mis_rec["same_json_as_initial"] = (ok1 and ok_mis and data_mis == data1)
        report["checks"]["write_reattempt_idempotency_mismatch"] = mis_rec

        r_res, ok_res, data_res = await runner.send(
            "POST",
            f"/v1/shipments/{awb_1}/reattempt",
            api_key=api_key,
            json_body={"date": d2, "slot": "afternoon", "note": "Synthetic reschedule probe"},
            idempotency_key=k2,
        )
        report["checks"]["write_reattempt_reschedule_new_key"] = _record(r_res, ok_res, data_res)

        # 7. Write: address update on awb_1.
        r_addr, ok_addr, data_addr = await runner.send(
            "POST",
            f"/v1/shipments/{awb_1}/address",
            api_key=api_key,
            json_body={
                "line1": "Flat 101 Synthetic Tower",
                "landmark": "Near Test Garden",
                "city": "Mumbai",
                "pincode": "400001",
            },
            idempotency_key=f"probe-addr-{uuid.uuid4().hex[:12]}",
        )
        report["checks"]["write_address"] = _record(r_addr, ok_addr, data_addr)

        # 8. Write: payment-mode on awb_2 (check for URL keys WITHOUT printing URLs!).
        r_pay, ok_pay, data_pay = await runner.send(
            "POST",
            f"/v1/shipments/{awb_2}/payment-mode",
            api_key=api_key,
            json_body={"mode": "prepaid"},
            idempotency_key=f"probe-pay-{uuid.uuid4().hex[:12]}",
        )
        pay_rec = _record(r_pay, ok_pay, data_pay)
        pay_rec["url_key_paths"] = _find_url_keys(data_pay) if ok_pay else []
        report["checks"]["write_payment_mode"] = pay_rec

        # 9. Write: RTO (isolated on awb_3).
        r_rto, ok_rto, data_rto = await runner.send(
            "POST",
            f"/v1/shipments/{awb_3}/rto",
            api_key=api_key,
            json_body={"reason": "Synthetic refusal verification"},
            idempotency_key=f"probe-rto-{uuid.uuid4().hex[:12]}",
        )
        report["checks"]["write_rto"] = _record(r_rto, ok_rto, data_rto)

        # 10. Write: Opt-out (isolated on awb_3).
        r_opt, ok_opt, data_opt = await runner.send(
            "POST",
            f"/v1/shipments/{awb_3}/opt-out",
            api_key=api_key,
            json_body={},
            idempotency_key=f"probe-opt-{uuid.uuid4().hex[:12]}",
        )
        report["checks"]["write_opt_out"] = _record(r_opt, ok_opt, data_opt)

        # 11. Post-write shipment inspections (shapes, timeline deltas, changed top-level key names).
        r_s1, ok_s1, ship_1_after = await runner.send("GET", f"/v1/shipments/{awb_1}", api_key=api_key, retry_transient=True)
        s1_rec = _record(r_s1, ok_s1, ship_1_after)
        if isinstance(ship_1_after, dict) and isinstance(ship_1_after.get("timeline"), list):
            s1_rec["timeline_len_before"] = tl_before
            s1_rec["timeline_len_after"] = len(ship_1_after["timeline"])
        if isinstance(ship_1_before, dict) and isinstance(ship_1_after, dict):
            s1_rec["changed_top_level_keys"] = sorted(
                k for k in set(ship_1_before) | set(ship_1_after)
                if ship_1_before.get(k) != ship_1_after.get(k)
            )
        report["checks"]["get_shipment_1_after_writes"] = s1_rec

        r_s2, ok_s2, ship_2_after = await runner.send("GET", f"/v1/shipments/{awb_2}", api_key=api_key, retry_transient=True)
        report["checks"]["get_shipment_2_after_payment"] = _record(r_s2, ok_s2, ship_2_after)

        r_s3, ok_s3, ship_3_after = await runner.send("GET", f"/v1/shipments/{awb_3}", api_key=api_key, retry_transient=True)
        s3_rec = _record(r_s3, ok_s3, ship_3_after)
        if isinstance(ship_3_after, dict):
            # Surface boolean flags only (e.g. opted_out) without raw strings/PII.
            s3_rec["bool_flags"] = {
                k: v for k, v in sorted(ship_3_after.items()) if isinstance(v, bool)
            }
        report["checks"]["get_shipment_3_after_rto_opt_out"] = s3_rec

        # 12. Optional non-2xx check on unknown shipment (404 shape).
        r_404, ok_404, data_404 = await runner.send(
            "GET",
            f"/v1/shipments/NONEXISTENT{uuid.uuid4().hex[:6].upper()}",
            api_key=api_key,
            retry_transient=False,
        )
        report["checks"]["get_shipment_404"] = _record(r_404, ok_404, data_404)

    finally:
        report["total_live_requests"] = runner.request_count
        report["rate_limit_events"] = runner.rate_limit_events
        await runner.aclose()

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Opt-in live TMS sandbox contract verifier.")
    parser.add_argument(
        "--confirm-live",
        action="store_true",
        help="Required confirmation to create a disposable synthetic tenant and run live checks.",
    )
    parser.add_argument(
        "--base-url",
        default=DEFAULT_TMS_BASE_URL,
        help="TMS sandbox base URL.",
    )
    args = parser.parse_args()
    if not args.confirm_live:
        print("Refusing to make live requests without --confirm-live.", file=sys.stderr)
        return 2

    report = asyncio.run(run_verification(args.base_url))
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
