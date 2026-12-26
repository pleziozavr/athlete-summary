"""Чтение и проверка папки атлета: что есть, чего нет и всё ли в порядке.

Отсутствующий файл — это не ошибка: такой источник считается недоступным, и отчёт
отмечает пробел. Ошибкой считается только повреждённый файл: пустой, без нужных
столбцов, с нечисловым значением или неверной датой. По повреждённым данным отчёт
не строится.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Callable

WORKOUT_TYPES = ("planned", "completed")

TP_WORKOUTS = {
    "date": date, "id": str, "sport": str, "type": str, "title": str,
    "planned_min": float, "actual_min": float, "planned_tss": float, "actual_tss": float,
    "planned_km": float, "actual_km": float,
}
TP_FITNESS = {"date": date, "tss": float, "ctl": float, "atl": float, "tsb": float}
GARMIN_DAILY = {
    "date": date, "hrv": float, "hrv_7d": float, "hrv_baseline": float, "hrv_low": float, "hrv_high": float,
    "hrv_status": str, "resting_hr": float, "sleep_hours": float,
}
CYCLOMETRY_WORKOUTS = {
    "date": date, "filename": str, "sport": str, "title": str, "duration_min": float, "energy": float,
    "cps": float, "gps": float, "awcs": float, "swcs": float, "awc_min": float, "swc_min": float,
}
CYCLOMETRY_LOAD = {"date": date, "stress": float, "ctl": float, "atl": float, "tsb": float}
CYCLOMETRY_COMPONENTS = {"date": date, "component": str, "ctl": float, "atl": float, "ratio": float}

SOURCE_FILES = {
    "trainingpeaks_workouts.csv": "TrainingPeaks",
    "trainingpeaks_fitness.csv": "TrainingPeaks",
    "garmin_daily.csv": "Garmin",
    "cyclometry_workouts.csv": "Cyclometry",
    "cyclometry_load.csv": "Cyclometry",
    "cyclometry_components.csv": "Cyclometry",
    "cyclometry_model.json": "Cyclometry",
}


class DataError(Exception):
    """Данные повреждены или неполны. Отчёт по ним не строится."""


def parse_date(value: Any, where: str) -> date:
    text = str(value or "").strip()[:10]
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise DataError(f"Неверная дата «{value}» ({where}): нужен формат ГГГГ-ММ-ДД.") from exc


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise DataError(f"Файл {path.name} сохранён не в UTF-8.") from exc
    except OSError as exc:
        raise DataError(f"Не удалось прочитать {path.name}: {exc.strerror or exc}.") from exc


def _number(text: Any, column: str, where: str, line: int) -> float | None:
    value = str(text or "").strip()
    if value == "":
        return None
    try:
        return float(value)
    except ValueError as exc:
        raise DataError(f"{where}, строка {line}: в столбце «{column}» не число: «{value}».") from exc


def _read_table(path: Path, columns: dict[str, type], label: str) -> list[dict[str, Any]]:
    """Прочитать CSV и привести столбцы к типам: дата, число или текст."""
    text = _read_text(path)
    lines = text.splitlines()
    if not any(line.strip() for line in lines):
        raise DataError(f"Файл {path.name} пуст.")
    reader = csv.DictReader(lines)
    missing = [column for column in columns if column not in (reader.fieldnames or [])]
    if missing:
        raise DataError(
            f"В {path.name} нет столбцов: {', '.join(missing)}. Это не выгрузка «{label}»."
        )
    rows: list[dict[str, Any]] = []
    for line, raw in enumerate(reader, start=2):
        if None in raw:
            raise DataError(f"{path.name}, строка {line}: столбцов больше, чем в заголовке.")
        row: dict[str, Any] = {}
        for column, kind in columns.items():
            cell = raw.get(column) or ""
            if kind is date:
                row[column] = parse_date(cell, f"{path.name}, строка {line}") if cell.strip() else None
            elif kind is float:
                row[column] = _number(cell, column, path.name, line)
            else:
                row[column] = cell.strip()
        if row["date"] is None:
            raise DataError(f"{path.name}, строка {line}: нет даты.")
        rows.append(row)
    return sorted(rows, key=lambda row: row["date"])


def _check_tp_workout(row: dict[str, Any]) -> None:
    if row["type"] not in WORKOUT_TYPES:
        raise DataError(
            f"trainingpeaks_workouts.csv, {row['date']}: неизвестный тип тренировки «{row['type']}», "
            f"нужно «planned» или «completed»."
        )


def _read_model(path: Path) -> list[dict[str, Any]]:
    try:
        model = json.loads(_read_text(path))
    except json.JSONDecodeError as exc:
        raise DataError(f"Файл {path.name} повреждён — это не JSON.") from exc
    if not isinstance(model, list) or not model:
        raise DataError(f"Файл {path.name} должен содержать список записей модели атлета.")
    rows = []
    for entry in model:
        if not isinstance(entry, dict):
            raise DataError(f"Файл {path.name}: запись модели должна быть объектом с датой и параметрами.")
        where = f"{path.name}, запись {entry.get('date')}"
        try:
            values = {key: float(entry[key]) for key in ("cp", "gp", "awc", "swc")}
        except (KeyError, TypeError, ValueError) as exc:
            raise DataError(
                f"В {path.name} у записи {entry.get('date')} не хватает чисел cp / gp / awc / swc."
            ) from exc
        rows.append({"date": parse_date(entry.get("date"), where), **values, "source": entry.get("source")})
    return sorted(rows, key=lambda row: row["date"])


@dataclass
class AthleteData:
    """Всё, что нашлось в папке атлета. Значение None — файла этого источника нет."""

    folder: Path
    athlete: dict[str, Any]
    tp_workouts: list[dict[str, Any]] | None = None
    tp_fitness: list[dict[str, Any]] | None = None
    garmin_daily: list[dict[str, Any]] | None = None
    cyc_workouts: list[dict[str, Any]] | None = None
    cyc_load: list[dict[str, Any]] | None = None
    cyc_components: list[dict[str, Any]] | None = None
    cyc_model: list[dict[str, Any]] | None = None

    def has(self, source: str) -> bool:
        groups = {
            "trainingpeaks": ("tp_workouts", "tp_fitness"),
            "garmin": ("garmin_daily",),
            "cyclometry": ("cyc_workouts", "cyc_load", "cyc_components", "cyc_model"),
        }
        return any(getattr(self, name) is not None for name in groups[source])

    def last_date(self, source: str) -> date | None:
        """Последняя дата, которая есть у источника, по любому его файлу."""
        groups = {
            "trainingpeaks": ("tp_workouts", "tp_fitness"),
            "garmin": ("garmin_daily",),
            "cyclometry": ("cyc_workouts", "cyc_load", "cyc_components"),
        }
        dates = []
        for name in groups[source]:
            rows = getattr(self, name)
            if rows:
                dates.append(rows[-1]["date"])
        return max(dates) if dates else None

    def all_dates(self) -> list[date]:
        dates: list[date] = []
        for rows in vars(self).values():
            if isinstance(rows, list):
                dates.extend(row["date"] for row in rows if isinstance(row, dict) and row.get("date"))
        return dates


def load_athlete(folder: Path) -> AthleteData:
    """Собрать папку атлета. Повреждённый файл — DataError с понятным сообщением."""
    if not folder.is_dir():
        raise DataError(f"Папка «{folder}» не найдена.")
    data = AthleteData(folder=folder, athlete={})

    athlete_file = folder / "athlete.json"
    if athlete_file.exists():
        try:
            data.athlete = json.loads(_read_text(athlete_file))
        except json.JSONDecodeError as exc:
            raise DataError("Файл athlete.json повреждён — это не JSON.") from exc
        if not isinstance(data.athlete, dict):
            raise DataError("В athlete.json должен быть объект с именем атлета.")

    tables: list[tuple[str, dict[str, type], str, str, Callable[[dict[str, Any]], None] | None]] = [
        ("trainingpeaks_workouts.csv", TP_WORKOUTS, "TrainingPeaks", "tp_workouts", _check_tp_workout),
        ("trainingpeaks_fitness.csv", TP_FITNESS, "TrainingPeaks", "tp_fitness", None),
        ("garmin_daily.csv", GARMIN_DAILY, "Garmin", "garmin_daily", None),
        ("cyclometry_workouts.csv", CYCLOMETRY_WORKOUTS, "Cyclometry", "cyc_workouts", None),
        ("cyclometry_load.csv", CYCLOMETRY_LOAD, "Cyclometry", "cyc_load", None),
        ("cyclometry_components.csv", CYCLOMETRY_COMPONENTS, "Cyclometry", "cyc_components", None),
    ]
    for filename, columns, label, attribute, check in tables:
        path = folder / filename
        if not path.exists():
            continue
        rows = _read_table(path, columns, label)
        if check:
            for row in rows:
                check(row)
        setattr(data, attribute, rows)

    if (folder / "cyclometry_model.json").exists():
        data.cyc_model = _read_model(folder / "cyclometry_model.json")
    if not data.all_dates():
        raise DataError(f"В папке «{folder}» нет выгрузок ни одного источника.")
    return data
