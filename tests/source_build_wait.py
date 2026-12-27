"""Wait for a source build job that a test started through the API."""

from __future__ import annotations

import time


def wait_for_build(client, job_id: str, timeout_s: float = 60.0) -> dict:
    """The build job once it no longer runs, or ``AssertionError`` after ``timeout_s``.

    Waits on the clock, not a request count: a loaded runner can answer hundreds
    of status reads before the build's background task finishes.
    """
    deadline = time.monotonic() + timeout_s
    while True:
        job = client.get(f"/api/sources/builds/{job_id}").json()
        if job["status"] != "running":
            return job
        if time.monotonic() >= deadline:
            raise AssertionError(f"the source build did not finish within {timeout_s:g} seconds: {job}")
        time.sleep(0.05)
