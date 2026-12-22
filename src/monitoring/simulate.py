"""Поток новых клиентов по неделям: без сдвига, сдвиг данных и сдвиг зависимости."""

import argparse
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from src.data.columns import TARGET


def stable(df, n, rng):
    """Клиенты из того же распределения, что и train."""
    return df.sample(n=n, random_state=rng)


def covariate(df, n, rng, risky_share=0.5, limit_factor=0.7):
    """Сдвиг состава клиентов: больше просрочек в последнем месяце и ниже лимиты.

    Строки остаются реальными клиентами из теста, меняется только их доля
    (в train клиентов с PAY_0 >= 1 около 23%).
    """
    risky = df[df["PAY_0"] >= 1]
    other = df[df["PAY_0"] < 1]
    n_risky = int(round(n * risky_share))
    out = pd.concat(
        [
            risky.sample(n=n_risky, replace=n_risky > len(risky), random_state=rng),
            other.sample(n=n - n_risky, random_state=rng),
        ]
    )
    out["LIMIT_BAL"] = (out["LIMIT_BAL"] * limit_factor).round(-3).clip(lower=10_000)
    return out.sample(frac=1, random_state=rng)


def concept(df, n, rng, flip_share=0.5, utilization=0.5):
    """Признаки те же, меняется связь с таргетом: дефолтят и клиенты без просрочек,
    у которых долг больше половины лимита (как при росте ставок)."""
    out = df.sample(n=n, random_state=rng).copy()
    used = out["BILL_AMT1"] / out["LIMIT_BAL"]
    segment = (out[TARGET] == 0) & (out["PAY_0"] <= 0) & (used > utilization)
    flip = segment & (rng.random(len(out)) < flip_share)
    out.loc[flip, TARGET] = 1
    return out


SCENARIOS = {"stable": stable, "covariate": covariate, "concept": concept}


def make_batches(df, weeks, batch_size, start, seed=42):
    """Список (дата недели, батч) по плану недель из params.yaml."""
    rng = np.random.default_rng(seed)
    batches = []
    for i, week in enumerate(weeks):
        week = dict(week)
        scenario = SCENARIOS[week.pop("scenario")]
        batch = scenario(df, batch_size, rng, **week).reset_index(drop=True)
        batches.append((start + timedelta(weeks=i), batch))
    return batches


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--params", default="params.yaml")
    parser.add_argument("--source", default="data/processed/test.csv")
    parser.add_argument("--out-dir", default="data/incoming")
    args = parser.parse_args()

    with open(args.params) as f:
        cfg = yaml.safe_load(f)["monitoring"]["simulation"]

    df = pd.read_csv(args.source)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    start = date.fromisoformat(str(cfg["start_date"]))
    batches = make_batches(df, cfg["weeks"], cfg["batch_size"], start, cfg["seed"])
    for (day, batch), week in zip(batches, cfg["weeks"]):
        path = out_dir / f"{day.isoformat()}.csv"
        batch.to_csv(path, index=False)
        print(
            f"{path}: {week['scenario']}, {len(batch)} клиентов, "
            f"доля дефолтов {batch[TARGET].mean():.3f}"
        )


if __name__ == "__main__":
    main()
