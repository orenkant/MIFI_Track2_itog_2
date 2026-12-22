"""Данные для переобучения: недельные батчи, отложенная часть и выборка кандидата."""

from datetime import date
from pathlib import Path

import pandas as pd
from sklearn.model_selection import train_test_split

from src.data.columns import FEATURE_COLS, TARGET

# меньше - val из новых строк слишком мал, тогда учусь как раньше, на train
MIN_NEW_ROWS = 1000


def row_key(df):
    """Хеш признаков клиента: один и тот же клиент в разных неделях даёт один ключ."""
    return pd.util.hash_pandas_object(df[FEATURE_COLS], index=False).to_numpy()


def in_holdout(df, share):
    return row_key(df) % 100 < round(share * 100)


def list_batches(incoming_dir, until=None, after=None):
    """[(дата, путь)] батчей data/incoming/<дата>.csv по возрастанию даты."""
    out = []
    for path in sorted(Path(incoming_dir).glob("*.csv")):
        try:
            day = date.fromisoformat(path.stem)
        except ValueError:
            continue
        if (until is None or day <= until) and (after is None or day > after):
            out.append((day, path))
    return out


def count_new_rows(incoming_dir, after, until):
    """Размеченные строки, пришедшие после обучения champion."""
    return sum(
        len(pd.read_csv(path)) for _, path in list_batches(incoming_dir, until, after)
    )


def holdout_set(incoming_dir, until, cfg):
    """Отложенная часть последних eval_weeks недель: на ней сравниваю модели."""
    batches = list_batches(incoming_dir, until)[-cfg["eval_weeks"] :]
    parts = [pd.read_csv(path) for _, path in batches]
    parts = [df[in_holdout(df, cfg["holdout_share"])] for df in parts]
    return pd.concat(parts, ignore_index=True), [d.isoformat() for d, _ in batches]


def training_set(base, incoming_dir, until, cfg, val_size, seed):
    """Выборки для кандидата: fit, val и эталон для отчётов дрифта.

    base - исходный train. Из батчей беру только клиентов вне отложенной части,
    у клиента, который пришёл несколько раз, оставляю последнюю разметку.
    Новые строки повторяю recent_weight раз. Val - только новые строки: по нему
    ранняя остановка и порог, а со старым train в val сеть останавливалась
    раньше, чем успевала подстроиться под новые данные.
    """
    parts = []
    for day, path in list_batches(incoming_dir, until):
        df = pd.read_csv(path)
        parts.append(df[~in_holdout(df, cfg["holdout_share"])].assign(_day=day))
    new = pd.concat(parts, ignore_index=True) if parts else base.iloc[0:0]
    if len(new):
        new = new.sort_values("_day").drop_duplicates(FEATURE_COLS, keep="last")
    new = new.drop(columns="_day", errors="ignore")
    # клиенты из отложенной части не должны попасть в обучение и через train,
    # а если клиент из train пришёл снова, верна новая разметка
    base = base[~in_holdout(base, cfg["holdout_share"])]
    base = base[~pd.Series(row_key(base)).isin(row_key(new)).to_numpy()]

    def split(df):
        return train_test_split(
            df, test_size=val_size, stratify=df[TARGET], random_state=seed
        )

    base_fit, base_val = split(base)
    weight = cfg["recent_weight"]
    if len(new) >= MIN_NEW_ROWS:
        new_fit, val = split(new)
        fit = pd.concat([base_fit] + [new_fit] * weight, ignore_index=True)
    else:
        fit, val = base_fit, base_val
    reference = pd.concat([base, new], ignore_index=True)
    return fit, val, reference, len(new)
