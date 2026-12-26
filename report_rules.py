"""Правила сводки: пороги, показатели трёх разделов и флаги.

Здесь только расчёт, без вывода. На входе — AthleteData, на выходе — словарь,
из которого report_render делает Markdown и HTML.

Все пороги собраны в THRESHOLDS, а источники правил перечислены в RULES: отчёт
показывает, по каким правилам сделан каждый вывод, и тренер может их поменять.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
from statistics import mean
from typing import Any

from athlete_data import AthleteData

THRESHOLDS = {
    "form_stable_ctl": 2.0,     # |ΔCTL| за период меньше — форма стоит на месте
    "sport_skew_pp": 10.0,      # отклонение доли вида спорта от целевой, процентные пункты
    "skipped_share": 0.20,      # доля пропущенных плановых тренировок
    "plan_overshoot": 1.10,     # выполнено на 10% больше запланированного TSS
    "load_spike": 1.30,         # неделя в 1,3 раза тяжелее средней за предыдущие четыре
    "fatigue_tsb": -10.0,       # TSB TrainingPeaks ниже −10 — высокая усталость
    "hrv_bad_days": 4,          # дней HRV вне нормы за последние 7
    "rhr_rise": 5.0,            # утренний пульс выше на 5 уд/мин к предыдущему периоду
    "sleep_min_hours": 7.0,     # средняя ночь короче — недосып
    "discharge_full": 0.15,     # в буфере осталось меньше 15% после тренировки
    "discharge_count": 2,       # полных разрядов за последние 7 дней
    "min_coverage": 0.5,        # данные покрывают меньше половины дней периода — выводов не делаем
    "min_week_days": 4,         # меньше 4 дней данных за последнюю неделю — неделю не оцениваем
}

RULES = [
    "Форма растёт, если CTL TrainingPeaks за период прибавил больше 2; стоит на месте, если изменился не более чем на 2; снижается, если упал больше чем на 2.",
    "Вид спорта считается перекошенным, если его доля времени отличается от целевой (athlete.json, поле target_split) на 10 процентных пунктов и больше.",
    "Пропущенные тренировки — запланированные, с длительностью или TSS, без выполнения. Записи без плана и с видом «Other» — заметки в календаре, они не считаются.",
    "Тренировка «выше плана», если сумма выполненного TSS превышает запланированный на 10% и больше.",
    "Скачок нагрузки — неделя, которая тяжелее средней за предыдущие четыре недели в 1,3 раза и больше (тренерское правило «острой к хронической нагрузке»).",
    "Высокая усталость — TSB TrainingPeaks на конец периода не выше −10. Статус TSB: выше +25 очень свежий, выше +10 свежий, выше 0 нейтральный, выше −10 усталый, выше −25 очень усталый, ниже — истощён.",
    "Баланс ЦП/АВЦ по методике Cyclometry (подкаст №18, F4S_WAXleUc): прибавка к 20-минутке = АВЦ / 1200 с; её доля от ЦП меньше 6% — сторона ЦП, 6–12% — баланс, больше 12% — сторона АВЦ.",
    "Полный разряд буфера — когда после тренировки в нём осталось меньше 15% (в рабочей тренировке рекомендуют оставлять 15–30% АВЦ; WDwR2fCYof4, _LsG985ehh0). На восстановление после полного разряда нужно 2–4 дня (594y55OMT00, WDwR2fCYof4).",
    "Шкала Cyclometry для усталости tsb = усталость − форма: выше 8 — отдых, выше 4 — легко, выше 0 — умеренно, иначе тяжело (предсказатель платформы). В TrainingPeaks знак TSB обратный.",
    "Восстановление по Garmin: HRV вне нормы 4 и больше дней из последних 7; утренний пульс выше на 5 уд/мин и больше к предыдущему периоду (по методике Cyclometry утренний пульс ±5–10 — повод разбираться; HRV коррелирует с восстановлением лишь на 50–60%, коридор индивидуален — 594y55OMT00, cr1XiUyPuMg, 57Do9Mxxgok); средняя ночь короче 7 часов.",
    "Риск перегрузки высокий, когда высокая усталость или скачок нагрузки совпадают с плохим восстановлением; средний, когда плохо что-то одно; низкий — когда всё в норме.",
    "Если данные источника покрывают меньше половины дней периода, выводы по этому источнику не делаются — в отчёте отмечается нехватка данных. Последняя неделя не оценивается, если в ней меньше 4 дней данных.",
]

SPORT_RU = {
    "Swim": "плавание", "Bike": "вело", "Run": "бег", "Strength": "сила", "Brick": "брик",
    "MtnBike": "МТБ", "Walk": "ходьба", "Crosstrain": "кросс-тренинг", "Race": "гонка",
    "XCSki": "лыжи", "Rowing": "гребля", "Custom": "другое", "Other": "прочее", "DayOff": "отдых",
}
NOTE_SPORTS = {"Other", "DayOff"}  # заметки в календаре и дни отдыха — не тренировки
COMPONENTS = (("cps", "CP"), ("gps", "GP"), ("awcs", "AWC"), ("swcs", "SWC"))
MODEL_PARAMS = (("cp", "CP"), ("gp", "GP"), ("awc", "AWC"), ("swc", "SWC"))
SOURCE_FILES = {
    "TrainingPeaks": (("tp_workouts", "trainingpeaks_workouts.csv"), ("tp_fitness", "trainingpeaks_fitness.csv")),
    "Garmin": (("garmin_daily", "garmin_daily.csv"),),
    "Cyclometry": (
        ("cyc_workouts", "cyclometry_workouts.csv"), ("cyc_load", "cyclometry_load.csv"),
        ("cyc_components", "cyclometry_components.csv"), ("cyc_model", "cyclometry_model.json"),
    ),
}

WARN, OK, INFO = "warn", "ok", "info"


@dataclass(frozen=True)
class Period:
    end: date
    weeks: int
    cur_start: date
    prev_start: date
    prev_end: date

    @property
    def cur_end(self) -> date:
        return self.end


def make_period(end: date, weeks: int) -> Period:
    return Period(
        end=end,
        weeks=weeks,
        cur_start=end - timedelta(days=weeks * 7 - 1),
        prev_start=end - timedelta(days=weeks * 14 - 1),
        prev_end=end - timedelta(days=weeks * 7),
    )


# -- форматирование чисел и слов ---------------------------------------------


def fmt(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "—"
    return f"{value:.{digits}f}".replace(".", ",").replace("-", "−")


def signed(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "—"
    sign = "+" if value > 0 else ("−" if value < 0 else "±")
    return sign + fmt(abs(value), digits)


def percent(value: float | None, digits: int = 0) -> str:
    return "—" if value is None else fmt(value, digits) + " %"


def plural(count: int, one: str, few: str, many: str) -> str:
    tail, hundred = count % 10, count % 100
    if tail == 1 and hundred != 11:
        return one
    if 2 <= tail <= 4 and not 12 <= hundred <= 14:
        return few
    return many


def sport_ru(sport: str) -> str:
    return SPORT_RU.get(sport, sport.lower() if sport else "—")


def tsb_status(tsb: float) -> str:
    if tsb > 25:
        return "очень свежий, риск потери формы"
    if tsb > 10:
        return "свежий"
    if tsb > 0:
        return "нейтральный"
    if tsb > -10:
        return "усталый, усваивает нагрузку"
    if tsb > -25:
        return "очень усталый, высокая усталость"
    return "истощён, риск перетренированности"


def cyc_status(fatigue: float) -> str:
    if fatigue > 8:
        return "отдых"
    if fatigue > 4:
        return "легко"
    if fatigue > 0:
        return "умеренно"
    return "тяжело"


def balance_pct(params: dict[str, Any] | None) -> float | None:
    """Доля прибавки АВЦ / 1200 с в ЦП, в процентах — баланс ЦП/АВЦ по методике Cyclometry."""
    if not params or not params["cp"]:
        return None
    return params["awc"] / 1200 / params["cp"] * 100


def balance_label(pct: float | None) -> str:
    if pct is None:
        return "нет данных"
    if pct < 6:
        return "сторона ЦП («дизель»)"
    if pct <= 12:
        return "баланс"
    return "сторона АВЦ"


def _mean(values: list[float | None]) -> float | None:
    clean = [value for value in values if value is not None]
    return mean(clean) if clean else None


def _latest(rows: list[dict[str, Any]], day: date) -> dict[str, Any] | None:
    """Последняя запись не позже указанного дня."""
    return next((row for row in reversed(rows) if row["date"] <= day), None)


def _in(row: dict[str, Any], start: date, end: date) -> bool:
    return start <= row["date"] <= end


def _powered(workout: dict[str, Any]) -> bool:
    """Тренировка с мощностью: только у таких Cyclometry считает стресс и разряд буферов."""
    return any((workout[key] or 0) > 0 for key, _ in COMPONENTS)


def _done(workout: dict[str, Any]) -> bool:
    return workout["type"] == "completed" and workout["sport"] not in NOTE_SPORTS


def _flag(level: str, text: str, hint: str | None = None) -> dict[str, str]:
    return {"level": level, "text": text, "hint": hint}


def _bullets(heading: str, lines: list[str]) -> dict[str, Any]:
    return {"heading": heading, "bullets": lines}


def _table(heading: str, columns: list[str], rows: list[list[str]]) -> dict[str, Any]:
    return {"heading": heading, "table": {"columns": columns, "rows": rows}}


def _gap(heading: str, what: str) -> dict[str, Any]:
    return {"heading": heading, "note": f"Нет данных: {what}."}


def _arrow(before: float | None, after: float | None) -> str:
    """Было → стало (разница). Если одного конца нет, показывается тот, что известен."""
    if before is None and after is None:
        return "—"
    change = signed(after - before) if before is not None and after is not None else "—"
    return f"{fmt(before)} → {fmt(after)} ({change})"


def _change(before: float, after: float) -> str:
    if not before:
        return "—"
    return signed((after - before) / before * 100, 0) + " %"


def _span_note(first: date, last: date, period: Period, source: str) -> str | None:
    """Предупреждение, если данные источника не покрывают оба периода."""
    if first > period.prev_start:
        return f"Данные {source} начинаются {first:%d.%m.%Y} — прошлый период неполный."
    if last < period.cur_end:
        return f"Данные {source} заканчиваются {last:%d.%m.%Y}: до конца периода не хватает {(period.cur_end - last).days} дн."
    return None


def _coverage(rows: list[dict[str, Any]], period: Period, source: str) -> str | None:
    return _span_note(rows[0]["date"], rows[-1]["date"], period, source)


def _sparse(rows: list[dict[str, Any]] | None, period: Period) -> tuple[int, int] | None:
    """(дней с данными, дней в периоде), если данные покрывают меньше половины периода; иначе None."""
    if not rows:
        return None
    total = period.weeks * 7
    covered = sum(1 for row in rows if period.cur_start <= row["date"] <= period.cur_end)
    return (covered, total) if covered < total * THRESHOLDS["min_coverage"] else None


# -- TrainingPeaks -----------------------------------------------------------


def _volume(workouts: list[dict[str, Any]], start: date, end: date) -> dict[str, Any]:
    by_sport: dict[str, dict[str, float]] = {}
    for workout in (w for w in workouts if _in(w, start, end) and _done(w)):
        sport = by_sport.setdefault(workout["sport"], {"count": 0, "hours": 0.0, "tss": 0.0, "km": 0.0})
        sport["count"] += 1
        sport["hours"] += (workout["actual_min"] or 0) / 60
        sport["tss"] += workout["actual_tss"] or 0
        sport["km"] += workout["actual_km"] or 0
    hours = sum(sport["hours"] for sport in by_sport.values())
    for sport in by_sport.values():
        sport["share"] = sport["hours"] / hours if hours else 0.0
    return {
        "count": sum(sport["count"] for sport in by_sport.values()), "hours": hours,
        "tss": sum(sport["tss"] for sport in by_sport.values()), "by_sport": by_sport,
    }


def _plan(workouts: list[dict[str, Any]], period: Period) -> dict[str, Any]:
    """План текущего периода: что пропущено и насколько факт ушёл от плана."""
    skipped = [
        w for w in workouts
        if _in(w, period.cur_start, period.cur_end) and w["type"] == "planned"
        and w["sport"] not in NOTE_SPORTS and (w["planned_min"] or w["planned_tss"])
    ]
    with_plan = [
        w for w in workouts
        if _in(w, period.cur_start, period.cur_end) and _done(w) and w["planned_tss"]
    ]
    planned_tss = sum(w["planned_tss"] for w in with_plan)
    total = len(skipped) + len(with_plan)
    return {
        "skipped": skipped,
        "skipped_by_sport": Counter(w["sport"] for w in skipped),
        "total": total,
        "skipped_share": len(skipped) / total if total else None,
        "overshoot": sum(w["actual_tss"] or 0 for w in with_plan) / planned_tss if planned_tss else None,
    }


def _weeks(workouts: list[dict[str, Any]], period: Period) -> list[dict[str, Any]]:
    """Нагрузка по неделям от начала прошлого периода и отношение каждой к средней за предыдущие четыре.

    Недели вне данных не считаются «нулевой нагрузкой»: они не входят в базу для сравнения.
    """
    weeks = []
    start = period.prev_start
    first, last = workouts[0]["date"], workouts[-1]["date"]
    while start <= period.cur_end:
        end = min(start + timedelta(days=6), period.cur_end)
        done = [w for w in workouts if _in(w, start, end) and _done(w)]
        weeks.append({
            "start": start, "current": start >= period.cur_start, "known": first <= start and end <= last,
            "tss": sum(w["actual_tss"] or 0 for w in done),
            "hours": sum((w["actual_min"] or 0) for w in done) / 60,
        })
        start += timedelta(days=7)
    for index, week in enumerate(weeks):
        baseline = _mean([w["tss"] for w in weeks[max(0, index - 4):index] if w["known"]])
        week["ratio"] = week["tss"] / baseline if week["known"] and baseline else None
    return weeks


def _longest(workouts: list[dict[str, Any]], period: Period) -> dict[str, dict[str, Any]]:
    result = {}
    for sport in ("Bike", "Run"):
        rows = [
            w for w in workouts
            if _in(w, period.cur_start, period.cur_end) and _done(w) and w["sport"] == sport and w["actual_km"]
        ]
        if rows:
            result[sport] = max(rows, key=lambda w: w["actual_km"] or 0)
    return result


def _form_tp(data: AthleteData, period: Period, cur: dict[str, Any], prev: dict[str, Any]) -> dict[str, Any]:
    if data.tp_workouts is None and data.tp_fitness is None:
        return {"parts": [_gap("Нагрузка и форма", "нет выгрузки TrainingPeaks (trainingpeaks_*.csv)")],
                "flags": [], "facts": {}}
    parts: list[dict[str, Any]] = []
    rows: list[list[str]] = []
    facts: dict[str, Any] = {"ctl_delta": None, "tsb_end": None, "missing": None}
    if data.tp_workouts:
        rows.append(["Часы в неделю", fmt(prev["hours"] / period.weeks), fmt(cur["hours"] / period.weeks)])
        rows.append(["TSS в неделю", fmt(prev["tss"] / period.weeks), fmt(cur["tss"] / period.weeks)])
    if data.tp_fitness:
        start_ref = _latest(data.tp_fitness, period.cur_start)
        end_ref = _latest(data.tp_fitness, period.cur_end)
        prev_ref = _latest(data.tp_fitness, period.prev_start)
        ctl_start = start_ref["ctl"] if start_ref else None
        ctl_end = end_ref["ctl"] if end_ref else None
        facts["ctl_delta"] = ctl_end - ctl_start if ctl_start is not None and ctl_end is not None else None
        facts["tsb_end"] = end_ref["tsb"] if end_ref else None
        facts["sparse"] = _sparse(data.tp_fitness, period)
        facts["missing"] = (
            "на начало и конец периода" if ctl_start is None and ctl_end is None else
            "на начало периода" if ctl_start is None else
            "на конец периода" if ctl_end is None else None
        )
        rows.insert(0, [
            "CTL: начало → конец периода",
            _arrow(prev_ref["ctl"] if prev_ref else None, ctl_start),
            _arrow(ctl_start, ctl_end),
        ])
    if rows:
        parts.append(_table("Нагрузка и форма (TrainingPeaks)", ["Показатель", "Прошлый период", "Текущий"], rows))
    if data.tp_workouts is None:
        parts.append(_gap("Объём по неделям", "нет файла trainingpeaks_workouts.csv"))
    if data.tp_fitness is None:
        parts.append(_gap("Форма (CTL / TSB)", "нет файла trainingpeaks_fitness.csv"))
    tables = [table for table in (data.tp_workouts, data.tp_fitness) if table]
    if tables:
        note = _span_note(
            min(table[0]["date"] for table in tables), max(table[-1]["date"] for table in tables),
            period, "TrainingPeaks",
        )
        if note:
            parts.append({"heading": "Полнота данных", "note": note})

    delta = facts["ctl_delta"]
    flags: list[dict[str, str]] = []
    if facts.get("sparse"):
        covered, total = facts["sparse"]
        flags.append(_flag(
            INFO, f"Форма по CTL не оценена: данные TrainingPeaks есть только за {covered} из {total} "
            + plural(total, "день", "дня", "дней") + " периода",
        ))
    elif delta is None:
        flags.append(_flag(INFO, f"Рост формы по CTL не оценён: нет данных о форме {facts['missing']}"))
    elif delta > THRESHOLDS["form_stable_ctl"]:
        flags.append(_flag(OK, f"Форма растёт: CTL за период {signed(delta)}"))
    elif abs(delta) <= THRESHOLDS["form_stable_ctl"]:
        flags.append(_flag(WARN, f"Форма стоит на месте: CTL за период {signed(delta)}",
                           "добавить одну развивающую сессию в неделю"))
    else:
        flags.append(_flag(WARN, f"Форма снижается: CTL за период {signed(delta)}",
                           "проверить, не потеряны ли объёмные тренировки"))
    return {"parts": parts, "flags": flags, "facts": facts}


def _balance_tp(data: AthleteData, period: Period, cur: dict[str, Any], prev: dict[str, Any],
                plan: dict[str, Any], sparse: tuple[int, int] | None = None) -> dict[str, Any]:
    if data.tp_workouts is None:
        return {"parts": [_gap("Виды спорта и план", "нет выгрузки TrainingPeaks")], "flags": [], "headline": None}
    target = data.athlete.get("target_split") or {}
    rows, skew = [], []
    for sport in sorted(cur["by_sport"], key=lambda s: -cur["by_sport"][s]["hours"]):
        now = cur["by_sport"][sport]
        before = prev["by_sport"].get(sport)
        goal = target.get(sport)
        deviation = (now["share"] - goal) * 100 if goal is not None else None
        rows.append([
            sport_ru(sport).capitalize(), fmt(now["hours"]), percent(now["share"] * 100),
            fmt(before["hours"]) if before and before["hours"] else "—",
            percent(goal * 100) if goal is not None else "—",
            signed(deviation, 0) if deviation is not None else "—",
        ])
        if deviation is not None and abs(deviation) >= THRESHOLDS["sport_skew_pp"]:
            skew.append((sport, deviation, now["share"], goal))
    parts: list[dict[str, Any]] = []
    flags: list[dict[str, str]] = []
    if rows:
        parts.append(_table(
            "Виды спорта: часы и доля времени",
            ["Вид", "Часы", "Доля", "Часы в прошлый период", "Цель", "Отклонение, п. п."],
            rows,
        ))
    lines = [
        f"Запланировано сессий: {plan['total']}, пропущено: {len(plan['skipped'])}",
        "Выполнено против плана по TSS: " + (
            signed((plan["overshoot"] - 1) * 100, 0) + " %" if plan["overshoot"] is not None else "план не задан"
        ),
    ]
    for sport, longest in _longest(data.tp_workouts, period).items():
        lines.append(
            f"Самая длинная тренировка, {sport_ru(sport)}: {fmt(longest['actual_km'], 0)} км, {longest['date']:%d.%m}"
        )
    parts.append(_bullets("План и ключевые тренировки", lines))

    if sparse:
        covered, total = sparse
        flags.append(_flag(
            INFO, f"Баланс по видам не оценён: данные TrainingPeaks есть только за {covered} из {total} "
            + plural(total, "день", "дня", "дней") + " периода",
        ))
        return {"parts": parts, "flags": flags, "headline": None}
    if not target:
        flags.append(_flag(INFO, "Целевые доли видов спорта не заданы в athlete.json — баланс по видам не оценён"))
    elif skew:
        for sport, deviation, share, goal in skew:
            if deviation > 0:
                flags.append(_flag(
                    WARN, f"Перекос: {sport_ru(sport)} — {percent(share * 100)} времени при цели {percent(goal * 100)}",
                    "заменить одну сессию этого вида отстающим видом",
                ))
            else:
                flags.append(_flag(
                    WARN, f"Недобирает {sport_ru(sport)}: {percent(share * 100)} времени при цели {percent(goal * 100)}",
                    "вернуть в план одну-две сессии этого вида",
                ))
    else:
        flags.append(_flag(OK, "Виды спорта в целевых долях"))
    if plan["skipped_share"] is not None and plan["skipped_share"] >= THRESHOLDS["skipped_share"]:
        by_sport = ", ".join(f"{sport_ru(s)} — {n}" for s, n in plan["skipped_by_sport"].most_common())
        flags.append(_flag(WARN, f"Пропущено {len(plan['skipped'])} из {plan['total']} плановых тренировок ({by_sport})"))
    headline = None
    if skew:
        over = [sport_ru(s) for s, deviation, *_ in skew if deviation > 0]
        under = [sport_ru(s) for s, deviation, *_ in skew if deviation < 0]
        bits = []
        if over:
            bits.append("перекос: " + ", ".join(over))
        if under:
            bits.append("мало: " + ", ".join(under))
        headline = ", ".join(bits)
    elif target:
        headline = "виды в целевых долях"
    return {"parts": parts, "flags": flags, "headline": headline}


# -- Cyclometry --------------------------------------------------------------


def _cyc_stress(workouts: list[dict[str, Any]], start: date, end: date) -> dict[str, Any]:
    rows = [w for w in workouts if _in(w, start, end) and _powered(w)]
    sums = {name: sum(w[key] or 0 for w in rows) for key, name in COMPONENTS}
    total = sum(sums.values())
    return {
        "count": len(rows), "sums": sums, "total": total,
        "shares": {name: (value / total * 100 if total else 0.0) for name, value in sums.items()},
    }


def _discharges(workouts: list[dict[str, Any]], model: list[dict[str, Any]] | None, period: Period) -> dict[str, Any]:
    """Разряды буферов за текущий период: какая доля АВЦ и СВЦ осталась после тренировки."""
    items = []
    for workout in workouts:
        if not _in(workout, period.cur_start, period.cur_end) or not _powered(workout):
            continue
        params = _latest(model, workout["date"]) if model else None
        if not params:
            continue
        left = {
            name: (workout[f"{key}_min"] or 0) / params[key] if params[key] else None
            for key, name in (("awc", "AWC"), ("swc", "SWC"))
        }
        known = [value for value in left.values() if value is not None]
        items.append({
            "date": workout["date"], "sport": workout["sport"], "left": left,
            "min_left": min(known) if known else None,
        })
    def is_full(item: dict[str, Any]) -> bool:
        return item["min_left"] is not None and item["min_left"] <= THRESHOLDS["discharge_full"]

    last7 = [i for i in items if period.cur_end - timedelta(days=6) <= i["date"] <= period.cur_end]
    return {
        "items": items,
        "full_total": sum(map(is_full, items)),
        "full_last7": [i for i in last7 if is_full(i)],
        "below_zero": [i for i in items if i["min_left"] is not None and i["min_left"] < 0],
        "deepest": min(items, key=lambda i: i["min_left"]) if items else None,
    }


def _form_cyc(data: AthleteData, period: Period) -> dict[str, Any]:
    if not data.has("cyclometry"):
        return {"parts": [_gap("Модель и нагрузка Cyclometry", "нет выгрузки Cyclometry (cyclometry_*)")], "flags": []}
    parts: list[dict[str, Any]] = []
    flags: list[dict[str, str]] = []
    if data.cyc_model:
        start_model, end_model = _latest(data.cyc_model, period.cur_start), _latest(data.cyc_model, period.cur_end)
        if end_model:
            rows = [
                [name, fmt(start_model[key], 0) if start_model else "—", fmt(end_model[key], 0),
                 signed(end_model[key] - start_model[key], 0) if start_model else "—"]
                for key, name in MODEL_PARAMS
            ]
            parts.append(_table(
                "Модель атлета (Cyclometry)",
                ["Параметр", "На начало периода", "На конец периода", "Изменение"], rows,
            ))
        for index, entry in enumerate(data.cyc_model):
            if index and period.cur_start < entry["date"] <= period.cur_end:
                before = data.cyc_model[index - 1]
                changes = ", ".join(
                    f"{name} {fmt(before[key], 0)} → {fmt(entry[key], 0)}"
                    for key, name in MODEL_PARAMS if entry[key] != before[key]
                )
                if changes:
                    flags.append(_flag(OK, f"Модель Cyclometry пересмотрена {entry['date']:%d.%m}: {changes}"))
    if data.cyc_load:
        start_ref, end_ref = _latest(data.cyc_load, period.cur_start), _latest(data.cyc_load, period.cur_end)
        # Записи на границах может не быть, если период начинается раньше данных.
        lines = [f"Форма по Cyclometry (ctl): {_arrow(start_ref['ctl'] if start_ref else None, end_ref['ctl'] if end_ref else None)}"]
        if data.cyc_workouts:
            previous = _cyc_stress(data.cyc_workouts, period.prev_start, period.prev_end)["total"]
            current = _cyc_stress(data.cyc_workouts, period.cur_start, period.cur_end)["total"]
            lines.append(f"Суммарный стресс: {fmt(previous, 0)} за прошлый период, {fmt(current, 0)} за текущий")
        note = _coverage(data.cyc_load, period, "Cyclometry")
        if note:
            lines.append(note)
        parts.append(_bullets("Нагрузка по Cyclometry", lines))
    if not parts:
        parts.append(_gap("Модель и нагрузка Cyclometry", "в выгрузке Cyclometry нет данных о модели и нагрузке"))
    return {"parts": parts, "flags": flags}


def _balance_cyc(data: AthleteData, period: Period) -> dict[str, Any]:
    if data.cyc_workouts is None and data.cyc_model is None and data.cyc_components is None:
        return {"parts": [_gap("Стресс по компонентам", "нет выгрузки Cyclometry")], "flags": []}
    parts: list[dict[str, Any]] = []
    flags: list[dict[str, str]] = []
    if data.cyc_workouts:
        cur = _cyc_stress(data.cyc_workouts, period.cur_start, period.cur_end)
        prev = _cyc_stress(data.cyc_workouts, period.prev_start, period.prev_end)
        rows = [
            [name, fmt(prev["sums"][name], 0), fmt(cur["sums"][name], 0), percent(cur["shares"][name]),
             _change(prev["sums"][name], cur["sums"][name])]
            for _, name in COMPONENTS
        ]
        parts.append(_table(
            "Стресс по компонентам, тренировки с мощностью",
            ["Компонент", "Прошлый период", "Текущий", "Доля", "Изменение"],
            rows,
        ))
    if data.cyc_model:
        pct = balance_pct(_latest(data.cyc_model, period.cur_end))
        parts.append(_bullets("Баланс ЦП/АВЦ", [f"{percent(pct, 1)} — {balance_label(pct)} (норма 6–12 %)"]))
        if pct is None:
            flags.append(_flag(INFO, "Баланс ЦП/АВЦ не оценён: в модели нет ЦП"))
        elif 6 <= pct <= 12:
            flags.append(_flag(OK, f"Баланс ЦП/АВЦ {percent(pct, 1)} — в коридоре 6–12 %"))
        else:
            flags.append(_flag(INFO, f"Баланс ЦП/АВЦ {percent(pct, 1)} — {balance_label(pct)}"))
    if data.cyc_components:
        rows = [
            [c["component"], fmt(c["ctl"]), fmt(c["atl"]), signed(c["atl"] - c["ctl"]), fmt(c["ratio"], 2)]
            for c in data.cyc_components
        ]
        parts.append(_table(
            f"Форма и усталость по компонентам на {data.cyc_components[0]['date']:%d.%m}",
            ["Компонент", "Форма", "Усталость", "Усталость − форма", "Усталость / форма"],
            rows,
        ))
        fresh = sorted(data.cyc_components, key=lambda c: c["ratio"])
        parts.append(_bullets("Где атлет свеж, а где утомлён", [
            f"Самый свежий компонент — {fresh[0]['component']} ({fmt(fresh[0]['ratio'], 2)}), "
            f"самый загруженный — {fresh[-1]['component']} ({fmt(fresh[-1]['ratio'], 2)})"
        ]))
    return {"parts": parts, "flags": flags}


def _overload_cyc(data: AthleteData, period: Period) -> dict[str, Any]:
    if not data.has("cyclometry"):
        return {"parts": [_gap("Усталость и разряды буферов (Cyclometry)", "нет выгрузки Cyclometry")],
                "flags": [], "facts": {}}
    parts: list[dict[str, Any]] = []
    flags: list[dict[str, str]] = []
    facts: dict[str, Any] = {"discharge_bad": None}
    sparse = _sparse(data.cyc_load, period)
    if data.cyc_load:
        end_ref = _latest(data.cyc_load, period.cur_end)
        if end_ref and end_ref["atl"] is not None and end_ref["ctl"] is not None:
            fatigue = end_ref["atl"] - end_ref["ctl"]
            parts.append(_bullets("Усталость по Cyclometry", [
                f"Усталость минус форма на конец периода: {signed(fatigue)} — по шкале Cyclometry «{cyc_status(fatigue)}».",
                "Это та же величина, что TSB в TrainingPeaks, только с обратным знаком.",
            ]))
    if data.cyc_workouts and data.cyc_model:
        discharges = _discharges(data.cyc_workouts, data.cyc_model, period)
        dates = ", ".join(f"{i['date']:%d.%m}" for i in discharges["full_last7"])
        lines = [
            f"Тренировок с мощностью в периоде: {len(discharges['items'])}; "
            f"полных разрядов буферов: {discharges['full_total']}",
            f"Полных разрядов за последние 7 дней: {len(discharges['full_last7'])}"
            + (f" ({dates})" if dates else ""),
            f"Разрядов «в минус» (параметры модели занижены): {len(discharges['below_zero'])}",
        ]
        deepest = discharges["deepest"]
        if deepest:
            buffer = min(deepest["left"], key=lambda name: deepest["left"][name] or 0)
            lines.append(
                f"Самый глубокий разряд: {deepest['date']:%d.%m}, в буфере {buffer} осталось "
                f"{percent(deepest['min_left'] * 100, 0)}"
            )
        if sparse:
            covered, total = sparse
            lines.append(f"Данных мало: {covered} из {total} дней периода — разряды не оценены")
        parts.append(_bullets("Разряды буферов", lines))
        count = len(discharges["full_last7"])
        if not sparse:
            facts["discharge_bad"] = count >= THRESHOLDS["discharge_count"]
        if not sparse and count:
            flags.append(_flag(
                WARN if facts["discharge_bad"] else OK,
                f"Полных разрядов буферов за последние 7 дней: {count}",
                "после полного разряда буфер восстанавливается 2–4 дня — не ставить два таких усилия подряд"
                if facts["discharge_bad"] else None,
            ))
    elif data.cyc_workouts:
        parts.append(_gap("Разряды буферов", "нет файла cyclometry_model.json — не с чем сравнить остаток буфера"))
    if not parts:
        parts.append(_gap("Усталость и разряды буферов (Cyclometry)", "в выгрузке Cyclometry нет данных о нагрузке"))
    return {"parts": parts, "flags": flags, "facts": facts}


# -- Garmin ------------------------------------------------------------------


def _garmin(data: AthleteData, period: Period) -> dict[str, Any]:
    rows = data.garmin_daily or []
    cur = [r for r in rows if _in(r, period.cur_start, period.cur_end)]
    prev = [r for r in rows if _in(r, period.prev_start, period.prev_end)]
    last7 = [r for r in rows if period.cur_end - timedelta(days=6) <= r["date"] <= period.cur_end]

    def off(row: dict[str, Any]) -> bool:
        return bool(row["hrv_status"]) and row["hrv_status"] != "BALANCED"

    streak = 0
    for row in reversed(rows):
        if row["date"] > period.cur_end:
            continue
        if off(row):
            streak += 1
        else:
            break
    baseline7 = _mean([r["hrv_baseline"] for r in last7])
    hrv7 = _mean([r["hrv"] for r in last7])
    return {
        "cur": cur, "prev": prev, "last7": last7,
        "hrv_cur": _mean([r["hrv"] for r in cur]), "hrv_prev": _mean([r["hrv"] for r in prev]),
        "baseline_cur": _mean([r["hrv_baseline"] for r in cur]),
        "baseline_prev": _mean([r["hrv_baseline"] for r in prev]),
        "bad_cur": sum(map(off, cur)), "last7_bad": sum(map(off, last7)), "streak": streak,
        "hrv_dev": (hrv7 - baseline7) / baseline7 * 100 if hrv7 is not None and baseline7 else None,
        "rhr_cur": _mean([r["resting_hr"] for r in cur]), "rhr_prev": _mean([r["resting_hr"] for r in prev]),
        "sleep_cur": _mean([r["sleep_hours"] for r in cur]), "sleep_prev": _mean([r["sleep_hours"] for r in prev]),
        "short_nights": sum(1 for r in cur if r["sleep_hours"] is not None and r["sleep_hours"] < 6),
        "missing_days": period.weeks * 7 - len(cur),
    }


def _recovery_garmin(data: AthleteData, period: Period) -> dict[str, Any]:
    if data.garmin_daily is None:
        return {"parts": [_gap("Восстановление (Garmin)", "нет файла garmin_daily.csv")], "flags": [], "facts": {}}
    g = _garmin(data, period)
    sparse = _sparse(data.garmin_daily, period)
    week_known = len(g["last7"]) >= THRESHOLDS["min_week_days"]  # неделю есть по чему судить
    rhr_change = g["rhr_cur"] - g["rhr_prev"] if g["rhr_cur"] is not None and g["rhr_prev"] is not None else None
    parts = [_table(
        "Восстановление (Garmin)",
        ["Показатель", "Прошлый период", "Текущий"],
        [
            ["HRV за ночь, среднее", fmt(g["hrv_prev"]), fmt(g["hrv_cur"])],
            ["HRV: норма атлета", fmt(g["baseline_prev"]), fmt(g["baseline_cur"])],
            ["Дней с HRV вне нормы", "—", f"{g['bad_cur']} из {len(g['cur'])}"],
            ["Утренний пульс, уд/мин", fmt(g["rhr_prev"]),
             fmt(g["rhr_cur"]) + (f" ({signed(rhr_change, 0)})" if rhr_change is not None else "")],
            ["Сон, часов в ночь", fmt(g["sleep_prev"]), fmt(g["sleep_cur"])],
        ],
    )]
    lines = []
    if week_known:
        dev = f", среднее за неделю {signed(g['hrv_dev'], 0)} % к норме" if g["hrv_dev"] is not None else ""
        lines.append(f"Последние 7 дней: HRV вне нормы {g['last7_bad']} из {len(g['last7'])}{dev}")
    if g["streak"]:
        lines.append(
            f"Подряд с HRV вне нормы на конец периода: {g['streak']} "
            + plural(g["streak"], "день", "дня", "дней")
        )
    if g["short_nights"] and not sparse:
        lines.append(f"Ночей короче 6 часов: {g['short_nights']}")
    note = _coverage(data.garmin_daily, period, "Garmin")
    if sparse:
        covered, total = sparse
        lines.append(f"Данных мало: {covered} из {total} дней периода — восстановление не оценено")
    else:
        if g["missing_days"] > 0:
            lines.append(f"Дней без данных: {g['missing_days']}")
        if note:
            lines.append(note)
    parts.append(_bullets("Последняя неделя", lines))
    if sparse:
        return {"parts": parts, "flags": [], "facts": {}}

    flags: list[dict[str, str]] = []
    facts: dict[str, Any] = {}
    if week_known:
        bad = g["last7_bad"] >= THRESHOLDS["hrv_bad_days"]
        dev = f", среднее {signed(g['hrv_dev'], 0)} % к норме" if g["hrv_dev"] is not None else ""
        flags.append(_flag(
            WARN if bad else OK,
            f"HRV вне нормы {g['last7_bad']} из {len(g['last7'])} последних дней{dev}",
            "снизить интенсивность, пока HRV не вернётся в норму" if bad else None,
        ))
        facts["hrv_bad"] = bad
    if rhr_change is not None:
        bad = rhr_change >= THRESHOLDS["rhr_rise"]
        flags.append(_flag(
            WARN if bad else OK,
            f"Утренний пульс {signed(rhr_change, 0)} уд/мин к предыдущему периоду",
            "проверить сон, болезнь и стресс вне тренировок" if bad else None,
        ))
        facts["rhr_bad"] = bad
    if g["sleep_cur"] is not None:
        bad = g["sleep_cur"] < THRESHOLDS["sleep_min_hours"]
        flags.append(_flag(
            WARN if bad else OK,
            f"Сон в среднем {fmt(g['sleep_cur'])} ч в ночь"
            + (f", коротких ночей: {g['short_nights']}" if g["short_nights"] else ""),
            "вынести сон в приоритет: без него нагрузка не усваивается" if bad else None,
        ))
        facts["sleep_bad"] = bad
    return {"parts": parts, "flags": flags, "facts": facts}


# -- перегрузка --------------------------------------------------------------


def _overload_tp(data: AthleteData, period: Period, tsb_end: float | None, plan: dict[str, Any] | None,
                 sparse: tuple[int, int] | None = None) -> dict[str, Any]:
    if data.tp_workouts is None and data.tp_fitness is None:
        return {"parts": [_gap("Усталость и нагрузка (TrainingPeaks)", "нет выгрузки TrainingPeaks")],
                "flags": [], "facts": {}}
    parts: list[dict[str, Any]] = []
    flags: list[dict[str, str]] = []
    facts: dict[str, Any] = {}
    if data.tp_workouts:
        weeks = _weeks(data.tp_workouts, period)
        parts.append(_table(
            "Нагрузка по неделям (TrainingPeaks)",
            ["Неделя с", "TSS", "Часы", "К средней за 4 недели"],
            [
                [f"{w['start']:%d.%m}" + (" · текущий период" if w["current"] else ""),
                 fmt(w["tss"], 0), fmt(w["hours"]), fmt(w["ratio"], 2)]
                for w in weeks
            ],
        ))
        spikes = [] if sparse else [
            w for w in weeks if w["current"] and w["ratio"] and w["ratio"] >= THRESHOLDS["load_spike"]
        ]
        worst = max(spikes, key=lambda w: w["ratio"]) if spikes else None
        facts["spike"] = worst
        if worst:
            flags.append(_flag(
                WARN,
                f"Скачок нагрузки: неделя с {worst['start']:%d.%m} — {fmt(worst['tss'], 0)} TSS, "
                f"в {fmt(worst['ratio'], 1)} раза выше средней за предыдущие 4 недели",
                "на следующую неделю не прибавлять — закрепить",
            ))
    if tsb_end is not None:
        facts["fatigue_high"] = tsb_end <= THRESHOLDS["fatigue_tsb"]
        flags.append(_flag(
            WARN if facts["fatigue_high"] else OK,
            f"Форма (TSB) на конец периода {signed(tsb_end)} — {tsb_status(tsb_end)}",
            "снизить интенсивность, дать 2–3 лёгких дня" if facts["fatigue_high"] else None,
        ))
        parts.append(_bullets("Усталость по TrainingPeaks", [
            f"TSB на конец периода: {signed(tsb_end)} — {tsb_status(tsb_end)}.",
            "Отрицательный TSB — накопленная усталость.",
        ]))
    if plan and plan["overshoot"] is not None and not sparse:
        over = (plan["overshoot"] - 1) * 100
        if plan["overshoot"] >= THRESHOLDS["plan_overshoot"]:
            flags.append(_flag(
                WARN, f"Выполнено на {signed(over, 0)} % больше запланированного по TSS",
                "проверить, не выполняются ли лёгкие сессии тяжелее плана",
            ))
        else:
            flags.append(_flag(OK, f"Тренировки в рамках плана по TSS ({signed(over, 0)} %)"))
    return {"parts": parts, "flags": flags, "facts": facts}


# -- источники и сборка отчёта -----------------------------------------------


def _sources(data: AthleteData, period: Period) -> list[dict[str, str]]:
    result = []
    for name, files in SOURCE_FILES.items():
        present = [(attribute, filename) for attribute, filename in files if getattr(data, attribute) is not None]
        if not present:
            result.append({
                "name": name, "state": "missing",
                "note": "нет файлов: " + ", ".join(filename for _, filename in files),
            })
            continue
        missing = [filename for attribute, filename in files if getattr(data, attribute) is None]
        notes = ["нет файла: " + ", ".join(missing)] if missing else []
        rows = [getattr(data, attribute) for attribute, _ in present]
        first, last = rows[0][0]["date"], max(r[-1]["date"] for r in rows)
        if first > period.cur_start:
            notes.append(f"данные начинаются {first:%d.%m.%Y}")
        if last < period.cur_end:
            notes.append(f"данные заканчиваются {last:%d.%m.%Y}")
        result.append({"name": name, "state": "partial" if notes else "ok", "note": "; ".join(notes)})
    return result


def build_report(data: AthleteData, end: date, weeks: int) -> dict[str, Any]:
    """Собрать отчёт: источники, флаги, три раздела и главный вывод."""
    period = make_period(end, weeks)
    cur = _volume(data.tp_workouts, period.cur_start, period.cur_end) if data.tp_workouts else None
    prev = _volume(data.tp_workouts, period.prev_start, period.prev_end) if data.tp_workouts else None
    plan = _plan(data.tp_workouts, period) if data.tp_workouts else None

    form_tp = _form_tp(data, period, cur, prev)
    form_cyc = _form_cyc(data, period)
    tp_sparse = form_tp["facts"].get("sparse")  # данных TrainingPeaks мало — выводы по ним не делаем
    tsb_end = None if tp_sparse else form_tp["facts"].get("tsb_end")
    balance_tp = _balance_tp(data, period, cur, prev, plan, tp_sparse)
    balance_cyc = _balance_cyc(data, period)
    overload_tp = _overload_tp(data, period, tsb_end, plan, tp_sparse)
    overload_cyc = _overload_cyc(data, period)
    recovery = _recovery_garmin(data, period)

    blocks = (form_tp, form_cyc, balance_tp, balance_cyc, overload_tp, overload_cyc, recovery)
    flags = [flag for block in blocks for flag in block["flags"]]
    flags.sort(key=lambda flag: {WARN: 0, OK: 1, INFO: 2}[flag["level"]])  # сортировка устойчива

    tp_facts, cyc_facts, garmin_facts = overload_tp["facts"], overload_cyc["facts"], recovery["facts"]
    load_facts = [tp_facts.get("fatigue_high"), True if tp_facts.get("spike") else None]
    load_known = any(value is not None for value in load_facts)
    load_high = any(bool(value) for value in load_facts)
    recovery_facts = [
        garmin_facts.get("hrv_bad"), garmin_facts.get("rhr_bad"), garmin_facts.get("sleep_bad"),
        cyc_facts.get("discharge_bad"),
    ]
    recovery_known = any(value is not None for value in recovery_facts)
    recovery_bad = any(bool(value) for value in recovery_facts)

    # Риск называем «низким» только когда обе стороны оценены; если одна сторона
    # неизвестна, плохое по другой даёт минимум «средний», а без плохого — «не оценён».
    risk: str | None = None
    hint: str | None = None
    if not load_known and not recovery_known:
        risk_text = "нет данных"
        cross = ["Нагрузку и восстановление сравнить не с чем: нет данных TrainingPeaks и Garmin."]
    else:
        if load_high and recovery_bad:
            risk = "высокий"
            hint = "Снизить интенсивность на ближайшую неделю, дать 2–3 лёгких дня и повторить сводку через 7 дней."
        elif load_high or recovery_bad:
            risk = "средний"
            hint = (
                "Нагрузка высокая, но восстановление держится: план можно продолжать, следя за HRV и сном."
                if load_high and recovery_known else
                "Восстановление ухудшено без высокой нагрузки: проверить сон, болезнь и стресс вне тренировок."
                if recovery_bad and load_known else
                "Нагрузка высокая, а восстановление не оценено: считать риск повышенным и не прибавлять, "
                "пока нет данных Garmin."
                if load_high else
                "Восстановление ухудшено, а нагрузка не оценена: не прибавлять, пока по данным TrainingPeaks "
                "не ясно, дело ли в нагрузке."
            )
        elif load_known and recovery_known:
            risk = "низкий"
        else:
            hint = (
                "Нагрузка в разумных пределах, но восстановление неизвестно: риск станет известен, "
                "когда появятся данные Garmin."
                if load_known else
                "Восстановление в норме, но нагрузка неизвестна: риск станет известен, когда появятся данные "
                "TrainingPeaks за период."
            )
        risk_text = risk or "не оценён"
        load_text = "нагрузка высокая" if load_high else "нагрузка в разумных пределах" if load_known else "нагрузка не оценена"
        recovery_text = (
            "восстановление ухудшено" if recovery_bad else "восстановление в норме"
            if recovery_known else "восстановление не оценено"
        )
        cross = [f"{load_text.capitalize()}, {recovery_text} — риск перегрузки: {risk_text}."]
        if hint:
            cross.append(hint)

    delta = form_tp["facts"].get("ctl_delta")
    missing = form_tp["facts"].get("missing")
    form_text = (
        "форма: недостаточно данных" if tp_sparse else
        "форма: нет данных " + missing if missing else
        "форма: нет данных" if delta is None else
        "форма растёт" if delta > THRESHOLDS["form_stable_ctl"] else
        "форма снижается" if delta < -THRESHOLDS["form_stable_ctl"] else "форма стабильна"
    )
    parts = [form_text, balance_tp["headline"], f"риск перегрузки: {risk_text}"]
    headline = " · ".join(part for part in parts if part)

    return {
        "athlete": str(data.athlete.get("name") or data.folder.name),
        "folder": data.folder.name,
        "period": {
            "start": period.cur_start, "end": period.cur_end,
            "prev_start": period.prev_start, "prev_end": period.prev_end, "weeks": weeks,
        },
        "sources": _sources(data, period),
        "headline": headline, "risk": risk, "risk_hint": hint,
        "flags": flags,
        "sections": [
            {"title": "1. Рост формы", "parts": form_tp["parts"] + form_cyc["parts"]},
            {"title": "2. Баланс", "parts": balance_tp["parts"] + balance_cyc["parts"]},
            {"title": "3. Перегрузка", "parts": (
                overload_tp["parts"] + overload_cyc["parts"] + recovery["parts"]
                + [_bullets("Сопоставление нагрузки и восстановления", cross)]
            )},
        ],
        "rules": RULES,
    }
