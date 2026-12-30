from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.queue import QUEUE_NOTIFICATIONS, policy_for
from app.schemas.candidate_crm import NoteCreate, NotePatch, TagCreate, TagPatch
from app.tasks.mentions import deliver_mention


@pytest.mark.parametrize("value", ["", " \n ", "x" * 8001, "a\x00b", None, {}, 42])
def test_bad_content(value):
    with pytest.raises(ValidationError):
        NoteCreate.model_validate({"content": value, "application_id": uuid4()})


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"mentions": None},
        {"content": None},
        {"is_private": 0},
        {"mentions": [uuid4()] * 2},
        {"mentions": [uuid4() for _ in range(31)]},
        {"mentions": ["bad"]},
        {"author_id": uuid4()},
        {"is_private": True, "mentions": [uuid4()]},
    ],
)
def test_invalid_patch(data):
    with pytest.raises(ValidationError):
        NotePatch.model_validate(data)


def test_defaults_and_queue():
    assert NoteCreate(application_id=uuid4(), content="آزمون").is_private
    policy = policy_for(deliver_mention)
    assert policy.queue_name == QUEUE_NOTIFICATIONS and policy.retry is not None and policy.retry.max > 0
    with pytest.raises(ValidationError):
        TagCreate(name=" ")
    with pytest.raises(ValidationError):
        TagPatch.model_validate({"name": None})
