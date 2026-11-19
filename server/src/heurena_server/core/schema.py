"""The core schema, as text, so tests and the server apply the same thing."""

from pathlib import Path

SCHEMA = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
