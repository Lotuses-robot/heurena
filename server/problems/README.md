# problems/

Each subdirectory is one problem pack: `meta.json`, `statement.md`, the judge,
and whatever resources it ships. The server scans this directory at startup.

**Pack contents are not in this repository.** They live on the deployment
machine, because a pack's seeds are the answer key and publishing them would
hand out the test data. This directory only marks where the server looks; see
`docs/出题教程.md` for how to build one and `server/src/heurena_server/core/packs.py`
for what the loader accepts.
