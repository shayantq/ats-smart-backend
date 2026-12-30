import pytest
from pydantic import ValidationError

from app.core.queue import QUEUE_NOTIFICATIONS, policy_for
from app.schemas.recommendations import reasons, ThresholdInput
from app.tasks.recommendations import deliver_recommendation


@pytest.mark.parametrize("value", [-1, 101, False, 91.3, "80"])
def test_threshold_contract(value):
    with pytest.raises(ValidationError):
        ThresholdInput.model_validate({"threshold": value})


@pytest.mark.parametrize(
    "score, cutoff,expected",
    [
        (100, 99, True),
        (1, 0, True),
        (100, 100, False),
        (99, 99, False),
        (80, 90, False),
        (None, 0, False),
        (100, None, False),
        (101, 50, False),
        (-1, 0, False),
    ],
)
def test_explanation(score, cutoff, expected):
    assert reasons("Applied", score, cutoff) == (["above_threshold"] if expected else [])
    assert reasons("Technical Interview", score, cutoff)[0] == "technical_interview"
    assert reasons("HR Interview", score, cutoff)[0] == "hr_interview"


def test_dispatch_policy():
    policy = policy_for(deliver_recommendation)
    assert policy.queue_name == QUEUE_NOTIFICATIONS and policy.retry is not None and policy.retry.max > 0
