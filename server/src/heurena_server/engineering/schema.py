"""The engineering schema, as text.

Applied **after** core, dispatch and versus: `engineering_submissions`
references `problems(id)` and `users(id)`, and `engineering_jobs` references
`records(id)`. Putting it before any of those would make `create_schema` fail
with an unresolved foreign key.

`api/app.py`'s `ALL_SCHEMAS` is where that order is written down.
"""

from pathlib import Path

SCHEMA = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
