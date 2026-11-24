"""A tiny HTTP client for the probes, so each probe script reads as a test."""

import json
import os
import urllib.error
import urllib.request

urllib.request.install_opener(
    urllib.request.build_opener(urllib.request.ProxyHandler({}))
)


def base():
    return os.environ.get("PROBE_BASE", "http://127.0.0.1:8801")


def call(method, path, *, body=None, cookie=None, bearer=None,
         ctype="application/json", timeout=45, raw=False):
    headers = {}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = ctype
    if cookie:
        headers["Cookie"] = cookie
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    request = urllib.request.Request(base() + path, data=data, headers=headers,
                                     method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read()
            set_cookie = response.headers.get("Set-Cookie")
            result = (response.status,
                      _maybe_json(payload),
                      set_cookie.split(";")[0] if set_cookie else None)
            # The headers stay an HTTPMessage: it is case-insensitive, and a
            # plain dict is not (urllib hands back `set-cookie` lowercase, so
            # `.get("Set-Cookie")` on a dict misses).
            result += (response.headers,)
            return result
    except urllib.error.HTTPError as exc:
        payload = exc.read()
        return (exc.code, _maybe_json(payload), None, exc.headers)


def _maybe_json(raw):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace")


def register(name, invite, password="password1"):
    """(status, payload, cookie, headers) -- same shape as `call`.

    Every helper here returns the full tuple so a caller that needs a header
    does not have to reach past a shorter one; the earlier mixed arities cost
    two probe runs to `too many values to unpack`.
    """
    return call(
        "POST", "/api/auth/register",
        body={"inviteCode": invite, "username": name, "password": password},
    )


#: The track the probes play on. Most packs declare no `tracks`, so this is
#: the default one (L48). A probe about tracks itself passes another.
TRACK = "main"


def submit(cookie, problem, code, track=TRACK):
    return call("PUT", f"/api/problems/{problem}/tracks/{track}/mysubmission",
                body={"code": code}, cookie=cookie)


def post_match(cookie, problem, track=TRACK):
    return call("POST", f"/api/problems/{problem}/tracks/{track}/match",
                body={}, cookie=cookie)


def get_match(cookie, problem, track=TRACK):
    return call("GET", f"/api/problems/{problem}/tracks/{track}/match",
                cookie=cookie)


def delete_match(cookie, problem, track=TRACK):
    return call("DELETE", f"/api/problems/{problem}/tracks/{track}/match",
                cookie=cookie)


def ladder(problem, cookie=None, track=TRACK):
    return call("GET", f"/api/problems/{problem}/tracks/{track}/ladder",
                cookie=cookie)


def games(cookie, problem, page=1, limit=20, track=None):
    url = f"/api/problems/{problem}/games?page={page}&limit={limit}"
    if track is not None:
        url += f"&track={track}"
    return call("GET", url, cookie=cookie)


def work(bearer, timeout=45):
    return call("GET", "/api/sandbox/work", bearer=bearer, timeout=timeout)


def work_or_none(bearer, timeout=5):
    """A `/work` attempt that treats a timeout as "nothing to claim".

    The long poll holds for 30 seconds, so a short client timeout is a normal
    outcome, not an error: it means the server had nothing to give. Probes
    that just want to drain a queue use this; ones asserting on the poll
    itself use `work` and check the status.
    """
    try:
        status, payload, cookie, headers = work(bearer, timeout=timeout)
    except Exception:                            # noqa: BLE001 - timeout is fine
        return None
    return payload if status == 200 else None


def result(bearer, key, *, ok=True, outcome=None, error=None,
           evaluation_id="probe"):
    body = {"evaluationId": evaluation_id, "key": key, "ok": ok}
    if outcome is not None:
        body["outcome"] = outcome
    if error is not None:
        body["error"] = error
    return call("POST", "/api/sandbox/result", body=body, bearer=bearer)