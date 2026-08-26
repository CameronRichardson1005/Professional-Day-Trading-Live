from __future__ import annotations

from .capital_allocator import (
    build_cash_safe_exposure_ceiling,
)
from .config import (
    WEBULL_CAPITAL_DEPLOYMENT_FRACTION,
    WEBULL_ORDER_SUBMISSION_ENABLED,
    WEBULL_REQUIRE_MANUAL_APPROVAL,
)
from .webull_account_snapshot import (
    WebullAccountSnapshotClient,
    WebullAccountSnapshotError,
)
from .webull_safety import WebullAccountState


def format_account_diagnostic(
    state: WebullAccountState,
) -> str:
    dynamic_ceiling = build_cash_safe_exposure_ceiling(
        state,
        deployment_fraction=(
            WEBULL_CAPITAL_DEPLOYMENT_FRACTION
        ),
    )

    remaining_allowance = round(
        max(
            0.0,
            dynamic_ceiling
            - state.current_total_exposure,
        ),
        2,
    )

    safe_for_preview = (
        state.data_is_current
        and state.account_type.strip().upper() == "CASH"
        and state.available_cash > 0
        and remaining_allowance > 0
    )

    lines = [
        "WEBULL READ-ONLY ACCOUNT DIAGNOSTIC",
        "-----------------------------------",
        f"Account type: {state.account_type}",
        f"Available cash: ${state.available_cash:,.2f}",
        (
            "Bot-managed position exposure: "
            f"${state.position_exposure:,.2f}"
        ),
        (
            "Bot-managed open-buy exposure: "
            f"${state.open_buy_order_exposure:,.2f}"
        ),
        (
            "Current bot-managed exposure: "
            f"${state.current_total_exposure:,.2f}"
        ),
        (
            "Personal position exposure: "
            f"${state.personal_position_exposure:,.2f}"
        ),
        (
            "Personal open-buy exposure: "
            f"${state.personal_open_buy_order_exposure:,.2f}"
        ),
        (
            "Broker total exposure: "
            f"${state.broker_total_exposure:,.2f}"
        ),
        (
            "Protected personal symbols: "
            + (
                ", ".join(sorted(state.protected_symbols))
                if state.protected_symbols
                else "None"
            )
        ),
        (
            "Dynamic 90% bot ceiling: "
            f"${dynamic_ceiling:,.2f}"
        ),
        (
            "Remaining bot allowance: "
            f"${remaining_allowance:,.2f}"
        ),
        (
            "Account data current: "
            f"{'YES' if state.data_is_current else 'NO'}"
        ),
        (
            "Cash account confirmed: "
            f"{'YES' if state.account_type.strip().upper() == 'CASH' else 'NO'}"
        ),
        (
            "Manual approval required: "
            f"{'YES' if WEBULL_REQUIRE_MANUAL_APPROVAL else 'NO'}"
        ),
        (
            "Real order submission enabled: "
            f"{'YES' if WEBULL_ORDER_SUBMISSION_ENABLED else 'NO'}"
        ),
        (
            "Preview safety status: "
            f"{'ELIGIBLE' if safe_for_preview else 'BLOCKED'}"
        ),
        "",
        "READ ONLY — NO ORDERS SUBMITTED OR MODIFIED",
    ]

    return "\n".join(lines)


def run_diagnostic(
    snapshot_client: (
        WebullAccountSnapshotClient | None
    ) = None,
) -> int:
    client = (
        snapshot_client
        or WebullAccountSnapshotClient()
    )

    try:
        state = client.get_account_state()
    except WebullAccountSnapshotError as error:
        print("WEBULL READ-ONLY ACCOUNT DIAGNOSTIC")
        print("-----------------------------------")
        print("Status: BLOCKED")
        print(f"Reason: {error}")
        print("")
        print(
            "READ ONLY — NO ORDERS SUBMITTED OR MODIFIED"
        )
        return 1
    except Exception as error:
        print("WEBULL READ-ONLY ACCOUNT DIAGNOSTIC")
        print("-----------------------------------")
        print("Status: BLOCKED")
        print(
            "Reason: unexpected read-only account "
            f"lookup failure: {error}"
        )
        print("")
        print(
            "READ ONLY — NO ORDERS SUBMITTED OR MODIFIED"
        )
        return 1

    print(format_account_diagnostic(state))
    return 0


if __name__ == "__main__":
    raise SystemExit(run_diagnostic())
