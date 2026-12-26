"""Демонстрационный набор: вымышленный атлет на 9 недель в формате выгрузок проекта.

    python3 make_demo.py

Пишет папку data/demo рядом с собой. Данные полностью вымышленные и не содержат
ничего личного. Набор воспроизводится бит в бит: одни и те же тренировки и тот же
 seed генератора.

Тренировки заданы недельными шаблонами, а дневные CTL / ATL / TSB и нагрузка
Cyclometry рассчитываются из них по тем же формулам, что применяют сами платформы,
поэтому демо-данные согласованы между собой не хуже живых.

Окно: 21.09 — 22.11.2026. Запасная неделя, прошлый период 28.09 — 25.10 и текущий
период 26.10 — 22.11. В текущем периоде заложена такая картина:
  форма растёт (CTL прибавляет больше 10) — нагрузка неделю за неделей растёт;
  перекос в беге — длинные поездки запланированы, но пропущены;
  высокий риск перегрузки — усталость и скачок нагрузки на фоне падения HRV,
  роста утреннего пульса и недосыпа.
"""

from __future__ import annotations

import csv
import json
import random
from datetime import date, timedelta
from pathlib import Path

END = date(2026, 11, 22)            # воскресенье
WINDOW_WEEKS = 9                    # как в живой выгрузке
WARMUP_WEEKS = 12                   # невидимый разгон, чтобы форма вышла на устоявшийся уровень
WINDOW_START = END - timedelta(days=WINDOW_WEEKS * 7 - 1)
FIRST_MONDAY = WINDOW_START - timedelta(weeks=WARMUP_WEEKS)

# (день недели с понедельника, вид, название, минуты, TSS)
SWIM_TECH = (0, "Swim", "Техника плавания", 60, 55)
SWIM_VOLUME = (0, "Swim", "Плавание объёмное", 50, 45)
RUN_INTERVALS = (1, "Run", "Интервалы 4×4 мин", 60, 75)
RUN_TEMPO = (1, "Run", "Бег темповый", 45, 55)
RUN_LONG = (6, "Run", "Бег длинный", 80, 85)
RUN_EASY = (6, "Run", "Бег E1", 50, 50)
BIKE_EASY_90 = (2, "Bike", "Вело E1", 90, 65)
BIKE_EASY_75 = (2, "Bike", "Вело E1", 75, 55)
BIKE_EASY_60 = (2, "Bike", "Вело E1", 60, 45)
BIKE_LONG_150 = (5, "Bike", "Вело длинное", 150, 110)
BIKE_LONG_180 = (5, "Bike", "Вело длинное", 180, 130)
STRENGTH = (4, "Strength", "Силовая: ноги", 30, 20)
SKIPPED_BIKE_LONG = BIKE_LONG_150   # в текущем периоде — только план, без выполнения

PREVIOUS = [  # сбалансированные недели
    [SWIM_TECH, RUN_INTERVALS, BIKE_EASY_90, (3, "Swim", "Плавание объёмное", 50, 45), STRENGTH, BIKE_LONG_150, RUN_LONG],
    [SWIM_VOLUME, RUN_TEMPO, BIKE_EASY_75, STRENGTH, SWIM_TECH, BIKE_LONG_180, RUN_EASY],
    [SWIM_TECH, RUN_LONG, BIKE_EASY_90, (3, "Swim", "Плавание объёмное", 50, 45), STRENGTH, BIKE_LONG_150, RUN_EASY],
]
CURRENT = [  # бег вытесняет вело, нагрузка растёт
    [SWIM_TECH, RUN_INTERVALS, BIKE_EASY_60, RUN_TEMPO, STRENGTH, (5, "Run", "Бег длинный", 90, 95), (6, "Run", "Бег E1", 60, 60)],
    [SWIM_TECH, RUN_INTERVALS, (1, "Run", "Бег E1, вторая", 40, 35), BIKE_EASY_60, RUN_TEMPO, STRENGTH,
     (5, "Run", "Бег длинный", 110, 120), (6, "Run", "Бег E1", 60, 60), (6, "Run", "Бег E1, вторая", 40, 35)],
    [SWIM_TECH, RUN_INTERVALS, (1, "Run", "Бег E1, вторая", 45, 40), BIKE_EASY_60, (3, "Run", "Бег темповый", 50, 62),
     (3, "Run", "Бег E1, вторая", 40, 35), STRENGTH, (5, "Run", "Бег длинный", 125, 140),
     (6, "Run", "Бег E1", 70, 72), (6, "Run", "Бег E1, вторая", 45, 40)],
    [(0, "Swim", "Плавание объёмное", 70, 65), RUN_INTERVALS, (1, "Run", "Бег E1, вторая", 45, 40), BIKE_EASY_60,
     (3, "Run", "Бег темповый", 60, 78), (3, "Run", "Бег E1, вторая", 45, 40), STRENGTH,
     (5, "Run", "Бег длинный с финишным ускорением", 150, 180), (6, "Run", "Бег E1", 80, 90),
     (6, "Run", "Бег E1, вторая", 45, 40)],
]

