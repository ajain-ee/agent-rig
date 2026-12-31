import pytest
from mod import add

def test_pass():
    assert add(1, 2) == 3

def test_fail():
    assert add(1, 2) == 4

@pytest.fixture
def boom():
    raise RuntimeError("fixture exploded")

def test_error(boom):
    pass

@pytest.mark.skip(reason="nope")
def test_skip():
    pass

@pytest.mark.xfail(reason="known")
def test_xfail():
    assert False

@pytest.mark.xfail(reason="fixed?")
def test_xpass():
    assert True

@pytest.mark.xfail(strict=True, reason="strict")
def test_xpass_strict():
    assert True

@pytest.mark.parametrize("a,b", [(1, 2), (3, 4)])
def test_param(a, b):
    assert add(a, b) == a + b
