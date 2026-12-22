from datetime import date

import numpy as np
import pytest

from src.data.columns import FEATURE_COLS, TARGET
from src.data.make_dataset import clean_data
from src.retraining.dataset import (
    count_new_rows,
    holdout_set,
    in_holdout,
    list_batches,
    row_key,
    training_set,
)
from src.retraining.triggers import decide

CFG = {
    "holdout_share": 0.3,
    "eval_weeks": 2,
    "recent_weight": 5,
    "min_new_rows": 5000,
}


@pytest.fixture
def df(raw_sample):
    return clean_data(raw_sample)


@pytest.fixture
def base(df):
    # как в проекте: train и новые клиенты - разные строки
    return df.iloc[:500]


@pytest.fixture
def pool(df):
    return df.iloc[500:]


@pytest.fixture
def incoming(tmp_path, pool):
    rng = np.random.default_rng(0)
    for day in ["2026-11-02", "2026-11-09", "2026-11-16"]:
        pool.sample(n=300, random_state=rng).to_csv(
            tmp_path / f"{day}.csv", index=False
        )
    (tmp_path / "notes.csv").write_text("не батч\n")
    return tmp_path


def test_row_key_ignores_target_and_index(df):
    flipped = df.copy()
    flipped[TARGET] = 1 - flipped[TARGET]
    flipped.index = flipped.index + 100
    assert (row_key(df) == row_key(flipped)).all()


def test_holdout_share(df):
    share = in_holdout(df, 0.3).mean()
    assert 0.2 < share < 0.4


def test_list_batches_by_date(incoming):
    days = [d.isoformat() for d, _ in list_batches(incoming)]
    assert days == ["2026-11-02", "2026-11-09", "2026-11-16"]
    assert len(list_batches(incoming, until=date(2026, 11, 9))) == 2
    assert len(list_batches(incoming, after=date(2026, 11, 2))) == 2
    assert count_new_rows(incoming, date(2026, 11, 2), date(2026, 11, 16)) == 600


def test_holdout_takes_last_weeks(incoming):
    holdout, weeks = holdout_set(incoming, date(2026, 11, 16), CFG)
    assert weeks == ["2026-11-09", "2026-11-16"]
    assert in_holdout(holdout, 0.3).all()


def test_training_set_has_no_holdout_clients(base, incoming, monkeypatch):
    monkeypatch.setattr("src.retraining.dataset.MIN_NEW_ROWS", 100)
    fit, val, reference, n_new = training_set(
        base, incoming, date(2026, 11, 16), CFG, 0.15, 0
    )
    for part in (fit, val, reference):
        assert not in_holdout(part, 0.3).any()
    holdout, _ = holdout_set(incoming, date(2026, 11, 16), CFG)
    assert not set(row_key(holdout)) & set(row_key(fit))
    # в эталоне каждый клиент один раз, новые строки повторены только в fit
    assert not reference.duplicated(FEATURE_COLS).any()
    assert n_new > 100
    assert len(fit) > len(reference)


def test_training_set_keeps_latest_label(base, pool, tmp_path, monkeypatch):
    monkeypatch.setattr("src.retraining.dataset.MIN_NEW_ROWS", 100)
    batch = pool[~in_holdout(pool, 0.3)]
    batch.to_csv(tmp_path / "2026-11-02.csv", index=False)
    relabeled = batch.assign(**{TARGET: 1})
    relabeled.to_csv(tmp_path / "2026-11-09.csv", index=False)
    _, val, _, n_new = training_set(base, tmp_path, date(2026, 11, 9), CFG, 0.15, 0)
    assert n_new == len(batch)
    # val только из новых строк, и у них последняя разметка
    assert (val[TARGET] == 1).all()


def test_decide_reasons():
    cfg = {"min_new_rows": 5000}
    assert decide({"retrain_recommended": False}, 100, cfg) == (False, [])
    retrain, reasons = decide(
        {"retrain_recommended": True, "status": "concept_drift"}, 6000, cfg
    )
    assert retrain and len(reasons) == 2
    assert decide({"retrain_recommended": False}, 0, cfg, force=True)[0]
