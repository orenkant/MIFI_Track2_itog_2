"""Нейросеть (MLP на PyTorch) для PD-модели."""

import argparse
import json
import os
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import torch
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import FunctionTransformer, OneHotEncoder, StandardScaler
from torch import nn
from torch.utils.data import DataLoader, TensorDataset

from src.data.columns import BILL_COLS, FEATURE_COLS, PAY_AMT_COLS, TARGET
from src.features.build_features import (
    CATEGORICAL_FEATURES,
    NUMERIC_FEATURES,
    add_features,
    signed_log1p,
)
from src.models.metrics import compute_metrics, find_best_threshold

NN_DIR = Path("models/nn")
FIGURES_DIR = Path("reports/figures")
RUN_INFO_PATH = Path("reports/nn_mlflow_run.json")

MONEY_FEATURES = ["LIMIT_BAL", "BILL_MEAN", "PAY_AMT_MEAN"] + BILL_COLS + PAY_AMT_COLS
OTHER_NUMERIC = [c for c in NUMERIC_FEATURES if c not in MONEY_FEATURES]


class CreditMLP(nn.Module):
    """Полносвязная сеть, на выходе логит дефолта."""

    def __init__(self, n_features, hidden=(128, 64), dropout=0.2):
        super().__init__()
        layers, prev = [], n_features
        for size in hidden:
            layers += [nn.Linear(prev, size), nn.ReLU(), nn.Dropout(dropout)]
            prev = size
        layers.append(nn.Linear(prev, 1))
        self.net = nn.Sequential(*layers)

    def forward(self, x):
        return self.net(x).squeeze(-1)


class ProbaModel(nn.Module):
    """Обёртка для экспорта: сразу отдаёт вероятность, а не логит."""

    def __init__(self, model):
        super().__init__()
        self.model = model

    def forward(self, x):
        return torch.sigmoid(self.model(x))


def create_nn_preprocessor(log_amounts=True):
    """Признаки как у бустинга, суммы сжимаю логарифмом из-за длинных хвостов."""
    money_steps = [("imputer", SimpleImputer(strategy="median"))]
    if log_amounts:
        money_steps.append(("log", FunctionTransformer(signed_log1p)))
    money_steps.append(("scaler", StandardScaler()))

    columns = ColumnTransformer(
        [
            ("money", Pipeline(money_steps), MONEY_FEATURES),
            (
                "num",
                Pipeline(
                    [
                        ("imputer", SimpleImputer(strategy="median")),
                        ("scaler", StandardScaler()),
                    ]
                ),
                OTHER_NUMERIC,
            ),
            (
                "cat",
                Pipeline(
                    [
                        ("imputer", SimpleImputer(strategy="most_frequent")),
                        (
                            "onehot",
                            OneHotEncoder(handle_unknown="ignore", sparse_output=False),
                        ),
                    ]
                ),
                CATEGORICAL_FEATURES,
            ),
        ]
    )
    return Pipeline(
        [("features", FunctionTransformer(add_features)), ("columns", columns)]
    )


def to_matrix(preprocessor, df):
    return np.asarray(preprocessor.transform(df[FEATURE_COLS]), dtype=np.float32)


@torch.no_grad()
def predict_proba(model, X, batch_size=4096):
    model.eval()
    out = [
        torch.sigmoid(model(torch.from_numpy(X[i : i + batch_size])))
        for i in range(0, len(X), batch_size)
    ]
    return torch.cat(out).numpy()


def train_mlp(X_fit, y_fit, X_val, y_val, cfg):
    """Обучение с ранней остановкой по ROC-AUC на валидации."""
    torch.manual_seed(cfg["random_state"])
    model = CreditMLP(X_fit.shape[1], cfg["hidden"], cfg["dropout"])
    optimizer = torch.optim.AdamW(
        model.parameters(), lr=cfg["lr"], weight_decay=cfg["weight_decay"]
    )
    loss_fn = nn.BCEWithLogitsLoss()
    loader = DataLoader(
        TensorDataset(torch.from_numpy(X_fit), torch.from_numpy(y_fit)),
        batch_size=cfg["batch_size"],
        shuffle=True,
        generator=torch.Generator().manual_seed(cfg["random_state"]),
    )

    history, best_auc, best_state, bad_epochs = [], -1.0, None, 0
    for epoch in range(1, cfg["max_epochs"] + 1):
        model.train()
        total_loss = 0.0
        for xb, yb in loader:
            optimizer.zero_grad()
            loss = loss_fn(model(xb), yb)
            loss.backward()
            optimizer.step()
            total_loss += loss.item() * len(xb)

        val_proba = predict_proba(model, X_val)
        val_auc = compute_metrics(y_val, val_proba)["roc_auc"]
        history.append(
            {"epoch": epoch, "train_loss": total_loss / len(X_fit), "val_auc": val_auc}
        )

        if val_auc > best_auc + 1e-4:
            best_auc, bad_epochs = val_auc, 0
            best_state = {k: v.clone() for k, v in model.state_dict().items()}
        else:
            bad_epochs += 1
            if bad_epochs >= cfg["patience"]:
                break

    model.load_state_dict(best_state)
    return model, pd.DataFrame(history)


