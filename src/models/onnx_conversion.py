"""Конвертация MLP в ONNX и динамическая квантизация в INT8.

Собираю два варианта: только сеть (model.onnx) и сеть вместе с предобработкой
(pipeline.onnx), которому на вход подаются 23 сырых признака клиента.
"""

import argparse
from pathlib import Path

import numpy as np
import onnx
import torch
from onnxruntime.quantization import QuantType, quantize_dynamic
from onnxruntime.quantization.shape_inference import quant_pre_process
from torch import nn

from src.data.columns import BILL_COLS, FEATURE_COLS, PAY_AMT_COLS, PAY_STATUS_COLS
from src.features.build_features import AGE_BINS, AGE_LABELS
from src.models.nn import MONEY_FEATURES, NN_DIR, OTHER_NUMERIC, ProbaModel, load_nn

OPSET = 18


def _idx(cols):
    return torch.tensor([FEATURE_COLS.index(c) for c in cols])


def _buf(values):
    return torch.tensor(np.asarray(values, dtype=np.float32))


class PreprocessLayer(nn.Module):
    """Повторяет add_features и ColumnTransformer с параметрами из sklearn."""

    def __init__(self, preprocessor):
        super().__init__()
        ct = preprocessor.named_steps["columns"]
        money = ct.named_transformers_["money"].named_steps
        num = ct.named_transformers_["num"].named_steps
        cat = ct.named_transformers_["cat"].named_steps

        # логарифм сумм включается параметром nn.log_amounts при обучении
        self.log_amounts = "log" in money
        self.register_buffer("money_median", _buf(money["imputer"].statistics_))
        self.register_buffer("money_mean", _buf(money["scaler"].mean_))
        self.register_buffer("money_scale", _buf(money["scaler"].scale_))
        self.register_buffer("num_median", _buf(num["imputer"].statistics_))
        self.register_buffer("num_mean", _buf(num["scaler"].mean_))
        self.register_buffer("num_scale", _buf(num["scaler"].scale_))

        self.register_buffer("pay_idx", _idx(PAY_STATUS_COLS))
        self.register_buffer("bill_idx", _idx(BILL_COLS))
        self.register_buffer("pay_amt_idx", _idx(PAY_AMT_COLS))
        self.limit_i, self.age_i = FEATURE_COLS.index("LIMIT_BAL"), FEATURE_COLS.index(
            "AGE"
        )
        self.bill1_i = FEATURE_COLS.index("BILL_AMT1")

        sex, edu, mar, age_bin = cat["onehot"].categories_
        self.cat_cols = [
            FEATURE_COLS.index(c) for c in ("SEX", "EDUCATION", "MARRIAGE")
        ]
        for name, cats in zip(("sex", "edu", "mar"), (sex, edu, mar)):
            self.register_buffer(f"{name}_cats", _buf(cats.astype(float)))
        # AGE_BIN в sklearn строковый, здесь работаю с номером интервала
        self.register_buffer("age_edges", _buf(AGE_BINS[1:-1]))
        self.register_buffer(
            "age_bin_cats", _buf([AGE_LABELS.index(label) for label in age_bin])
        )

    def forward(self, x):
        pay = x[:, self.pay_idx]
        bill = x[:, self.bill_idx]
        pay_amt = x[:, self.pay_amt_idx]
        limit, age = x[:, self.limit_i], x[:, self.age_i]

        total_bill, total_paid = bill.sum(1), pay_amt.sum(1)
        safe_bill = torch.where(total_bill > 0, total_bill, torch.ones_like(total_bill))
        pay_ratio = torch.where(
            total_bill > 0, total_paid / safe_bill, torch.ones_like(total_bill)
        ).clamp(max=5.0)
        engineered = {
            "MONTHS_DELAYED": (pay > 0).float().sum(1),
            "MAX_DELAY": pay.max(1).values.clamp(min=0),
            "UTILIZATION": x[:, self.bill1_i] / limit,
            "BILL_MEAN": bill.mean(1),
            "PAY_AMT_MEAN": pay_amt.mean(1),
            "PAY_RATIO": pay_ratio,
        }

        def column(name):
            if name in engineered:
                return engineered[name]
            return x[:, FEATURE_COLS.index(name)]

        money = torch.stack([column(c) for c in MONEY_FEATURES], 1)
        money = torch.where(torch.isnan(money), self.money_median, money)
        if self.log_amounts:
            money = torch.sign(money) * torch.log1p(money.abs())
        money = (money - self.money_mean) / self.money_scale

        other = torch.stack([column(c) for c in OTHER_NUMERIC], 1)
        other = torch.where(torch.isnan(other), self.num_median, other)
        other = (other - self.num_mean) / self.num_scale

        # неизвестная категория даёт нулевой вектор, как handle_unknown="ignore"
        sex, edu, mar = (x[:, i : i + 1] for i in self.cat_cols)
        age_bin = torch.bucketize(age, self.age_edges, right=True).float().unsqueeze(1)
        onehot = [
            (sex == self.sex_cats).float(),
            (edu == self.edu_cats).float(),
            (mar == self.mar_cats).float(),
            (age_bin == self.age_bin_cats).float(),
        ]
        return torch.cat([money, other] + onehot, 1)


class PipelineModel(nn.Module):
    """Предобработка + сеть + сигмоида."""

    def __init__(self, preprocessor, model):
        super().__init__()
        self.pre = PreprocessLayer(preprocessor)
        self.model = model

    def forward(self, x):
        return torch.sigmoid(self.model(self.pre(x)))


def export_onnx(module, n_inputs, path):
    dummy = torch.ones(4, n_inputs, dtype=torch.float32)
    torch.onnx.export(
        module.eval(),
        (dummy,),
        str(path),
        input_names=["input"],
        output_names=["probability"],
        dynamic_shapes={"x": {0: torch.export.Dim("batch")}},
        opset_version=OPSET,
        dynamo=True,
        external_data=False,
        verbose=False,
    )
    # экспортёр пишет в каждый узел служебные метаданные, для инференса они не нужны
    proto = onnx.load(str(path))
    for node in proto.graph.node:
        del node.metadata_props[:]
    onnx.checker.check_model(proto)
    onnx.save(proto, str(path))


def quantize(fp32_path, int8_path):
    prep_path = fp32_path.with_name(fp32_path.stem + "_prep.onnx")
    quant_pre_process(str(fp32_path), str(prep_path), skip_symbolic_shape=True)
    # веса в INT8, активации квантуются на лету, калибровочные данные не нужны
    quantize_dynamic(
        str(prep_path),
        str(int8_path),
        weight_type=QuantType.QInt8,
        op_types_to_quantize=["MatMul", "Gemm"],
    )
    prep_path.unlink()
    onnx.checker.check_model(onnx.load(str(int8_path)))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--nn-dir", default=str(NN_DIR))
    args = parser.parse_args()

    nn_dir = Path(args.nn_dir)
    preprocessor, model, meta = load_nn(nn_dir)

    export_onnx(ProbaModel(model), meta["n_features"], nn_dir / "model.onnx")
    export_onnx(
        PipelineModel(preprocessor, model), len(FEATURE_COLS), nn_dir / "pipeline.onnx"
    )
    for name in ("model", "pipeline"):
        quantize(nn_dir / f"{name}.onnx", nn_dir / f"{name}_int8.onnx")

    names = ["mlp.pt"] + [
        f"{n}{s}.onnx" for n in ("model", "pipeline") for s in ("", "_int8")
    ]
    for name in names:
        print(f"{name:20s} {(nn_dir / name).stat().st_size / 1024:7.1f} КБ")


if __name__ == "__main__":
    main()
