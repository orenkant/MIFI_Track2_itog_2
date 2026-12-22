"""Нужно ли переобучение: по дрифту, по объёму новых данных или вручную."""


def decide(drift_summary, new_rows, cfg, force=False):
    """Возвращает (нужно ли, список причин)."""
    reasons = []
    if force:
        reasons.append("ручной запуск")
    if drift_summary.get("retrain_recommended"):
        reasons.append(f"дрифт: {drift_summary['status']}")
    if new_rows >= cfg["min_new_rows"]:
        reasons.append(f"новых размеченных строк {new_rows} >= {cfg['min_new_rows']}")
    return bool(reasons), reasons
