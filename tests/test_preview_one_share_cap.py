from trading_bot.config import (
    WEBULL_CAPITAL_DEPLOYMENT_FRACTION,
    WEBULL_ORDER_SUBMISSION_ENABLED,
    WEBULL_PREVIEW_MAX_SHARES,
    WEBULL_TRADING_KILL_SWITCH,
)


def test_preview_share_cap_allows_capital_allocator_sizing():
    # Preview sizing must allow the capital allocator to recommend
    # more than one share when account capacity permits.
    assert WEBULL_PREVIEW_MAX_SHARES > 1


def test_read_only_reconciliation_preserves_webull_safety_invariants():
    # Diagnostics must not weaken the preview-only safety boundary.
    assert WEBULL_ORDER_SUBMISSION_ENABLED is False
    assert WEBULL_TRADING_KILL_SWITCH is True
    assert WEBULL_CAPITAL_DEPLOYMENT_FRACTION == 0.9
