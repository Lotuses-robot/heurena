#!/bin/bash
# Does the sandbox's stored token authenticate against the running server?
#
# The service polls every second and logs nothing but "poll failed", which is
# the same line a network error produces. This separates the two: it makes the
# exact request the sandbox makes, with the exact token it reads, and prints
# the status and body.
set -u

TOKEN=$(cat /etc/heurena/sandbox.token)
echo "token: ${TOKEN:0:16}... (${#TOKEN} chars)"

echo
echo "=== GET /api/sandbox/status ==="
curl -s -m 10 -w '\nHTTP %{http_code}\n' \
    -H "Authorization: Bearer ${TOKEN}" \
    "http://192.168.1.107:8081/api/sandbox/status" 2>&1 | tail -3

echo
echo "=== GET /api/sandbox/work (long poll, may block) ==="
curl -s -m 12 -w '\nHTTP %{http_code}\n' \
    -H "Authorization: Bearer ${TOKEN}" \
    "http://192.168.1.107:8081/api/sandbox/work" 2>&1 | tail -3

echo
echo "=== which server is on 8081 ==="
ss -lntp 2>/dev/null | grep 8081 || echo "(not listening locally -- it is on the Windows host)"