"""Verdicts in the Manytask score-report protocol."""

from enum import StrEnum


class SubmissionVerdict(StrEnum):
    OK = "OK"
    FAIL = "FAIL"
