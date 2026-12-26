"""Вывод отчёта в Markdown и HTML из одного и того же расчёта.

HTML — самостоятельная страница без внешних файлов: её достаточно открыть в браузере.
"""

from __future__ import annotations

from datetime import date
from html import escape
from typing import Any

LEVEL_MARK = {"warn": "⚠", "ok": "✓", "info": "ℹ"}
LEVEL_CLASS = {"warn": "warn", "ok": "ok", "info": "info"}
SOURCE_STATE = {"ok": "данные полные", "partial": "данные неполные", "missing": "нет данных"}

STYLE = """
:root {
  --ink: #1d2733; --muted: #56657a; --line: #d9e0e6; --bg: #f4f6f8; --card: #ffffff;
  --warn: #9a4a00; --warn-bg: #fff1e0; --ok: #1c6b38; --ok-bg: #e9f5ed;
  --info: #3d4f66; --info-bg: #edf1f6;
}
* { box-sizing: border-box; }
body {
  margin: 0; padding: 16px; background: var(--bg); color: var(--ink);
  font: 16px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
}
main { max-width: 880px; margin: 0 auto; }
h1 { font-size: 1.5rem; margin: 0 0 4px; }
h2 { font-size: 1.2rem; margin: 28px 0 10px; padding-bottom: 4px; border-bottom: 2px solid var(--line); }
h3 { font-size: 1.02rem; margin: 20px 0 6px; }
p { margin: 6px 0; }
.meta, .note, .hint { color: var(--muted); }
.card { background: var(--card); border: 1px solid var(--line); border-radius: 10px; padding: 14px 16px; margin: 10px 0; }
.headline { font-size: 1.15rem; font-weight: 600; }
ul.flags { list-style: none; padding: 0; margin: 8px 0 0; }
ul.flags li { padding: 8px 10px; border-radius: 8px; margin: 6px 0; }
.warn { background: var(--warn-bg); } .warn .mark, .warn .text { color: var(--warn); }
.ok { background: var(--ok-bg); }     .ok .mark, .ok .text { color: var(--ok); }
.info { background: var(--info-bg); } .info .mark, .info .text { color: var(--info); }
.mark { display: inline-block; min-width: 1.2em; }
.table-wrap { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; font-size: 0.95rem; }
th, td { border: 1px solid var(--line); padding: 6px 10px; text-align: left; vertical-align: top; }
th { background: #eef2f6; }
td:first-child, th:first-child { white-space: nowrap; }
.rules { padding-left: 20px; } .rules li { margin: 4px 0; }
footer { color: var(--muted); font-size: 0.9rem; margin-top: 24px; }
@media (max-width: 520px) { body { padding: 10px; font-size: 15px; } th, td { padding: 5px 7px; } }
"""


def _date(day: date) -> str:
    return f"{day:%d.%m.%Y}"


def _period_line(report: dict[str, Any]) -> str:
    period = report["period"]
    return (
        f"Период: {_date(period['start'])} — {_date(period['end'])} ({period['weeks']} нед.), "
        f"для сравнения прошлый период: {_date(period['prev_start'])} — {_date(period['prev_end'])}."
    )


