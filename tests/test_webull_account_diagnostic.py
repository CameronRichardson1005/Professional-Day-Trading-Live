from trading_bot.webull_account_diagnostic import (
    format_account_diagnostic,
    run_diagnostic,
)
from trading_bot.webull_account_snapshot import (
    WebullAccountSnapshotError,
)
from trading_bot.webull_safety import (
    WebullAccountState,
)


class FakeSnapshotClient:
    def __init__(self, state):
        self.state = state
        self.calls = 0

    def get_account_state(self):
        self.calls += 1
        return self.state


class FailingSnapshotClient:
    def get_account_state(self):
        raise WebullAccountSnapshotError(
            "strict validation failed"
        )


def cash_state(
    *,
    available_cash=1000.0,
    position_exposure=0.0,
    open_buy_order_exposure=0.0,
    personal_position_exposure=0.0,
    personal_open_buy_order_exposure=0.0,
    protected_symbols=frozenset(),
):
    return WebullAccountState(
        account_type="CASH",
        available_cash=available_cash,
        position_exposure=position_exposure,
        open_buy_order_exposure=(
            open_buy_order_exposure
        ),
        data_is_current=True,
        personal_position_exposure=(
            personal_position_exposure
        ),
        personal_open_buy_order_exposure=(
            personal_open_buy_order_exposure
        ),
        protected_symbols=protected_symbols,
    )


def test_formats_redacted_cash_account_summary():
    output = format_account_diagnostic(
        cash_state(
            available_cash=1000.0,
            position_exposure=100.0,
            open_buy_order_exposure=50.0,
            personal_position_exposure=900.0,
            personal_open_buy_order_exposure=25.0,
            protected_symbols=frozenset(
                {"BBAI", "COIN"}
            ),
        )
    )

    assert "Account type: CASH" in output
    assert "Available cash: $1,000.00" in output
    assert "Bot-managed position exposure: $100.00" in output
    assert "Bot-managed open-buy exposure: $50.00" in output
    assert "Current bot-managed exposure: $150.00" in output
    assert "Personal position exposure: $900.00" in output
    assert "Personal open-buy exposure: $25.00" in output
    assert "Broker total exposure: $1,075.00" in output
    assert "Protected personal symbols: BBAI, COIN" in output
    assert "Dynamic 90% bot ceiling: $1,050.00" in output
    assert "Remaining bot allowance: $900.00" in output
    assert "Real order submission enabled: NO" in output
    assert "Preview safety status: ELIGIBLE" in output
    assert "NO ORDERS SUBMITTED OR MODIFIED" in output


def test_margin_account_is_reported_as_blocked():
    output = format_account_diagnostic(
        WebullAccountState(
            account_type="MARGIN",
            available_cash=1000.0,
            position_exposure=0.0,
            open_buy_order_exposure=0.0,
            data_is_current=True,
        )
    )

    assert "Cash account confirmed: NO" in output
    assert "Preview safety status: BLOCKED" in output


def test_zero_cash_blocks_preview_status():
    output = format_account_diagnostic(
        cash_state(
            position_exposure=475.0,
            available_cash=0.0,
        )
    )

    assert "Remaining bot allowance: $0.00" in output
    assert "Preview safety status: BLOCKED" in output


def test_diagnostic_reads_snapshot_once(capsys):
    client = FakeSnapshotClient(
        cash_state()
    )

    result = run_diagnostic(client)
    output = capsys.readouterr().out

    assert result == 0
    assert client.calls == 1
    assert "Account type: CASH" in output
    assert "Real order submission enabled: NO" in output


def test_diagnostic_failure_is_fail_closed(capsys):
    result = run_diagnostic(
        FailingSnapshotClient()
    )
    output = capsys.readouterr().out

    assert result == 1
    assert "Status: BLOCKED" in output
    assert "strict validation failed" in output
    assert "NO ORDERS SUBMITTED OR MODIFIED" in output


def test_output_does_not_include_account_identifier():
    output = format_account_diagnostic(
        cash_state()
    )

    assert "account_id" not in output.lower()
    assert "account-1" not in output.lower()
