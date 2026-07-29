"""Денежная арифметика.

Единственное место в проекте, где определены правила округления. Все суммы —
``Decimal``; ``float`` для денег в кодовой базе запрещён (см. ADR-0002).

Тенге не имеет разменной единицы в обороте банковских платежей: график
погашения всегда в целых тенге. Промежуточные величины (проценты за период)
считаются с полной точностью и квантуются только на границе — при формировании
строки графика.
"""

from __future__ import annotations

import calendar
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, getcontext, localcontext
from typing import Final

# 28 знаков по умолчанию мало для 300-месячных графиков с накоплением:
# берём запас, квантование всё равно явное.
getcontext().prec = 50

TENGE: Final = Decimal("1")
"""Шаг квантования платежа — один тенге."""

PRECISE: Final = Decimal("0.00000001")
"""Шаг для промежуточных величин, которые нужно сравнивать в тестах."""

ZERO: Final = Decimal("0")

HUNDRED: Final = Decimal("100")

MONTHS_IN_YEAR: Final = Decimal("12")

DAYS_IN_YEAR: Final = Decimal("365")
"""Day-count конвенция actual/365, как в правилах расчёта ГЭСВ."""


def money(value: str | int | Decimal) -> Decimal:
    """Сконструировать денежную величину.

    Принимает только точные представления. ``float`` отклоняется намеренно:
    ``Decimal(0.1)`` даёт 0.1000000000000000055511151231257827, и такие
    значения, размноженные по 300 платежам, дают расхождение с графиком банка.
    """
    if isinstance(value, float):  # pragma: no cover - защита от неверного вызова
        raise TypeError(
            "float недопустим для денежных величин: передайте str или Decimal"
        )
    return Decimal(value)


def to_tenge(value: Decimal) -> Decimal:
    """Округлить до целого тенге (half-up, как в банковской практике РК)."""
    return value.quantize(TENGE, rounding=ROUND_HALF_UP)


def pct(value: Decimal) -> Decimal:
    """Проценты → доля: 21.5 → 0.215."""
    return value / HUNDRED


def monthly_rate(annual_rate_pct: Decimal) -> Decimal:
    """Месячная ставка из годовой номинальной.

    Используется простое деление на 12 — именно так банки РК начисляют
    вознаграждение по аннуитету, и именно поэтому ГЭСВ оказывается выше
    номинальной ставки: 12 капитализаций за год.
    """
    with localcontext() as ctx:
        ctx.prec = 50
        return pct(annual_rate_pct) / MONTHS_IN_YEAR


def add_months(anchor: date, count: int) -> date:
    """Прибавить месяцы, прижимая день к последнему числу короткого месяца.

    Выдача 31 января → платёж 28 (29) февраля → 31 марта. Так же ведут себя
    графики банков; наивное ``timedelta(days=30)`` даёт расхождение по датам и,
    как следствие, по ГЭСВ на actual/365.
    """
    total = anchor.month - 1 + count
    year = anchor.year + total // 12
    month = total % 12 + 1
    day = min(anchor.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def year_fraction(start: date, end: date) -> Decimal:
    """Доля года между датами по actual/365."""
    return Decimal((end - start).days) / DAYS_IN_YEAR
