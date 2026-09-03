from pathlib import Path
from types import SimpleNamespace

from trading_bot.models import Stock
from trading_bot.risk_adjusted_allocator import (
    RiskAdjustedOpportunity,
)
from trading_bot.risk_adjusted_live_shadow import (
    build_causal_dominance_equal_weight_shadow,
    current_production_allocations,
    derive_original_daily_pool,
    find_latest_realized_master_before,
)


def test_latest_master_excludes_current_day(
    tmp_path,
):
    directory = Path(tmp_path)

    old = (
        directory
        / (
            "scanner_realized_master_"
            "2026-03-02_to_2026-08-12.csv"
        )
    )

    correct = (
        directory
        / (
            "scanner_realized_master_"
            "2026-03-02_to_2026-08-13.csv"
        )
    )

    current = (
        directory
        / (
            "scanner_realized_master_"
            "2026-03-02_to_2026-08-14.csv"
        )
    )

    future = (
        directory
        / (
            "scanner_realized_master_"
            "2026-03-02_to_2026-08-15.csv"
        )
    )

    for path in (
        old,
        correct,
        current,
        future,
    ):
        path.write_text(
            "date,symbol\n",
            encoding="utf-8",
        )

    selected = (
        find_latest_realized_master_before(
            trading_date="2026-08-14",
            research_dir=directory,
        )
    )

    assert selected == correct


def test_original_pool_reconstructs_reservations():
    stock = Stock(
        symbol="OPEN"
    )

    stock.webull_preview = {
        "status": "PREVIEW READY",
        "deployableCapitalPool": 6000.0,
        "reservedCapitalBeforeBatch": 3000.0,
    }

    pool = derive_original_daily_pool(
        stocks={
            "OPEN": stock,
        },
    )

    assert pool == 9000.0






def test_no_preview_metadata_returns_none():
    pool = derive_original_daily_pool(
        stocks={},
    )

    assert pool is None


def test_reads_actual_production_recommendations():
    stock = Stock(
        symbol="OPEN"
    )

    stock.webull_preview = {
        "status": "PREVIEW READY",
        "recommendedAllocation": 3000.0,
    }

    allocations = (
        current_production_allocations(
            stocks={
                "OPEN": stock,
            },
        )
    )

    assert allocations[
        (
            "MANIPULATION",
            "OPEN",
        )
    ] == 3000.0

def test_atomic_shadow_payload_write(
    tmp_path,
):
    import json

    from trading_bot.risk_adjusted_live_shadow import (
        write_live_shadow_payload_atomic,
    )

    output = (
        Path(tmp_path)
        / "shadow"
        / "2026-08-14.json"
    )

    payload = {
        "tradingDate": "2026-08-14",
        "shadowOnly": True,
        "productionSizingChanged": False,
    }

    written = (
        write_live_shadow_payload_atomic(
            payload=payload,
            output_path=output,
        )
    )

    assert written == output
    assert output.exists()

    loaded = json.loads(
        output.read_text(
            encoding="utf-8"
        )
    )

    assert loaded == payload
    assert not output.with_suffix(
        ".json.tmp"
    ).exists()


def test_live_snapshot_interface_is_manipulation_only(
    monkeypatch,
    tmp_path,
):
    import json
    import trading_bot.risk_adjusted_live_shadow as live_module

    history = SimpleNamespace(
        source_path=tmp_path / "historical.csv",
        source_start_date="2026-03-02",
        source_end_date="2026-08-13",
        model="V1",
        strict=True,
        performance=SimpleNamespace(
            manipulation=SimpleNamespace(
                filled_trades=30,
                expectancy_per_filled_trade_pct=1.0,
                win_rate_pct=60.0,
            ),
        ),
    )
    monkeypatch.setattr(
        live_module,
        "load_live_shadow_history",
        lambda **kwargs: history,
    )

    stock = Stock(
        symbol="OPEN",
        signal="INVEST",
        limit_buy=10.0,
        limit_sell=12.0,
        trading_stop_loss=9.0,
    )
    stock.webull_preview = {
        "status": "PREVIEW READY",
        "deployableCapitalPool": 1000.0,
        "reservedCapitalBeforeBatch": 0.0,
        "recommendedAllocation": 1000.0,
    }
    output = tmp_path / "shadow.json"

    written, payload = live_module.write_live_shadow_snapshot(
        trading_date="2026-08-14",
        stocks={"OPEN": stock},
        output_path=output,
    )

    assert written == output
    assert payload["status"] == "READY"
    serialized = json.dumps(payload).lower()
    assert "quickflip" not in serialized
    assert "quick_flip" not in serialized


