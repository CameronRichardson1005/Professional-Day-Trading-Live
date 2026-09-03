from types import SimpleNamespace

import trading_bot.live_committed_allocator as module

from trading_bot.risk_adjusted_allocator import (
    RiskAdjustedOpportunity,
)


def history():
    return SimpleNamespace(
        manipulation=object(),
    )


def test_quick_flip_allocation_interfaces_are_removed():
    import trading_bot.risk_adjusted_strategy_adapters as adapters

    assert not hasattr(
        module,
        "build_live_quick_flip_allocation_plan",
    )
    assert not hasattr(
        adapters,
        "build_quick_flip_opportunity",
    )


def test_live_manipulation_uses_committed_dominance_policy(
    monkeypatch,
):
    seen = {}

    def load_history(**kwargs):
        seen.update(kwargs)
        return history()

    monkeypatch.setattr(
        module,
        "load_live_committed_history",
        load_history,
    )

    def opportunity(stock, *, performance):
        reward = (
            3.0
            if stock.symbol == "BEST"
            else 1.0
        )

        return RiskAdjustedOpportunity(
            symbol=stock.symbol,
            strategy="MANIPULATION",
            expected_reward_pct=reward,
            expected_risk_pct=1.0,
        )

    monkeypatch.setattr(
        module,
        "build_manipulation_opportunity",
        opportunity,
    )

    stocks = {
        "BEST": SimpleNamespace(
            symbol="BEST",
            signal="INVEST",
        ),
        "OTHER": SimpleNamespace(
            symbol="OTHER",
            signal="INVEST",
        ),
    }

    plan = (
        module
        .build_live_manipulation_allocation_plan(
            stocks=stocks,
            trading_date="2026-08-17",
            deployable_pool=9000.0,
        )
    )

    assert seen["trading_date"] == (
        "2026-08-17"
    )

    assert seen["research_dir"] == "runtime/research"

    assert (
        plan.decision_reason
        == "DOMINANT_OPPORTUNITY"
    )

    funded = [
        item
        for item in plan.allocations
        if item.allocation_weight > 0
    ]

    assert len(funded) == 1
    assert funded[0].symbol == "BEST"
    assert (
        funded[0].recommended_allocation
        == 9000.0
    )


def test_live_manipulation_equal_weights_when_not_dominant(
    monkeypatch,
):
    monkeypatch.setattr(
        module,
        "load_live_committed_history",
        lambda **kwargs: history(),
    )

    rewards = {
        "A": 1.4,
        "B": 1.2,
    }

    monkeypatch.setattr(
        module,
        "build_manipulation_opportunity",
        lambda stock, *, performance: (
            RiskAdjustedOpportunity(
                symbol=stock.symbol,
                strategy="MANIPULATION",
                expected_reward_pct=(
                    rewards[stock.symbol]
                ),
                expected_risk_pct=1.0,
            )
        ),
    )

    plan = (
        module
        .build_live_manipulation_allocation_plan(
            stocks={
                symbol: SimpleNamespace(
                    symbol=symbol,
                    signal="INVEST",
                )
                for symbol in ("A", "B")
            },
            trading_date="2026-08-17",
            deployable_pool=9000.0,
        )
    )

    assert (
        plan.decision_reason
        == "EQUAL_WEIGHT_PORTFOLIO"
    )

    assert {
        item.recommended_allocation
        for item in plan.allocations
    } == {
        4500.0,
    }









def test_live_history_uses_walk_forward_production_context(
    monkeypatch,
    tmp_path,
):
    source = (
        tmp_path
        / "scanner_realized_master_"
        "2026-03-02_to_2026-08-13.csv"
    )

    source.write_text(
        "date,symbol\n",
        encoding="utf-8",
    )

    raw_rows = [
        {
            "date": "2026-08-13",
            "symbol": "BBAI",
        },
    ]

    expected_production_history = [
        {
            "date": "2026-08-13",
            "symbol": "BBAI",
            "v1_selected": "YES",
        },
    ]

    manipulation = object()
    seen = []

    monkeypatch.setattr(
        module,
        "find_latest_realized_master_before",
        lambda **kwargs: source,
    )

    monkeypatch.setattr(
        module,
        "load_master_rows",
        lambda source_path: raw_rows,
    )

    def fake_production_rows(
        rows,
        *,
        permanent_symbols,
    ):
        assert rows is raw_rows

        assert permanent_symbols == {
            str(symbol).upper()
            for symbol in module.TICKERS
        }

        return (
            expected_production_history
        )

    monkeypatch.setattr(
        module,
        "production_rows",
        fake_production_rows,
    )

    def fake_performance_before_date(
        *,
        production_history,
        trading_date,
    ):
        assert (
            production_history
            is expected_production_history
        )

        assert (
            trading_date
            == "2026-08-14"
        )

        seen.append("MANIPULATION")
        return manipulation

    monkeypatch.setattr(
        module,
        "performance_before_date",
        fake_performance_before_date,
    )

    result = (
        module
        .load_live_committed_history(
            trading_date="2026-08-14",
            research_dir=tmp_path,
        )
    )

    assert result.source_path == source

    assert (
        result.production_history
        is expected_production_history
    )

    assert (
        result.manipulation
        is manipulation
    )

    assert seen == [
        "MANIPULATION",
    ]
    assert not hasattr(result, "quick_flip")
