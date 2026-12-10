"""Бэкапы базы.

Копия делается через SQLite backup API: это безопасно даже во время работы.
Бэкап пишется при запуске, при закрытии программы и по кнопке в меню.
Если в настройках указана доп. папка (флешка, внешний диск) и она доступна,
копия пишется и туда.
"""
import datetime
import logging
import sqlite3
from pathlib import Path

from django.conf import settings
from django.db import connection

logger = logging.getLogger(__name__)


def _db_path() -> str:
    return str(settings.DATABASES["default"]["NAME"])


def _copy_db(target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(_db_path())
    try:
        dst = sqlite3.connect(str(target))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _prune(folder: Path, keep: int) -> None:
    files = sorted(folder.glob("janana-*.sqlite3"))
    for old in files[:-keep] if keep and len(files) > keep else []:
        try:
            old.unlink()
        except OSError:
            logger.warning("Не удалось удалить старый бэкап %s", old)


def make_backup(reason: str = "manual") -> list[Path]:
    """Сделать бэкап. Возвращает список созданных файлов."""
    connection.close()  # закрыть соединение Django, чтобы копия была согласованной
    stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    name = f"janana-{stamp}-{reason}.sqlite3"
    made = []

    main_target = Path(settings.BACKUP_DIR) / name
    _copy_db(main_target)
    _prune(Path(settings.BACKUP_DIR), settings.BACKUP_KEEP)
    made.append(main_target)

    try:
        from .models import ClinicSettings

        extra = ClinicSettings.load().backup_extra_dir.strip()
    except Exception:  # таблицы ещё нет (первый запуск)
        extra = ""
    if extra.startswith(("\\\\", "//")):
        # Сетевые папки (\\сервер\папка) запрещены: копия базы с паролями и ПД ушла бы с компьютера.
        logger.warning("Доп. папка для бэкапа — сетевая, пропускаем: %s", extra)
        extra = ""
    if extra:
        extra_dir = Path(extra)
        if extra_dir.anchor and Path(extra_dir.anchor).exists():
            try:
                _copy_db(extra_dir / name)
                _prune(extra_dir, settings.BACKUP_KEEP)
                made.append(extra_dir / name)
            except OSError:
                logger.warning("Доп. папка для бэкапа недоступна: %s", extra_dir)
    return made


def list_backups() -> list[Path]:
    return sorted(Path(settings.BACKUP_DIR).glob("janana-*.sqlite3"), reverse=True)
