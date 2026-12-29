"""I4.7: POST .../import queues an Import job (202); the tests that need the imported feature wait for the job here."""
import time


def wait_done(list_jobs, job, timeout=300):
    """Poll `list_jobs()` (the "jobs" of GET /documents/<id>/import-jobs) until `job` (the 202 reply, or its id) is done,
    which is when its Import feature is in the tab. A job that failed or was cancelled raises. Returns the job."""
    job_id = job["id"] if isinstance(job, dict) else job
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = next((j for j in list_jobs() if j["id"] == job_id), None)
        assert found is not None, f"job {job_id} is not in the Document's list"
        if found["state"] == "done":
            return found
        assert found["state"] in ("queued", "running"), found
        time.sleep(0.2)
    raise AssertionError(f"job {job_id} was not done in {timeout} s")
