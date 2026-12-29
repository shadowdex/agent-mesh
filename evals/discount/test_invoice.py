from invoice import discounted


def test_percentage_discount():
    assert discounted(200.0, 10) == 180.0
