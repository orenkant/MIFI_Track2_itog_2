"""Веб-интерфейс для кредитного скоринга: ходит в API по HTTP."""

import os

import pandas as pd
import requests
import streamlit as st

API_URL = os.getenv("API_URL", "http://localhost:8000").rstrip("/")
TIMEOUT = 30
# ключ к API из Kubernetes Secret, локально пустой
HEADERS = {"X-API-Key": os.getenv("API_KEY", "")}

PAY_STATUS = ["PAY_0", "PAY_2", "PAY_3", "PAY_4", "PAY_5", "PAY_6"]
BILL = [f"BILL_AMT{i}" for i in range(1, 7)]
PAY_AMT = [f"PAY_AMT{i}" for i in range(1, 7)]
FEATURES = (
    ["LIMIT_BAL", "SEX", "EDUCATION", "MARRIAGE", "AGE"] + PAY_STATUS + BILL + PAY_AMT
)

st.set_page_config(page_title="Кредитный скоринг", layout="wide")
st.title("Вероятность дефолта по кредитной карте")


def api_status():
    try:
        return requests.get(f"{API_URL}/ready", timeout=5).json()
    except requests.RequestException:
        return None


status = api_status()
if status:
    st.caption(
        f"API: {API_URL} · модель {status['model_version']} · "
        f"порог {status['threshold']:.3f}"
    )
else:
    st.error(f"API недоступен: {API_URL}")

single, batch = st.tabs(["Один клиент", "Файл CSV"])

with single:
    with st.form("client"):
        c1, c2, c3 = st.columns(3)
        client = {
            "LIMIT_BAL": c1.number_input("Кредитный лимит", 1.0, 2_000_000.0, 20000.0),
            "SEX": c1.selectbox(
                "Пол", [1, 2], index=1, format_func={1: "муж", 2: "жен"}.get
            ),
            "EDUCATION": c1.selectbox("Образование", [1, 2, 3, 4], index=1),
            "MARRIAGE": c1.selectbox("Семейное положение", [1, 2, 3]),
            "AGE": c1.number_input("Возраст", 18, 100, 24),
        }
        c2.markdown("Статус платежа по месяцам (-2..9, больше 0 - месяцы просрочки)")
        for col, default in zip(PAY_STATUS, [2, 2, -1, -1, -2, -2]):
            client[col] = c2.number_input(col, -2, 9, default)
        c3.markdown("Счета и платежи")
        for col, default in zip(BILL, [3913, 3102, 689, 0, 0, 0]):
            client[col] = c3.number_input(
                col, -1_000_000.0, 3_000_000.0, float(default)
            )
        for col, default in zip(PAY_AMT, [0, 689, 0, 0, 0, 0]):
            client[col] = c3.number_input(col, 0.0, 3_000_000.0, float(default))
        submitted = st.form_submit_button("Оценить")

    if submitted:
        try:
            resp = requests.post(
                f"{API_URL}/predict", json=client, headers=HEADERS, timeout=TIMEOUT
            )
            resp.raise_for_status()
            result = resp.json()
            label = "высокий риск" if result["default_prediction"] else "низкий риск"
            proba = result["default_probability"]
            st.metric("Вероятность дефолта", f"{proba:.1%}", label)
        except requests.RequestException as e:
            st.error(f"Ошибка запроса к API: {e}")

with batch:
    uploaded = st.file_uploader(f"CSV с колонками: {', '.join(FEATURES)}", type="csv")
    if uploaded is not None:
        df = pd.read_csv(uploaded)
        missing = [c for c in FEATURES if c not in df.columns]
        if missing:
            st.error(f"Нет колонок: {', '.join(missing)}")
        else:
            rows = df[FEATURES].head(1000)
            try:
                resp = requests.post(
                    f"{API_URL}/predict_batch",
                    json=rows.to_dict(orient="records"),
                    headers=HEADERS,
                    timeout=TIMEOUT,
                )
                resp.raise_for_status()
                out = pd.concat(
                    [rows.reset_index(drop=True), pd.DataFrame(resp.json())], axis=1
                )
                st.dataframe(out, use_container_width=True)
                st.download_button(
                    "Скачать результат", out.to_csv(index=False), "predictions.csv"
                )
            except requests.RequestException as e:
                st.error(f"Ошибка запроса к API: {e}")
