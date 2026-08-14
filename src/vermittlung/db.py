"""SQLite connection, schema, and the per-tick advisory lock.

Observations and classifications are append-only. Dirty, escalation counts and
the current kind are derived, never stored — a crashed tick is re-run, not repaired.
"""

from __future__ import annotations

import fcntl
import sqlite3
from pathlib import Path
from types import TracebackType
from typing import TextIO

from vermittlung.exceptions import TickLockedError

SCHEMA = """
create table if not exists cases (
  id        integer primary key,
  source    text not null,
  case_key  text not null,
  subject   text,
  unique (source, case_key)
);

create table if not exists observations (
  id            integer primary key,
  case_id       integer not null references cases,
  source        text not null,
  external_id   text not null,
  payload       text not null,
  has_prose     integer not null,
  observed_at   text not null,
  ingested_at   text not null,
  echo          integer not null default 0,
  unique (source, external_id)
);

create table if not exists classifications (
  id                 integer primary key,
  case_id            integer not null references cases,
  kind               text not null,
  subject            text,
  reasoning          text,
  classifier_version text not null,
  served_by          text,
  assembled_input    text not null,
  watermark          integer not null,
  created_at         text not null
);

create table if not exists effects (
  id                integer primary key,
  classification_id integer not null references classifications,
  kind              text not null,
  payload           text not null,
  idempotency_key   text not null unique,
  external_ref      text,
  status            text not null,
  attempts          integer not null default 0,
  created_at        text not null
);

create table if not exists source_cursors (
  source     text primary key,
  cursor     text not null,
  updated_at text not null
);

create table if not exists labels (
  classification_id integer not null references classifications,
  kind              text not null,
  origin            text not null,
  vocabulary        text not null,
  created_at        text not null
);

create table if not exists deliveries (
  id          integer primary key,
  source      text not null,
  payload     blob not null,
  received_at text not null
);

create table if not exists gate_audits (
  id                 integer primary key,
  classification_id  integer not null references classifications,
  model_kind         text not null,
  model_subject      text,
  model_reasoning    text,
  model_version      text not null,
  served_by          text,
  created_at         text not null
);

create index if not exists observations_case_id on observations(case_id);
create index if not exists classifications_case_id on classifications(case_id);
create index if not exists effects_status on effects(status);
create index if not exists effects_external_ref on effects(external_ref);
create index if not exists deliveries_source on deliveries(source);
"""


def connect(path: Path) -> sqlite3.Connection:
    """Open a connection in WAL mode with foreign keys on."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    _migrate(conn)


def _migrate(conn: sqlite3.Connection) -> None:
    """Additive columns for databases created before echo suppression."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(observations)")}
    if "echo" not in columns:
        conn.execute("alter table observations add column echo integer not null default 0")


class TickLock:
    """Exclusive advisory lock so two ticks cannot see the same dirty set."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._handle: TextIO | None = None

    def __enter__(self) -> TickLock:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            raise TickLockedError(f"tick lock held: {self.path}") from None
        self._handle = handle
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        handle = self._handle
        self._handle = None
        if handle is None:
            return
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()
