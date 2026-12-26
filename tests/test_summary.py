"""Автопроверки «Сводки по атлету»: python3 -m unittest discover -s tests

Контрольные значения DEMO_* посчитаны отдельно, напрямую из CSV демо-набора, и
записаны здесь числами: проверка сверяет с ними и сами файлы, и отчёт.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import csv
import io
import re
import shutil
import sys
import tempfile
import textwrap
import unittest
import unittest.mock
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import analyze  # noqa: E402
import cli_ru  # noqa: E402
import export  # noqa: E402
import make_demo  # noqa: E402
from athlete_data import DataError, load_athlete  # noqa: E402
from mcp_client import McpClient, McpToolError  # noqa: E402
from report_render import render_html, render_markdown  # noqa: E402
from report_rules import (  # noqa: E402
    RULES, THRESHOLDS, balance_label, balance_pct, build_report, cyc_status, fmt, make_period,
    plural, signed, tsb_status,
)

DEMO = ROOT / "data" / "demo"
CYCLOMETRY_FILES = ("cyclometry_workouts.csv", "cyclometry_load.csv", "cyclometry_components.csv", "cyclometry_model.json")
END = date(2026, 11, 22)
PERIOD_START, PREV_START, PREV_END = date(2026, 10, 26), date(2026, 9, 28), date(2026, 10, 25)

# --- контрольные значения демо-набора (независимый пересчёт из CSV) ----------
DEMO_CTL = {"prev_start": 61.7, "start": 62.3, "end": 71.2, "delta": 8.9, "prev_delta": 0.6}
DEMO_TSB_END = -20.2
DEMO_HOURS = {"Run": 25.5, "Swim": 4.2, "Bike": 4.0, "Strength": 2.0}
DEMO_SHARES = {"Run": 71, "Swim": 12, "Bike": 11, "Strength": 6}
DEMO_WEEKLY_TSS = [455, 410, 430, 455, 405, 500, 584, 673]
DEMO_WEEK_RATIOS = [0.93, 1.18, 1.31, 1.38]
DEMO_STRESS = {"CP": 43775, "GP": 13220, "AWC": 8765, "SWC": 6982.5}
DEMO_DISCHARGES = (5, 2)            # полных разрядов за период, за последние 7 дней
DEMO_BALANCE_PCT = 6.8
DEMO_HRV_LAST7 = (7, -23)           # дней вне нормы из 7, отклонение среднего к норме, %
DEMO_RHR = (44.9, 50.5)             # средний утренний пульс: прошлый период, текущий
DEMO_SLEEP = (7.67, 6.81, 7)        # средний сон: прошлый, текущий, коротких ночей
DEMO_PLAN = (4, 36)                 # пропущено плановых, выполнено с планом
DEMO_HEADLINE = "форма растёт · перекос: бег, мало: вело · риск перегрузки: высокий"


def read_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def run_analyze(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = analyze.main(argv)
    return code, out.getvalue(), err.getvalue()


class DemoFiles(unittest.TestCase):
    """Демо-набор воспроизводится и согласован с контрольными числами."""

    def test_regenerates_identically(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_demo.build(Path(tmp))
            for name in sorted(p.name for p in DEMO.iterdir()):
                self.assertEqual((DEMO / name).read_bytes(), (Path(tmp) / name).read_bytes(), name)

    def test_fitness_values(self):
        ctl = {r["date"]: float(r["ctl"]) for r in read_csv(DEMO / "trainingpeaks_fitness.csv")}
        tsb = {r["date"]: float(r["tsb"]) for r in read_csv(DEMO / "trainingpeaks_fitness.csv")}
        self.assertEqual([ctl[PREV_START.isoformat()], ctl[PERIOD_START.isoformat()], ctl[END.isoformat()],
                          round(ctl[END.isoformat()] - ctl[PERIOD_START.isoformat()], 1),
                          round(ctl[PERIOD_START.isoformat()] - ctl[PREV_START.isoformat()], 1)],
                         [DEMO_CTL[k] for k in ("prev_start", "start", "end", "delta", "prev_delta")])
        self.assertEqual(tsb[END.isoformat()], DEMO_TSB_END)

    def test_daily_tss_matches_workouts(self):
        daily = {r["date"]: float(r["tss"]) for r in read_csv(DEMO / "trainingpeaks_fitness.csv")}
        done = read_csv(DEMO / "trainingpeaks_workouts.csv")
        for day, tss in daily.items():
            self.assertAlmostEqual(tss, sum(float(w["actual_tss"] or 0) for w in done
                                            if w["date"] == day and w["type"] == "completed"), places=1, msg=day)

    def test_hours_and_shares_by_sport(self):
        hours: dict[str, float] = {}
        for w in read_csv(DEMO / "trainingpeaks_workouts.csv"):
            if w["type"] == "completed" and PERIOD_START.isoformat() <= w["date"] <= END.isoformat():
                hours[w["sport"]] = hours.get(w["sport"], 0) + float(w["actual_min"]) / 60
        total = sum(hours.values())
        for sport, value in DEMO_HOURS.items():
            self.assertEqual(round(hours[sport], 1), value, sport)
            self.assertEqual(round(hours[sport] / total * 100), DEMO_SHARES[sport], sport)

    def test_weekly_tss_and_spike_ratios(self):
        weeks, monday = [], PREV_START
        while monday <= END:
            sunday = monday + timedelta(days=6)
            weeks.append(sum(float(w["actual_tss"] or 0) for w in read_csv(DEMO / "trainingpeaks_workouts.csv")
                             if w["type"] == "completed" and monday.isoformat() <= w["date"] <= sunday.isoformat()))
            monday += timedelta(days=7)
        self.assertEqual(weeks, DEMO_WEEKLY_TSS)
        ratios = [round(weeks[i] / (sum(weeks[i - 4:i]) / 4), 2) for i in range(4, 8)]
        self.assertEqual(ratios, DEMO_WEEK_RATIOS)

    def test_plan_counts(self):
        done = [w for w in read_csv(DEMO / "trainingpeaks_workouts.csv")
                if PERIOD_START.isoformat() <= w["date"] <= END.isoformat()]
        skipped = sum(w["type"] == "planned" for w in done)
        with_plan = sum(w["type"] == "completed" and bool(w["planned_tss"]) for w in done)
        self.assertEqual((skipped, with_plan), DEMO_PLAN)

    def test_component_stress(self):
        sums = dict.fromkeys(DEMO_STRESS, 0.0)
        for c in read_csv(DEMO / "cyclometry_workouts.csv"):
            if PERIOD_START.isoformat() <= c["date"] <= END.isoformat() and float(c["cps"] or 0) > 0:
                for key, name in (("cps", "CP"), ("gps", "GP"), ("awcs", "AWC"), ("swcs", "SWC")):
                    sums[name] += float(c[key] or 0)
        for name, value in DEMO_STRESS.items():
            self.assertAlmostEqual(sums[name], value, places=1, msg=name)

    def test_garmin_recovery(self):
        rows = read_csv(DEMO / "garmin_daily.csv")
        last7 = [r for r in rows if (END - timedelta(days=6)).isoformat() <= r["date"] <= END.isoformat()]
        self.assertEqual(sum(r["hrv_status"] != "BALANCED" for r in last7), DEMO_HRV_LAST7[0])
        self.assertEqual(round((sum(float(r["hrv"]) for r in last7) / 7 - 55) / 55 * 100), DEMO_HRV_LAST7[1])
        period = lambda a, b: [r for r in rows if a.isoformat() <= r["date"] <= b.isoformat()]
        mean = lambda rs, key: sum(float(r[key]) for r in rs) / len(rs)
        self.assertEqual((round(mean(period(PREV_START, PREV_END), "resting_hr"), 1),
                          round(mean(period(PERIOD_START, END), "resting_hr"), 1)), DEMO_RHR)
        self.assertEqual((round(mean(period(PREV_START, PREV_END), "sleep_hours"), 2),
                          round(mean(period(PERIOD_START, END), "sleep_hours"), 2)), DEMO_SLEEP[:2])
        self.assertEqual(sum(float(r["sleep_hours"]) < 6 for r in period(PERIOD_START, END)), DEMO_SLEEP[2])


class ReportOnDemo(unittest.TestCase):
    """Отчёт по демо-набору повторяет контрольные значения и заложенный вывод."""

    @classmethod
    def setUpClass(cls):
        cls.report = build_report(load_athlete(DEMO), END, 4)
        cls.markdown = render_markdown(cls.report)
        cls.flags = [f["text"] for f in cls.report["flags"]]

    def test_headline_and_risk(self):
        self.assertEqual(self.report["headline"], DEMO_HEADLINE)
        self.assertEqual(self.report["risk"], "высокий")
        self.assertTrue(self.report["risk_hint"])

    def test_period(self):
        period = self.report["period"]
        self.assertEqual((period["start"], period["end"], period["prev_start"], period["prev_end"]),
                         (PERIOD_START, END, PREV_START, PREV_END))

    def test_form_numbers(self):
        table = self.report["sections"][0]["parts"][0]["table"]["rows"]
        self.assertEqual(table[0], ["CTL: начало → конец периода", "61,7 → 62,3 (+0,6)", "62,3 → 71,2 (+8,9)"])
        self.assertTrue(any(text.startswith("Форма растёт: CTL за период +8,9") for text in self.flags))
        self.assertTrue(any("CP 215 → 220" in text for text in self.flags))

    def test_balance_numbers_and_flags(self):
        rows = self.report["sections"][1]["parts"][0]["table"]["rows"]
        self.assertEqual([r[0] for r in rows], ["Бег", "Плавание", "Вело", "Сила"])
        self.assertEqual([r[2] for r in rows], ["71 %", "12 %", "11 %", "6 %"])
        self.assertEqual([r[5] for r in rows], ["+46", "−8", "−39", "+1"])
        self.assertTrue(any(text.startswith("Перекос: бег — 71 %") for text in self.flags))
        self.assertTrue(any(text.startswith("Недобирает вело: 11 %") for text in self.flags))
        self.assertTrue(any(text.startswith("Баланс ЦП/АВЦ 6,8 %") for text in self.flags))

    def test_overload_numbers_and_flags(self):
        self.assertTrue(any(text.startswith("Скачок нагрузки: неделя с 16.11 — 673 TSS, в 1,4 раза") for text in self.flags))
        self.assertTrue(any(text.startswith("Форма (TSB) на конец периода −20,2") for text in self.flags))
        self.assertTrue(any(text.startswith("Выполнено на +12 %") for text in self.flags))
        self.assertTrue(any(text.startswith("Полных разрядов буферов за последние 7 дней: 2") for text in self.flags))
        self.assertTrue(any(text.startswith("HRV вне нормы 7 из 7 последних дней, среднее −23 %") for text in self.flags))
        self.assertTrue(any(text.startswith("Утренний пульс +6 уд/мин") for text in self.flags))
        self.assertTrue(any(text.startswith("Сон в среднем 6,8 ч") for text in self.flags))

    def test_flags_are_sorted_warnings_first(self):
        levels = [f["level"] for f in self.report["flags"]]
        order = {"warn": 0, "ok": 1, "info": 2}
        self.assertEqual(levels, sorted(levels, key=order.get))

    def test_rendering_contains_everything(self):
        for text in (DEMO_HEADLINE, "По каким правилам сделан вывод", "Нагрузка по неделям", "Разряды буферов"):
            self.assertIn(text, self.markdown)
        html = render_html(self.report)
        self.assertIn('<html lang="ru">', html)
        self.assertIn('name="viewport"', html)
        self.assertEqual(html.count("<th "), html.count('scope="col"'))   # у каждого заголовка таблицы есть scope
        self.assertEqual(len(self.report["rules"]), len(RULES))

    def test_html_escapes_text(self):
        report = copy.deepcopy(self.report)
        report["athlete"] = "<script>alert(1)</script> & «имя»"
        html = render_html(report)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt; &amp; «имя»", html)


class MissingSources(unittest.TestCase):
    """Недоступный источник — не ошибка: отчёт строится, пробел отмечен."""

    def copy_without(self, *names: str) -> Path:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        for item in DEMO.iterdir():
            if item.name not in names:
                shutil.copy(item, tmp / item.name)
        return tmp

    def test_without_garmin(self):
        report = build_report(load_athlete(self.copy_without("garmin_daily.csv", "garmin_meta.json")), END, 4)
        states = {s["name"]: s["state"] for s in report["sources"]}
        self.assertEqual(states, {"TrainingPeaks": "ok", "Garmin": "missing", "Cyclometry": "ok"})
        self.assertFalse(any("HRV" in f["text"] or "Утренний пульс" in f["text"] for f in report["flags"]))
        text = render_markdown(report)
        self.assertIn("Garmin — нет данных (нет файлов: garmin_daily.csv)", text)
        self.assertIn("Нет данных: нет файла garmin_daily.csv.", text)

    def test_without_cyclometry(self):
        report = build_report(load_athlete(self.copy_without("cyclometry_workouts.csv", "cyclometry_load.csv",
                                                            "cyclometry_components.csv", "cyclometry_model.json")), END, 4)
        source = next(s for s in report["sources"] if s["name"] == "Cyclometry")
        self.assertEqual(source["state"], "missing")
        self.assertFalse(any("Cyclometry" in f["text"] for f in report["flags"]))
        self.assertIn("Нет данных: нет выгрузки Cyclometry", render_markdown(report))

    def test_partial_source_is_reported(self):
        report = build_report(load_athlete(self.copy_without("trainingpeaks_fitness.csv")), END, 4)
        source = next(s for s in report["sources"] if s["name"] == "TrainingPeaks")
        self.assertEqual(source["state"], "partial")
        self.assertIn("trainingpeaks_fitness.csv", source["note"])
        self.assertFalse(any("TSB" in f["text"] for f in report["flags"]))  # усталость по TrainingPeaks не оценена
        self.assertTrue(any("Нет данных: нет файла trainingpeaks_fitness.csv." in part.get("note", "")
                            for part in report["sections"][0]["parts"]))

    def test_stale_data_is_reported(self):
        tmp = self.copy_without()
        rows = [r for r in read_csv(tmp / "garmin_daily.csv") if r["date"] <= "2026-11-10"]
        with (tmp / "garmin_daily.csv").open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        report = build_report(load_athlete(tmp), END, 4)
        source = next(s for s in report["sources"] if s["name"] == "Garmin")
        self.assertEqual(source["state"], "partial")
        self.assertIn("заканчиваются 10.11.2026", source["note"])
        self.assertFalse(any("последних дней" in f["text"] for f in report["flags"]))  # за последнюю неделю данных нет

    def test_risk_is_not_called_low_when_one_side_unknown(self):
        """Без данных одной стороны риск не называют низким: плохое по другой даёт минимум «средний»."""
        calm_end = date(2026, 10, 18)  # окно без скачков нагрузки и с TSB около нуля
        tp_only = build_report(load_athlete(self.copy_without("garmin_daily.csv", "garmin_meta.json", *CYCLOMETRY_FILES)), END, 4)
        self.assertTrue(tp_only["headline"].endswith("риск перегрузки: средний"))  # скачок нагрузки есть, восстановление неизвестно
        self.assertIn("восстановление не оценено — риск перегрузки: средний", render_markdown(tp_only))
        tp_only_calm = build_report(
            load_athlete(self.copy_without("garmin_daily.csv", "garmin_meta.json", *CYCLOMETRY_FILES)), calm_end, 4)
        self.assertTrue(tp_only_calm["headline"].endswith("риск перегрузки: не оценён"))
        self.assertIn("но восстановление неизвестно", tp_only_calm["risk_hint"])
        no_tp = build_report(load_athlete(self.copy_without("trainingpeaks_workouts.csv", "trainingpeaks_fitness.csv")), END, 4)
        self.assertTrue(no_tp["headline"].endswith("риск перегрузки: средний"))  # восстановление плохое, нагрузка неизвестна
        self.assertIn("Нагрузка не оценена, восстановление ухудшено", render_markdown(no_tp))


class BrokenInput(unittest.TestCase):
    """Пустой и некорректный ввод: понятная ошибка, отчёт не создаётся."""

    def folder(self) -> Path:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        return tmp

    def test_empty_folder(self):
        with self.assertRaisesRegex(DataError, "нет выгрузок ни одного источника"):
            load_athlete(self.folder())

    def test_missing_folder(self):
        with self.assertRaisesRegex(DataError, "не найдена"):
            load_athlete(self.folder() / "нет-такой")

    def test_empty_file(self):
        tmp = self.folder()
        shutil.copy(DEMO / "garmin_daily.csv", tmp)
        (tmp / "garmin_daily.csv").write_text("", encoding="utf-8")
        with self.assertRaisesRegex(DataError, "garmin_daily.csv пуст"):
            load_athlete(tmp)

    def test_wrong_columns(self):
        tmp = self.folder()
        (tmp / "garmin_daily.csv").write_text("date,pulse\n2026-11-01,50\n", encoding="utf-8")
        with self.assertRaisesRegex(DataError, "В garmin_daily.csv нет столбцов: hrv"):
            load_athlete(tmp)

    def test_non_numeric_value_names_file_and_line(self):
        tmp = self.folder()
        lines = (DEMO / "garmin_daily.csv").read_text(encoding="utf-8").splitlines()
        lines[3] = lines[3].replace(",55.0,", ",пятьдесят,", 1)
        (tmp / "garmin_daily.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(DataError, r"garmin_daily.csv, строка 4: в столбце «hrv_baseline» не число: «пятьдесят»"):
            load_athlete(tmp)

    def test_bad_date(self):
        tmp = self.folder()
        (tmp / "cyclometry_load.csv").write_text("date,stress,ctl,atl,tsb\n22/11/2026,10,5,6,1\n", encoding="utf-8")
        with self.assertRaisesRegex(DataError, "Неверная дата «22/11/2026»"):
            load_athlete(tmp)

    def test_unknown_workout_type(self):
        tmp = self.folder()
        (tmp / "trainingpeaks_workouts.csv").write_text(
            "date,id,sport,type,title,planned_min,actual_min,planned_tss,actual_tss,planned_km,actual_km\n"
            "2026-11-01,1,Run,done,Бег,60,60,60,60,,10\n", encoding="utf-8")
        with self.assertRaisesRegex(DataError, "неизвестный тип тренировки «done»"):
            load_athlete(tmp)

    def test_broken_json(self):
        tmp = self.folder()
        (tmp / "cyclometry_model.json").write_text("[{не json", encoding="utf-8")
        with self.assertRaisesRegex(DataError, "cyclometry_model.json повреждён"):
            load_athlete(tmp)
        tmp2 = self.folder()
        (tmp2 / "athlete.json").write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(DataError, "athlete.json повреждён"):
            load_athlete(tmp2)

    def test_cli_creates_no_report_on_error(self):
        tmp = self.folder()
        (tmp / "garmin_daily.csv").write_text("date,hrv\n2026-11-01,50\n", encoding="utf-8")  # не все столбцы
        out = tmp / "reports"
        code, stdout, stderr = run_analyze([str(tmp), "--out", str(out)])
        self.assertEqual(code, 1)
        self.assertTrue(stderr.startswith("Ошибка: В garmin_daily.csv нет столбцов"), stderr)
        self.assertFalse(out.exists())

    def test_cli_rejects_bad_arguments(self):
        for argv in ([str(DEMO), "--weeks", "0"], [str(DEMO), "--end", "2026-13-40"], [str(DEMO), "--end", "завтра"]):
            with self.subTest(argv=argv):
                code, _, stderr = run_analyze(argv)
                self.assertIn(code, (1, 2))
                self.assertTrue(stderr.startswith("Ошибка"), stderr)

    def test_period_beyond_calendar_is_an_argument_error(self):
        """Слишком большой --weeks или --end у края календаря — ошибка параметра, а не порча данных."""
        out = self.folder() / "reports"
        for argv in ([str(DEMO), "--weeks", "100000"], [str(DEMO), "--end", "9999-12-31"]):
            with self.subTest(argv=argv):
                code, _, stderr = run_analyze([*argv, "--out", str(out)])
                self.assertEqual(code, 2)
                self.assertTrue(stderr.startswith("Ошибка: период выходит за пределы календаря"), stderr)
        self.assertFalse(out.exists())


class CommandLine(unittest.TestCase):
    def run_to_tmp(self, argv: list[str]) -> tuple[int, str, Path]:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        code, stdout, stderr = run_analyze([*argv, "--out", str(tmp)])
        return code, stdout + stderr, tmp

    def test_main_scenario(self):
        code, stdout, tmp = self.run_to_tmp([str(DEMO)])
        self.assertEqual(code, 0)
        self.assertIn(DEMO_HEADLINE, stdout)
        self.assertTrue((tmp / "demo_2026-11-22.md").exists())
        self.assertTrue((tmp / "demo_2026-11-22.html").exists())

    def test_repeat_run_gives_same_report(self):
        first_code, _, first = self.run_to_tmp([str(DEMO)])
        second_code, _, second = self.run_to_tmp([str(DEMO)])
        self.assertEqual((first_code, second_code), (0, 0))
        for name in ("demo_2026-11-22.md", "demo_2026-11-22.html"):
            self.assertEqual((first / name).read_bytes(), (second / name).read_bytes(), name)

    def test_period_wider_than_data(self):
        """Период шире данных: отчёт строится, недостающее помечено, а не падает."""
        code, stdout, tmp = self.run_to_tmp([str(DEMO), "--weeks", "10"])
        self.assertEqual(code, 0, stdout)
        report = build_report(load_athlete(DEMO), END, 10)
        sources = {s["name"]: s for s in report["sources"]}
        self.assertTrue(all(sources[name]["state"] == "partial" for name in sources))
        self.assertIn("данные начинаются 21.09.2026", sources["Cyclometry"]["note"])
        self.assertTrue(any("прошлый период неполный" in part.get("note", "") for part in report["sections"][0]["parts"]))
        model_table = next(part for part in report["sections"][0]["parts"] if part["heading"] == "Модель атлета (Cyclometry)")["table"]["rows"]
        self.assertEqual(model_table[0], ["CP", "210", "220", "+10"])   # в силе модель от 15.08; пересмотр 10.11 внутри периода
        load_lines = next(part for part in report["sections"][0]["parts"] if part["heading"] == "Нагрузка по Cyclometry")["bullets"]
        self.assertTrue(any(line.startswith("Форма по Cyclometry (ctl): — →") for line in load_lines))

    def test_end_on_first_data_day(self):
        """Период, в котором данные есть только за последний день: выводы не делаются."""
        code, stdout, tmp = self.run_to_tmp([str(DEMO), "--end", "2026-09-21"])
        self.assertEqual(code, 0, stdout)
        self.assertTrue((tmp / "demo_2026-09-21.md").exists())
        report = build_report(load_athlete(DEMO), date(2026, 9, 21), 4)
        self.assertEqual(report["headline"], "форма: недостаточно данных · риск перегрузки: нет данных")
        texts = [flag["text"] for flag in report["flags"]]
        self.assertIn("Форма по CTL не оценена: данные TrainingPeaks есть только за 1 из 28 дней периода", texts)
        self.assertIn("Баланс по видам не оценён: данные TrainingPeaks есть только за 1 из 28 дней периода", texts)
        judged = ("HRV", "Утренний пульс", "Сон", "Полных разрядов", "Перекос", "Недобирает", "Скачок", "Форма (TSB)", "Пропущено")
        self.assertFalse(any(text.startswith(judged) for text in texts))  # ни «нормы», ни «внимания» по одному дню
        text = (tmp / "demo_2026-09-21.md").read_text(encoding="utf-8")
        self.assertIn("Данных мало: 1 из 28 дней периода — восстановление не оценено", text)

    def test_no_false_spike_before_data_starts(self):
        """Недели до начала данных — не «нулевая нагрузка»: первая нормальная неделя не выглядит скачком."""
        report = build_report(load_athlete(DEMO), date(2026, 10, 18), 4)
        self.assertFalse(any(f["text"].startswith("Скачок нагрузки") for f in report["flags"]))
        weeks = next(part for part in report["sections"][2]["parts"] if part["heading"] == "Нагрузка по неделям (TrainingPeaks)")
        ratios = [row[3] for row in weeks["table"]["rows"]]
        self.assertEqual(ratios[:5], ["—"] * 5)   # четыре недели до данных и первая неделя без базы для сравнения
        self.assertTrue(all(float(r.replace(",", ".")) < 1.3 for r in ratios[5:]), ratios)

    def test_end_beyond_data_marks_stale_sources(self):
        code, _, tmp = self.run_to_tmp([str(DEMO), "--end", "2026-12-31"])
        self.assertEqual(code, 0)
        text = (tmp / "demo_2026-12-31.md").read_text(encoding="utf-8")
        for source in ("TrainingPeaks", "Garmin", "Cyclometry"):
            self.assertIn(f"{source} — данные неполные (данные заканчиваются 22.11.2026", text)
        self.assertIn("до конца периода не хватает 39 дн.", text)

    def test_weeks_and_end_override(self):
        code, stdout, tmp = self.run_to_tmp([str(DEMO), "--weeks", "2"])
        self.assertEqual(code, 0)
        report = build_report(load_athlete(DEMO), END, 2)
        self.assertEqual(report["period"]["start"], date(2026, 11, 9))
        self.assertTrue((tmp / "demo_2026-11-22.md").exists())
        code, _, tmp = self.run_to_tmp([str(DEMO), "--end", "2026-11-15"])
        self.assertEqual(code, 0)
        self.assertTrue((tmp / "demo_2026-11-15.md").exists())
        earlier = build_report(load_athlete(DEMO), date(2026, 11, 15), 4)
        self.assertIn("риск перегрузки: высокий", earlier["headline"])  # вывод следует за данными, а не за датой запуска


class CliLanguage(unittest.TestCase):
    """Справка и ошибки параметров — по-русски, как остальной интерфейс проекта."""

    def run_cli(self, module, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                unittest.mock.patch.object(sys, "argv", [f"{module.__name__}.py", *argv]):
            try:
                code = module.main(argv)
            except SystemExit as exc:
                code = exc.code or 0
        return code, out.getvalue(), err.getvalue()

    def test_analyze_help_is_russian(self):
        code, out, _ = self.run_cli(analyze, ["--help"])
        self.assertEqual(code, 0)
        for phrase in ("использование: ", "обязательные параметры:", "показать справку и выйти",
                       "--weeks НЕД", "--out ПАПКА", "ПАПКА_АТЛЕТА"):
            self.assertIn(phrase, out)
        for english in ("usage:", "positional arguments", "options:", "show this help"):
            self.assertNotIn(english, out)

    def test_argument_errors_are_russian(self):
        cases = [
            (analyze, [], 2, "Ошибка аргументов: не указан обязательный параметр: ПАПКА_АТЛЕТА"),
            (analyze, [str(DEMO), "--weeks", "x"], 2, "Ошибка аргументов: параметр --weeks: нужно целое число, а передано «x»"),
            (analyze, [str(DEMO), "--unknown"], 2, "неизвестные параметры: --unknown"),
            (export, ["foo"], 2, "параметр ИСТОЧНИК: нет такого значения: 'foo' (возможно: 'tp', 'garmin', 'cyclometry')"),
            (export, ["tp"], 2, "Ошибка аргументов: не указан обязательный параметр: --out"),
        ]
        for module, argv, code, phrase in cases:
            with self.subTest(module=module.__name__, argv=argv):
                # Имя программы не проверяем: при запуске через «python -m unittest» его подставляет сам unittest.
                actual, out, err = self.run_cli(module, argv)
                self.assertEqual(actual, code, err)
                self.assertTrue(err.startswith("использование: "), err)
                self.assertIn(phrase, err)
                self.assertNotIn("usage:", err)

    def test_translations_keep_placeholders(self):
        """В переводе те же подстановки, что в оригинале, иначе argparse не сможет вставить значения."""
        fields = lambda text: sorted(re.findall(r"%\([^)]+\)[sr]|%[sr]", text))
        for source, target in cli_ru.PHRASES.items():
            self.assertEqual(fields(source), fields(target), source)

    def test_whole(self):
        self.assertEqual(cli_ru.whole("12"), 12)
        with self.assertRaises(argparse.ArgumentTypeError) as caught:
            cli_ru.whole("двенадцать")
        self.assertEqual(str(caught.exception), "нужно целое число, а передано «двенадцать»")


class Rules(unittest.TestCase):
    def test_period_math(self):
        period = make_period(END, 4)
        self.assertEqual((period.cur_start, period.cur_end, period.prev_start, period.prev_end),
                         (date(2026, 10, 26), END, date(2026, 9, 28), date(2026, 10, 25)))

    def test_tsb_status_boundaries(self):
        self.assertEqual([tsb_status(v) for v in (30, 25, 10, 0, -10, -25, -30)],
                         ["очень свежий, риск потери формы", "свежий", "нейтральный", "усталый, усваивает нагрузку",
                          "очень усталый, высокая усталость", "истощён, риск перетренированности",
                          "истощён, риск перетренированности"])

    def test_cyclometry_status_boundaries(self):
        self.assertEqual([cyc_status(v) for v in (9, 8, 5, 4, 1, 0)],
                         ["отдых", "легко", "легко", "умеренно", "умеренно", "тяжело"])

    def test_balance_rule_boundaries(self):
        model = lambda awc, cp: {"awc": awc, "cp": cp}
        self.assertAlmostEqual(balance_pct(model(14400, 200)), 6.0)       # ровно 6 % — ещё баланс
        self.assertEqual(balance_label(balance_pct(model(14400, 200))), "баланс")
        self.assertEqual(balance_label(balance_pct(model(13000, 200))), "сторона ЦП («дизель»)")
        self.assertAlmostEqual(balance_pct(model(24000, 200)), 10.0)
        self.assertEqual(balance_label(balance_pct(model(30000, 200))), "сторона АВЦ")
        self.assertIsNone(balance_pct({"cp": 0, "awc": 1000}))

    def test_thresholds_used_by_report(self):
        self.assertEqual(THRESHOLDS["fatigue_tsb"], -10.0)
        self.assertEqual(THRESHOLDS["hrv_bad_days"], 4)
        self.assertEqual(THRESHOLDS["discharge_full"], 0.15)

    def test_formatting(self):
        self.assertEqual(fmt(None), "—")
        self.assertEqual(fmt(-8.66), "−8,7")
        self.assertEqual(signed(8.9), "+8,9")
        self.assertEqual(signed(0), "±0,0")
        self.assertEqual(signed(None), "—")
        self.assertEqual([plural(n, "день", "дня", "дней") for n in (1, 2, 5, 11, 21, 22, 25)], ["день", "дня", "дней", "дней", "день", "дня", "дней"])

    def test_discharge_threshold_boundary(self):
        data = load_athlete(DEMO)
        # 2 полных разряда за последние 7 дней — ровно порог: флаг «внимание»
        discharge_flag = next(f for f in build_report(data, END, 4)["flags"] if "Полных разрядов" in f["text"])
        self.assertEqual(discharge_flag["level"], "warn")


class ExportRules(unittest.TestCase):
    """Правила выгрузки, которые проверяются без обращения к живым источникам."""

    def test_load_history_window_ends_at_period_end(self):
        today = date(2026, 12, 26)
        self.assertEqual(export.load_history_days(today, 4, today), 28)                  # конец периода — сегодня
        self.assertEqual(export.load_history_days(date(2026, 12, 20), 4, today), 34)     # шесть дней назад
        self.assertEqual(export.load_history_days(date(2027, 1, 10), 4, today), 28)      # конец в будущем — как сегодня
        with self.assertRaisesRegex(export.SourceUnavailable, "не более чем за 365 дней"):
            export.load_history_days(date(2025, 11, 1), 9, today)                        # за пределами года

    def test_retry_message_names_the_source(self):
        class Flaky:
            calls = 0

            def call(self, tool, arguments=None):
                self.calls += 1
                if self.calls < 3:
                    raise McpToolError("network error: connection reset")
                return {"ok": True}

        err = io.StringIO()
        with unittest.mock.patch.object(export, "RETRY_PAUSE", 0), contextlib.redirect_stderr(err):
            self.assertEqual(export._call(Flaky(), "list_workouts", source="Cyclometry"), {"ok": True})
        self.assertEqual(err.getvalue().count("Сбой сети при обращении к Cyclometry, повтор"), 2)
        self.assertNotIn("TrainingPeaks", err.getvalue())


FAKE_SERVER = textwrap.dedent("""
    import json, sys
    for line in sys.stdin:
        message = json.loads(line)
        if "method" not in message:
            continue
        if message["method"] == "notifications/initialized":
            continue
        if message["method"] == "initialize":
            result = {"protocolVersion": "2024-11-05", "capabilities": {}, "serverInfo": {"name": "fake"}}
        elif message["method"] == "tools/list":
            result = {"tools": [{"name": "echo"}, {"name": "fail"}, {"name": "broken"}]}
        elif message["method"] == "tools/call":
            name, arguments = message["params"]["name"], message["params"].get("arguments", {})
            if name == "fail":
                print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "error": {"code": -1, "message": "AUTH_INVALID"}}), flush=True)
                continue
            if name == "broken":
                text = "не JSON"
            else:
                text = json.dumps({"echo": arguments}, ensure_ascii=False)
            result = {"content": [{"type": "text", "text": text}], "isError": False}
        else:
            print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32601, "message": "Method not found"}}), flush=True)
            continue
        print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}, ensure_ascii=False), flush=True)
