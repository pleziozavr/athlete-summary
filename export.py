"""Выгрузка данных атлета из внешних источников в папку атлета.

    python3 export.py tp --athlete 1234567 --out data/real/athlete
    python3 export.py tp --account self --out data/real/athlete
    python3 export.py garmin --out data/real/athlete
    python3 export.py cyclometry --out data/real/athlete

Источник tp — TrainingPeaks: тренировки «план / факт» и дневные CTL / ATL / TSB.
Работает через MCP-сервер tp-mcp: нужна его установка и действующая авторизация.
  coach (по умолчанию) — тренерский аккаунт, атлет задаётся параметром --athlete;
  self — личный профиль атлета через обёртку tp-self (~/tools/tp-self/tp_self.py).

Источник garmin — дневные HRV, утренний пульс и сон из локальной выгрузки
проекта garmin-dashboard (~/garmin-dashboard/data).

Источник cyclometry — стресс тренировок по компонентам CP / GP / AWC / SWC, дневная
нагрузка и история модели атлета. Работает через MCP-мост
~/tools/cyclometry-mcp-bridge/bridge.py (нужен сохранённый токен).
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from cli_ru import Parser, whole
from mcp_client import McpClient, McpError, McpToolError

CHUNK_DAYS = 14  # tp-mcp обрезает слишком большой ответ, поэтому качаем короткими кусками
DEFAULT_WEEKS = 9  # два периода по 4 недели и ещё один день до их начала
RETRIES = 3  # попытки вызова инструмента чтения при сбое сети
RETRY_PAUSE = 3  # пауза перед повтором в секундах, растёт с каждой попыткой
NETWORK_ERROR_SIGNS = ("network error", "connection", "timed out", "timeout", "could not get athlete id")


class SourceUnavailable(Exception):
    """Источник недоступен: нет авторизации, сети, инструмента или нужного файла."""


def common(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("--out", required=True, metavar="ПАПКА", help="папка атлета, куда записать выгрузку")
    sub.add_argument("--end", metavar="ДАТА", help="последний день периода (ГГГГ-ММ-ДД), по умолчанию сегодня")
    sub.add_argument("--weeks", type=whole, default=DEFAULT_WEEKS, metavar="НЕД", help="сколько недель выгрузить")


# -- запуск серверов ---------------------------------------------------------


def default_tp_mcp() -> str:
    found = shutil.which("tp-mcp")
    if found:
        return found
    for candidate in (
        Path.home() / "tools/trainingpeaks-mcp-main/.venv/bin/tp-mcp",
        Path.home() / "tools/trainingpeaks-mcp-main/.venv/Scripts/tp-mcp.exe",
    ):
        if candidate.exists():
            return str(candidate)
    raise SourceUnavailable(
        "Не найден tp-mcp. Укажите путь параметром --tp-mcp или установите tp-mcp."
    )


def tp_server_command(account: str, override: str | None) -> list[str]:
    """Команда запуска MCP-сервера TrainingPeaks для выбранного аккаунта."""
    if override:
        return [override, "serve"]
    if account == "coach":
        return [default_tp_mcp(), "serve"]
    tools = Path.home() / "tools"
    wrapper = tools / "tp-self/tp_self.py"
    for python in (tools / "trainingpeaks-mcp-main/.venv/bin/python", tools / "trainingpeaks-mcp-main/.venv/Scripts/python.exe"):
        if python.exists() and wrapper.exists():
            return [str(python), str(wrapper), "serve"]
    raise SourceUnavailable(
        "Не найден личный профиль tp-self (~/tools/tp-self/tp_self.py в окружении tp-mcp)."
    )


# -- TrainingPeaks -----------------------------------------------------------


def _call(mcp: McpClient, tool: str, arguments: dict[str, Any] | None = None, *, source: str = "TrainingPeaks") -> Any:
    """Вызвать инструмент чтения, повторяя вызов при сбое сети.

    Повторять можно только чтение: при записи повтор мог бы применить изменение дважды.
    source — имя источника в сообщении о повторе.
    """
    for attempt in range(1, RETRIES + 1):
        try:
            return mcp.call(tool, arguments)
        except McpToolError as exc:
            transient = any(sign in str(exc).lower() for sign in NETWORK_ERROR_SIGNS)
            if not transient or attempt == RETRIES:
                raise
            print(
                f"Сбой сети при обращении к {source}, повтор {attempt} из {RETRIES - 1}…",
                file=sys.stderr,
            )
            time.sleep(RETRY_PAUSE * attempt)
    raise AssertionError("цикл повторов не может закончиться без возврата или исключения")


def resolve_athlete(mcp: McpClient, athlete: str | None) -> tuple[str | None, str]:
    """Вернуть (id для запросов, имя) атлета. Останавливается, если имя подходит нескольким."""
    if athlete is None:
        profile = _call(mcp, "tp_get_profile")
        return None, str(profile.get("name") or "")
    roster = _call(mcp, "tp_list_athletes").get("athletes", [])
    if athlete.isdigit():
        for entry in roster:
            if str(entry.get("athlete_id")) == athlete:
                return athlete, str(entry.get("name") or "")
        raise SourceUnavailable(f"Атлет с id {athlete} не найден в вашем ростере TrainingPeaks.")
    wanted = athlete.strip().lower()
    exact = [e for e in roster if str(e.get("name") or "").lower() == wanted]
    matches = exact or [e for e in roster if wanted in str(e.get("name") or "").lower()]
    if len(matches) == 1:
        return str(matches[0]["athlete_id"]), str(matches[0]["name"])
    if not matches:
        raise SourceUnavailable(f"Атлет «{athlete}» не найден в вашем ростере TrainingPeaks.")
    listed = "\n".join(f"  {m.get('name')} (id {m.get('athlete_id')})" for m in matches)
    raise SourceUnavailable(f"Имени «{athlete}» соответствует несколько атлетов, укажите id:\n{listed}")


def _target(athlete_id: str | None) -> dict[str, Any]:
    return {"athlete": athlete_id} if athlete_id else {}


def fetch_workouts(mcp: McpClient, athlete_id: str | None, start: date, end: date) -> list[dict]:
    workouts: dict[str, dict] = {}
    chunk_start = start
    while chunk_start <= end:
        chunk_end = min(chunk_start + timedelta(days=CHUNK_DAYS - 1), end)
        response = _call(
            mcp,
            "tp_get_workouts",
            {"start_date": chunk_start.isoformat(), "end_date": chunk_end.isoformat(), **_target(athlete_id)},
        )
        if not isinstance(response, dict):
            raise SourceUnavailable(
                f"TrainingPeaks вернул неполный список тренировок за {chunk_start}…{chunk_end}."
            )
        workouts_part = response.get("workouts", [])
        if response.get("count") != len(workouts_part):
            raise SourceUnavailable(
                f"TrainingPeaks вернул неполный список тренировок за {chunk_start}…{chunk_end}."
            )
        for workout in workouts_part:
            workouts[str(workout["id"])] = workout
        chunk_start = chunk_end + timedelta(days=1)
    return sorted(workouts.values(), key=lambda w: (str(w.get("date")), str(w.get("id"))))


def fetch_fitness(mcp: McpClient, athlete_id: str | None, start: date, end: date) -> list[dict]:
    response = _call(
        mcp,
        "tp_get_fitness",
        {"start_date": start.isoformat(), "end_date": end.isoformat(), **_target(athlete_id)},
    )
    if not isinstance(response, dict):
        raise SourceUnavailable("TrainingPeaks вернул неполные данные о форме (CTL / ATL / TSB).")
    return response.get("daily_data", [])


def _minutes(hours: Any) -> float | None:
    return None if hours is None else round(hours * 60, 1)


def _rounded(value: Any, digits: int = 1) -> float | None:
    return None if value is None else round(float(value), digits)


def _write_csv(path: Path, header: list[str], rows: list[list[Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def export_tp(
    athlete: str | None, out: Path, end: date, weeks: int, account: str, tp_mcp: str | None
) -> list[str]:
    start = end - timedelta(days=weeks * 7 - 1)
    try:
        with McpClient(tp_server_command(account, tp_mcp)) as mcp:
            athlete_id, name = resolve_athlete(mcp, athlete)
            workouts = fetch_workouts(mcp, athlete_id, start, end)
            fitness = fetch_fitness(mcp, athlete_id, start, end)
    except McpError as exc:
        if athlete is None:
            raise SourceUnavailable(
                f"Не удалось прочитать собственный профиль атлета ({exc}). "
                "Для тренерского аккаунта укажите атлета параметром --athlete."
            ) from exc
        raise SourceUnavailable(f"TrainingPeaks недоступен: {exc}") from exc

    out.mkdir(parents=True, exist_ok=True)
    _write_csv(
        out / "trainingpeaks_workouts.csv",
        [
            "date", "id", "sport", "type", "title",
            "planned_min", "actual_min", "planned_tss", "actual_tss", "planned_km", "actual_km",
        ],
        [
            [
                w.get("date"), w.get("id"), w.get("sport") or "", w.get("type"), w.get("title") or "",
                _minutes(w.get("duration_planned")), _minutes(w.get("duration_actual")),
                _rounded(w.get("tss_planned")), _rounded(w.get("tss_actual")),
                _rounded(w.get("distance_planned_km"), 2), _rounded(w.get("distance_actual_km"), 2),
            ]
            for w in workouts
        ],
    )
    _write_csv(
        out / "trainingpeaks_fitness.csv",
        ["date", "tss", "ctl", "atl", "tsb"],
        [
            [day.get("date"), _rounded(day.get("tss")), day.get("ctl"), day.get("atl"), day.get("tsb")]
            for day in fitness
        ],
    )
    meta = {
        "source": "trainingpeaks",
        "account": account,
        "athlete_id": athlete_id,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "workouts": len(workouts),
        "days": len(fitness),
        "exported_at": datetime.now().isoformat(timespec="seconds"),
    }
    (out / "trainingpeaks_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    athlete_file = out / "athlete.json"
    if name and not athlete_file.exists():
        athlete_file.write_text(
            json.dumps({"name": name}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    completed = sum(1 for w in workouts if w.get("type") == "completed")
    return [
        f"TrainingPeaks → {out}",
        f"Атлет: {name or '—'} (id {athlete_id or 'собственный профиль'})",
        f"Период: {start} … {end}",
        f"Тренировок: {len(workouts)} (выполнено {completed})",
        f"Дней с данными о форме: {len(fitness)}",
        "Файлы: trainingpeaks_workouts.csv, trainingpeaks_fitness.csv, trainingpeaks_meta.json",
    ]


# -- Garmin ------------------------------------------------------------------


def _load_json(path: Path) -> dict:
    """Прочитать выгрузку Garmin: словарь «дата → запись». Нет файла — пусто."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SourceUnavailable(f"Файл {path.name} повреждён — это не JSON.") from exc
    return data if isinstance(data, dict) else {}


