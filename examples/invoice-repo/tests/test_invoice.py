from invoice import line_total


def test_half_cent_rounds_up():
    assert line_total("2.675", 1) == 2.68


def test_whole_amount():
    assert line_total("10.00", 3) == 30.0
