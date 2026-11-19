"""One helper the probes share: waiting for a condition to become true.

Named `sandbox` because that is what every caller uses it for ("wait until the
sandbox can claim this"), but there is no sandbox object here -- the probes
speak the wire directly through `client`. An earlier version of this file had
a polling Sandbox class; nothing used it, and dead code in a test tool is worse
than in production because nobody runs it to find out.
"""

import time


def wait_until(predicate, *, timeout=30, interval=0.25, label="condition"):
    """Return the first truthy result of `predicate`, or raise.

    Raising rather than returning None: every caller is asserting that some
    state change will happen (a match finishes, a snapshot appears), and a
    silent None would turn "the server never did it" into a `TypeError` further
    down, where the cause is unreadable.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError(f"timed out after {timeout}s waiting for {label}")