"""Unit tests for hosting domain dataclasses."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import datetime, timezone

import pytest

from app.hosting.models import Comment, MergeRequest, derive_project_path_from_web_url


class TestMergeRequest:
    def test_is_frozen(self) -> None:
        mr = MergeRequest(
            project_id=1,
            mr_iid=1,
            sha="x",
            web_url="x",
            source_branch="s",
            target_branch="t",
            author_username="u",
            labels=(),
            title="t",
            project_path_with_namespace="group/proj",
        )
        with pytest.raises(FrozenInstanceError):
            mr.project_id = 2  # type: ignore[misc]


class TestComment:
    def test_is_frozen(self) -> None:
        c = Comment(
            id=1,
            author_username="u",
            body="b",
            created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        with pytest.raises(FrozenInstanceError):
            c.body = "y"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("url", "expected_path"),
    [
        ("https://gitlab.example.com/group/sub/proj/-/merge_requests/42", "group/sub/proj"),
        ("", ""),
        ("https://gitlab.test/group/proj", ""),
    ],
    ids=["nested-project", "empty-url", "missing-mr-suffix"],
)
def test_derive_project_path_from_web_url(url: str, expected_path: str) -> None:
    assert derive_project_path_from_web_url(url) == expected_path
