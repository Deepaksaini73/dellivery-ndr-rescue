"""Low-cardinality, PII-free in-process operational telemetry counters (GAP-14).

Strict privacy invariant:
    - Methods accept NO raw strings, phone numbers, messages, AWBs, or API keys.
    - Only integer counters are tracked and exposed.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass


@dataclass(frozen=True)
class OpsTelemetrySnapshot:
    tms_errors: int
    tms_429_responses: int
    tms_5xx_responses: int
    gemini_errors: int
    gemini_fallbacks: int
    stop_processing_failures: int
    cleanup_runs: int
    cleanup_failures: int
    cleanup_deleted_sessions: int
    cleanup_cleared_eval_keys: int
    cleanup_deleted_rate_limit_buckets: int


class OpsTelemetryCounters:
    """Thread-safe integer counter registry with zero high-cardinality labels."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._tms_errors = 0
            self._tms_429 = 0
            self._tms_5xx = 0
            self._gemini_errors = 0
            self._gemini_fallbacks = 0
            self._stop_failures = 0
            self._cleanup_runs = 0
            self._cleanup_failures = 0
            self._cleanup_sessions = 0
            self._cleanup_eval_keys = 0
            self._cleanup_buckets = 0

    def record_tms_429(self) -> None:
        with self._lock:
            self._tms_429 += 1
            self._tms_errors += 1

    def record_tms_5xx(self) -> None:
        with self._lock:
            self._tms_5xx += 1
            self._tms_errors += 1

    def record_tms_error(self) -> None:
        with self._lock:
            self._tms_errors += 1

    def record_gemini_error(self) -> None:
        with self._lock:
            self._gemini_errors += 1

    def record_gemini_fallback(self) -> None:
        with self._lock:
            self._gemini_fallbacks += 1

    def record_stop_failure(self) -> None:
        with self._lock:
            self._stop_failures += 1

    def record_cleanup_result(
        self,
        *,
        deleted_sessions: int = 0,
        cleared_eval_keys: int = 0,
        deleted_buckets: int = 0,
    ) -> None:
        with self._lock:
            self._cleanup_runs += 1
            self._cleanup_sessions += max(0, int(deleted_sessions))
            self._cleanup_eval_keys += max(0, int(cleared_eval_keys))
            self._cleanup_buckets += max(0, int(deleted_buckets))

    def record_cleanup_failure(self) -> None:
        with self._lock:
            self._cleanup_failures += 1

    def snapshot(self) -> OpsTelemetrySnapshot:
        with self._lock:
            return OpsTelemetrySnapshot(
                tms_errors=self._tms_errors,
                tms_429_responses=self._tms_429,
                tms_5xx_responses=self._tms_5xx,
                gemini_errors=self._gemini_errors,
                gemini_fallbacks=self._gemini_fallbacks,
                stop_processing_failures=self._stop_failures,
                cleanup_runs=self._cleanup_runs,
                cleanup_failures=self._cleanup_failures,
                cleanup_deleted_sessions=self._cleanup_sessions,
                cleanup_cleared_eval_keys=self._cleanup_eval_keys,
                cleanup_deleted_rate_limit_buckets=self._cleanup_buckets,
            )


ops_telemetry = OpsTelemetryCounters()
