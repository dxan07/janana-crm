"""Проверка ИИН Республики Казахстан и извлечение даты рождения и пола."""
import datetime

_W1 = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]
_W2 = [3, 4, 5, 6, 7, 8, 9, 10, 11, 1, 2]


def _checksum_ok(iin: str) -> bool:
    digits = [int(c) for c in iin]
    s = sum(d * w for d, w in zip(digits[:11], _W1)) % 11
    if s == 10:
        s = sum(d * w for d, w in zip(digits[:11], _W2)) % 11
        if s == 10:
            return False
    return s == digits[11]


def parse_iin(iin: str):
    """Вернуть (дата_рождения, пол 'M'/'F') или None, если ИИН некорректен."""
    if not iin or len(iin) != 12 or not iin.isdigit():
        return None
    if not _checksum_ok(iin):
        return None
    century_digit = int(iin[6])
    centuries = {1: 1800, 2: 1800, 3: 1900, 4: 1900, 5: 2000, 6: 2000}
    if century_digit not in centuries:
        return None
    year = centuries[century_digit] + int(iin[0:2])
    try:
        birth = datetime.date(year, int(iin[2:4]), int(iin[4:6]))
    except ValueError:
        return None
    gender = "M" if century_digit % 2 == 1 else "F"
    return birth, gender


def is_valid_iin(iin: str) -> bool:
    return parse_iin(iin) is not None
