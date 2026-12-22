import re

import numpy as np
import pandas as pd
import pytest
import yaml

from src.models.registry import gain
from src.models.metrics import bootstrap_auc_diff
from src.monitoring.ab_test import (
    analyze_ab,
    client_id,
    expected_variant,
    two_proportions,
    verdict,
)

CFG = {"bootstrap": 200, "auc_margin": 0.02, "seed": 0}


def test_variant_matches_httproute_regex():
    with open("deployment/kubernetes/experiments/httproute-ab.yaml") as f:
        route = yaml.safe_load(f)
    regex = route["spec"]["rules"][0]["matches"][0]["headers"][0]["value"]
    ids = [client_id(i) for i in range(2000)]
    for cid in ids:
        assert (re.fullmatch(regex, cid) is not None) == (expected_variant(cid) == "b")
    share_b = np.mean([expected_variant(c) == "b" for c in ids])
    assert 0.45 < share_b < 0.55


def test_two_proportions():
    assert two_proportions(100, 1000, 100, 1000) == pytest.approx(1.0)
    assert two_proportions(100, 1000, 200, 1000) < 0.001


def test_paired_bootstrap_is_narrower():
    rng = np.random.default_rng(0)
    y = rng.integers(0, 2, 2000)
    p = np.clip(y * 0.3 + rng.random(2000) * 0.7, 0, 1)
    paired = bootstrap_auc_diff(y, p, y, p + 1e-4, 200, rng, paired=True)
    unpaired = bootstrap_auc_diff(y, p, y, p + 1e-4, 200, rng)
    assert paired[1] - paired[0] < unpaired[1] - unpaired[0]


@pytest.mark.parametrize(
    "ci, expected",
    [((-0.01, 0.01), "B не хуже A"), ((-0.05, -0.01), "B хуже A")],
)
def test_verdict(ci, expected):
    assert verdict(ci, 0.02) == expected
    assert "мало" in verdict((-0.03, 0.03), 0.02)


def test_analyze_ab_groups():
    rng = np.random.default_rng(1)
    n = 3000
    ids = [client_id(i, "t") for i in range(n)]
    y = rng.integers(0, 2, n)
    res = pd.DataFrame(
        {
            "client_id": ids,
            "target": y,
            "proba": np.clip(y * 0.4 + rng.random(n) * 0.6, 0, 1),
            "latency_ms": rng.random(n) * 10,
        }
    )
    res["model_version"] = [
        "v2" if expected_variant(c) == "b" else "v1" for c in res["client_id"]
    ]
    out = analyze_ab(res, 0.5, CFG, rng)
    assert (out["version_a"], out["version_b"]) == ("v1", "v2")
    assert out["routed_as_expected"] == 1.0
    assert out["a"]["n"] + out["b"]["n"] == n
    assert out["srm_p_value"] > 0.01


def test_gain_needs_real_improvement():
    report = {
        "mode": "shadow",
        "auc_diff": 0.0,
        "auc_diff_ci95": [-0.0001, 0.0001],
        "server_p95_ms_a": 11.5,
        "server_p95_ms_b": 11.4,
    }
    assert gain(report) == ""
    assert gain({**report, "server_p95_ms_b": 8.0})
    assert gain({**report, "auc_diff": 0.02, "auc_diff_ci95": [0.01, 0.03]})
