from datetime import date

import numpy as np
import pandas as pd
import pytest

from src.data.columns import FEATURE_COLS, TARGET
from src.data.make_dataset import clean_data
from src.data.validation import validate_dataframe
from src.monitoring.simulate import concept, covariate, make_batches, stable


@pytest.fixture
def df(raw_sample):
    return clean_data(raw_sample)


@pytest.fixture
def rng():
    return np.random.default_rng(0)


def test_stable_keeps_distribution(df, rng):
    batch = stable(df, 300, rng)
    assert len(batch) == 300
    assert abs(batch[TARGET].mean() - df[TARGET].mean()) < 0.1


def test_covariate_shifts_features(df, rng):
    batch = covariate(df, 300, rng, risky_share=0.5, limit_factor=0.7)
    assert len(batch) == 300
    assert (batch["PAY_0"] >= 1).mean() == 0.5
    assert batch["LIMIT_BAL"].median() < df["LIMIT_BAL"].median()
    # сдвинутые данные всё ещё проходят валидацию: это дрифт, а не ошибка в данных
    ok, _ = validate_dataframe(
        pd.DataFrame(batch[FEATURE_COLS]), with_target=False, with_id=False
    )
    assert ok


def test_concept_changes_only_target(df, rng):
    batch = concept(df, 500, rng, flip_share=1.0)
    source = df.loc[batch.index]
    pd.testing.assert_frame_equal(batch[FEATURE_COLS], source[FEATURE_COLS])
    assert batch[TARGET].mean() > source[TARGET].mean()
    # дефолты не исчезают, только добавляются
    assert (batch[TARGET] >= source[TARGET]).all()


def test_make_batches_plan(df):
    weeks = [{"scenario": "stable"}, {"scenario": "covariate", "risky_share": 0.4}]
    batches = make_batches(df, weeks, 200, date(2026, 11, 2), seed=1)
    assert [d.isoformat() for d, _ in batches] == ["2026-11-02", "2026-11-09"]
    assert all(len(b) == 200 for _, b in batches)
    again = make_batches(df, weeks, 200, date(2026, 11, 2), seed=1)
    pd.testing.assert_frame_equal(batches[1][1], again[1][1])


def test_params_readable_by_dvc():
    # DVC не принимает даты в params.yaml, поэтому start_date записан строкой
    import yaml

    def walk(value):
        if isinstance(value, dict):
            return all(walk(v) for v in value.values())
        if isinstance(value, list):
            return all(walk(v) for v in value)
        return value is None or isinstance(value, (str, int, float, bool))

    with open("params.yaml") as f:
        assert walk(yaml.safe_load(f))
