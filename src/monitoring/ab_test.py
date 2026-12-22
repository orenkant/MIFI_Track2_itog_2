"""A/B и shadow для двух версий модели через Gateway.

ab: клиенты теста с x-client-id идут через Gateway, версию каждому выбирает HTTPRoute
(deployment/kubernetes/experiments/httproute-ab.yaml). Сравниваю группы между собой.
shadow: те же клиенты идут на stable, Gateway копирует запросы на B. Ответы обеих
версий беру из логов API в Loki и сравниваю попарно по client_id.
"""

import argparse
import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import requests
import yaml
from scipy import stats
from sklearn.metrics import precision_score, recall_score, roc_auc_score

from src.data.columns import FEATURE_COLS, TARGET


def client_id(i, salt="ab"):
    return hashlib.sha256(f"{salt}-{i}".encode()).hexdigest()[:16]


def expected_variant(cid):
    """Та же логика, что в HTTPRoute: последний hex-символ 8-f - версия B."""
    return "b" if cid[-1] in "89abcdef" else "a"


def send(df, url, api_key, workers=8):
    """Один /predict на клиента; возвращает ответы с задержкой на стороне клиента."""
    http = requests.Session()
    headers = {"X-API-Key": api_key} if api_key else {}
    rows = df[FEATURE_COLS].to_dict(orient="records")

    def call(i):
        start = time.perf_counter()
        resp = http.post(
            f"{url}/api/predict",
            json=rows[i],
            headers={**headers, "x-client-id": df["client_id"].iat[i]},
            timeout=10,
        )
        latency = (time.perf_counter() - start) * 1000
        resp.raise_for_status()
        body = resp.json()
        return body["model_version"], body["default_probability"], latency

    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(call, range(len(df))))
    out = df.copy()
    out["model_version"], out["proba"], out["latency_ms"] = zip(*results)
    return out


def bootstrap_auc_diff(y_a, p_a, y_b, p_b, n_boot, rng, paired=False):
    """95% интервал разницы ROC-AUC (B - A) бутстрепом."""
    diffs = []
    for _ in range(n_boot):
        ia = rng.integers(0, len(y_a), len(y_a))
        ib = ia if paired else rng.integers(0, len(y_b), len(y_b))
        if len(np.unique(y_a[ia])) < 2 or len(np.unique(y_b[ib])) < 2:
            continue
        diffs.append(roc_auc_score(y_b[ib], p_b[ib]) - roc_auc_score(y_a[ia], p_a[ia]))
    low, high = np.percentile(diffs, [2.5, 97.5])
    return round(float(low), 4), round(float(high), 4)


def two_proportions(k_a, n_a, k_b, n_b):
    """z-тест разницы долей, двусторонний p-value."""
    p = (k_a + k_b) / (n_a + n_b)
    se = np.sqrt(p * (1 - p) * (1 / n_a + 1 / n_b))
    z = (k_b / n_b - k_a / n_a) / se
    return float(2 * stats.norm.sf(abs(z)))


def verdict(ci, margin):
    if ci[0] > -margin:
        return "B не хуже A"
    if ci[1] < 0:
        return "B хуже A"
    return "разница не значима, но интервал шире допуска: данных мало для вывода"


def group_metrics(g, threshold):
    pred = (g["proba"] >= threshold).astype(int)
    return {
        "n": len(g),
        "roc_auc": round(roc_auc_score(g[TARGET], g["proba"]), 4),
        "recall": round(recall_score(g[TARGET], pred), 4),
        "precision": round(precision_score(g[TARGET], pred), 4),
        "predicted_default_rate": round(float(pred.mean()), 4),
        "actual_default_rate": round(float(g[TARGET].mean()), 4),
        "latency_p50_ms": round(float(g["latency_ms"].median()), 2),
        "latency_p95_ms": round(float(g["latency_ms"].quantile(0.95)), 2),
    }


def analyze_ab(res, threshold, cfg, rng):
    versions = sorted(res["model_version"].unique())
    res["variant"] = res["client_id"].map(expected_variant)
    # версия A - та, что досталась группе a
    version_a = res.loc[res["variant"] == "a", "model_version"].mode()[0]
    version_b = next(v for v in versions if v != version_a)
    a = res[res["model_version"] == version_a]
    b = res[res["model_version"] == version_b]

    routed_ok = float(
        (
            res["model_version"] == res["variant"].map({"a": version_a, "b": version_b})
        ).mean()
    )
    # SRM: не перекошены ли группы относительно задуманных 50/50
    srm_p = float(stats.chisquare([len(a), len(b)]).pvalue)

    ma, mb = group_metrics(a, threshold), group_metrics(b, threshold)
    ci = bootstrap_auc_diff(
        a[TARGET].to_numpy(),
        a["proba"].to_numpy(),
        b[TARGET].to_numpy(),
        b["proba"].to_numpy(),
        cfg["bootstrap"],
        rng,
    )
    rate_p = two_proportions(
        ma["predicted_default_rate"] * ma["n"],
        ma["n"],
        mb["predicted_default_rate"] * mb["n"],
        mb["n"],
    )
    return {
        "mode": "ab",
        "version_a": version_a,
        "version_b": version_b,
        "routed_as_expected": round(routed_ok, 4),
        "srm_p_value": round(srm_p, 4),
        "a": ma,
        "b": mb,
        "auc_diff": round(mb["roc_auc"] - ma["roc_auc"], 4),
        "auc_diff_ci95": ci,
        "default_rate_p_value": round(rate_p, 4),
        "auc_margin": cfg["auc_margin"],
        "b_not_worse": bool(ci[0] > -cfg["auc_margin"]),
        "verdict": verdict(ci, cfg["auc_margin"]),
    }