def export_garmin(profile: str, out: Path, end: date, weeks: int, garmin_data: Path) -> list[str]:
    """Дневные HRV, утренний пульс и сон из локальной выгрузки garmin-dashboard.

    Файлы обновляет сам garmin-dashboard (pull.py); здесь ключ API не нужен.
    Норма HRV — середина коридора balancedLow…balancedUpper, каким его считает Garmin.
    """
    root = garmin_data if profile == "main" else garmin_data / profile
    sources = {name: _load_json(root / name) for name in ("hrv.json", "daily.json", "sleep.json")}
    if not any(sources.values()):
        raise SourceUnavailable(
            f"Нет данных Garmin в {root}. Обновите выгрузку проектом garmin-dashboard (pull.py)."
        )
    start = end - timedelta(days=weeks * 7 - 1)
    days = sorted(
        key
        for key in set().union(*(s.keys() for s in sources.values()))
        if start.isoformat() <= key <= end.isoformat()
    )
    if not days:
        latest = max(set().union(*(s.keys() for s in sources.values())), default="нет")
        raise SourceUnavailable(
            f"В выгрузке Garmin нет дат в периоде {start}…{end}. "
            f"Последняя дата в данных: {latest}. Обновите выгрузку проектом garmin-dashboard."
        )
    rows = []
    for day in days:
        hrv = sources["hrv.json"].get(day) or {}
        baseline = hrv.get("baseline") or {}
        heart = (sources["daily.json"].get(day) or {}).get("heartRate") or {}
        sleep_seconds = (sources["sleep.json"].get(day) or {}).get("sleepTimeSeconds")
        rows.append(
            [
                day,
                hrv.get("lastNightAvg"),
                hrv.get("weeklyAvg"),
                _rounded((baseline.get("balancedLow") + baseline.get("balancedUpper")) / 2)
                if baseline.get("balancedLow") is not None and baseline.get("balancedUpper") is not None else None,
                baseline.get("balancedLow"),
                baseline.get("balancedUpper"),
                hrv.get("status"),
                heart.get("restingValue") or None,
                round(sleep_seconds / 3600, 2) if sleep_seconds else None,
            ]
        )
    out.mkdir(parents=True, exist_ok=True)
    _write_csv(
        out / "garmin_daily.csv",
        [
            "date", "hrv", "hrv_7d", "hrv_baseline", "hrv_low", "hrv_high", "hrv_status",
            "resting_hr", "sleep_hours",
        ],
        rows,
    )
    meta = {
        "source": "garmin",
        "profile": profile,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "days": len(rows),
        "last_date": days[-1],
        "exported_at": datetime.now().isoformat(timespec="seconds"),
    }
    (out / "garmin_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    missing = [name for name, data in sources.items() if not data]
    return [
        f"Garmin → {out} (профиль {profile})",
        f"Период: {start} … {end}",
        f"Дней с данными: {len(rows)}; последняя дата: {days[-1]}",
        f"Дней с HRV: {sum(r[1] is not None for r in rows)}, "
        f"с утренним пульсом: {sum(r[6] is not None for r in rows)}, "
        f"со сном: {sum(r[7] is not None for r in rows)}",
        f"Нет файлов: {', '.join(missing)}" if missing else "Прочитаны hrv.json, daily.json, sleep.json",
        "Файлы: garmin_daily.csv, garmin_meta.json",
    ]


# -- Cyclometry --------------------------------------------------------------


def cyclometry_server_command(override: str | None) -> list[str]:
    if override:
        return ["python3", override]
    bridge = Path.home() / "tools/cyclometry-mcp-bridge/bridge.py"
    if bridge.exists():
        return ["python3", str(bridge)]
    raise SourceUnavailable(
        "Не найден мост Cyclometry (~/tools/cyclometry-mcp-bridge/bridge.py). "
        "Укажите путь параметром --bridge."
    )


def _in_period(item: dict, start: date, end: date) -> bool:
    day = str(item.get("date", ""))[:10]
    return start.isoformat() <= day <= end.isoformat()


MAX_LOAD_DAYS = 365  # больше дней истории нагрузки Cyclometry не отдаёт


def load_history_days(end: date, weeks: int, today: date | None = None) -> int:
    """Сколько дней истории нагрузки запросить, чтобы окно заканчивалось в end.

    Cyclometry считает историю назад от сегодняшнего дня. Если конец периода в прошлом,
    окно нужно сдвинуть назад на столько же дней — иначе начало периода обрежется.
    """
    days = weeks * 7 + max(0, ((today or date.today()) - end).days)
    if days > MAX_LOAD_DAYS:
        raise SourceUnavailable(
            "Cyclometry отдаёт историю нагрузки не более чем за 365 дней: конец периода слишком давно в прошлом. "
            "Укажите более поздний --end."
        )
    return days


def export_cyclometry(out: Path, end: date, weeks: int, bridge: str | None) -> list[str]:
    """Стресс по компонентам, дневная нагрузка и история модели атлета из Cyclometry.

    Знак tsb здесь как в самой Cyclometry: tsb = усталость − форма, то есть
    положительное значение означает накопленную усталость (в TrainingPeaks наоборот).
    """
    start = end - timedelta(days=weeks * 7 - 1)
    history_days = load_history_days(end, weeks)
    try:
        with McpClient(cyclometry_server_command(bridge)) as mcp:
            workouts = _call(
                mcp, "list_workouts", {"from": start.isoformat(), "to": end.isoformat(), "limit": 1000},
                source="Cyclometry",
            )
            load = _call(mcp, "get_training_load", {"history_days": history_days}, source="Cyclometry")
            model = _call(mcp, "get_athlete_history", {"limit": 100}, source="Cyclometry")
    except McpError as exc:
        raise SourceUnavailable(f"Cyclometry недоступен: {exc}") from exc
    if not isinstance(workouts, list) or not isinstance(model, list):
        raise SourceUnavailable("Cyclometry вернул неожиданный формат данных: тренировки или модель.")
    if len(workouts) >= 1000:
        # Сервер отдаёт не больше 1000 строк: молча обрезанный список — не полная выгрузка.
        raise SourceUnavailable(
            "В периоде больше 1000 тренировок, Cyclometry отдал бы неполный список. Сократите период параметром --weeks."
        )
    if not isinstance(load, dict) or not isinstance(load.get("history"), list):
        raise SourceUnavailable("Cyclometry вернул неожиданный формат данных: нагрузка.")

    out.mkdir(parents=True, exist_ok=True)
    # Сервер отдаёт списки от новых к старым; в папке атлета хронология всегда по возрастанию.
    workouts = sorted(
        (w for w in workouts if _in_period(w, start, end)),
        key=lambda w: (str(w.get("date")), str(w.get("filename"))),
    )
    _write_csv(
        out / "cyclometry_workouts.csv",
        [
            "date", "filename", "sport", "title", "duration_min", "energy",
            "cps", "gps", "awcs", "swcs", "awc_min", "swc_min",
        ],
        [
            [
                w.get("date"), w.get("filename"), w.get("sportType") or "",
                w.get("stravaName") or w.get("name") or "",
                _rounded((w.get("duration") or 0) / 60), w.get("totalEnergy"),
                w.get("cps"), w.get("gps"), w.get("awcs"), w.get("swcs"),
                w.get("awcMinValue"), w.get("swcMinValue"),
            ]
            for w in workouts
        ],
    )
    history = sorted(
        (h for h in load["history"] if _in_period(h, start, end)), key=lambda h: str(h.get("date"))
    )
    _write_csv(
        out / "cyclometry_load.csv",
        ["date", "stress", "ctl", "atl", "tsb"],
        [[h.get("date"), h.get("stress"), h.get("ctl"), h.get("atl"), h.get("tsb")] for h in history],
    )
    _write_csv(
        out / "cyclometry_components.csv",
        ["date", "component", "ctl", "atl", "ratio"],
        [
            [load.get("date"), c.get("component"), c.get("ctl"), c.get("atl"), c.get("ratio")]
            for c in load.get("components") or []
        ],
    )
    model_rows = sorted(
        [
            {
                "date": str(m.get("changedAt", ""))[:10],
                "cp": m.get("cp"), "gp": m.get("gp"), "awc": m.get("awc"), "swc": m.get("swc"),
                "source": m.get("source"),
            }
            for m in model
        ],
        key=lambda m: str(m["date"]),
    )
    (out / "cyclometry_model.json").write_text(
        json.dumps(model_rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    meta = {
        "source": "cyclometry",
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "workouts": len(workouts),
        "days": len(history),
        "recommendation": load.get("recommendation"),
        "exported_at": datetime.now().isoformat(timespec="seconds"),
    }
    (out / "cyclometry_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    with_power = sum(1 for w in workouts if (w.get("cps") or 0) + (w.get("gps") or 0) > 0)
    return [
        f"Cyclometry → {out}",
        f"Период: {start} … {end}",
        f"Тренировок: {len(workouts)} (с мощностью и стрессом: {with_power})",
        f"Дней нагрузки: {len(history)}",
        "Компоненты сейчас: "
        + ", ".join(f"{c.get('component')} {c.get('ctl')}/{c.get('atl')}" for c in load.get("components") or []),
        f"Записей истории модели: {len(model_rows)}",
        "Файлы: cyclometry_workouts.csv, cyclometry_load.csv, cyclometry_components.csv, "
        "cyclometry_model.json, cyclometry_meta.json",
    ]


# -- командная строка --------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = Parser(description="Выгрузка данных атлета для «Сводки по атлету».")
    sources = parser.add_subparsers(dest="source", required=True, metavar="ИСТОЧНИК")

    tp = sources.add_parser("tp", help="TrainingPeaks: тренировки и CTL / ATL / TSB (через tp-mcp)")
    tp.add_argument(
        "--account", choices=("coach", "self"), default="coach", metavar="АККАУНТ", help="чей аккаунт TrainingPeaks",
    )
    tp.add_argument("--athlete", metavar="ID", help="id или имя атлета из ростера; без параметра — ваш профиль")
    tp.add_argument("--tp-mcp", metavar="ПУТЬ", help="путь к исполняемому файлу tp-mcp (для аккаунта coach)")
    common(tp)

    garmin = sources.add_parser("garmin", help="Garmin: HRV, утренний пульс и сон (из выгрузки garmin-dashboard)")
    garmin.add_argument(
        "--profile", default="main", metavar="ПРОФИЛЬ", help="профиль атлета в garmin-dashboard, по умолчанию main",
    )
    garmin.add_argument("--garmin-data", metavar="ПАПКА", help="папка data проекта garmin-dashboard")
    common(garmin)

    cyclometry = sources.add_parser(
        "cyclometry", help="Cyclometry: стресс по компонентам и нагрузка (через MCP-мост)",
    )
    cyclometry.add_argument("--bridge", metavar="ПУТЬ", help="путь к bridge.py MCP-моста Cyclometry")
    common(cyclometry)

    args = parser.parse_args(argv)
    try:
        end = date.fromisoformat(args.end) if args.end else date.today()
    except ValueError:
        print("Ошибка: неверная дата в --end, нужен формат ГГГГ-ММ-ДД.", file=sys.stderr)
        return 2
    try:
        if args.weeks < 1:
            raise SourceUnavailable("--weeks должен быть не меньше 1.")
        if args.source == "tp":
            lines = export_tp(args.athlete, Path(args.out), end, args.weeks, args.account, args.tp_mcp)
        elif args.source == "garmin":
            data = Path(args.garmin_data) if args.garmin_data else Path.home() / "garmin-dashboard" / "data"
            lines = export_garmin(args.profile, Path(args.out), end, args.weeks, data)
        else:
            lines = export_cyclometry(Path(args.out), end, args.weeks, args.bridge)
    except SourceUnavailable as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
