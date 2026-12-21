"""Бенчмарк инференса: PyTorch, ONNX FP32, ONNX INT8 и прошлая модель (HistGB)."""

import argparse
import os
import platform
import time
from pathlib import Path

import joblib
import numpy as np
import onnxruntime as ort
import pandas as pd
import torch
from threadpoolctl import threadpool_limits

from src.data.columns import FEATURE_COLS
from src.models.nn import NN_DIR, load_nn, to_matrix

WARMUP = 10
ITERATIONS = {1: 1000, 64: 300, 1024: 50}


def onnx_session(path, threads, device):
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = threads
    opts.inter_op_num_threads = 1
    providers = ["CPUExecutionProvider"]
    if device == "cuda":
        providers.insert(0, "CUDAExecutionProvider")
    sess = ort.InferenceSession(str(path), opts, providers=providers)
    # без CUDA onnxruntime молча уходит на CPU, такие цифры выдавать за GPU нельзя
    if device == "cuda" and sess.get_providers()[0] != "CUDAExecutionProvider":
        raise SystemExit(
            f"{path.name}: CUDA недоступна, провайдеры {sess.get_providers()}"
        )
    name = sess.get_inputs()[0].name
    return lambda X: sess.run(None, {name: X})[0]


def torch_runner(model, device):
    model = model.to(device).eval()

    @torch.inference_mode()
    def run(X):
        out = torch.sigmoid(model(torch.from_numpy(X).to(device)))
        return out.cpu().numpy()

    return run


def measure(fn, data, batch):
    n_iter = ITERATIONS.get(batch, 100)
    for _ in range(WARMUP):
        fn(data)
    times = []
    for _ in range(n_iter):
        start = time.perf_counter()
        fn(data)
        times.append(time.perf_counter() - start)
    times = np.array(times) * 1000
    return {
        "p50_ms": float(np.percentile(times, 50)),
        "p95_ms": float(np.percentile(times, 95)),
        "rows_per_sec": float(batch / (times.mean() / 1000)),
    }


def prepare_device(device):
    """Проверяет GPU и возвращает описание железа для отчёта."""
    if device == "cuda":
        if not torch.cuda.is_available():
            raise SystemExit("torch не видит GPU")
        # CUDA и cuDNN стоят pip-пакетами nvidia-*, onnxruntime подгружает их сам
        if hasattr(ort, "preload_dlls"):
            ort.preload_dlls()
        return torch.cuda.get_device_name(0)
    cpu = platform.processor() or platform.machine()
    try:
        with open("/proc/cpuinfo") as f:
            cpu = next(
                line.split(":", 1)[1].strip() for line in f if "model name" in line
            )
    except OSError, StopIteration:
        pass
    return cpu


def cpu_limit():
    """Лимит CPU контейнера из cgroup v2, если он задан."""
    try:
        quota, period = open("/sys/fs/cgroup/cpu.max").read().split()
        return "" if quota == "max" else f"{int(quota) / int(period):g}"
    except OSError, ValueError:
        return ""


def build_engines(nn_dir, device, threads, baseline_path):
    preprocessor, model, _ = load_nn(nn_dir)
    torch.set_num_threads(threads)
    engines = {"pytorch": torch_runner(model, device)}
    engines["onnx_fp32"] = onnx_session(nn_dir / "model.onnx", threads, device)
    # динамическая INT8-квантизация в onnxruntime работает только на CPU
    if device == "cpu":
        engines["onnx_int8"] = onnx_session(nn_dir / "model_int8.onnx", threads, device)

    # графы с предобработкой внутри, им нужен только перевод DataFrame в float32
    pipelines = {
        "pipeline_fp32": onnx_session(nn_dir / "pipeline.onnx", threads, device)
    }
    if device == "cpu":
        pipelines["pipeline_int8"] = onnx_session(
            nn_dir / "pipeline_int8.onnx", threads, device
        )

    baseline = None
    if baseline_path and Path(baseline_path).exists():
        baseline = joblib.load(baseline_path)
    return preprocessor, engines, pipelines, baseline


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--tag", default="local", help="где запускаю: local, gke-cpu, ..."
    )
    parser.add_argument("--device", default="cpu", choices=["cpu", "cuda"])
    parser.add_argument("--threads", type=int, nargs="+", default=[1, 4])
    parser.add_argument("--batches", type=int, nargs="+", default=[1, 64, 1024])
    parser.add_argument("--data", default="data/processed/test.csv")
    parser.add_argument("--nn-dir", default=str(NN_DIR))
    parser.add_argument("--baseline", default="models/model.pkl")
    parser.add_argument("--out-dir", default="reports/benchmark")
    parser.add_argument(
        "--print-csv", action="store_true", help="вывести CSV в лог (для Job)"
    )
    parser.add_argument(
        "--record-hardware",
        action="store_true",
        help="записать модель CPU/GPU и лимит CPU (для прогонов на инстансах GKE)",
    )
    args = parser.parse_args()

    hardware, limit = prepare_device(args.device), cpu_limit()
    if args.record_hardware:
        print(
            f"Железо: {hardware}, лимит CPU: {limit or 'нет'}, ядер: {os.cpu_count()}"
        )
    else:
        hardware, limit = "", ""
    df = pd.read_csv(args.data)[FEATURE_COLS]
    rows = []
    for threads in args.threads:
        preprocessor, engines, pipelines, baseline = build_engines(
            Path(args.nn_dir), args.device, threads, args.baseline
        )
        for batch in args.batches:
            sample = df.sample(batch, replace=batch > len(df), random_state=0)
            X = to_matrix(preprocessor, sample)

            cases = []
            for name, fn in engines.items():
                # model - только сеть на готовой матрице, full - вместе с предобработкой
                cases.append((name, "model", fn, X))
                cases.append(
                    (
                        name,
                        "full",
                        lambda d, f=fn: f(to_matrix(preprocessor, d)),
                        sample,
                    )
                )
            for name, fn in pipelines.items():
                cases.append(
                    (name, "full", lambda d, f=fn: f(d.to_numpy(np.float32)), sample)
                )
            if baseline is not None and args.device == "cpu":
                cases.append(
                    (
                        "histgb",
                        "full",
                        lambda d: baseline.predict_proba(d)[:, 1],
                        sample,
                    )
                )

            for name, mode, fn, data in cases:
                # HistGB считает через OpenMP, ограничиваю ему потоки так же
                with threadpool_limits(limits=threads):
                    result = measure(fn, data, batch)
                rows.append(
                    {
                        "tag": args.tag,
                        "device": args.device,
                        "hardware": hardware,
                        "cpu_limit": limit,
                        "engine": name,
                        "mode": mode,
                        "threads": threads,
                        "batch": batch,
                        **result,
                    }
                )
                print(
                    f"{name:10s} {mode:5s} threads={threads} batch={batch:5d} "
                    f"p50={result['p50_ms']:8.3f} мс "
                    f"{result['rows_per_sec']:12.0f} строк/с"
                )

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = pd.DataFrame(rows).round(4)
    out.to_csv(out_dir / f"inference_{args.tag}.csv", index=False)
    print(f"Сохранено в {out_dir / f'inference_{args.tag}.csv'}")
    if args.print_csv:
        print("=== CSV BEGIN ===")
        print(out.to_csv(index=False), end="")
        print("=== CSV END ===")


if __name__ == "__main__":
    main()
