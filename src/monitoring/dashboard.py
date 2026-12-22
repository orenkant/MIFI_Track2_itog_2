"""Панели дашборда проекта в Evidently UI."""

from evidently.sdk.panels import PanelMetric, counter_panel, line_plot_panel, text_panel

KEY_FEATURES = ["LIMIT_BAL", "PAY_0", "PAY_2", "BILL_AMT1", "AGE"]


def add_panels(project):
    dash = project.dashboard
    dash.add_panel(
        text_panel(
            "PD-модель: дрифт и качество по неделям",
            "Эталон - train. PSI выше 0.2 - сдвиг признака или вероятности "
            "дефолта, сдвиг двух признаков и больше - дрифт данных. "
            "Качество - по размеченным батчам.",
        )
    )
    dash.add_panel(
        counter_panel(
            "Recall (последний батч)",
            [PanelMetric(metric="Recall")],
            size="half",
        )
    )
    dash.add_panel(
        counter_panel(
            "ROC-AUC (последний батч)",
            [PanelMetric(metric="RocAuc")],
            size="half",
        )
    )
    dash.add_panel(
        line_plot_panel(
            "Доля признаков с дрифтом",
            [
                PanelMetric(
                    legend="доля",
                    metric="DriftedColumnsCount",
                    metric_labels={"value_type": "share"},
                )
            ],
            size="half",
        )
    )
    dash.add_panel(
        line_plot_panel(
            "PSI вероятности дефолта",
            [
                PanelMetric(
                    legend="PSI",
                    metric="ValueDrift",
                    metric_labels={"column": "default_probability"},
                )
            ],
            size="half",
        )
    )
    dash.add_panel(
        line_plot_panel(
            "PSI ключевых признаков",
            [
                PanelMetric(
                    legend=col, metric="ValueDrift", metric_labels={"column": col}
                )
                for col in KEY_FEATURES
            ],
        )
    )
    dash.add_panel(
        line_plot_panel(
            "Качество на размеченных батчах",
            [
                PanelMetric(legend="ROC-AUC", metric="RocAuc"),
                PanelMetric(legend="recall", metric="Recall"),
                PanelMetric(legend="precision", metric="Precision"),
            ],
        )
    )
