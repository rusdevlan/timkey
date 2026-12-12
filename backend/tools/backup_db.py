"""Согласованная копия SQLite, включая данные из WAL."""

import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


def backup_database(source: Path, directory: Path) -> Path:
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as src:
        directory.mkdir(parents=True, exist_ok=True)
        name = datetime.now(timezone.utc).strftime("timkey_%Y%m%d_%H%M%S")
        for suffix in range(1000):
            target = directory / (f"{name}_{suffix}.db" if suffix else f"{name}.db")
            try:
                target.touch(exist_ok=False)
                break
            except FileExistsError:
                continue
        else:
            raise FileExistsError("Не удалось выбрать свободное имя копии")
        try:
            with closing(sqlite3.connect(target)) as dst:
                src.backup(dst)
                if dst.execute("PRAGMA quick_check").fetchone() != ("ok",):
                    raise RuntimeError("Не удалось проверить резервную копию")
        except Exception:
            target.unlink(missing_ok=True)
            raise
    return target


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app.db import DB_FILE, PROJECT_ROOT

    print(backup_database(DB_FILE, PROJECT_ROOT / "backups"))
