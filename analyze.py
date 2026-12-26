"""Сводка по атлету: отчёт по папке с выгрузками TrainingPeaks, Garmin и Cyclometry.

    python3 analyze.py data/demo
    python3 analyze.py data/real/athlete --weeks 4

Отчёт записывается в Markdown и HTML: сначала вывод и флаги, ниже три раздела —
рост формы, баланс, перегрузка. Чего в данных нет, то отмечено как пробел.
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

from athlete_data import DataError, load_athlete
from cli_ru import Parser, whole
from report_render import render_html, render_markdown
from report_rules import build_report


def main(argv: list[str] | None = None) -> int:
    parser = Parser(description="Сводка по атлету: рост формы, баланс, перегрузка.")
    parser.add_argument("folder", metavar="ПАПКА_АТЛЕТА", help="папка атлета с выгрузками")
    parser.add_argument("--weeks", type=whole, default=4, metavar="НЕД", help="длина периода в неделях, по умолчанию 4")
    parser.add_argument(
        "--end", metavar="ДАТА", help="последний день периода (ГГГГ-ММ-ДД), по умолчанию — последняя дата в данных",
    )
    parser.add_argument("--out", default="reports", metavar="ПАПКА", help="куда записать отчёт, по умолчанию reports/")
    args = parser.parse_args(argv)

    try:
        end = date.fromisoformat(args.end) if args.end else None
    except ValueError:
        print("Ошибка: неверная дата в --end, нужен формат ГГГГ-ММ-ДД.", file=sys.stderr)
        return 2

    try:
        if args.weeks < 1:
            raise DataError("--weeks должен быть не меньше 1.")
        data = load_athlete(Path(args.folder))
    except DataError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1

    try:
        report = build_report(data, end or max(data.all_dates()), args.weeks)
    except OverflowError:  # период вылез за край календаря: слишком большой --weeks или --end у 31.12.9999
        print("Ошибка: период выходит за пределы календаря. Уменьшите --weeks или выберите --end раньше.", file=sys.stderr)
        return 2
    except Exception as exc:  # непредвиденный сбой расчёта — понятное сообщение вместо стека
        print(
            f"Ошибка: отчёт не удалось построить ({type(exc).__name__}: {exc}). "
            "Проверьте файлы в папке атлета.",
            file=sys.stderr,
        )
        return 1

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = f"{data.folder.name}_{report['period']['end'].isoformat()}"
    try:
        (out / f"{stem}.md").write_text(render_markdown(report), encoding="utf-8")
        (out / f"{stem}.html").write_text(render_html(report), encoding="utf-8")
    except OSError as exc:
        print(f"Ошибка: не удалось записать отчёт в {out}: {exc.strerror or exc}", file=sys.stderr)
        return 1

    print(report["headline"])
    for name in (f"{stem}.md", f"{stem}.html"):
        print(f"Отчёт: {out / name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
