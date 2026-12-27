import pytest

from second_look.compare import compare
from second_look.database import Result

CASES = [
    ([(1, "a")], [("a", 1)], "same"),
    ([(1,), (2,)], [(2,), (1,)], "same"),
    ([(1,)], [(1.001,)], "same"),
    ([("a",)], [("a", 5)], "same"),
    ([("a",), ("a",)], [("a",)], "repeats"),
    ([(1,)], [(2,)], "different"),
    ([], [], "same"),
    ([], [(1,)], "different"),
    ([(1, 2), (2, 1)], [(1, 1), (2, 2)], "different"),
    ([(None,)], [(0,)], "different"),
    ([(0.0109,)], [(0.0149,)], "different"),
    ([(0.33333,)], [(0.333333,)], "same"),
    ([("1998",)], [(1998,)], "same"),
    ([("007",)], [(7,)], "different"),
]


@pytest.mark.parametrize("a, b, expected", CASES)
def test_compare(a, b, expected):
    assert compare(Result(a), Result(b)) == expected
    assert compare(Result(b), Result(a)) == expected


def test_error():
    assert compare(Result(error="x"), Result([(1,)])) == "error"


@pytest.mark.parametrize("a, b", [(50.005, 50.00499999999999), (12.345, 12.345000000000001), (0.12345, 0.12345000000000002)])
def test_two_ways_to_calculate_the_same_number(a, b):
    assert compare(Result([(a,)], ["x"]), Result([(b,)], ["x"])) == "same"
