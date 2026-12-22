from pathlib import Path

import pytest

SAMPLE_PATH = Path(__file__).parent / "data" / "sample.csv"


@pytest.fixture
def raw_sample():
    # pandas импортирую здесь: тест DAG идёт в окружении Airflow без pandas
    import pandas as pd

    # 1000 строк из исходного датасета (стратифицированно по таргету)
    return pd.read_csv(SAMPLE_PATH)
