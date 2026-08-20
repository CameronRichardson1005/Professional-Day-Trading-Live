from datetime import datetime
from zoneinfo import ZoneInfo

from .indicators import calculate_wilder_atr


def daily_bar_date(bar: dict) -> str:
    text = str(bar["t"]).strip()

    if text.endswith("Z"):
        text = text[:-1] + "+00:00"

    return (
        datetime
        .fromisoformat(text)
        .astimezone(
            ZoneInfo("America/New_York")
        )
        .strftime("%Y-%m-%d")
    )


def build_atr_by_date(
    *,
    daily_bars: list[dict],
    test_dates: list[str],
    period: int = 14,
) -> dict[str, float]:
    """
    Build Wilder ATR values using ONLY daily bars before
    each test date.

    This prevents look-ahead bias.
    """
    sorted_daily = sorted(
        daily_bars,
        key=lambda bar: str(bar["t"]),
    )

    result = {}

    for test_date in sorted(
        set(test_dates)
    ):
        prior = [
            bar
            for bar in sorted_daily
            if daily_bar_date(bar)
            < test_date
        ]

        if len(prior) < period + 1:
            continue

        atr = calculate_wilder_atr(
            bars=prior,
            period=period,
        )

        if atr is not None:
            result[test_date] = atr

    return result
