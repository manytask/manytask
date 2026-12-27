from pathlib import Path
from runpy import run_path


def test_add() -> None:
    solution = run_path(str(Path(__file__).with_name("solution.py")))
    left, right = 2, 3
    assert solution["add"](left, right) == left + right
