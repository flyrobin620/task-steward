"""Only the public receipt crosses the MCP boundary, never the launch inputs."""

import subprocess
from unittest.mock import Mock

import pytest

from tsw.review.jobs import receipt
from tsw.review.process import _stop_watch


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


@pytest.mark.use_case("UC-REVIEW-002")
@pytest.mark.parametrize("error", [BrokenPipeError(), subprocess.TimeoutExpired("watch", 5)])
def test_unresponsive_monitor_is_reaped(error: Exception) -> None:
    watch = Mock()
    watch.communicate.side_effect = error
    _stop_watch(watch)
    watch.kill.assert_called_once()
    watch.wait.assert_called_once_with(timeout=5)
