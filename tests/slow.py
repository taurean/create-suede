def slow(because):
    """Marks a test that cannot run in 250 ms; `because` says why. Such tests share `slow_tests_seconds`."""
    def mark(test):
        test.slow_because = because
        return test
    return mark
