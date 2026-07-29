"""Типы предметной области.

Все структуры иммутабельны (``frozen=True``): условия займа, попавшие в расчёт,
не должны меняться после того, как на них сослался прогон агента. Это то же
требование, что и bitemporal-хранение офферов, только на уровне процесса.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import StrEnum

from tyin.core.money import ZERO

MAX_NOMINAL_RATE_PCT = Decimal("400")
"""Верхняя граница домена номинальной ставки, см. LoanTerms.__post_init__."""


class PaymentType(StrEnum):
    """Метод погашения."""

    ANNUITY = "annuity"
    """Аннуитет: равный платёж, проценты «съедают» начало срока."""

    DIFFERENTIATED = "differentiated"
    """Дифференцированный: равное тело долга, убывающий платёж."""


class DayCount(StrEnum):
    """Конвенция дисконтирования при расчёте ГЭСВ."""

    ACTUAL_365 = "actual/365"
    """Фактические даты платежей. Основная методика."""

    MONTHLY = "monthly"
    """Равные месячные периоды. Даёт результат на сотые доли выше;
    используется для сверки и как fallback, когда дата выдачи неизвестна."""


@dataclass(frozen=True, slots=True)
class Fees:
    """Комиссии и обязательные платежи, включаемые в ГЭСВ.

    Включаются только обязательные платежи. Добровольная страховка, от которой
    заёмщик может отказаться без изменения условий, в ГЭСВ не входит — за это
    отвечает вызывающая сторона, здесь считается всё переданное.
    """

    origination_pct: Decimal = ZERO
    """Комиссия за организацию займа, % от суммы, удерживается при выдаче."""

    origination_fixed: Decimal = ZERO
    """Фиксированная комиссия при выдаче, тенге."""

    insurance_upfront_pct: Decimal = ZERO
    """Единовременная страховая премия, % от суммы."""

    monthly_fixed: Decimal = ZERO
    """Ежемесячная комиссия за обслуживание, тенге."""

    monthly_pct_of_principal: Decimal = ZERO
    """Ежемесячный платёж, % от первоначальной суммы (личное страхование)."""

    def is_empty(self) -> bool:
        return all(
            v == ZERO
            for v in (
                self.origination_pct,
                self.origination_fixed,
                self.insurance_upfront_pct,
                self.monthly_fixed,
                self.monthly_pct_of_principal,
            )
        )


@dataclass(frozen=True, slots=True)
class LoanTerms:
    """Полные условия займа — вход детерминированного движка."""

    principal: Decimal
    annual_rate_pct: Decimal
    months: int
    payment_type: PaymentType = PaymentType.ANNUITY
    fees: Fees = field(default_factory=Fees)
    disbursed_on: date | None = None
    """Дата выдачи. Нужна только для actual/365; без неё используется MONTHLY."""

    def __post_init__(self) -> None:
        if self.principal <= 0:
            raise ValueError("сумма займа должна быть положительной")
        if self.annual_rate_pct < 0:
            raise ValueError("ставка не может быть отрицательной")
        if self.months < 1:
            raise ValueError("срок должен быть не менее одного месяца")
        if self.months > 480:
            raise ValueError("срок свыше 40 лет не встречается на рынке РК")
        if self.annual_rate_pct > MAX_NOMINAL_RATE_PCT:
            # Потолок домена, а не регуляторный лимит. ГК РК ограничивает
            # ГЭСВ 100% годовых, для краткосрочных микрозаймов действует 179%.
            # Всё, что выше 400% номинальных, — это ошибка ввода или парсинга,
            # и считать по таким условиям график бессмысленно.
            raise ValueError(
                f"ставка {self.annual_rate_pct}% выходит за пределы рынка РК: "
                f"проверьте единицы измерения (возможно, указана дневная ставка)"
            )


@dataclass(frozen=True, slots=True)
class ScheduleRow:
    """Строка графика погашения."""

    number: int
    due_on: date | None
    payment: Decimal
    """Платёж по займу без комиссий."""
    interest: Decimal
    principal_part: Decimal
    fees: Decimal
    """Комиссии периода — платятся сверх ``payment``."""
    balance_after: Decimal

    @property
    def total_due(self) -> Decimal:
        """Сколько заёмщик фактически отдаёт в этом месяце."""
        return self.payment + self.fees


@dataclass(frozen=True, slots=True)
class Schedule:
    """График погашения целиком."""

    terms: LoanTerms
    rows: tuple[ScheduleRow, ...]
    upfront_fees: Decimal
    """Комиссии, удержанные при выдаче."""

    @property
    def total_interest(self) -> Decimal:
        return sum((r.interest for r in self.rows), start=ZERO)

    @property
    def total_fees(self) -> Decimal:
        return sum((r.fees for r in self.rows), start=ZERO) + self.upfront_fees

    @property
    def total_paid(self) -> Decimal:
        """Всё, что заёмщик отдаёт за срок, включая удержанное при выдаче."""
        return sum((r.total_due for r in self.rows), start=ZERO) + self.upfront_fees

    @property
    def overpayment(self) -> Decimal:
        """Переплата: сколько сверх полученного на руки."""
        return self.total_paid - self.terms.principal

    @property
    def net_disbursed(self) -> Decimal:
        """Сумма на руки после удержания комиссий при выдаче."""
        return self.terms.principal - self.upfront_fees

    @property
    def first_payment(self) -> Decimal:
        return self.rows[0].total_due

    @property
    def last_payment(self) -> Decimal:
        return self.rows[-1].total_due

    @property
    def is_equal_payment(self) -> bool:
        """Все платежи равны (с точностью до корректировки последнего)."""
        amounts = {r.total_due for r in self.rows[:-1]}
        return len(amounts) <= 1