def test_safe_bot_shadow_wrapper_isolates_failure(
    capsys,
):
    from trading_bot.bot import TradingBot

    bot = object.__new__(
        TradingBot
    )

    def fail_shadow(
        *,
        date_str,
    ):
        raise RuntimeError(
            "shadow failure"
        )

    bot.write_risk_adjusted_live_shadow = (
        fail_shadow
    )

    bot._run_risk_adjusted_live_shadow_safely(
        date_str="2026-08-14",
    )

    output = capsys.readouterr().out

    assert (
        "Risk-adjusted capital shadow "
        "report failed"
        in output
    )

    assert (
        "Live preview sizing remains unchanged"
        in output
    )


def test_safe_bot_shadow_wrapper_calls_writer():
    from trading_bot.bot import TradingBot

    bot = object.__new__(
        TradingBot
    )

    events = []

    bot.write_risk_adjusted_live_shadow = (
        lambda *,
        date_str: events.append(
            date_str
        )
    )

    bot._run_risk_adjusted_live_shadow_safely(
        date_str="2026-08-14",
    )

    assert events == [
        "2026-08-14"
    ]



def test_causal_dominance_shadow_manipulation_consumes_zero_reserve_pool():
    opportunities = [
        RiskAdjustedOpportunity(
            symbol="OPEN",
            strategy="MANIPULATION",
            expected_reward_pct=2.0,
            expected_risk_pct=1.0,
        ),
        RiskAdjustedOpportunity(
            symbol="SOUN",
            strategy="MANIPULATION",
            expected_reward_pct=1.5,
            expected_risk_pct=1.0,
        ),
    ]

    payload = (
        build_causal_dominance_equal_weight_shadow(
            opportunities=opportunities,
            deployable_pool=9000.0,
            production_allocations={},
        )
    )

    assert len(
        payload["events"]
    ) == 1

    event = payload[
        "events"
    ][0]

    assert (
        event["eventTime"]
        == "09:45_ET"
    )

    assert (
        event["decisionReason"]
        == "EQUAL_WEIGHT_PORTFOLIO"
    )

    funded = [
        item
        for item
        in event["allocations"]
        if item["allocationWeight"]
        > 0
    ]

    assert len(funded) == 2

    assert {
        item[
            "recommendedAllocation"
        ]
        for item in funded
    } == {
        4500.0,
    }

    assert payload["allocated"] == 9000.0
    assert payload["cashRetained"] == 0.0


