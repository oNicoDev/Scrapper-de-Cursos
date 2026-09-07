import json
import os
from datetime import datetime, timezone

import config


def _progress_path(course_dir: str) -> str:
    return os.path.join(course_dir, config.PROGRESS_FILENAME)


def log_entry(course_dir: str, **fields) -> None:
    """Acrescenta uma linha JSON com o resultado de uma aula processada."""
    entry = {"timestamp": datetime.now(timezone.utc).isoformat(), **fields}
    os.makedirs(course_dir, exist_ok=True)
    with open(_progress_path(course_dir), "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def get_last_entry(course_dir: str) -> dict | None:
    """Lê a última linha do log de progresso — usada pra retomar de onde parou."""
    path = _progress_path(course_dir)
    if not os.path.exists(path):
        return None
    last = None
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    last = json.loads(line)
                except json.JSONDecodeError:
                    continue
    return last
