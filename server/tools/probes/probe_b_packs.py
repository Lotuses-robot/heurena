"""Direction B: problem packs.

What the pack loader promises at the wire, not at the function:
  * a bad pack is skipped, the server still starts, the good one serves
  * `resources` is exactly `meta.json`'s list -- the judge is not in it
  * a changed fingerprint reloads; a changed endsAt does not
  * path-traversal names are refused at load, not at dispatch
"""

import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import client  # noqa: E402
import fixtures  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
GOMOKU = os.path.join(fixtures.REPO, "tests", "fixtures", "gomoku")
PASSED, FAILED = [], []


def check(label, condition, detail=""):
    if condition:
        PASSED.append(label)
        print(f"  ok    {label}")
    else:
        FAILED.append(f"{label} {detail}")
        print(f"  FAIL  {label} {detail}")


def make_pack(root, name, *, mutate=None):
    """Copy gomoku to root/name, then let `mutate(dir, meta)` change it."""
    target = os.path.join(root, name)
    shutil.copytree(GOMOKU, target)
    meta_path = os.path.join(target, "meta.json")
    with open(meta_path, encoding="utf-8") as f:
        meta = json.load(f)
    if mutate:
        mutate(target, meta)
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f)
    return target


def run(workdir, port, packs_dir):
    os.environ["PROBE_BASE"] = f"http://127.0.0.1:{port}"
    server, log = fixtures.start_server(workdir, port=port, problems_dir=packs_dir)
    try:
        print("1. a good pack serves")
        status, problems, _, _ = client.call("GET", "/api/problem")
        ids = [p["id"] for p in problems["items"]]
        check("the good pack is listed", "good" in ids, str(ids))
        check("the broken pack is not", "broken" not in ids, str(ids))
        check("the traversal pack is not", "traversal" not in ids, str(ids))

        status, page, _, _ = client.call("GET", "/api/problem/good")
        check("statement is present", "五子棋" in page.get("statement", ""),
              page.get("statement", "")[:80])

        print("2. resources are the declared list, nothing more")
        invites = fixtures.fresh_invites(os.path.join(workdir, "db.sqlite"), 3)
        status, _, cookie, _ = client.register("dave", invites[0])
        check("registered", status == 201, str(status))
        status, payload, _, _ = client.call(
            "GET", "/api/problem/good/resources", cookie=cookie)
        check("200", status == 200, str(payload))
        names = [f["name"] for f in payload["files"]]
        check("exactly template.py", names == ["template.py"], str(names))
        check("no judge.py", "judge.py" not in names, str(names))
        check("no statement.md", "statement.md" not in names, str(names))
        check("no meta.json", "meta.json" not in names, str(names))
        check("the list carries no content",
              all("content" not in f for f in payload["files"]),
              str(payload["files"][0]))
        check("but does carry a size", payload["files"][0].get("sizeBytes", 0) > 0,
              str(payload["files"][0]))

        print("2b. one file at a time")
        status, one, _, headers = client.call(
            "GET", "/api/problem/good/resources/template.py", cookie=cookie)
        check("fetching a resource is 200", status == 200, str(one)[:80])
        # The response is the file, not a JSON envelope. `client.call` leaves a
        # non-JSON body as a string, which is what a browser would show too.
        check("the body is the file itself", isinstance(one, str), type(one))
        check("with the template's content",
              "read_line" in (one or "") or "五子棋" in (one or ""),
              str(one)[:80])
        check("labelled as python",
              headers["content-type"].startswith("text/x-python"),
              headers["content-type"])

        status, _, _, _ = client.call(
            "GET", "/api/problem/good/resources/judge.py", cookie=cookie)
        check("the judge is not reachable this way", status == 404, str(status))

        status, _, _, _ = client.call(
            "GET", "/api/problem/good/resources/nope.py", cookie=cookie)
        check("an unknown name is 404", status == 404, str(status))

        status, _, _, _ = client.call("GET", "/api/problem/good/resources")
        check("resources without a cookie is 401", status == 401, str(status))

        status, _, _, _ = client.call(
            "GET", "/api/problem/good/resources/template.py")
        check("and single-file without a cookie is 401", status == 401, str(status))

        print("3. the problem page never carries the judge")
        status, page, _, _ = client.call("GET", "/api/problem/good", cookie=cookie)
        blob = json.dumps(page, ensure_ascii=False)
        check("no judge source in the page", "rpc_client" not in blob,
              "judge code leaked")
        # Any `meta.json` key would do as the sentinel; `limits` is the one
        # that stays in the format now that `estimatedDurationMs` is gone (X22).
        check("no meta in the page", "playerMemMb" not in blob)

        print("4. a missing problem")
        for path in ("/api/problem/ghost",
                     "/api/problem/ghost/resources",
                     "/api/problem/ghost/tracks/main/ladder",
                     "/api/problem/ghost/games"):
            status, payload, _, _ = client.call("GET", path, cookie=cookie)
            check(f"{path} is 404", status == 404, f"{status} {payload}")

        with open(log.name if hasattr(log, "name") else
                  os.path.join(workdir, "server.log"), encoding="utf-8",
                  errors="replace") as f:
            text = f.read()
        check("the skipped pack was logged", "broken" in text, "no log line")
        check("so was the traversal one", "traversal" in text, "no log line")

    finally:
        fixtures.stop(server)


