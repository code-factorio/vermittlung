"""Persistence. Derived quantities are computed here, never written as flags."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator
from pathlib import Path

from vermittlung.clock import Clock, now_ts
from vermittlung.db import connect, init_schema
from vermittlung.effects import idempotency_key
from vermittlung.models import (
    VOCABULARY_V1,
    Case,
    Classification,
    ClassificationDraft,
    DirtyCase,
    Effect,
    EffectDraft,
    EffectKind,
    EffectStatus,
    IncomingObservation,
    Kind,
    LabelOrigin,
    Observation,
)


class Store:
    """Single-writer SQLite store for bus state."""

    def __init__(self, path: Path, *, clock: Clock = now_ts) -> None:
        self.path = path
        self.clock = clock
        conn = connect(path)
        try:
            init_schema(conn)
        finally:
            conn.close()

    def connect(self) -> sqlite3.Connection:
        return connect(self.path)

    def enqueue_delivery(self, source: str, payload: bytes) -> int:
        conn = self.connect()
        try:
            cur = conn.execute(
                "insert into deliveries (source, payload, received_at) values (?, ?, ?)",
                (source, payload, self.clock()),
            )
            return int(cur.lastrowid)
        finally:
            conn.close()

    def drain_deliveries(self, source: str) -> list[bytes]:
        """Return and delete queued webhook bodies for one source."""
        conn = self.connect()
        try:
            conn.execute("begin immediate")
            rows = conn.execute(
                "select id, payload from deliveries where source = ? order by id",
                (source,),
            ).fetchall()
            if rows:
                ids = [row["id"] for row in rows]
                conn.execute(
                    f"delete from deliveries where id in ({','.join('?' * len(ids))})",
                    ids,
                )
            conn.execute("commit")
            return [bytes(row["payload"]) for row in rows]
        except Exception:
            conn.execute("rollback")
            raise
        finally:
            conn.close()

    def cursor(self, source: str) -> str | None:
        conn = self.connect()
        try:
            row = conn.execute(
                "select cursor from source_cursors where source = ?",
                (source,),
            ).fetchone()
            return None if row is None else str(row["cursor"])
        finally:
            conn.close()

    def ingest(
        self,
        incoming: Iterable[IncomingObservation],
        *,
        source: str,
        new_cursor: str | None,
    ) -> int:
        """Insert observations, then advance the cursor. That order is load-bearing."""
        incoming = list(incoming)
        conn = self.connect()
        inserted = 0
        try:
            conn.execute("begin immediate")
            echo_refs = _known_echo_refs(conn, incoming)
            for item in incoming:
                case_id = _upsert_case(conn, item)
                echo = item.echo or item.external_id in echo_refs
                cur = conn.execute(
                    """
                    insert or ignore into observations
                      (case_id, source, external_id, payload, has_prose,
                       observed_at, ingested_at, echo)
                    values (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        case_id,
                        item.source,
                        item.external_id,
                        item.payload,
                        1 if item.has_prose else 0,
                        item.observed_at,
                        self.clock(),
                        1 if echo else 0,
                    ),
                )
                inserted += cur.rowcount
            if new_cursor is not None:
                conn.execute(
                    """
                    insert into source_cursors (source, cursor, updated_at)
                    values (?, ?, ?)
                    on conflict (source) do update set
                      cursor = excluded.cursor,
                      updated_at = excluded.updated_at
                    """,
                    (source, new_cursor, self.clock()),
                )
            conn.execute("commit")
            return inserted
        except Exception:
            conn.execute("rollback")
            raise
        finally:
            conn.close()

    def select_dirty(self, *, limit: int) -> list[DirtyCase]:
        """Capture watermarks now. Assembly must not read above them."""
        conn = self.connect()
        try:
            rows = conn.execute(
                """
                select c.id, c.source, c.case_key, c.subject, max(o.id) as watermark
                from cases c
                join observations o on o.case_id = c.id
                where o.echo = 0
                group by c.id
                having max(o.id) > coalesce(
                  (select watermark from classifications
                   where case_id = c.id order by id desc limit 1), 0)
                order by c.id
                limit ?
                """,
                (limit,),
            ).fetchall()
            return [
                DirtyCase(
                    case=Case(
                        id=row["id"],
                        source=row["source"],
                        case_key=row["case_key"],
                        subject=row["subject"],
                    ),
                    watermark=int(row["watermark"]),
                )
                for row in rows
            ]
        finally:
            conn.close()

    def observations_upto(self, case_id: int, watermark: int) -> list[Observation]:
        conn = self.connect()
        try:
            rows = conn.execute(
                """
                select id, case_id, source, external_id, payload, has_prose,
                       observed_at, ingested_at, echo
                from observations
                where case_id = ? and id <= ?
                order by id
                """,
                (case_id, watermark),
            ).fetchall()
            return [_observation(row) for row in rows]
        finally:
            conn.close()

    def escalation_count(self, case_id: int) -> int:
        """Classifications since the case last went clean (spec §3, §9.2)."""
        conn = self.connect()
        try:
            row = conn.execute(
                """
                select count(*) as n
                from classifications
                where case_id = ?
                  and id > coalesce((
                    select cl.id from classifications cl
                    where cl.case_id = ?
                      and cl.watermark >= coalesce((
                        select max(o.id) from observations o
                        where o.case_id = cl.case_id
                          and o.ingested_at <= cl.created_at
                      ), 0)
                    order by cl.id desc
                    limit 1
                  ), 0)
                """,
                (case_id, case_id),
            ).fetchone()
            return int(row["n"]) if row is not None else 0
        finally:
            conn.close()

    def write_triage(
        self,
        case_id: int,
        draft: ClassificationDraft,
        effects: Iterable[EffectDraft],
    ) -> Classification:
        """One transaction: classification row plus pending effects. The crash boundary."""
        conn = self.connect()
        try:
            conn.execute("begin immediate")
            created = self.clock()
            cur = conn.execute(
                """
                insert into classifications (
                  case_id, kind, subject, reasoning, classifier_version,
                  served_by, assembled_input, watermark, created_at
                ) values (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    case_id,
                    draft.kind.value,
                    draft.subject,
                    draft.reasoning,
                    draft.classifier_version,
                    draft.served_by,
                    draft.assembled_input,
                    draft.watermark,
                    created,
                ),
            )
            classification_id = int(cur.lastrowid)
            for effect in effects:
                key = idempotency_key(classification_id, effect.kind.value, effect.target)
                payload = dict(effect.payload)
                if payload.get("classification_id") == 0:
                    payload["classification_id"] = classification_id
                conn.execute(
                    """
                    insert or ignore into effects (
                      classification_id, kind, payload, idempotency_key,
                      status, attempts, created_at
                    ) values (?, ?, ?, ?, ?, 0, ?)
                    """,
                    (
                        classification_id,
                        effect.kind.value,
                        json.dumps(payload, sort_keys=True, separators=(",", ":")),
                        key,
                        EffectStatus.PENDING.value,
                        created,
                    ),
                )
            conn.execute("commit")
            return Classification(
                id=classification_id,
                case_id=case_id,
                kind=draft.kind,
                subject=draft.subject,
                reasoning=draft.reasoning,
                classifier_version=draft.classifier_version,
                served_by=draft.served_by,
                assembled_input=draft.assembled_input,
                watermark=draft.watermark,
                created_at=created,
            )
        except Exception:
            conn.execute("rollback")
            raise
        finally:
            conn.close()

    def pending_effects(self) -> list[Effect]:
        """All pending effects, including stragglers from a crashed predecessor."""
        conn = self.connect()
        try:
            rows = conn.execute(
                """
                select id, classification_id, kind, payload, idempotency_key,
                       external_ref, status, attempts, created_at
                from effects
                where status = ?
                order by id
                """,
                (EffectStatus.PENDING.value,),
            ).fetchall()
            return [_effect(row) for row in rows]
        finally:
            conn.close()

    def mark_effect_done(self, effect_id: int, external_ref: str) -> None:
        """Record the source ref and mark done in one transaction (spec §10)."""
        conn = self.connect()
        try:
            conn.execute("begin immediate")
            conn.execute(
                """
                update effects
                set status = ?, external_ref = ?, attempts = attempts + 1
                where id = ?
                """,
                (EffectStatus.DONE.value, external_ref, effect_id),
            )
            conn.execute("commit")
        except Exception:
            conn.execute("rollback")
            raise
        finally:
            conn.close()

    def mark_effect_failed(self, effect_id: int) -> None:
        conn = self.connect()
        try:
            conn.execute("begin immediate")
            conn.execute(
                """
                update effects
                set status = ?, attempts = attempts + 1
                where id = ?
                """,
                (EffectStatus.FAILED.value, effect_id),
            )
            conn.execute("commit")
        except Exception:
            conn.execute("rollback")
            raise
        finally:
            conn.close()

    def bump_attempts(self, effect_id: int) -> int:
        conn = self.connect()
        try:
            conn.execute("begin immediate")
            conn.execute(
                "update effects set attempts = attempts + 1 where id = ?",
                (effect_id,),
            )
            row = conn.execute(
                "select attempts from effects where id = ?",
                (effect_id,),
            ).fetchone()
            conn.execute("commit")
            return int(row["attempts"]) if row is not None else 0
        except Exception:
            conn.execute("rollback")
            raise
        finally:
            conn.close()

    def add_label(
        self,
        classification_id: int,
        kind: Kind,
        origin: LabelOrigin,
        *,
        vocabulary: str = VOCABULARY_V1,
    ) -> None:
        conn = self.connect()
        try:
            conn.execute(
                """
                insert into labels (classification_id, kind, origin, vocabulary, created_at)
                values (?, ?, ?, ?, ?)
                """,
                (classification_id, kind.value, origin.value, vocabulary, self.clock()),
            )
        finally:
            conn.close()

    def add_gate_audit(
        self,
        classification_id: int,
        draft: ClassificationDraft,
    ) -> None:
        conn = self.connect()
        try:
            conn.execute(
                """
                insert into gate_audits (
                  classification_id, model_kind, model_subject, model_reasoning,
                  model_version, served_by, created_at
                ) values (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    classification_id,
                    draft.kind.value,
                    draft.subject,
                    draft.reasoning,
                    draft.classifier_version,
                    draft.served_by,
                    self.clock(),
                ),
            )
        finally:
            conn.close()

    def iter_classifications(self) -> Iterator[Classification]:
        conn = self.connect()
        try:
            rows = conn.execute(
                """
                select id, case_id, kind, subject, reasoning, classifier_version,
                       served_by, assembled_input, watermark, created_at
                from classifications
                order by id
                """
            )
            for row in rows:
                yield _classification(row)
        finally:
            conn.close()

    def gated_classifications(self) -> list[Classification]:
        conn = self.connect()
        try:
            rows = conn.execute(
                """
                select id, case_id, kind, subject, reasoning, classifier_version,
                       served_by, assembled_input, watermark, created_at
                from classifications
                where classifier_version like 'gate:%'
                order by id
                """
            ).fetchall()
            return [_classification(row) for row in rows]
        finally:
            conn.close()

    def get_effect(self, effect_id: int) -> Effect | None:
        conn = self.connect()
        try:
            row = conn.execute(
                """
                select id, classification_id, kind, payload, idempotency_key,
                       external_ref, status, attempts, created_at
                from effects where id = ?
                """,
                (effect_id,),
            ).fetchone()
            return None if row is None else _effect(row)
        finally:
            conn.close()

    def get_classification(self, classification_id: int) -> Classification | None:
        conn = self.connect()
        try:
            row = conn.execute(
                """
                select id, case_id, kind, subject, reasoning, classifier_version,
                       served_by, assembled_input, watermark, created_at
                from classifications where id = ?
                """,
                (classification_id,),
            ).fetchone()
            return None if row is None else _classification(row)
        finally:
            conn.close()