""")


class McpClientAgainstFakeServer(unittest.TestCase):
    """Клиент MCP без сети и аккаунтов: сервер-заглушка в temp-папке."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        (cls.tmp / "fake_server.py").write_text(FAKE_SERVER, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def client(self) -> McpClient:
        return McpClient([sys.executable, str(self.tmp / "fake_server.py")], timeout=20)

    def test_handshake_and_call(self):
        with self.client() as mcp:
            self.assertEqual([t["name"] for t in mcp.list_tools()], ["echo", "fail", "broken"])
            self.assertEqual(mcp.call("echo", {"x": 1, "y": "ы"}), {"echo": {"x": 1, "y": "ы"}})

    def test_non_json_answer_is_returned_as_text(self):
        with self.client() as mcp:
            self.assertEqual(mcp.call("broken"), "не JSON")

    def test_protocol_error_is_tool_error(self):
        with self.client() as mcp:
            with self.assertRaisesRegex(McpToolError, "AUTH_INVALID"):
                mcp.call("fail")

    def test_unknown_method_is_tool_error(self):
        with self.client() as mcp:
            with self.assertRaisesRegex(McpToolError, "Method not found"):
                mcp._run(mcp._request("no/such", {}))

    def test_bad_command_is_reported(self):
        with self.assertRaisesRegex(Exception, "непустым списком строк"):
            McpClient([])
        with self.assertRaisesRegex(Exception, "Не удалось запустить"):
            with McpClient(["/нет-такой-исполняемого-файла"]):
                pass


if __name__ == "__main__":
    unittest.main()
