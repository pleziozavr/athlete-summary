"""Русская справка и русские ошибки параметров командной строки.

Стандартный argparse печатает их по-английски: «usage:», «positional arguments»,
«the following arguments are required». Здесь его словарь подменён русскими
фразами, а Parser печатает ошибку в формате проекта: строка использования
и «Ошибка аргументов: …».
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

# Ключи — фразы argparse до подстановки значений; в разных версиях Python у одной
# фразы могут быть позиционные (%s) или именованные (%(type)s) подстановки.
PHRASES = {
    "usage: ": "использование: ",
    "options": "параметры",
    "optional arguments": "параметры",       # так секция называлась до Python 3.10
    "positional arguments": "обязательные параметры",
    "subcommands": "подкоманды",
    "show this help message and exit": "показать справку и выйти",
    "the following arguments are required: %s": "не указан обязательный параметр: %s",
    "argument %s: %s": "параметр %s: %s",
    "argument %(argument_name)s: %(message)s": "параметр %(argument_name)s: %(message)s",
    "invalid %s value: %r": "недопустимое значение (%s): %r",
    "invalid %(type)s value: %(value)r": "недопустимое значение (%(type)s): %(value)r",
    "invalid choice: %r (choose from %s)": "нет такого значения: %r (возможно: %s)",
    "invalid choice: %(value)r (choose from %(choices)s)": "нет такого значения: %(value)r (возможно: %(choices)s)",
    "unrecognized arguments: %s": "неизвестные параметры: %s",
    "expected one argument": "нужно одно значение",
    "ignored explicit argument %r": "лишнее значение: %r",
    "ambiguous option: %s could match %s": "неоднозначное сокращение: %s может означать %s",
    "ambiguous option: %(option)s could match %(matches)s":
        "неоднозначное сокращение: %(option)s может означать %(matches)s",
    "no such option: %r": "нет такого параметра: %r",
    "%(prog)s: error: %(message)s\n": "%(prog)s: ошибка: %(message)s\n",
}


def translate(message: str) -> str:
    return PHRASES.get(message, message)


def whole(text: str) -> int:
    """Целое число для параметра вида --weeks: ошибка словами, а не «invalid int value»."""
    try:
        return int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"нужно целое число, а передано «{text}»") from None


class Parser(argparse.ArgumentParser):
    """Тот же ArgumentParser, но с русскими сообщениями и ошибкой в формате проекта."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        argparse._ = translate  # argparse обращается к словарю в момент печати сообщения
        super().__init__(*args, **kwargs)

    def error(self, message: str) -> None:  # noqa: D401 — сигнатура argparse
        if message.startswith("argument "):
            # В Python 3.9 приставку «argument …: …» argparse не переводит — правим здесь.
            message = "параметр " + message[len("argument "):]
        self.print_usage(sys.stderr)
        print(f"Ошибка аргументов: {message}", file=sys.stderr)
        sys.exit(2)
