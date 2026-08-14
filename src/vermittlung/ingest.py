"""Phase 1 — drain queued deliveries and poll each adapter through one writer."""

from __future__ import annotations

import logging
from collections.abc import Mapping

from vermittlung.adapters.protocol import Adapter
from vermittlung.exceptions import AdapterError
from vermittlung.store import Store

log = logging.getLogger(__name__)


def ingest_all(store: Store, adapters: Mapping[str, Adapter]) -> int:
    """Webhook and sweep produce identical rows: both call Adapter then Store.ingest."""
    inserted = 0
    for adapter in adapters.values():
        inserted += ingest_adapter(store, adapter)
    return inserted


def ingest_adapter(store: Store, adapter: Adapter) -> int:
    queued = 0
    for delivery in store.pending_deliveries(adapter.name):
        try:
            observations = adapter.receive(delivery.payload)
        except (AdapterError, ValueError) as exc:
            log.warning("retaining delivery for %s: %s", adapter.name, exc)
            continue
        queued += store.ingest_delivery(delivery, observations, source=adapter.name)

    cursor = store.cursor(adapter.name)
    try:
        observations, new_cursor = adapter.poll(cursor)
    except AdapterError as exc:
        log.warning("poll failed for %s: %s", adapter.name, exc)
        return queued
    # Cursors advance only after their observations commit.
    polled = store.ingest(observations, source=adapter.name, new_cursor=new_cursor)
    return queued + polled
