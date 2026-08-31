import json
import re

from trading_bot.config import (
    WEBULL_ORDER_SUBMISSION_ENABLED,
    WEBULL_SANDBOX_EXIT_MANAGEMENT_ENABLED,
    WEBULL_TRADING_KILL_SWITCH,
)
from trading_bot.webull_protective_exit_readiness import (
    run_webull_protective_exit_readiness,
)


def canonical_text(value):
    return re.sub(
        r"[^a-z0-9]",
        "",
        value.lower(),
    )


def test_readiness_partial_restart_residual_close_preserves_personal_shares(
    tmp_path,
):
    result = run_webull_protective_exit_readiness(root=tmp_path)

    assert result.passed is True
    assert result.outcomes == (
        "EXIT_SUBMITTED",
        "PARTIALLY_FILLED",
        "CANCELLED",
        "EXIT_RESIDUAL_SUBMITTED",
        "FILLED",
    )
    assert result.bot_remaining_quantity == 0
    assert result.protected_quantity == 3
    assert result.sandbox_place_count == 2


def test_readiness_does_not_enable_production_or_default_sandbox_arm(
    tmp_path,
):
    assert WEBULL_ORDER_SUBMISSION_ENABLED is False
    assert WEBULL_TRADING_KILL_SWITCH is True
    assert WEBULL_SANDBOX_EXIT_MANAGEMENT_ENABLED is False

    result = run_webull_protective_exit_readiness(root=tmp_path)

    assert result.passed is True
    assert WEBULL_ORDER_SUBMISSION_ENABLED is False
    assert WEBULL_TRADING_KILL_SWITCH is True
    assert WEBULL_SANDBOX_EXIT_MANAGEMENT_ENABLED is False


def test_readiness_ledger_contains_no_sensitive_boundary_fields(tmp_path):
    run_webull_protective_exit_readiness(root=tmp_path)
    ledger_path = tmp_path / "webull_protective_exits.json"
    parsed = json.loads(ledger_path.read_text(encoding="utf-8"))
    text = canonical_text(json.dumps(parsed, sort_keys=True))

    for forbidden in (
        "accountid",
        "appsecret",
        "credentials",
        "approvaltoken",
        "rawresponse",
        "tradeclient",
    ):
        assert forbidden not in text
