"""Вероятности дефолта для батча: pipeline.onnx как в API или запросами к API."""

import hashlib
import json

import numpy as np

from src.data.columns import FEATURE_COLS


def file_md5(path):
    with open(path, "rb") as f:
        return hashlib.md5(f.read(), usedforsecurity=False).hexdigest()


class LocalScorer:
    def __init__(
        self, model_path="models/nn/pipeline.onnx", meta_path="models/nn/meta.json"
    ):
        import onnxruntime as ort

        self.session = ort.InferenceSession(
            model_path, providers=["CPUExecutionProvider"]
        )
        self.input_name = self.session.get_inputs()[0].name
        with open(meta_path) as f:
            meta = json.load(f)
        self.threshold = float(meta["threshold"])
        self.model_version = meta.get("model_version", meta["model_name"])
        self.model_md5 = file_md5(model_path)

    def predict_proba(self, df):
        X = df[FEATURE_COLS].to_numpy(np.float32)
        return self.session.run(None, {self.input_name: X})[0].ravel()


class ApiScorer:
    def __init__(self, url, api_key="", batch_size=500):
        import requests

        self.http = requests.Session()
        if api_key:
            self.http.headers["X-API-Key"] = api_key
        self.url = url.rstrip("/")
        self.batch_size = batch_size
        info = self.http.get(f"{self.url}/ready", timeout=10).json()
        self.threshold = float(info["threshold"])
        self.model_version = info["model_version"]
        self.model_md5 = info["model_md5"]

    def predict_proba(self, df):
        probas = []
        for start in range(0, len(df), self.batch_size):
            chunk = df.iloc[start : start + self.batch_size][FEATURE_COLS]
            resp = self.http.post(
                f"{self.url}/predict_batch",
                json=chunk.to_dict(orient="records"),
                timeout=60,
            )
            resp.raise_for_status()
            probas += [item["default_probability"] for item in resp.json()]
        return np.array(probas, dtype=np.float32)