MODEL = [
    {"date": "2026-08-15", "cp": 210, "gp": 285, "awc": 15000, "swc": 10000, "source": "user"},
    {"date": "2026-10-01", "cp": 215, "gp": 285, "awc": 17000, "swc": 11500, "source": "user"},
    {"date": "2026-11-10", "cp": 220, "gp": 290, "awc": 18000, "swc": 12000, "source": "user"},
]
COMPONENTS = [  # форма и усталость по компонентам на 22.11
    ("CP", 18.2, 16.4), ("GP", 11.3, 13.6), ("AWC", 13.8, 17.9), ("SWC", 2.4, 5.0),
]

KM_PER_MIN = {"Swim": 0.037, "Bike": 0.5, "Run": 0.17}
ENERGY_PER_HOUR = {"Swim": 450, "Bike": 600, "Run": 700, "Strength": 250}
CYC_SPORT = {"Swim": "Swim", "Bike": "Ride", "Run": "Run", "Strength": "WeightTraining"}


def _sessions() -> list[dict]:
    """Все тренировки от начала разгона до конца окна, в хронологическом порядке."""
    sessions = []
    identifier = 900000
    for week in range(WARMUP_WEEKS + WINDOW_WEEKS):
        monday = FIRST_MONDAY + timedelta(weeks=week)
        if week < WARMUP_WEEKS + 1:      # разгон и запасная неделя — по прошлым шаблонам
            template, extra = PREVIOUS[week % 3], []
        elif week < WARMUP_WEEKS + 5:    # прошлый период
            template, extra = PREVIOUS[(week - WARMUP_WEEKS - 1) % 3], []
        else:                            # текущий период
            template, extra = CURRENT[week - WARMUP_WEEKS - 5], [SKIPPED_BIKE_LONG]
        for offset, sport, name, minutes, tss in list(template) + extra:
            day = monday + timedelta(days=offset)
            identifier += 1
            sessions.append({
                "date": day, "id": identifier, "sport": sport, "name": name, "minutes": minutes, "tss": tss,
                "completed": (offset, sport, name, minutes, tss) in template,
                "in_window": day >= WINDOW_START,
                "time": "18-00-00" if any(s["date"] == day for s in sessions) else "08-00-00",
            })
    return sessions


def _model_at(day: date) -> dict:
    """Модель, действовавшая в этот день; до первой записи — самая ранняя."""
    dated = [(date.fromisoformat(m["date"]), m) for m in MODEL]
    return next((m for start, m in reversed(dated) if start <= day), MODEL[0])


def _stress(name: str, sport: str, minutes: int, day: date) -> dict:
    """Стресс по компонентам и остаток буферов после тренировки — по её типу."""
    model = _model_at(day)
    if name == "Интервалы 4×4 мин":
        stress = {"cps": 1500, "gps": 1400, "awcs": 1600, "swcs": 1500, "awc_left": 0.12, "swc_left": 0.08}
    elif name == "Бег темповый":
        stress = {"cps": 26 * minutes, "gps": 12 * minutes, "awcs": 10 * minutes, "swcs": 4 * minutes,
                  "awc_left": 0.38, "swc_left": 0.55}
    elif name == "Бег длинный с финишным ускорением":
        stress = {"cps": 22 * minutes, "gps": 3 * minutes, "awcs": 40, "swcs": 20, "awc_left": 0.10, "swc_left": 0.12}
    elif name == "Бег длинный":
        stress = {"cps": 22 * minutes, "gps": 3 * minutes, "awcs": minutes, "swcs": 0.5 * minutes,
                  "awc_left": 0.45, "swc_left": 0.70}
    elif name == "Вело длинное":
        stress = {"cps": 20 * minutes, "gps": 2 * minutes, "awcs": 0, "swcs": 0, "awc_left": 0.93, "swc_left": 0.95}
    elif name == "Вело E1":
        stress = {"cps": 23 * minutes, "gps": 3 * minutes, "awcs": 0, "swcs": 0, "awc_left": 0.95, "swc_left": 0.97}
    elif name.startswith("Бег E1"):
        stress = {"cps": 27 * minutes, "gps": 5 * minutes, "awcs": 0, "swcs": 0, "awc_left": 0.85, "swc_left": 0.90}
    else:
        stress = {"cps": 0, "gps": 0, "awcs": 0, "swcs": 0, "awc_left": 0.0, "swc_left": 0.0}
    return {
        **stress,
        "awc_min": round(stress["awc_left"] * model["awc"]) if stress["cps"] else 0,
        "swc_min": round(stress["swc_left"] * model["swc"]) if stress["cps"] else 0,
    }


