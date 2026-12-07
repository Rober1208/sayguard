from sayguard import codes


def test_every_code_has_a_level():
    assert set(codes.LEVEL) == set(codes.CODES)
    assert set(codes.LEVEL.values()) <= set(codes.LEVELS)
    assert len(set(codes.CODES)) == len(codes.CODES)


def test_unknown_or_missing_code_is_never_healthy():
    assert codes.level("okay") == "error"
    assert codes.level(None) == "error"
    assert codes.level("okay", "detector") == "error"


def test_levels():
    assert codes.level(codes.OK) == "ok"
    assert codes.level(codes.DISABLED) == "ok"
    assert codes.level(codes.BUSY) == "warning"
    assert codes.level(codes.UNREACHABLE) == "error"
    assert codes.level(codes.NO_DRIVER) == "error"


def test_optional_components_are_capped_at_warning():
    assert codes.level(codes.UNREACHABLE, "llm") == "warning"      # rules still work through the code-only parser
    assert codes.level(codes.NO_MODEL, "verifier") == "warning"
    assert codes.level("typo", "asr") == "warning"
    assert codes.level(codes.NO_MODEL, "detector") == "error"      # detection is not optional
    assert codes.level(codes.UNPLUGGED, "chip") == "error"
    assert codes.level(codes.BUSY, "llm") == "warning"
    assert codes.level(codes.OK, "llm") == "ok"


def test_worst():
    assert codes.worst([]) == "ok"
    assert codes.worst([codes.OK, codes.IDLE]) == "ok"
    assert codes.worst([codes.OK, codes.LOADING]) == "warning"
    assert codes.worst([codes.LOADING, codes.UNPLUGGED, codes.OK]) == "error"
    assert codes.worst_level(["ok", "warning"]) == "warning"
    assert codes.worst_level(["ok", "nonsense"]) == "error"


def test_usable_codes():
    assert codes.USABLE == {codes.OK, codes.IDLE}
