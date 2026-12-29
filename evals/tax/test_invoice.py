from invoice import with_tax


def test_gross_includes_net():
    assert with_tax(100.0, 20) == 120.0
