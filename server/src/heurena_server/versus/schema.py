"""The versus schema, as text.

Applied after core and dispatch: versus_records.record_id references
records(id).
"""

from pathlib import Path

SCHEMA = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