def plot_history(history, path):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax1 = plt.subplots(figsize=(7, 4))
    ax1.plot(history["epoch"], history["train_loss"], label="train loss")
    ax1.set_xlabel("эпоха")
    ax1.set_ylabel("BCE loss")
    ax2 = ax1.twinx()
    ax2.plot(
        history["epoch"], history["val_auc"], color="tab:orange", label="val ROC-AUC"
    )
    ax2.set_ylabel("ROC-AUC")
    lines = ax1.get_lines() + ax2.get_lines()
    ax1.legend(lines, [line.get_label() for line in lines], loc="center right")
    ax1.set_title("Обучение MLP")
    fig.tight_layout()
    fig.savefig(path, dpi=100)
    plt.close(fig)


def load_nn(nn_dir=NN_DIR):
    """Загружает препроцессор, сеть и метаданные."""
    nn_dir = Path(nn_dir)
    with open(nn_dir / "meta.json") as f:
        meta = json.load(f)
    preprocessor = joblib.load(nn_dir / "preprocessor.pkl")
    model = CreditMLP(meta["n_features"], meta["hidden"], meta["dropout"])
    model.load_state_dict(torch.load(nn_dir / "mlp.pt", weights_only=True))
    model.eval()
    return preprocessor, model, meta


def main():
    # MLflow, yaml и matplotlib нужны только для обучения, при инференсе их не тяну
    import mlflow
    import yaml

    parser = argparse.ArgumentParser()
    parser.add_argument("--params", default="params.yaml")
    args = parser.parse_args()

    with open(args.params) as f:
        params = yaml.safe_load(f)
    cfg = params["nn"]
    mlflow_cfg = params["train"]["mlflow"]
    processed = Path(params["data"]["processed_dir"])

    train = pd.read_csv(processed / "train.csv")
    test = pd.read_csv(processed / "test.csv")
    # валидацию отрезаю от train: по ней ранняя остановка и порог, тест не трогаю
    fit, val = train_test_split(
        train,
        test_size=cfg["val_size"],
        stratify=train[TARGET],
        random_state=cfg["random_state"],
    )

    preprocessor = create_nn_preprocessor(cfg["log_amounts"]).fit(fit[FEATURE_COLS])
    X_fit, X_val, X_test = (to_matrix(preprocessor, d) for d in (fit, val, test))
    y_fit, y_val = (d[TARGET].to_numpy(np.float32) for d in (fit, val))
    y_test = test[TARGET].to_numpy()

    mlflow.set_tracking_uri(
        os.getenv("MLFLOW_TRACKING_URI", mlflow_cfg["tracking_uri"])
    )
    mlflow.set_experiment(mlflow_cfg["experiment_name"])
    with mlflow.start_run(run_name="mlp") as run:
        model, history = train_mlp(X_fit, y_fit, X_val, y_val, cfg)

        val_proba = predict_proba(model, X_val)
        threshold = find_best_threshold(y_val, val_proba)
        test_metrics = compute_metrics(y_test, predict_proba(model, X_test), threshold)
        best = history.loc[history["val_auc"].idxmax()]

        mlflow.log_params(
            {
                "model_type": "mlp",
                "n_features": X_fit.shape[1],
                **{k: v for k, v in cfg.items() if k != "random_state"},
            }
        )
        mlflow.log_metrics(
            {
                "val_roc_auc": best["val_auc"],
                "best_epoch": best["epoch"],
                "threshold": threshold,
                **{f"test_{k}": v for k, v in test_metrics.items()},
            }
        )

        NN_DIR.mkdir(parents=True, exist_ok=True)
        FIGURES_DIR.mkdir(parents=True, exist_ok=True)
        joblib.dump(preprocessor, NN_DIR / "preprocessor.pkl")
        torch.save(model.state_dict(), NN_DIR / "mlp.pt")
        history.to_csv(NN_DIR / "history.csv", index=False)
        plot_history(history, FIGURES_DIR / "nn_training.png")

        # run_id пишу отдельно: meta.json - зависимость экспорта в ONNX, и новый run
        # при той же модели не должен его перезапускать
        with open(RUN_INFO_PATH, "w") as f:
            json.dump({"mlflow_run_id": run.info.run_id}, f, indent=2)

        meta = {
            "model_name": "mlp",
            "n_features": int(X_fit.shape[1]),
            "hidden": cfg["hidden"],
            "dropout": cfg["dropout"],
            "threshold": threshold,
            "best_epoch": int(best["epoch"]),
            "features": FEATURE_COLS,
        }
        with open(NN_DIR / "meta.json", "w") as f:
            json.dump(meta, f, indent=2, ensure_ascii=False)
        mlflow.log_artifacts(str(NN_DIR), artifact_path="nn")
        mlflow.log_artifact(str(FIGURES_DIR / "nn_training.png"))

    metrics = {
        "model_name": "mlp",
        "val_roc_auc": best["val_auc"],
        "threshold": threshold,
        **{f"test_{k}": v for k, v in test_metrics.items()},
    }
    with open("metrics_nn.json", "w") as f:
        json.dump(
            {
                k: v if isinstance(v, str) else round(float(v), 4)
                for k, v in metrics.items()
            },
            f,
            indent=2,
        )
    print(
        f"mlp: эпох={len(history)} (лучшая {int(best['epoch'])}), "
        f"val_auc={best['val_auc']:.4f}, test_auc={test_metrics['roc_auc']:.4f}, "
        f"f1={test_metrics['f1']:.4f}, порог={threshold:.3f}"
    )


if __name__ == "__main__":
    main()
