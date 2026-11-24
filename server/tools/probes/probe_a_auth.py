"""Direction A: accounts, cookies, sessions.

The unit tests cover the functions. This covers the wire: what a browser sees,
what a cookie jar does, and what happens with two browsers on one account.
"""

import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import client  # noqa: E402
import fixtures  # noqa: E402

WORKDIR = os.path.join(tempfile.gettempdir(), "heurena-probe-run-a")
HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("PROBE_PORT", "8801"))

PASSED, FAILED = [], []


def check(label, condition, detail=""):
    if condition:
        PASSED.append(label)
        print(f"  ok    {label}")
    else:
        FAILED.append(f"{label} {detail}")
        print(f"  FAIL  {label} {detail}")


def main():
    import shutil
    import subprocess

    shutil.rmtree(WORKDIR, ignore_errors=True)
    os.makedirs(WORKDIR)
    subprocess.run(
        [sys.executable, os.path.join(HERE, "make_db.py"), WORKDIR,
         "--invites", "6"],
        check=True, capture_output=True)
    os.environ["PROBE_BASE"] = f"http://127.0.0.1:{PORT}"
    env = fixtures.load_env(WORKDIR)
    invites = list(env["invites"].values())

    server, _ = fixtures.start_server(
        WORKDIR, port=PORT, problems_dir=os.path.join(fixtures.REPO, "tests", "fixtures"))
    try:
        print("1. register")
        status, payload, cookie, headers = client.call(
            "POST", "/api/auth/register",
            body={"inviteCode": invites[0], "username": "alice",
                  "password": "alicepass"})
        check("201", status == 201, str(payload))
        check("returns the user", payload["user"]["username"] == "alice")
        check("no admin flag", payload["user"]["isAdmin"] is False)

        set_cookie = headers.get("Set-Cookie", "")
        check("cookie is HttpOnly", "HttpOnly" in set_cookie, set_cookie)
        check("cookie is SameSite=Lax", "SameSite=Lax" in set_cookie, set_cookie)
        check("cookie has a Max-Age", "Max-Age=" in set_cookie, set_cookie)
        check("not Secure on plain http", "Secure" not in set_cookie, set_cookie)

        print("2. duplicate username")
        status, payload, _, _ = client.call(
            "POST", "/api/auth/register",
            body={"inviteCode": invites[1], "username": "alice",
                  "password": "otherpass"})
        check("400, not 500", status == 400, str(payload))
        check("code is username_taken",
              payload.get("error", {}).get("code") == "username_taken", str(payload))

        print("3. a used invite")
        status, payload, _, _ = client.call(
            "POST", "/api/auth/register",
            body={"inviteCode": invites[0], "username": "bob",
                  "password": "bobpasswd"})
        check("400", status == 400, str(payload))
        check("code is invite_invalid",
              payload.get("error", {}).get("code") == "invite_invalid", str(payload))

        print("4. malformed input")
        for label, body in (
            ("missing password", {"inviteCode": invites[1], "username": "x"}),
            ("username with a space",
             {"inviteCode": invites[1], "username": "a b", "password": "longenough"}),
            ("username starting with a digit",
             {"inviteCode": invites[1], "username": "1abc", "password": "longenough"}),
            ("short password",
             {"inviteCode": invites[1], "username": "carol", "password": "short"}),
            ("non-string username",
             {"inviteCode": invites[1], "username": 42, "password": "longenough"}),
            ("empty body", {}),
        ):
            status, payload, _, _ = client.call("POST", "/api/auth/register",
                                                body=body)
            check(f"{label} is 400", status == 400, f"{status} {payload}")
            check(f"{label} carries an error envelope",
                  isinstance(payload, dict) and "error" in payload, str(payload))

        print("5. login and two browsers")
        status, payload, cookie_a, headers = client.call(
            "POST", "/api/auth/login",
            body={"username": "alice", "password": "alicepass"})
        check("login is 200", status == 200, str(payload))
        status, payload, cookie_b, _ = client.call(
            "POST", "/api/auth/login",
            body={"username": "alice", "password": "alicepass"})
        check("a second login is a second session", status == 200)
        check("the two tokens differ", cookie_a != cookie_b, "same token")

        for name, jar in (("first", cookie_a), ("second", cookie_b)):
            status, payload, _, _ = client.call("GET", "/api/auth/me", cookie=jar)
            check(f"{name} browser sees me", payload.get("user", {}).get("username")
                  == "alice", str(payload))

        print("6. logout is per session")
        status, _, _, _ = client.call("POST", "/api/auth/logout", cookie=cookie_a)
        check("logout is 204", status == 204)
        status, payload, _, _ = client.call("GET", "/api/auth/me", cookie=cookie_a)
        check("the first browser is now anonymous", payload.get("user") is None,
              str(payload))
        status, payload, _, _ = client.call("GET", "/api/auth/me", cookie=cookie_b)
        check("the second browser is unaffected",
              payload.get("user", {}).get("username") == "alice", str(payload))

        status, payload, _, _ = client.call("GET", "/api/auth/me")
        check("no cookie is 200 with null",
              status == 200 and payload.get("user") is None, str(payload))

        print("7. a bogus cookie")
        status, payload, _, _ = client.call("GET", "/api/auth/me",
                                            cookie="heurena_session=deadbeef")
        check("unknown session reads as anonymous",
              payload.get("user") is None, str(payload))
        status, _, _, _ = client.call("GET", "/api/problems/gomoku/tracks/main/mysubmission",
                                      cookie="heurena_session=deadbeef")
        check("but a login-only endpoint is 401", status == 401, str(status))

        print("8. logout twice")
        status, _, _, _ = client.call("POST", "/api/auth/logout", cookie=cookie_b)
        check("the second logout is 204", status == 204)
        status, payload, _, _ = client.call("GET", "/api/auth/me", cookie=cookie_b)
        check("and the cookie is dead", payload.get("user") is None, str(payload))

        print("9. logout with no cookie")
        status, _, _, headers = client.call("POST", "/api/auth/logout")
        check("is not an error", status == 204, str(status))
        set_cookie = headers.get("Set-Cookie", "")
        check("and clears the cookie", "Max-Age=0" in set_cookie, set_cookie)

        print("10. wrong password does not say which part")
        status, payload, _, _ = client.call(
            "POST", "/api/auth/login",
            body={"username": "alice", "password": "wrongpass"})
        check("401", status == 401)
        status2, payload2, _, _ = client.call(
            "POST", "/api/auth/login",
            body={"username": "ghost", "password": "wrongpass"})
        check("the same answer for an unknown user",
              payload == payload2, f"{payload} vs {payload2}")

    finally:
        fixtures.stop(server)

    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    for failure in FAILED:
        print("  FAILED:", failure)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())