def _ewma(values: list[float], denominator: int, start: float) -> list[float]:
    result, value = [], start
    for item in values:
        value += (item - value) / denominator
        result.append(value)
    return result


def _running_mean(values: list[float], window: int) -> list[float]:
    return [sum(values[max(0, i - window + 1):i + 1]) / len(values[max(0, i - window + 1):i + 1]) for i in range(len(values))]


def build(out: Path) -> dict:
    # Seed зафиксирован намеренно: набор обязан воспроизводиться. Шифрования здесь нет.
    rng = random.Random(20261122)
    sessions = _sessions()
    days = [FIRST_MONDAY + timedelta(days=i) for i in range((END - FIRST_MONDAY).days + 1)]
    window = days[WARMUP_WEEKS * 7:]
    in_window = [s for s in sessions if s["in_window"]]

    # --- TrainingPeaks: дневная форма из дневного TSS, затем тренировки
    tss = {day: 0.0 for day in days}
    for s in sessions:
        if s["completed"]:
            tss[s["date"]] += s["tss"]
    ctl = _ewma([tss[day] for day in days], 42, 55.0)
    atl = _ewma([tss[day] for day in days], 7, 55.0)
    base = WARMUP_WEEKS * 7
    fitness = [
        {"date": day, "tss": round(tss[day], 1), "ctl": round(ctl[base + i], 1), "atl": round(atl[base + i], 1),
         "tsb": round(ctl[base + i - 1] - atl[base + i - 1], 1)}
        for i, day in enumerate(window)
    ]
    workouts = [{
        "date": s["date"], "id": s["id"], "sport": s["sport"], "type": "completed" if s["completed"] else "planned",
        "title": s["name"], "planned_min": float(s["minutes"]),
        "actual_min": float(s["minutes"]) if s["completed"] else None,
        "planned_tss": float(round(s["tss"] / 1.12)) if s["completed"] else float(s["tss"]),
        "actual_tss": float(s["tss"]) if s["completed"] else None,
        "planned_km": None,
        "actual_km": round(s["minutes"] * KM_PER_MIN[s["sport"]], 2)
        if s["completed"] and s["sport"] in KM_PER_MIN else None,
    } for s in in_window]

    # --- Cyclometry: стресс тренировок, дневная нагрузка, компоненты, модель
    stress = {day: 0.0 for day in days}
    cyc_workouts = []
    for s in sessions:
        if not s["completed"]:
            continue
        values = _stress(s["name"], s["sport"], s["minutes"], s["date"])
        stress[s["date"]] += (values["cps"] + values["gps"] + values["awcs"] + values["swcs"]) / 100
        if s["in_window"]:
            cyc_workouts.append({
                "date": s["date"], "filename": f"{s['date']}_{s['time']}", "sport": CYC_SPORT[s["sport"]],
                "title": s["name"], "duration_min": float(s["minutes"]),
                "energy": round(s["minutes"] / 60 * ENERGY_PER_HOUR[s["sport"]]),
                "cps": values["cps"], "gps": values["gps"], "awcs": values["awcs"], "swcs": values["swcs"],
                "awc_min": values["awc_min"], "swc_min": values["swc_min"],
            })
    cyc_ctl = _ewma([stress[day] for day in days], 35, 38.0)
    cyc_atl = _ewma([stress[day] for day in days], 6, 40.0)
    cyc_load = [
        {"date": day, "stress": round(stress[day], 1), "ctl": round(cyc_ctl[base + i], 1),
         "atl": round(cyc_atl[base + i], 1), "tsb": round(cyc_atl[base + i] - cyc_ctl[base + i], 1)}
        for i, day in enumerate(window)
    ]

    # --- Garmin: HRV падает с 1 ноября, с 8 ноября растёт пульс и недосып
    decline_from = date(2026, 11, 1)
    strain_from = date(2026, 11, 8)
    hrv = [
        rng.randint(40, 44) if day >= decline_from + timedelta(days=11)
        else 54 - (day - decline_from).days if day >= decline_from
        else 55 + rng.randint(-3, 3)
        for day in window
    ]
    weekly = _running_mean(hrv, 7)
    garmin = []
    for index, day in enumerate(window):
        week = round(weekly[index])
        status = "LOW" if week < 47 else "UNBALANCED" if week < 50 or week > 60 else "BALANCED"
        if day < strain_from:
            pulse, sleep = rng.randint(44, 46), round(rng.uniform(7.3, 8.0), 2)
        else:
            pulse, sleep = rng.randint(54, 57), round(rng.uniform(5.7, 6.4), 2)
        garmin.append({
            "date": day, "hrv": hrv[index], "hrv_7d": week, "hrv_baseline": 55.0,
            "hrv_low": 50, "hrv_high": 60, "hrv_status": status, "resting_hr": pulse, "sleep_hours": sleep,
        })

    # --- запись в файлы
    out.mkdir(parents=True, exist_ok=True)
    _csv(out / "trainingpeaks_workouts.csv",
         ["date", "id", "sport", "type", "title", "planned_min", "actual_min", "planned_tss", "actual_tss",
          "planned_km", "actual_km"], workouts)
    _csv(out / "trainingpeaks_fitness.csv", ["date", "tss", "ctl", "atl", "tsb"], fitness)
    _csv(out / "garmin_daily.csv",
         ["date", "hrv", "hrv_7d", "hrv_baseline", "hrv_low", "hrv_high", "hrv_status", "resting_hr", "sleep_hours"],
         garmin)
    _csv(out / "cyclometry_workouts.csv",
         ["date", "filename", "sport", "title", "duration_min", "energy", "cps", "gps", "awcs", "swcs", "awc_min",
          "swc_min"], cyc_workouts)
    _csv(out / "cyclometry_load.csv", ["date", "stress", "ctl", "atl", "tsb"], cyc_load)
    _csv(out / "cyclometry_components.csv", ["date", "component", "ctl", "atl", "ratio"],
         [{"date": END, "component": name, "ctl": form, "atl": fatigue, "ratio": round(fatigue / form, 2)}
          for name, form, fatigue in COMPONENTS])
    _json(out / "cyclometry_model.json", MODEL)
    _json(out / "athlete.json", {
        "name": "Учебный атлет (вымышленленный)",
        "target_split": {"Swim": 0.2, "Bike": 0.5, "Run": 0.25, "Strength": 0.05},
        "about": "Все данные вымышленные. Папка создана скриптом make_demo.py.",
    })
    exported = "2026-11-23T07:00:00"
    _json(out / "trainingpeaks_meta.json", {
        "source": "trainingpeaks", "account": "demo", "athlete_id": None,
        "start_date": WINDOW_START.isoformat(), "end_date": END.isoformat(),
        "workouts": len(workouts), "days": len(fitness), "exported_at": exported,
    })
    _json(out / "garmin_meta.json", {
        "source": "garmin", "profile": "demo", "start_date": WINDOW_START.isoformat(), "end_date": END.isoformat(),
        "days": len(garmin), "last_date": END.isoformat(), "exported_at": exported,
    })
    _json(out / "cyclometry_meta.json", {
        "source": "cyclometry", "start_date": WINDOW_START.isoformat(), "end_date": END.isoformat(),
        "workouts": len(cyc_workouts), "days": len(cyc_load),
        "recommendation": {"tsbIntensity": "MODERATE", "intensity": "MODERATE", "reason": None},
        "exported_at": exported,
    })
    return {"workouts": workouts, "fitness": fitness, "garmin": garmin}


def _csv(path: Path, header: list[str], rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        for row in rows:
            writer.writerow([row[key].isoformat() if isinstance(row[key], date) else row[key] for key in header])


def _json(path: Path, payload) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    out = Path(__file__).resolve().parent / "data" / "demo"
    data = build(out)
    print(f"Демо-набор записан в {out}")
    print(f"Тренировок: {len(data['workouts'])}, дней формы: {len(data['fitness'])}, дней Garmin: {len(data['garmin'])}")


if __name__ == "__main__":
    main()