def test_live_payload_preserves_v2_and_adds_causal_dominance_shadow(
    monkeypatch,
):
    import trading_bot.risk_adjusted_live_shadow as live_module

    from trading_bot.risk_adjusted_live_shadow import (
        build_live_shadow_payload,
    )

    opportunities = [
        RiskAdjustedOpportunity(
            symbol="OPEN",
            strategy="MANIPULATION",
            expected_reward_pct=2.0,
            expected_risk_pct=1.0,
        ),
        RiskAdjustedOpportunity(
            symbol="SOUN",
            strategy="MANIPULATION",
            expected_reward_pct=1.5,
            expected_risk_pct=1.0,
        ),
    ]

    history = SimpleNamespace(
        source_path=Path(
            "runtime/research/"
            "scanner_realized_master_"
            "2026-03-02_to_2026-08-13.csv"
        ),
        source_start_date="2026-03-02",
        source_end_date="2026-08-13",
        model="V1",
        strict=True,
        performance=SimpleNamespace(
            manipulation=SimpleNamespace(
                filled_trades=100,
            ),
        ),
    )

    monkeypatch.setattr(
        live_module,
        "build_live_opportunities",
        lambda **kwargs: list(
            opportunities
        ),
    )

    monkeypatch.setattr(
        live_module,
        "current_production_allocations",
        lambda **kwargs: {
            (
                "MANIPULATION",
                "OPEN",
            ): 3000.0,
            (
                "MANIPULATION",
                "SOUN",
            ): 6000.0,
        },
    )

    payload = build_live_shadow_payload(
        trading_date="2026-08-14",
        history=history,
        stocks={},
        deployable_pool=9000.0,
    )

    # Existing V2 shadow output remains present.
    assert (
        "comparisons"
        in payload
    )

    assert (
        "decisionReason"
        in payload
    )

    assert (
        payload[
            "productionSizingChanged"
        ]
        is False
    )

    assert (
        payload["shadowOnly"]
        is True
    )

    # New policy is additional observation-only output.
    assert (
        "dominanceEqualWeightShadow"
        in payload
    )

    shadow = payload[
        "dominanceEqualWeightShadow"
    ]

    assert (
        shadow["method"]
        == (
            "CAUSAL_DOMINANCE_"
            "EQUAL_WEIGHT_SHADOW_V1"
        )
    )

    assert (
        shadow[
            "productionSizingChanged"
        ]
        is False
    )

    assert (
        shadow["shadowOnly"]
        is True
    )

    assert len(
        shadow["events"]
    ) == 1

    event = shadow[
        "events"
    ][0]

    assert (
        event["eventTime"]
        == "09:45_ET"
    )

    assert (
        event["decisionReason"]
        == "EQUAL_WEIGHT_PORTFOLIO"
    )

    funded = [
        item
        for item
        in event["allocations"]
        if item[
            "allocationWeight"
        ]
        > 0
    ]

    assert len(
        funded
    ) == 2

    assert {
        item[
            "recommendedAllocation"
        ]
        for item in funded
    } == {
        4500.0,
    }

    production = {
        (
            item["strategy"],
            item["symbol"],
        ): item[
            "productionRecommendedAllocation"
        ]
        for item in funded
    }

    assert production[
        (
            "MANIPULATION",
            "OPEN",
        )
    ] == 3000.0

    assert production[
        (
            "MANIPULATION",
            "SOUN",
        )
    ] == 6000.0

    import json

    serialized = json.dumps(payload).lower()
    assert "quickflip" not in serialized
    assert "quick_flip" not in serialized


def test_latest_history_prefers_longest_master_with_same_end_date(
    tmp_path,
):
    from trading_bot.risk_adjusted_live_shadow import (
        find_latest_realized_master_before,
    )

    full = (
        tmp_path
        / "scanner_realized_master_"
        "2026-03-02_to_2026-08-13.csv"
    )

    one_day = (
        tmp_path
        / "scanner_realized_master_"
        "2026-08-13_to_2026-08-13.csv"
    )

    older = (
        tmp_path
        / "scanner_realized_master_"
        "2026-03-02_to_2026-08-12.csv"
    )

    for item in (
        full,
        one_day,
        older,
    ):
        item.write_text(
            "date,symbol\n",
            encoding="utf-8",
        )

    selected = (
        find_latest_realized_master_before(
            trading_date="2026-08-14",
            research_dir=tmp_path,
        )
    )

    assert selected == full


def test_latest_history_excludes_current_and_future_data(
    tmp_path,
):
    from trading_bot.risk_adjusted_live_shadow import (
        find_latest_realized_master_before,
    )

    valid = (
        tmp_path
        / "scanner_realized_master_"
        "2026-03-02_to_2026-08-13.csv"
    )

    current = (
        tmp_path
        / "scanner_realized_master_"
        "2026-03-02_to_2026-08-14.csv"
    )

    future = (
        tmp_path
        / "scanner_realized_master_"
        "2026-03-02_to_2026-08-17.csv"
    )

    for item in (
        valid,
        current,
        future,
    ):
        item.write_text(
            "date,symbol\n",
            encoding="utf-8",
        )

    selected = (
        find_latest_realized_master_before(
            trading_date="2026-08-14",
            research_dir=tmp_path,
        )
    )

    assert selected == valid
