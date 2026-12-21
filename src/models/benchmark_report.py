"""Сводные таблицы бенчмарка и нагрузочных тестов из CSV в reports/benchmark."""

import argparse
import re
from pathlib import Path

import pandas as pd

ENGINE_ORDER = [
    "pytorch",
    "onnx_fp32",
    "onnx_int8",
    "pipeline_fp32",
    "pipeline_int8",
    "histgb",
]


def inference_tables(files):
    df = pd.concat([pd.read_csv(f) for f in files], ignore_index=True)
    parts = []
    for mode, title in (
        ("full", "Полный путь: сырые признаки -> вероятность, p50, мс"),
        ("model", "Только модель на готовой матрице, p50, мс"),
    ):
        sub = df[(df["mode"] == mode) & (df["threads"] == 1)]
        if sub.empty:
            continue
        table = sub.pivot_table(
            index=["tag", "batch"], columns="engine", values="p50_ms", aggfunc="first"
        )
        table = table[[e for e in ENGINE_ORDER if e in table.columns]]
        table = table.round(3).reset_index()
        parts.append(f"### {title} (1 поток)\n\n{table.to_markdown(index=False)}\n")

    best = df[df["engine"] == "pipeline_fp32"]
    if not best.empty:
        table = best.pivot_table(
            index=["tag", "threads"],
            columns="batch",
            values="rows_per_sec",
            aggfunc="first",
        )
        table.columns = [f"батч {c}" for c in table.columns]
        table = table.round(0).astype(int).reset_index()
        parts.append(
            "### pipeline.onnx: пропускная способность, строк/с\n\n"
            f"{table.to_markdown(index=False)}\n"
        )
    return parts


def loadtest_table(files):
    rows = []
    for f in files:
        m = re.match(r"loadtest_(.+)_r(\d+)_u(\d+)\.csv", f.name)
        if not m:
            continue
        stats = pd.read_csv(f)
        total = stats[stats["Name"] == "Aggregated"].iloc[0]
        rows.append(
            {
                "прогон": m.group(1),
                "подов API": int(m.group(2)),
                "пользователей": int(m.group(3)),
                "запросов": int(total["Request Count"]),
                "RPS": round(float(total["Requests/s"]), 1),
                "p50, мс": total["50%"],
                "p95, мс": total["95%"],
                "p99, мс": total["99%"],
                "ошибок, %": round(
                    100 * total["Failure Count"] / max(total["Request Count"], 1), 2
                ),
            }
        )
    if not rows:
        return []
    table = pd.DataFrame(rows).sort_values(["прогон", "подов API", "пользователей"])
    return [
        "### Нагрузочный тест (Locust через Gateway)\n\n"
        f"{table.to_markdown(index=False)}\n"
    ]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", default="reports/benchmark")
    parser.add_argument("--out", default="reports/benchmark/tables.md")
    args = parser.parse_args()

    root = Path(args.dir)
    parts = ["# Таблицы бенчмарка\n\nСобрано из CSV в этой папке: "]
    parts[0] += "`python -m src.models.benchmark_report`.\n"
    inference = sorted(root.glob("inference_*.csv"))
    if inference:
        parts += inference_tables(inference)
    parts += loadtest_table(sorted(root.glob("loadtest_*.csv")))
    Path(args.out).write_text("\n".join(parts))
    print(f"Сохранено в {args.out}")


if __name__ == "__main__":
    main()