def main():
    workdir = os.path.join(tempfile.gettempdir(), "heurena-probe-run-b")
    packs = os.path.join(workdir, "packs")
    shutil.rmtree(workdir, ignore_errors=True)
    os.makedirs(packs)

    make_pack(packs, "good")
    make_pack(packs, "broken", mutate=lambda d, m: m.pop("title"))
    make_pack(
        packs, "traversal",
        mutate=lambda d, m: m.__setitem__("resources", ["../../etc/passwd"]))

    import subprocess
    subprocess.run([sys.executable, os.path.join(HERE, "make_db.py"), workdir,
                    "--invites", "3"], check=True, capture_output=True)

    run(workdir, int(os.environ.get("PROBE_PORT", "8802")), packs)

    print("\n5. endsAt is written once")
    # Change endsAt on the pack already in the database. L15 says the value in
    # the database is final: the update is refused and logged, and the problem
    # keeps serving with its old end time (题包格式 §3.1 — "要真的改结束时间，
    # 只能手动改数据库"). The assertion is therefore on the stored value, not on
    # the problem disappearing.
    with open(os.path.join(packs, "good", "meta.json"), encoding="utf-8") as f:
        meta = json.load(f)
    meta["endsAt"] = "2027-06-01T00:00:00Z"
    meta["title"] = "不该生效的标题"
    with open(os.path.join(packs, "good", "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f)

    # Sections 5 and 6 restart the server on two more ports. They have to be
    # derived from PROBE_PORT, not written down: the base is what a caller
    # moves when 8802 is taken, and a hard-coded PROBE_BASE here sent the
    # client to a port nobody was listening on -- which looked like a 53-second
    # hang, not a wrong URL.
    base = int(os.environ.get("PROBE_PORT", "8802"))
    os.environ["PROBE_BASE"] = f"http://127.0.0.1:{base + 1}"
    server, log = fixtures.start_server(workdir, port=base + 1, problems_dir=packs)
    try:
        _, problems, _, _ = client.call("GET", "/api/problem")
        served = {p["id"]: p for p in problems["items"]}
        check("the problem still serves", "good" in served, str(list(served)))
        check("with the endsAt already in the database",
              served["good"]["endsAt"] == "2027-01-01T00:00:00Z",
              served["good"]["endsAt"])
        check("and the refused update changed nothing else either",
              served["good"]["title"] == "五子棋", served["good"]["title"])
        with open(os.path.join(workdir, "server.log"), encoding="utf-8",
                  errors="replace") as f:
            text = f.read()
        check("the refusal is logged", "endsAt changed" in text,
              "no refusal line")
    finally:
        fixtures.stop(server)

    print("\n6. a changed fingerprint reloads")
    meta["endsAt"] = "2027-01-01T00:00:00Z"          # put it back
    meta["title"] = "五子棋（改过）"                  # a fingerprint-only change
    with open(os.path.join(packs, "good", "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f)

    os.environ["PROBE_BASE"] = f"http://127.0.0.1:{base + 2}"
    server, log = fixtures.start_server(workdir, port=base + 2, problems_dir=packs)
    try:
        _, problems, _, _ = client.call("GET", "/api/problem")
        titles = {p["id"]: p["title"] for p in problems["items"]}
        check("the pack is served again", "good" in titles, str(titles))
        check("with the new title", titles.get("good") == "五子棋（改过）",
              str(titles))
        with open(os.path.join(workdir, "server.log"), encoding="utf-8",
                  errors="replace") as f:
            text = f.read()
        check("the fingerprint change is warned",
              "changed on disk" in text, "no warning line")
    finally:
        fixtures.stop(server)

    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    for failure in FAILED:
        print("  FAILED:", failure)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())