import json
import os
from datetime import UTC, datetime

import pytest

from trading_bot.webull_preview_store import (
    WebullPreviewStore,
    WebullPreviewStoreError,
)


def preview(symbol="OPEN"):
    return {
        "symbol": symbol,
        "quantity": 10,
        "limitPrice": 4.25,
        "targetPrice": 4.60,
        "tradingStopPrice": 4.10,
        "proposedExposure": 42.5,
        "status": "PREVIEW READY",
        "createdAt": datetime(
            2026,
            8,
            6,
            18,
            30,
            tzinfo=UTC,
        ).isoformat(),
    }


def test_load_previews_returns_all_validated_records(tmp_path):
    store = WebullPreviewStore(tmp_path / "previews.json")
    store.save_previews([preview("RIVN"), preview("OPEN")])

    loaded = store.load_previews()

    assert tuple(item["symbol"] for item in loaded) == ("OPEN", "RIVN")
    loaded[0]["symbol"] = "CHANGED"
    assert store.load_previews()[0]["symbol"] == "OPEN"


@pytest.mark.parametrize(
    "field",
    [
        "quantity",
        "limitPrice",
        "proposedExposure",
        "targetPrice",
        "tradingStopPrice",
        "rewardRisk",
    ],
)
def test_load_previews_rejects_boolean_numeric_evidence(tmp_path, field):
    path = tmp_path / "previews.json"
    malformed = preview()
    malformed[field] = True
    path.write_text(
        json.dumps({"version": 1, "previews": [malformed]}),
        encoding="utf-8",
    )

    with pytest.raises(WebullPreviewStoreError):
        WebullPreviewStore(path).load_previews()


def test_preview_survives_restart(tmp_path):
    path = tmp_path / "previews.json"

    WebullPreviewStore(path).save_previews([
        preview()
    ])

    restarted = WebullPreviewStore(path)

    stored = restarted.load_preview("open")

    assert stored is not None
    assert stored["symbol"] == "OPEN"
    assert stored["quantity"] == 10
    assert stored["limitPrice"] == 4.25
    assert stored["proposedExposure"] == 42.5


def test_store_file_is_private(tmp_path):
    path = tmp_path / "previews.json"

    WebullPreviewStore(path).save_previews([
        preview()
    ])

    assert os.stat(path).st_mode & 0o777 == 0o600


def test_rejects_sensitive_fields(tmp_path):
    unsafe = preview()
    unsafe["approvalToken"] = "secret"

    with pytest.raises(
        WebullPreviewStoreError,
        match="unsupported fields",
    ):
        WebullPreviewStore(
            tmp_path / "previews.json"
        ).save_previews([unsafe])


def test_rejects_exposure_mismatch(tmp_path):
    invalid = preview()
    invalid["proposedExposure"] = 99.0

    with pytest.raises(
        WebullPreviewStoreError,
        match="does not match",
    ):
        WebullPreviewStore(
            tmp_path / "previews.json"
        ).save_previews([invalid])


def test_file_contains_only_redacted_fields(
    tmp_path,
):
    path = tmp_path / "previews.json"

    WebullPreviewStore(path).save_previews([
        preview()
    ])

    payload = json.loads(
        path.read_text(encoding="utf-8")
    )
    record = payload["previews"][0]

    assert set(record) == {
        "symbol",
        "quantity",
        "limitPrice",
        "targetPrice",
        "tradingStopPrice",
        "proposedExposure",
        "status",
        "createdAt",
    }

    serialized = json.dumps(payload)

    assert "approvalToken" not in serialized
    assert "accountId" not in serialized
    assert "token_hash" not in serialized
    assert "proposalFingerprint" not in serialized


def test_strategy_metadata_survives_restart(
    tmp_path,
):
    path = tmp_path / "previews.json"

    enriched = preview()
    enriched.update({
        "strategyName": "MANIPULATION_OPENING_15M",
        "rewardRisk": 2.25,
        "confirmationTime": "10:07",
        "retracementPrice": 4.24,
        "impulseAtrMultiple": 0.82,
        "pullbackVolumeRatio": 0.61,
    })

    WebullPreviewStore(path).save_previews([
        enriched
    ])

    stored = WebullPreviewStore(
        path
    ).load_preview("OPEN")

    assert stored is not None
    assert stored["strategyName"] == (
        "MANIPULATION_OPENING_15M"
    )
    assert stored["rewardRisk"] == 2.25
    assert stored["confirmationTime"] == "10:07"
    assert stored["retracementPrice"] == 4.24
    assert stored["impulseAtrMultiple"] == 0.82
    assert stored["pullbackVolumeRatio"] == 0.61


def test_legacy_preview_without_strategy_metadata_loads(
    tmp_path,
):
    path = tmp_path / "previews.json"

    WebullPreviewStore(path).save_previews([
        preview()
    ])

    stored = WebullPreviewStore(
        path
    ).load_preview("OPEN")

    assert stored is not None
    assert "strategyName" not in stored
    assert "rewardRisk" not in stored
    assert "confirmationTime" not in stored
    assert "retracementPrice" not in stored
    assert "impulseAtrMultiple" not in stored
    assert "pullbackVolumeRatio" not in stored


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("rewardRisk", -1),
        ("retracementPrice", 0),
        ("impulseAtrMultiple", -0.1),
        ("pullbackVolumeRatio", -0.1),
        ("rewardRisk", float("nan")),
        ("rewardRisk", float("inf")),
    ],
)
def test_rejects_invalid_strategy_metadata(
    tmp_path,
    field,
    value,
):
    invalid = preview()
    invalid[field] = value

    with pytest.raises(
        WebullPreviewStoreError,
    ):
        WebullPreviewStore(
            tmp_path / "previews.json"
        ).save_previews([invalid])


@pytest.mark.parametrize(
    "strategy_name",
    [
        "QUICK_FLIP",
        "quick flip",
        " Quick_Flip ",
    ],
)
def test_new_quick_flip_preview_record_is_rejected(
    tmp_path,
    strategy_name,
):
    retired = preview()
    retired["strategyName"] = strategy_name

    with pytest.raises(
        WebullPreviewStoreError,
        match="retired strategy",
    ):
        WebullPreviewStore(
            tmp_path / "previews.json"
        ).save_previews([retired])


def test_historical_quick_flip_record_remains_readable(
    tmp_path,
):
    path = tmp_path / "previews.json"
    retired = {
        "symbol": "OPEN",
        "quantity": 10,
        "limitPrice": 9.50,
        "takeProfit1": 10.00,
        "takeProfit2": 10.50,
        "proposedExposure": 95.00,
        "strategyName": "QUICK_FLIP",
        "status": "PREVIEW READY",
        "createdAt": "2026-08-11T18:45:00Z",
    }
    path.write_text(
        json.dumps({
            "version": 1,
            "previews": [retired],
        }),
        encoding="utf-8",
    )

    records = WebullPreviewStore(path).load_previews()

    assert records[0]["strategyName"] == "QUICK_FLIP"
    assert records[0]["takeProfit1"] == 10.00
    assert records[0]["takeProfit2"] == 10.50
