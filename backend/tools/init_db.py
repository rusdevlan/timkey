import sys
import os
from datetime import datetime, timezone

# Добавляем путь к корню проекта, чтобы импорты из app работали
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.db import engine, Base, SessionLocal
from app.models import Zone, Scanner, Key

def init_db():
    # Создаем таблицы, если их еще нет
    Base.metadata.create_all(bind=engine)
    print("Таблицы успешно созданы!")

    db = SessionLocal()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    try:
        if not db.query(Zone).first():
            # 1. Сначала добавляем зоны и сохраняем их, чтобы сканеры могли на них ссылаться
            db.add_all([
                Zone(zone_id="z_storage", title="Зона хранения ключей (вахта)", floor=1, created_at=now),
                Zone(zone_id="z_corridor", title="Коридор", floor=1, created_at=now),
                Zone(zone_id="z_lab", title="Лаборатория", floor=1, created_at=now)
            ])
            db.commit()

            # 2. Теперь добавляем сканеры (они уже видят зоны)
            db.add_all([
                Scanner(scanner_id="scanner_01", title="Сканер 1 (вахта)", zone_id="z_storage", created_at=now),
                Scanner(scanner_id="scanner_02", title="Сканер 2 (коридор)", zone_id="z_corridor", created_at=now),
                Scanner(scanner_id="scanner_03", title="Сканер 3 (лаборатория)", zone_id="z_lab", created_at=now)
            ])
            db.commit()

            # 3. Добавляем ключи
            db.add_all([
                Key(title="Ключи 1", beacon_id="bcn-1-1", created_at=now),
                Key(title="Ключи 2", beacon_id="bcn-1-2", created_at=now),
                Key(title="Ключи 3", beacon_id="bcn-1-3", created_at=now)
            ])
            db.commit()

            print("Тестовые данные успешно добавлены!")
        else:
            print("Данные уже существуют в базе, пропускаем добавление.")

    except Exception as e:
        db.rollback() # Откатываем изменения в случае ошибки
        print(f"Произошла ошибка: {e}")
    finally:
        db.close() # Всегда закрываем сессию

if __name__ == "__main__":
    init_db()