# evidently в отдельном окружении (requirements-monitoring.txt), иначе тест пропускаю
import numpy as np
import pytest

pytest.importorskip("evidently")

from src.data.columns import TARGET  # noqa: E402
from src.data.make_dataset import clean_data  # noqa: E402
from src.monitoring.drift_report import (  # noqa: E402
    PROBA,
    add_predictions,
    build_report,
    summarize,
    to_dataset,
)
from src.monitoring.simulate import concept, covariate, stable  # noqa: E402

CFG = {
    "drift_method": "psi",
    "drift_threshold": 0.2,
    "drift_warning": 0.1,
    "min_drifted_features": 2,
    "max_auc_drop": 0.05,
    "max_calibration_gap": 0.05,
}


class FakeScorer:
    """Модель-заглушка: риск растёт с просрочкой и падает с лимитом."""

    threshold = 0.5
    model_version = "fake"
    model_md5 = "0"

    def predict_proba(self, df):
        z = 0.9 * df["PAY_0"] - 0.000004 * df["LIMIT_BAL"] - 0.5
        return (1 / (1 + np.exp(-z))).to_numpy(np.float32)


@pytest.fixture(scope="module")
def setup(raw_sample):
    df = clean_data(raw_sample)
    scorer = FakeScorer()
    reference = add_predictions(df, scorer)
    from sklearn.metrics import roc_auc_score

    baseline = {"test_roc_auc": roc_auc_score(df[TARGET], reference[PROBA])}
    return df, scorer, reference, baseline


@pytest.fixture(scope="module")
def raw_sample():
    import pandas as pd

    from tests.conftest import SAMPLE_PATH

    return pd.read_csv(SAMPLE_PATH)


def run(setup, batch, cfg=CFG):
    df, scorer, reference, baseline = setup
    current = add_predictions(batch, scorer)
    with_target = TARGET in current
    snapshot = build_report(cfg, scorer.threshold, with_target).run(
        to_dataset(current, with_target), to_dataset(reference, with_target)
    )
    return summarize("test", snapshot, current, reference, cfg, baseline, scorer)


def test_stable_batch_is_ok(setup):
    summary = run(setup, stable(setup[0], 500, np.random.default_rng(0)))
    assert summary["status"] == "ok"
    assert not summary["retrain_recommended"]
    assert summary["quality"]["auc_drop"] < CFG["max_auc_drop"]


def test_covariate_shift_is_data_drift(setup):
    batch = covariate(setup[0], 500, np.random.default_rng(0), 0.5, 0.7)
    summary = run(setup, batch)
    assert summary["status"] == "data_drift"
    assert {"LIMIT_BAL", "PAY_0"} <= set(summary["data_drift"]["drifted_features"])
    assert summary["prediction_drift"]["detected"]
    assert summary["retrain_recommended"]


def test_concept_shift_without_feature_drift(setup):
    batch = concept(setup[0], 500, np.random.default_rng(0), flip_share=1.0)
    summary = run(setup, batch)
    assert not summary["data_drift"]["detected"]
    assert summary["status"] == "concept_drift"
    assert summary["quality"]["calibration_shift"] > CFG["max_calibration_gap"]


def test_batch_without_labels(setup):
    batch = stable(setup[0], 300, np.random.default_rng(1)).drop(columns=[TARGET])
    summary = run(setup, batch)
    assert summary["quality"] is None
    assert summary["status"] == "ok"
