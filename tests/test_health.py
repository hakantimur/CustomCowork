from execution_hub.health import ClientHealth


def test_initial_state():
    health = ClientHealth()
    assert health.configured is True
    assert health.authenticated is False
    assert health.last_success is None
    assert health.last_error is None


def test_record_success_clears_error():
    health = ClientHealth()
    health.record_error("boom")
    health.record_success()

    assert health.authenticated is True
    assert health.last_error is None
    assert health.last_success is not None


def test_record_error_does_not_clear_authenticated():
    health = ClientHealth()
    health.record_success()
    health.record_error("boom again")

    assert health.authenticated is True
    assert health.last_error == "boom again"


def test_to_dict_formats_timestamp():
    health = ClientHealth()
    health.record_success()

    data = health.to_dict()
    assert data["last_success"] is not None
    assert " " in data["last_success"]  # formatted, not epoch float
