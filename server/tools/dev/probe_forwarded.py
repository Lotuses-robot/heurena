"""Is X-Forwarded-For actually honoured by the running server?

The only unambiguous test is to exhaust one address's allowance and check a
second address still works. If the header were ignored, both would share one
counter and the second address would be blocked too.

Runs against the live public endpoint, so it deliberately uses TEST-NET
addresses that no real client occupies.
"""
import json
import urllib.error
import urllib.request

URL = "https://arena.lotuses.cn/api/auth/login"


def attempt(ip: str) -> int:
    body = json.dumps({"username": "nobody-at-all", "password": "x"}).encode()
    req = urllib.request.Request(URL, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Forwarded-For", ip)
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


A, B = "203.0.113.9", "198.51.100.7"

print("exhausting", A, "...")
blocked_at = None
for i in range(55):
    code = attempt(A)
    if code == 429:
        blocked_at = i + 1
        print(f"  {A} blocked after {i + 1} attempts (429)")
        break
if blocked_at is None:
    print(f"  {A} never blocked -- the limiter is not counting")

print("checking", B, "is unaffected ...")
second = attempt(B)
print(f"  {B} -> {second}",
      "(separate identity: header honoured)" if second == 401
      else "(SHARED identity: header ignored!)")

print("confirming", A, "stays blocked ...")
print(f"  {A} -> {attempt(A)}")