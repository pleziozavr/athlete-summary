"""Приёмка по шести сценариям урока: запускает команды проекта и печатает факт.

    python3 acceptance.py

Каждый сценарий выполняется на копиях демо-набора во временной папке. Скрипт
ничего не оценивает сам: он показывает код возврата и первую строку ответа.
Выводы по этим прогонам записаны в ACCEPTANCE.md.

Живые источники (TrainingPeaks, Cyclometry, Garmin) здесь не вызываются: для них
проверяются только пути к ошибке, когда сервер или папка недоступны.
"""

from __future__ import annotations

import contextlib
import io
import re
import shutil
import sys
import tempfile
import unittest.mock
from pathlib import Path

import analyze
import export

ROOT = Path(__file__).resolve().parent
DEMO = ROOT / "data" / "demo"


def run(module, argv: list[str]) -> tuple[int, str, str]:
    """Выполнить команду проекта так же, как из терминала, и вернуть код и вывод."""
    out, err = io.StringIO(), io.StringIO()
    # argparse печатает имя программы из sys.argv[0] — подставляем имя команды проекта
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
            unittest.mock.patch.object(sys, "argv", [f"{module.__name__}.py", *argv]):
        try:
            code = module.main(argv)
        except SystemExit as exc:  # argparse: справка или неверный параметр
            code = exc.code or 0
    return code, out.getvalue().strip(), err.getvalue().strip()


def copy_demo(work: Path, name: str, *remove: str) -> Path:
    target = work / name
    shutil.copytree(DEMO, target)
    for filename in remove:
        (target / filename).unlink()
    return target


def report_files(out: Path) -> str:
    return ", ".join(sorted(p.name for p in out.iterdir())) if out.exists() else "папка не создана"


