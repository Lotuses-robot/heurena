"""The dispatch schema, as text.

Applied after core/schema.sql: records.problem_id references problems(id).
"""

from pathlib import Path

SCHEMA = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
