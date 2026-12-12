"""Выгрузить наблюдения за период в CSV для анализа или сценария replay."""

import argparse
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import DB_FILE, SessionLocal, begin_transaction, engine
from app.models import Key
from app.observations import observation_csv
from app.schema import require_current_schema
from app.timeutil import parse_iso


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from", dest="start", required=True, help="Начало включительно, ISO 8601")
    parser.add_argument("--to", dest="end", required=True, help="Конец не включается, ISO 8601")
    parser.add_argument("--key-id", type=int, help="Ограничить выгрузку одним ключом")
    parser.add_argument("--out", type=Path, required=True, help="Путь к новому файлу CSV")
    args = parser.parse_args(argv)
    try:
        start, end = parse_iso(args.start), parse_iso(args.end)
    except (ValueError, OverflowError):
        parser.error("Укажите даты в формате ISO 8601")
    if start >= end:
        parser.error("Начало должно быть раньше конца периода")
    if not DB_FILE.is_file():
        parser.error("База не найдена. Проверьте DB_PATH")
    require_current_schema(engine)
    with SessionLocal() as db:
        begin_transaction(db)
        if args.key_id is not None and db.get(Key, args.key_id) is None:
            parser.error("Ключ не найден")
        try:
            output = args.out.open("x", encoding="utf-8-sig", newline="")
        except OSError as exc:
            parser.error(f"Не удалось создать файл {args.out}. {exc}")
        try:
            with output:
                output.writelines(observation_csv(db, start, end, args.key_id))
        except BaseException:
            args.out.unlink(missing_ok=True)
            raise
    print(f"Наблюдения сохранены в {args.out}")


if __name__ == "__main__":
    main()
