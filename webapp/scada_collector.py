"""Retrying background ingestion for the cloud SCADA history."""

from __future__ import annotations

import threading
import time

import pandas as pd

from webapp.providers.scada import (
    DEFAULT_DB_PATH,
    fetch_logger_history,
    fetch_scada_snapshot,
    record_collector_attempt,
    record_history,
    record_snapshot,
)


class ScadaCollector:
    """Keep pulling cloud/logger data while the Streamlit process is alive."""

    def __init__(self, interval_seconds: int = 60) -> None:
        self.interval_seconds = max(30, interval_seconds)
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="scada-disk-collector", daemon=True
        )
        self._thread.start()

    def _run(self) -> None:
        retry_delay = self.interval_seconds
        while not self._stop.is_set():
            try:
                retry_delay = self._collect_once(retry_delay)
            except Exception as error:
                # Keep the worker alive even if the database or a status update
                # fails unexpectedly; a later attempt may succeed.
                try:
                    record_collector_attempt(f"collector: {error}", DEFAULT_DB_PATH)
                except Exception:
                    pass
                retry_delay = min(max(self.interval_seconds, retry_delay * 2), 300)
            self._stop.wait(retry_delay)

    def _collect_once(self, retry_delay: int) -> int:
        rows_written = 0
        errors = []
        try:
            # Keep finite source readings for history charts, including
            # slightly out-of-range values which the UI should not hide.
            frame = fetch_logger_history(timeout=45, mask_invalid_power=False)
            if frame.empty:
                raise ValueError("Cloud logger returned an empty history")
            rows_written = record_history(frame, DEFAULT_DB_PATH)
        except Exception as error:
            errors.append(f"cloud logger: {error}")

        # The live sheet can still provide the newest observation if the
        # logger export is temporarily unavailable.
        try:
            snapshot = fetch_scada_snapshot(timeout=20)
            rows_written += record_snapshot(snapshot, DEFAULT_DB_PATH)
        except Exception as error:
            errors.append(f"Google Sheet: {error}")

        if errors:
            record_collector_attempt("; ".join(errors), DEFAULT_DB_PATH)
            # A secondary source failure must not slow a healthy cloud feed.
            if rows_written > 0:
                return self.interval_seconds
            return min(max(self.interval_seconds, retry_delay * 2), 300)
        if rows_written == 0:
            # Re-downloading an unchanged CSV is normal between SCADA updates.
            record_collector_attempt(None, DEFAULT_DB_PATH)
        return self.interval_seconds

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=2)
