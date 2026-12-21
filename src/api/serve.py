"""Запуск API в контейнере: uvicorn с JSON-логами с первой строки."""

import os

import uvicorn

from src.api.observability import LOG_CONFIG, setup_logging

if __name__ == "__main__":
    # предупреждения при импорте приложения тоже должны уйти в JSON
    setup_logging()
    uvicorn.run(
        "src.api.app:app",
        host="0.0.0.0",  # nosec B104 - внутри контейнера
        port=8000,
        access_log=False,
        # за Gateway API доступен под /api, Swagger ссылается на /api/openapi.json
        root_path=os.getenv("ROOT_PATH", ""),
        log_config=LOG_CONFIG,
    )
