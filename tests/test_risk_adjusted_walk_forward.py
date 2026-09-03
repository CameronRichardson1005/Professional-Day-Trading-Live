from trading_bot.risk_adjusted_walk_forward import (
    performance_before_date,
    production_rows,
    run_walk_forward,
)


CORE = {
    "CORE",
}


def row(
    date,
    symbol,
    *,
    selected="",
    clean="YES",
    manip_signal="NO INVEST",
    manip_entry="",
    manip_target="",
    manip_stop="",
    manip_filled="",
    manip_return="",
):
    return {
        "date": date,
        "symbol": symbol,
        "v1_selected": selected,
        "post_opening_outcome_clean": clean,

        "manipulation_signal": manip_signal,
        "manipulation_entry": manip_entry,
        "manipulation_target": manip_target,
        "manipulation_trading_stop": manip_stop,
        "manipulation_filled": manip_filled,
        "manipulation_outcome": (
            "TARGET"
            if manip_filled == "YES"
            and float(
                manip_return or 0
            ) > 0
            else (
                "STOP"
                if manip_filled == "YES"
                else ""
            )
        ),
        "manipulation_return_pct": manip_return,

    }


def test_production_rows_include_core_and_v1_selected():
    rows = [
        row(
            "2026-03-02",
            "CORE",
        ),
        row(
            "2026-03-02",
            "CANDIDATE",
            selected="YES",
        ),
        row(
            "2026-03-02",
            "OTHER",
            selected="NO",
        ),
    ]

    result = production_rows(
        rows,
        permanent_symbols=CORE,
    )

    assert {
        item["symbol"]
        for item
        in result
    } == {
        "CORE",
        "CANDIDATE",
    }


def test_performance_context_never_uses_current_day():
    rows = [
        row(
            "2026-03-02",
            "CORE",
            manip_signal="INVEST",
            manip_entry="10",
            manip_target="11",
            manip_stop="9",
            manip_filled="YES",
            manip_return="2",
        ),
        row(
            "2026-03-03",
            "CORE",
            manip_signal="INVEST",
            manip_entry="10",
            manip_target="11",
            manip_stop="9",
            manip_filled="YES",
            manip_return="-5",
        ),
    ]

    summary = performance_before_date(
        production_history=rows,
        trading_date="2026-03-03",
    )

    assert summary.filled_trades == 1
    assert (
        summary.expectancy_per_filled_trade_pct
        == 2.0
    )


def test_walk_forward_result_is_manipulation_only():
    rows = [
        row(
            "2026-03-02",
            "CORE",
            manip_signal="INVEST",
            manip_entry="10",
            manip_target="12",
            manip_stop="9",
            manip_filled="YES",
            manip_return="2",
        ),
        row(
            "2026-03-03",
            "CORE",
            manip_signal="INVEST",
            manip_entry="10",
            manip_target="12",
            manip_stop="9",
            manip_filled="YES",
            manip_return="1",
        ),
    ]

    result = run_walk_forward(
        rows=rows,
        permanent_symbols=CORE,
    )
    day = result.days[-1]

    assert day.manipulation_signals == 1
    assert not hasattr(day, "quick_flip_signals")
    assert all(
        allocation.strategy == "MANIPULATION"
        for allocation in day.allocations
    )