def main() -> None:
    work = Path(tempfile.mkdtemp(prefix="acceptance."))
    shown: list[str] = []

    def show(title: str, command: str, result: tuple[int, str, str], extra: str = "") -> None:
        code, out, err = result
        first = (err or out).splitlines()[0] if (err or out) else ""
        lines = [f"[{title}] $ {command}", f"    код {code} · {first[:150]}"]
        if extra:
            lines.append(f"    {extra}")
        shown.extend(lines)

    try:
        out = work / "a"
        show("A", "python3 analyze.py data/demo", run(analyze, [str(DEMO), "--out", str(out)]), report_files(out))

        empty = work / "empty"
        empty.mkdir()
        broken = work / "b1"
        shutil.copytree(DEMO, broken)
        (broken / "garmin_daily.csv").write_text("", encoding="utf-8")
        not_number = copy_demo(work, "b2")
        source = (not_number / "cyclometry_workouts.csv").read_text(encoding="utf-8").splitlines()
        corrupted = re.sub(r",\d+(?:\.\d+)?,", ",сорок пять,", source[5], count=1)   # первое число в 6-й строке
        assert corrupted != source[5], "порча файла не сработала — сценарий фиктивный"
        source[5] = corrupted
        (not_number / "cyclometry_workouts.csv").write_text("\n".join(source) + "\n", encoding="utf-8")
        no_columns = work / "b3"
        no_columns.mkdir()
        (no_columns / "garmin_daily.csv").write_text("date,hrv\n2026-11-01,50\n", encoding="utf-8")
        bad_type = work / "b4"
        bad_type.mkdir()
        (bad_type / "trainingpeaks_workouts.csv").write_text(
            "date,id,sport,type,title,planned_min,actual_min,planned_tss,actual_tss,planned_km,actual_km\n"
            "2026-11-01,1,Run,done,Бег,60,60,60,60,,10\n", encoding="utf-8")
        errors = work / "errors"
        for folder, title in ((empty, "B1"), (broken, "B2"), (not_number, "B3"), (no_columns, "B4"), (bad_type, "B5")):
            show(title, f"python3 analyze.py <папка: {folder.name}>", run(analyze, [str(folder), "--out", str(errors)]))
        for index, argv in enumerate((["--weeks", "0"], ["--end", "2026-13-40"], ["--end", "завтра"], ["--weeks", "x"]), start=6):
            show(f"B{index}", "python3 analyze.py data/demo " + " ".join(argv), run(analyze, [str(DEMO), "--out", str(errors), *argv]))
        shown.append(f"    отчётов создано в случаях с ошибкой: {len(list(errors.iterdir())) if errors.exists() else 0}")

        bounds = work / "c"
        for weeks in (1, 2, 5, 9, 10, 500):
            show("C", f"python3 analyze.py data/demo --weeks {weeks}", run(analyze, [str(DEMO), "--out", str(bounds), "--weeks", str(weeks)]),
                 report_files(bounds))
        show("C", "python3 analyze.py data/demo --weeks 100000 (за край календаря)",
             run(analyze, [str(DEMO), "--out", str(bounds), "--weeks", "100000"]))
        show("C", "python3 analyze.py data/demo --end 2026-09-21 (первый день данных)",
             run(analyze, [str(DEMO), "--out", str(bounds), "--end", "2026-09-21"]), report_files(bounds))
        show("C", "python3 analyze.py data/demo --end 1900-01-01 (задолго до данных)",
             run(analyze, [str(DEMO), "--out", str(bounds), "--end", "1900-01-01"]), report_files(bounds))
        show("C", "python3 analyze.py data/demo --end 2026-12-31 (дальше последней даты данных)",
             run(analyze, [str(DEMO), "--out", str(bounds), "--end", "2026-12-31"]), report_files(bounds))
        show("C", "python3 analyze.py data/demo --end 9999-12-31 (край календаря)",
             run(analyze, [str(DEMO), "--out", str(bounds), "--end", "9999-12-31"]))

        first, second = work / "d1", work / "d2"
        run(analyze, [str(DEMO), "--out", str(first)])
        run(analyze, [str(DEMO), "--out", str(second)])
        same = all((first / name).read_bytes() == (second / name).read_bytes() for name in ("demo_2026-11-22.md", "demo_2026-11-22.html"))
        run(analyze, [str(DEMO), "--out", str(first), "--end", "2026-11-15"])
        shown.append(f"[D] два запуска подряд дают одинаковые файлы: {same}")
        shown.append(f"[D] после запуска с --end 2026-11-15 в папке: {report_files(first)}")

        gaps = work / "e"
        for name, title, removed in (
            ("e1", "E1 без Garmin", ("garmin_daily.csv", "garmin_meta.json")),
            ("e2", "E2 без Cyclometry", ("cyclometry_workouts.csv", "cyclometry_load.csv", "cyclometry_components.csv", "cyclometry_model.json")),
            ("e3", "E3 только TrainingPeaks", ("garmin_daily.csv", "garmin_meta.json", "cyclometry_workouts.csv", "cyclometry_load.csv",
                                               "cyclometry_components.csv", "cyclometry_model.json", "cyclometry_meta.json")),
        ):
            folder = copy_demo(work, name, *removed)
            show(title.split()[0], f"python3 analyze.py <копия демо: {title.split(' ', 1)[1]}>",
                 run(analyze, [str(folder), "--out", str(gaps)]), report_files(gaps))
        missing = work / "no-garmin-data"
        show("E4", "python3 export.py garmin --garmin-data <пустая папка>",
             run(export, ["garmin", "--out", str(gaps), "--garmin-data", str(missing)]))
        show("E5", "python3 export.py tp --tp-mcp <несуществующий путь>",
             run(export, ["tp", "--out", str(gaps), "--tp-mcp", "/нет-такого/tp-mcp"]))
        show("E6", "python3 export.py cyclometry --bridge <несуществующий путь>",
             run(export, ["cyclometry", "--out", str(gaps), "--bridge", "/нет-такого/bridge.py"]))

        show("F", "python3 analyze.py --help", run(analyze, ["--help"]))
        show("F", "python3 export.py --help", run(export, ["--help"]))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("\n".join(shown))


if __name__ == "__main__":
    main()
