import os
from pathlib import Path
import subprocess
import sys

import pytest


PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    "variable",
    [
        "WEBULL_MAX_TOTAL_EXPOSURE_DOLLARS",
        "WEBULL_OPERATIONAL_EXPOSURE_CAP_DOLLARS",
    ],
)
@pytest.mark.parametrize(
    "non_finite",
    ["nan", "inf", "-inf"],
)
def test_non_finite_exposure_configuration_stops_startup(
    variable,
    non_finite,
):
    environment = os.environ.copy()
    environment[variable] = non_finite

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import trading_bot.config",
        ],
        cwd=PROJECT_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "must be finite" in result.stderr
