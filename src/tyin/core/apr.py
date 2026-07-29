"""Расчёт ГЭСВ — годовой эффективной ставки вознаграждения.

Методика
-------
ГЭСВ по договору банковского займа определяется Правилами расчёта ГЭСВ
(постановление Правления НБ РК от 27.08.2018 № 197, п. 5). Математически это
внутренняя норма доходности (IRR) денежного потока между банком и заёмщиком:
ищется такая годовая ставка ``r``, при которой дисконтированная сумма всех
платежей заёмщика равна фактически полученной им сумме::

    n
    Σ   Пⱼ · (1 + r)^(−tⱼ / 365)  =  S − K
    j=1

где ``Пⱼ`` — платёж (тело + вознаграждение + обязательные комиссии), ``tⱼ`` —
число дней от выдачи до платежа, ``S`` — сумма займа, ``K`` — комиссии,
удержанные при выдаче.

Из этого следуют два свойства, которые часто удивляют:

* ГЭСВ **всегда выше** номинальной ставки при аннуитете, даже без комиссий:
  вознаграждение начисляется 12 раз в год, то есть капитализируется.
  10% номинальных → 10.47% ГЭСВ.
* Комиссия, удержанная при выдаче, повышает ГЭСВ сильнее, чем такая же сумма,
  размазанная по платежам: заёмщик получил меньше, а отдаёт столько же.

Калибровка
----------
Модель сверена с публикуемыми банками парами «номинал → ГЭСВ»; эталон —
программа «7-20-25» Halyk Bank, где при ставке 7% без комиссий банк указывает
ГЭСВ от 7,24%, а модель даёт 7,23%. См. ``tests/test_apr_calibration.py``.

Точный текст п. 5 следует получить с adilet.zan.kz и приложить к ADR-0003:
сайт закрывает автоматический доступ, и опираться на пересказы в статьях для
регуляторно значимой величины неправильно. Расхождения ожидаются в сотых долях
процента и касаются трактовки day-count, не сути метода.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from tyin.core.money import DAYS_IN_YEAR, HUNDRED, ZERO, year_fraction
from tyin.core.types import DayCount, Schedule

_TOLERANCE = 1e-12
_MAX_ITERATIONS = 200
_UPPER_BOUND = 1_000.0
"""Верхняя граница поиска: 100 000% годовых. ГК РК ограничивает ГЭСВ 100%, но
движок должен уметь посчитать и запредельный оффер, чтобы показать, что он
запредельный, а не упасть."""

_RATE_PRECISION = Decimal("0.01")
"""ГЭСВ публикуется с двумя знаками после запятой."""


class APRNotConverged(RuntimeError):
    """Поток платежей не имеет экономически осмысленной IRR."""


def cash_flows(
    schedule: Schedule, day_count: DayCount = DayCount.ACTUAL_365
) -> list[tuple[Decimal, Decimal]]:
    """Денежный поток заёмщика как ``[(доля года, сумма)]``.

    Положительная сумма — деньги получены заёмщиком, отрицательная — уплачены.
    """
    terms = schedule.terms
    use_dates = day_count is DayCount.ACTUAL_365 and terms.disbursed_on is not None

    flows: list[tuple[Decimal, Decimal]] = [(ZERO, schedule.net_disbursed)]

    for row in schedule.rows:
        if use_dates:
            assert terms.disbursed_on is not None and row.due_on is not None
            t = year_fraction(terms.disbursed_on, row.due_on)
        else:
            t = Decimal(row.number) / Decimal(12)
        flows.append((t, -row.total_due))

    return flows


def _net_present_value(flows: list[tuple[float, float]], rate: float) -> float:
    return sum(amount / (1.0 + rate) ** t for t, amount in flows)


def effective_rate(
    schedule: Schedule, day_count: DayCount = DayCount.ACTUAL_365
) -> Decimal:
    """ГЭСВ в процентах годовых, округлённая до двух знаков.

    Решение ищется бисекцией, а не методом Ньютона: NPV денежного потока займа
    строго **возрастает** по ставке (при t=0 стоит положительная выдача, все
    последующие потоки отрицательны и обесцениваются при росте ``r``), поэтому
    корень единственный и бисекция сходится всегда. Ньютон на длинных графиках
    с околонулевой ставкой уходит в расходимость. Скорость здесь не важна:
    ~50 итераций на вызов.
    """
    exact = _solve(schedule, day_count)
    return (exact * HUNDRED).quantize(_RATE_PRECISION, rounding=ROUND_HALF_UP)


def _solve(schedule: Schedule, day_count: DayCount) -> Decimal:
    flows = [(float(t), float(amount)) for t, amount in cash_flows(schedule, day_count)]

    # NPV при нулевой ставке — это просто «получил минус отдал».
    npv_at_zero = _net_present_value(flows, 0.0)

    # Беспроцентная рассрочка без комиссий: заёмщик отдаёт ровно столько,
    # сколько получил. ГЭСВ равна нулю, и бисекции нечего искать.
    if abs(npv_at_zero) < 0.005:
        return ZERO

    if npv_at_zero < 0:
        # Обычный заём: отдаёт больше, чем получил → ставка положительна.
        low, high = 0.0, _UPPER_BOUND
    else:
        # Отдаёт меньше, чем получил: субсидированный заём с отрицательной
        # эффективной ставкой. Ищем влево от нуля.
        low, high = -0.9999, 0.0

    npv_low = _net_present_value(flows, low)
    npv_high = _net_present_value(flows, high)
    if npv_low > 0 or npv_high < 0:
        raise APRNotConverged(
            "не удалось локализовать корень: поток платежей не соответствует "
            f"договору займа (NPV на границах: {npv_low:.4g}, {npv_high:.4g})"
        )

    for _ in range(_MAX_ITERATIONS):
        mid = (low + high) / 2.0
        npv_mid = _net_present_value(flows, mid)
        if abs(npv_mid) < _TOLERANCE or (high - low) < 1e-14:
            return Decimal(repr(mid))
        # NPV возрастает по ставке: отрицательное значение означает,
        # что истинная ставка выше середины.
        if npv_mid < 0:
            low = mid
        else:
            high = mid

    raise APRNotConverged(f"не сошлось за {_MAX_ITERATIONS} итераций")


def nominal_to_effective(annual_rate_pct: Decimal) -> Decimal:
    """Эффективная ставка при 12 капитализациях в год, без комиссий.

    Аналитическая формула ``(1 + i/12)^12 − 1`` — нижняя граница ГЭСВ для
    аннуитета. Используется как быстрая проверка результата IRR.
    """
    i = annual_rate_pct / HUNDRED / Decimal(12)
    return (((1 + i) ** 12 - 1) * HUNDRED).quantize(
        _RATE_PRECISION, rounding=ROUND_HALF_UP
    )


def usury_limit_exceeded(gesv_pct: Decimal) -> bool:
    """Превышает ли ГЭСВ потолок ст. 725-1 ГК РК (100% годовых)."""
    return gesv_pct > HUNDRED


__all__ = [
    "APRNotConverged",
    "DAYS_IN_YEAR",
    "cash_flows",
    "effective_rate",
    "nominal_to_effective",
    "usury_limit_exceeded",
]
