"""Проверка релиза через Gateway: доля ошибок и p95 задержки /api/predict.

Используется в CI после деплоя и на каждом шаге canary. Только стандартная
библиотека, чтобы запускать на раннере без установки зависимостей.
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SAMPLE = Path(__file__).with_name("sample_request.json")


def call(url, headers, body=None, timeout=10):
    """Возвращает (код ответа, задержка в мс, тело); сетевая ошибка - код 0."""
    req = urllib.request.Request(url, data=body, headers=headers)
    start = time.perf_counter()
    try:
        # схема адреса проверяется в main: только http(s)
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec B310
            code, payload = resp.status, resp.read()
    except urllib.error.HTTPError as e:
        code, payload = e.code, b""
    except urllib.error.URLError, TimeoutError, ConnectionError:
        code, payload = 0, b""
    return code, (time.perf_counter() - start) * 1000, payload


def p95(values):
    if not values:
        return float("nan")
    values = sorted(values)
    return values[min(len(values) - 1, int(0.95 * len(values)))]


def measure(base_url, api_key, track, n, concurrency):
    """Отправляет n запросов к /api/predict, возвращает (доля ошибок, p95 мс)."""
    headers = {"Content-Type": "application/json", "X-API-Key": api_key}
    if track:
        headers["x-canary"] = track
    body = SAMPLE.read_bytes()
    with ThreadPoolExecutor(concurrency) as pool:
        results = list(
            pool.map(lambda _: call(f"{base_url}/api/predict", headers, body), range(n))
        )
    errors = sum(1 for code, _, _ in results if code != 200)
    latencies = [ms for code, ms, _ in results if code == 200]
    return errors / n, p95(latencies)


def wait_ready(base_url, track, revision, timeout):
    """Ждёт, пока /api/ready отвечает и (если задано) отдаёт нужную ревизию."""
    headers = {"x-canary": track} if track else {}
    deadline = time.time() + timeout
    seen = None
    while time.time() < deadline:
        code, _, payload = call(f"{base_url}/api/ready", headers, timeout=5)
        if code == 200:
            seen = json.loads(payload).get("revision")
            if not revision or seen == revision:
                return True, seen
        time.sleep(3)
    return False, seen


def summary(lines):
    print("\n".join(lines))
    path = os.getenv("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write("\n".join(lines) + "\n\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", required=True, help="адрес Gateway, без /api")
    parser.add_argument("--api-key", default=os.getenv("API_KEY", ""))
    parser.add_argument("--track", choices=["always", "never"], default=None)
    parser.add_argument("--revision", help="ожидаемая ревизия образа в /api/ready")
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--rounds", type=int, default=1, help="повторов проверки")
    parser.add_argument("--interval", type=int, default=30, help="пауза между ними")
    parser.add_argument("--max-error-rate", type=float, default=0.01)
    parser.add_argument("--max-p95-ms", type=float, default=500)
    parser.add_argument(
        "--baseline",
        action="store_true",
        help="сравнить с stable: p95 canary не больше p95 stable * --max-ratio",
    )
    parser.add_argument("--max-ratio", type=float, default=1.5)
    parser.add_argument("--title", default="Проверка релиза")
    args = parser.parse_args()
    url = args.url.rstrip("/")
    if not url.startswith(("http://", "https://")):
        parser.error("--url должен начинаться с http:// или https://")

    ok, seen = wait_ready(url, args.track, args.revision, timeout=180)
    if not ok:
        summary(
            [
                f"### {args.title}: не готов",
                f"/api/ready не ответил ревизией {args.revision} (видел: {seen})",
            ]
        )
        sys.exit(1)

    lines = [
        f"### {args.title}",
        "",
        "| Раунд | Версия | Ошибки | p95, мс |",
        "|---|---|---|---|",
    ]
    failed = []
    for r in range(1, args.rounds + 1):
        err, lat = measure(
            url, args.api_key, args.track, args.requests, args.concurrency
        )
        name = {"always": "canary", "never": "stable"}.get(args.track, "все")
        lines.append(f"| {r} | {name} | {err:.2%} | {lat:.0f} |")
        if err > args.max_error_rate:
            failed.append(f"раунд {r}: ошибок {err:.2%} > {args.max_error_rate:.2%}")
        if lat > args.max_p95_ms:
            failed.append(f"раунд {r}: p95 {lat:.0f} мс > {args.max_p95_ms:.0f} мс")
        if args.baseline:
            b_err, b_lat = measure(
                url, args.api_key, "never", args.requests, args.concurrency
            )
            lines.append(f"| {r} | stable | {b_err:.2%} | {b_lat:.0f} |")
            # 20 мс запаса: на маленьких задержках отношение шумит
            if lat > b_lat * args.max_ratio + 20:
                failed.append(
                    f"раунд {r}: p95 canary {lat:.0f} мс против {b_lat:.0f} мс у stable"
                )
        if r < args.rounds:
            time.sleep(args.interval)

    lines.append("")
    lines.append("Результат: " + ("провал, " + "; ".join(failed) if failed else "ок"))
    summary(lines)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