def _known_echo_refs(
    conn: sqlite3.Connection,
    incoming: list[IncomingObservation],
) -> frozenset[str]:
    """Match arriving external_ids against refs the source assigned to our effects."""
    ids = [item.external_id for item in incoming if item.external_id]
    if not ids:
        return frozenset()
    placeholders = ",".join("?" * len(ids))
    rows = conn.execute(
        f"select external_ref from effects where external_ref in ({placeholders})",
        ids,
    ).fetchall()
    return frozenset(str(row["external_ref"]) for row in rows if row["external_ref"])


def _upsert_case(conn: sqlite3.Connection, item: IncomingObservation) -> int:
    conn.execute(
        """
        insert into cases (source, case_key, subject)
        values (?, ?, ?)
        on conflict (source, case_key) do update set
          subject = coalesce(cases.subject, excluded.subject)
        """,
        (item.source, item.case_key, item.subject),
    )
    row = conn.execute(
        "select id from cases where source = ? and case_key = ?",
        (item.source, item.case_key),
    ).fetchone()
    assert row is not None
    return int(row["id"])


def _observation(row: sqlite3.Row) -> Observation:
    return Observation(
        id=int(row["id"]),
        case_id=int(row["case_id"]),
        source=row["source"],
        external_id=row["external_id"],
        payload=row["payload"],
        has_prose=bool(row["has_prose"]),
        observed_at=row["observed_at"],
        ingested_at=row["ingested_at"],
        echo=bool(row["echo"]),
    )


def _classification(row: sqlite3.Row) -> Classification:
    return Classification(
        id=int(row["id"]),
        case_id=int(row["case_id"]),
        kind=Kind(row["kind"]),
        subject=row["subject"],
        reasoning=row["reasoning"] or "",
        classifier_version=row["classifier_version"],
        served_by=row["served_by"],
        assembled_input=row["assembled_input"],
        watermark=int(row["watermark"]),
        created_at=row["created_at"],
    )


def _effect(row: sqlite3.Row) -> Effect:
    return Effect(
        id=int(row["id"]),
        classification_id=int(row["classification_id"]),
        kind=EffectKind(row["kind"]),
        payload=row["payload"],
        idempotency_key=row["idempotency_key"],
        external_ref=row["external_ref"],
        status=EffectStatus(row["status"]),
        attempts=int(row["attempts"]),
        created_at=row["created_at"],
    )
