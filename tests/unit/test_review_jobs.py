"""Only the public receipt crosses the MCP boundary, never the launch inputs."""

import pytest

from tsw.review.jobs import receipt


@pytest.mark.use_case("UC-REVIEW-002")
def test_receipt_distinguishes_acceptance_from_a_verdict() -> None:
    job = dict(protocol=2, job_id="A", status="running", notes="private", pid=123, scope={})
    assert receipt(job) == {
        "protocol": 2,
        "job_id": "A",
        "status": "running",
        "poll_after_seconds": 15,
    }
    done = receipt({**job, "status": "completed", "result": {"verdict": "blocked"}})
    assert done == {"protocol": 2, "job_id": "A", "status": "completed", "verdict": "blocked"}
