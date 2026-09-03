from types import SimpleNamespace

from trading_bot.models import Stock
from trading_bot.risk_adjusted_allocator import (
    build_shadow_risk_adjusted_plan,
)
from trading_bot.risk_adjusted_strategy_adapters import (
    build_manipulation_opportunity,
)


def history(
    *,
    expectancy=1.0,
    win_rate=60.0,
    filled=30,
):
    return SimpleNamespace(
        expectancy_per_filled_trade_pct=(
            expectancy
        ),
        win_rate_pct=win_rate,
        filled_trades=filled,
    )


def manipulation_stock(
    *,
    symbol="OPEN",
    entry=10.0,
    target=11.0,
    stop=9.5,
):
    return Stock(
        symbol=symbol,
        signal="INVEST",
        limit_buy=entry,
        limit_sell=target,
        trading_stop_loss=stop,
    )


def test_manipulation_uses_real_stop_risk():
    opportunity = (
        build_manipulation_opportunity(
            manipulation_stock(
                entry=10.0,
                target=11.0,
                stop=9.5,
            ),
            performance=history(),
        )
    )

    assert (
        opportunity.expected_reward_pct
        == 10.0
    )

    assert (
        opportunity.expected_risk_pct
        == 5.0
    )


def test_manipulation_preserves_history():
    opportunity = (
        build_manipulation_opportunity(
            manipulation_stock(),
            performance=history(
                expectancy=1.4,
                win_rate=64.0,
                filled=42,
            ),
        )
    )

    assert opportunity.expectancy_pct == 1.4
    assert opportunity.win_rate_pct == 64.0
    assert opportunity.historical_samples == 42
















def test_adapter_output_remains_shadow_only():
    opportunity = (
        build_manipulation_opportunity(
            manipulation_stock(),
            performance=history(),
        )
    )

    plan = build_shadow_risk_adjusted_plan(
        [opportunity],
        deployable_pool=5000.0,
    )

    assert plan.shadow_only is True
