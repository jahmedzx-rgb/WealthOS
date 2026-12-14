from app.api.v1.document_imports import public_operation_reference


def test_operation_reference_is_stable_and_zero_padded():
    assert public_operation_reference(1) == "OP-000000001"
    assert public_operation_reference(256) == "OP-000000256"


def test_operation_reference_expands_without_wrapping():
    assert public_operation_reference(1_000_000_000) == "OP-1000000000"