def loki_lines(loki_url, namespace, track, start_ns, end_ns, limit=5000):
    """Строки логов /predict одного track из Loki, постранично от новых к старым."""
    query = (
        f'{{namespace="{namespace}", app="credit-scoring-api", track="{track}"}} '
        # без | json: иначе каждое поле становится меткой и каждая строка - потоком
        '|= `"route": "/predict"` |= `"client_id": "`'
    )
    lines, end = [], end_ns
    while True:
        resp = requests.get(
            f"{loki_url}/loki/api/v1/query_range",
            params={"query": query, "start": start_ns, "end": end, "limit": limit},
            timeout=60,
        )
        resp.raise_for_status()
        values = [v for s in resp.json()["data"]["result"] for v in s["values"]]
        lines += [json.loads(line) for _, line in values]
        if len(values) < limit:
            return lines
        end = min(int(ts) for ts, _ in values) - 1


def analyze_shadow(sent, loki_url, namespace, start_ns, threshold, cfg, rng):
    time.sleep(cfg.get("loki_delay", 20))
    end_ns = time.time_ns()
    logs = {}
    for track in ("stable", "b"):
        rows = pd.DataFrame(loki_lines(loki_url, namespace, track, start_ns, end_ns))
        rows = rows.drop_duplicates("client_id", keep="last")
        logs[track] = rows.set_index("client_id")[
            ["model_version", "default_probability", "duration_ms"]
        ]
    paired = (
        sent.set_index("client_id")[[TARGET]]
        .join(logs["stable"].add_suffix("_a"), how="inner")
        .join(logs["b"].add_suffix("_b"), how="inner")
    )
    p_a = paired["default_probability_a"].astype(float).to_numpy()
    p_b = paired["default_probability_b"].astype(float).to_numpy()
    y = paired[TARGET].to_numpy()
    diff = np.abs(p_a - p_b)
    ci = bootstrap_auc_diff(y, p_a, y, p_b, cfg["bootstrap"], rng, paired=True)
    auc_a, auc_b = roc_auc_score(y, p_a), roc_auc_score(y, p_b)
    return {
        "mode": "shadow",
        "version_a": paired["model_version_a"].iat[0],
        "version_b": paired["model_version_b"].iat[0],
        "sent": len(sent),
        "paired": len(paired),
        "mirrored_share": round(len(paired) / len(sent), 4),
        "mean_abs_diff": round(float(diff.mean()), 5),
        "max_abs_diff": round(float(diff.max()), 5),
        "same_class_share": round(
            float(((p_a >= threshold) == (p_b >= threshold)).mean()), 4
        ),
        "roc_auc_a": round(auc_a, 4),
        "roc_auc_b": round(auc_b, 4),
        "auc_diff": round(auc_b - auc_a, 4),
        "auc_diff_ci95": ci,
        "server_p95_ms_a": round(float(paired["duration_ms_a"].quantile(0.95)), 2),
        "server_p95_ms_b": round(float(paired["duration_ms_b"].quantile(0.95)), 2),
        "auc_margin": cfg["auc_margin"],
        "b_not_worse": bool(ci[0] > -cfg["auc_margin"]),
        "verdict": verdict(ci, cfg["auc_margin"]),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["ab", "shadow"])
    parser.add_argument("--url", default="http://localhost:8080")
    parser.add_argument("--api-key", default="")
    parser.add_argument("--namespace", default="credit-scoring-local")
    parser.add_argument("--loki-url", default="http://localhost:3100")
    parser.add_argument("--data", default="data/processed/test.csv")
    parser.add_argument("--n", type=int, help="клиентов, по умолчанию весь файл")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--params", default="params.yaml")
    parser.add_argument("--out", help="JSON с результатом")
    args = parser.parse_args()

    with open(args.params) as f:
        cfg = yaml.safe_load(f)["monitoring"]["experiment"]
    rng = np.random.default_rng(cfg["seed"])

    df = pd.read_csv(args.data)
    if args.n:
        df = df.sample(n=args.n, random_state=cfg["seed"])
    df = df.reset_index(drop=True)
    # соль своя для каждого режима, чтобы в логах shadow не было клиентов от A/B
    df["client_id"] = [client_id(i, args.mode) for i in range(len(df))]
    threshold = requests.get(f"{args.url}/api/ready", timeout=10).json()["threshold"]

    start_ns = time.time_ns()
    sent = send(df, args.url, args.api_key, args.workers)
    if args.mode == "ab":
        result = analyze_ab(sent, threshold, cfg, rng)
    else:
        result = analyze_shadow(
            sent, args.loki_url, args.namespace, start_ns, threshold, cfg, rng
        )

    print(json.dumps(result, indent=2, ensure_ascii=False))
    out = Path(args.out or f"reports/{args.mode}_test.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
