import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_NAMES = (
    "WEBULL_SANDBOX_EXIT_MANAGEMENT_ENABLED",
    "WEBULL_PROTECTIVE_EXIT_MAX_SNAPSHOT_AGE_SECONDS",
    "WEBULL_PROTECTIVE_EXIT_LEDGER_FILE",
    "WEBULL_PERSONAL_HOLDING_QUANTITIES",
)


def run_config(overrides=None):
    environment = os.environ.copy()
    for name in CONFIG_NAMES:
        environment.pop(name, None)
    environment.update(overrides or {})
    script = """
import json
from trading_bot import config
print(json.dumps({
    "management_enabled": config.WEBULL_SANDBOX_EXIT_MANAGEMENT_ENABLED,
    "max_age": config.WEBULL_PROTECTIVE_EXIT_MAX_SNAPSHOT_AGE_SECONDS,
    "ledger": str(config.WEBULL_PROTECTIVE_EXIT_LEDGER_FILE),
    "quantities": config.WEBULL_PERSONAL_HOLDING_QUANTITIES,
}))
"""
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=PROJECT_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


def test_exit_management_defaults_off_and_ledger_is_runtime():
    result = run_config()

    assert result.returncode == 0, result.stderr
    values = json.loads(result.stdout)
    assert values["management_enabled"] is False
    assert values["max_age"] == 60
    assert values["ledger"].endswith(
        "runtime/webull_protective_exits.json"
    )
    assert values["quantities"] == {}


def test_personal_holding_quantities_are_normalized():
    result = run_config({
        "WEBULL_PERSONAL_HOLDING_QUANTITIES": (
            "soun:2, AAPL:3.5"
        ),
    })

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["quantities"] == {
        "AAPL": 3.5,
        "SOUN": 2.0,
    }


@pytest.mark.parametrize(
    "value",
    [
        "SOUN",
        "SOUN:x",
        "SOUN:-1",
        "SOUN:inf",
        "SOUN:1,SOUN:2",
        ":1",
    ],
)
def test_invalid_personal_holding_quantities_stop_startup(value):
    result = run_config({
        "WEBULL_PERSONAL_HOLDING_QUANTITIES": value,
    })

    assert result.returncode != 0
    assert "WEBULL_PERSONAL_HOLDING_QUANTITIES" in result.stderr


@pytest.mark.parametrize("value", ["0", "-1", "not-a-number"])
def test_invalid_snapshot_age_stops_startup(value):
    result = run_config({
        "WEBULL_PROTECTIVE_EXIT_MAX_SNAPSHOT_AGE_SECONDS": value,
    })

    assert result.returncode != 0
    assert (
        "WEBULL_PROTECTIVE_EXIT_MAX_SNAPSHOT_AGE_SECONDS"
        in result.stderr
    )


def test_only_explicit_true_token_arms_sandbox_exit_management():
    armed = run_config({
        "WEBULL_SANDBOX_EXIT_MANAGEMENT_ENABLED": "true",
    })
    malformed = run_config({
        "WEBULL_SANDBOX_EXIT_MANAGEMENT_ENABLED": "surprise",
    })

    assert json.loads(armed.stdout)["management_enabled"] is True
    assert json.loads(malformed.stdout)["management_enabled"] is False
