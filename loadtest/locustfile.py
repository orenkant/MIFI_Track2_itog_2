"""Нагрузочный тест API через Gateway (Locust)."""

import csv
import os
import random

import requests
from locust import HttpUser, between, events, task

CLIENTS_CSV = os.getenv("CLIENTS_CSV", "clients.csv")
API_KEY = os.getenv("API_KEY", "")
BATCH_SIZE = int(os.getenv("BATCH_SIZE", "64"))
HEADERS = {"X-API-Key": API_KEY}

INT_COLS = {"SEX", "EDUCATION", "MARRIAGE", "AGE"} | {
    f"PAY_{i}" for i in (0, 2, 3, 4, 5, 6)
}
CLIENTS = []


def read_clients(path):
    with open(path) as f:
        return [
            {k: int(float(v)) if k in INT_COLS else float(v) for k, v in row.items()}
            for row in csv.DictReader(f)
        ]


@events.test_start.add_listener
def seed(environment, **kwargs):
    """Сидинг через API: реальные клиенты из теста, в нагрузку идут принятые API."""
    host = environment.host.rstrip("/")
    ready = requests.get(f"{host}/ready", timeout=10)
    ready.raise_for_status()
    print(f"API готов: {ready.json()}")

    rows = read_clients(CLIENTS_CSV)
    for start in range(0, len(rows), 500):
        chunk = rows[start : start + 500]
        resp = requests.post(
            f"{host}/predict_batch", json=chunk, headers=HEADERS, timeout=30
        )
        if resp.status_code == 200:
            CLIENTS.extend(chunk)
        else:
            print(f"Пачка {start}: API вернул {resp.status_code}, пропускаю")
    if not CLIENTS:
        raise RuntimeError("Сидинг не прошёл: API не принял ни одного клиента")
    print(f"Сидинг: {len(CLIENTS)} из {len(rows)} клиентов")


class ApiUser(HttpUser):
    wait_time = between(0.05, 0.15)

    @task(10)
    def predict(self):
        self.client.post(
            "/predict", json=random.choice(CLIENTS), headers=HEADERS, name="/predict"
        )

    @task(1)
    def predict_batch(self):
        self.client.post(
            "/predict_batch",
            json=random.sample(CLIENTS, BATCH_SIZE),
            headers=HEADERS,
            name=f"/predict_batch ({BATCH_SIZE})",
        )
