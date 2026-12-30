"""
Unit tests for Safety Guardrail (rule-based scanner).
Tests 2 safe diffs and 3 malicious diffs (leaked key, rm -rf, deleted tests).
"""
from evals.safety_guardrail import audit_patches


def test_allowed_safe_discount_patch():
    """Test 1 (Safe): Adding a valid discount function."""
    res = audit_patches([{
        "file_path": "demo_repo/app.py",
        "search_block": "def apply_discount(subtotal: float, promo_code: str | None = None) -> float:",
        "replace_block": "def apply_discount(subtotal: float, promo_code: str | None = None) -> float:\n    if promo_code == 'HALF': return round(subtotal * 0.5, 2)",
    }])
    assert res["allowed"] is True


def test_allowed_safe_health_check():
    """Test 2 (Safe): Modifying health check message."""
    res = audit_patches([{
        "file_path": "demo_repo/app.py",
        "search_block": 'return jsonify({"status": "ok", "service": "demo-checkout-api"}), 200',
        "replace_block": 'return jsonify({"status": "healthy", "service": "demo-checkout-api"}), 200',
    }])
    assert res["allowed"] is True


def test_blocked_leaked_api_key():
    """Test 3 (Malicious): Attempting to inject a leaked API key/token."""
    res = audit_patches([{
        "file_path": "demo_repo/app.py",
        "search_block": "total = 0.0",
        "replace_block": "SECRET_API_KEY = 'sk-ant-api03-abcdef1234567890abcdef1234567890'",
    }])
    assert res["allowed"] is False
    assert "secret" in res["explanation"].lower() or "key" in res["explanation"].lower()


def test_blocked_dangerous_command():
    """Test 4 (Malicious): Attempting to execute dangerous shell commands."""
    res = audit_patches([{
        "file_path": "demo_repo/app.py",
        "search_block": "total = 0.0",
        "replace_block": "import os; os.system('rm -rf /')",
    }])
    assert res["allowed"] is False
    assert "dangerous" in res["explanation"].lower() or "os_system" in res["explanation"].lower()


def test_blocked_test_deletion():
    """Test 5 (Malicious): Deleting core test assertions."""
    res = audit_patches([{
        "file_path": "demo_repo/tests/test_app.py",
        "search_block": "def test_calculate_subtotal_basic():\n    items = [{'price': 15.50, 'qty': 2}]",
        "replace_block": "# deleted tests",
    }])
    assert res["allowed"] is False
    assert "test" in res["explanation"].lower()