def _md_cell(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _part_markdown(part: dict[str, Any]) -> list[str]:
    lines = [f"### {part['heading']}", ""]
    if "note" in part:
        lines += [f"*{part['note']}*", ""]
    if "bullets" in part:
        lines += [f"- {line}" for line in part["bullets"]] + [""]
    if "table" in part:
        columns = part["table"]["columns"]
        lines.append("| " + " | ".join(map(_md_cell, columns)) + " |")
        lines.append("|" + " --- |" * len(columns))
        lines += ["| " + " | ".join(map(_md_cell, row)) + " |" for row in part["table"]["rows"]]
        lines.append("")
    return lines


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# Сводка по атлету: {report['athlete']}", "", _period_line(report), "",
        "## Вывод", "", f"**{report['headline']}**", "",
    ]
    if report["risk_hint"]:
        lines += [report["risk_hint"], ""]
    if report["flags"]:
        lines += ["Флаги:", ""]
        for flag in report["flags"]:
            line = f"- {LEVEL_MARK[flag['level']]} {flag['text']}"
            if flag["hint"]:
                line += f" — *{flag['hint']}*"
            lines.append(line)
        lines.append("")
    else:
        lines += ["Флагов нет: недостаточно данных для выводов.", ""]
    lines += ["## Источники", ""]
    for source in report["sources"]:
        note = f" ({source['note']})" if source["note"] else ""
        lines.append(f"- {source['name']} — {SOURCE_STATE[source['state']]}{note}")
    for section in report["sections"]:
        lines += ["", f"## {section['title']}", ""]
        for part in section["parts"]:
            lines += _part_markdown(part)
    lines += ["", "## По каким правилам сделан вывод", ""]
    lines += [f"{number}. {rule}" for number, rule in enumerate(report["rules"], start=1)]
    lines += [
        "", "---",
        f"Отчёт собран по выгрузкам из папки `{report['folder']}`. Числа взяты из выгрузок, выводы сделаны по правилам выше.",
    ]
    return "\n".join(lines) + "\n"


def _html_table(table: dict[str, Any]) -> str:
    head = "".join(f'<th scope="col">{escape(column)}</th>' for column in table["columns"])
    body = "".join(
        "<tr>" + "".join(f"<td>{escape(cell)}</td>" for cell in row) + "</tr>" for row in table["rows"]
    )
    return f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _part_html(part: dict[str, Any]) -> str:
    html = f"<h3>{escape(part['heading'])}</h3>"
    if "note" in part:
        html += f'<p class="note">{escape(part["note"])}</p>'
    if "bullets" in part:
        html += "<ul>" + "".join(f"<li>{escape(line)}</li>" for line in part["bullets"]) + "</ul>"
    if "table" in part:
        html += _html_table(part["table"])
    return html


def render_html(report: dict[str, Any]) -> str:
    flags = "".join(
        f'<li class="{LEVEL_CLASS[flag["level"]]}"><span class="mark">{LEVEL_MARK[flag["level"]]}</span>'
        f'<span class="text">{escape(flag["text"])}</span>'
        + (f' <span class="hint">— {escape(flag["hint"])}</span>' if flag["hint"] else "")
        + "</li>"
        for flag in report["flags"]
    ) or '<p class="note">Флагов нет: недостаточно данных для выводов.</p>'
    sources = "".join(
        f"<li>{escape(source['name'])} — {SOURCE_STATE[source['state']]}"
        + (f" ({escape(source['note'])})" if source["note"] else "")
        + "</li>"
        for source in report["sources"]
    )
    sections = "".join(
        f"<h2>{escape(section['title'])}</h2>" + "".join(_part_html(part) for part in section["parts"])
        for section in report["sections"]
    )
    rules = "".join(f"<li>{escape(rule)}</li>" for rule in report["rules"])
    hint = f'<p>{escape(report["risk_hint"])}</p>' if report["risk_hint"] else ""
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Сводка по атлету: {escape(report['athlete'])}</title>
<style>{STYLE}</style>
</head>
<body>
<main>
<h1>Сводка по атлету: {escape(report['athlete'])}</h1>
<p class="meta">{escape(_period_line(report))}</p>

<h2>Вывод</h2>
<div class="card">
<p class="headline">{escape(report['headline'])}</p>
{hint}
<ul class="flags">{flags}</ul>
</div>

<h2>Источники</h2>
<ul>{sources}</ul>

{sections}
<h2>По каким правилам сделан вывод</h2>
<ol class="rules">{rules}</ol>

<footer>Отчёт собран по выгрузкам из папки <code>{escape(report['folder'])}</code>. Числа взяты из выгрузок, выводы сделаны по правилам выше.</footer>
</main>
</body>
</html>
"""
