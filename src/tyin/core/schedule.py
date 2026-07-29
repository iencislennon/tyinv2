"""Построение графика погашения.

Инвариант, который проверяется property-тестами: сумма всех ``principal_part``
равна телу займа **точно**, без остатка в тиынах. Достигается корректировкой
последнего платежа — так же поступают банки.
"""

from __future__ import annotations

from decimal import Decimal

from tyin.core.money import (
    HUNDRED,
    ZERO,
    add_months,
    monthly_rate,
    to_tenge,
)
from tyin.core.types import Fees, LoanTerms, PaymentType, Schedule, ScheduleRow


def _upfront_fees(principal: Decimal, fees: Fees) -> Decimal:
    return to_tenge(
        principal * fees.origination_pct / HUNDRED
        + principal * fees.insurance_upfront_pct / HUNDRED
        + fees.origination_fixed
    )


def _monthly_fees(principal: Decimal, fees: Fees) -> Decimal:
    return to_tenge(
        fees.monthly_fixed + principal * fees.monthly_pct_of_principal / HUNDRED
    )


def annuity_payment(principal: Decimal, annual_rate_pct: Decimal, months: int) -> Decimal:
    """Аннуитетный платёж.

    При нулевой ставке формула ``P·r·(1+r)^n / ((1+r)^n − 1)`` даёт 0/0 —
    именно на этом падала legacy-версия (см. AUDIT 1.2), потому что на рынке РК
    рассрочка под 0% встречается постоянно. Здесь нулевая ставка обрабатывается
    как предельный случай: платёж равен телу, разделённому на срок.
    """
    if annual_rate_pct == ZERO:
        return to_tenge(principal / months)

    r = monthly_rate(annual_rate_pct)
    growth = (1 + r) ** months
    return to_tenge(principal * r * growth / (growth - 1))


def build_schedule(terms: LoanTerms) -> Schedule:
    """Построить полный график по условиям займа."""
    if terms.payment_type is PaymentType.ANNUITY:
        rows = _annuity_rows(terms)
    else:
        rows = _differentiated_rows(terms)

    return Schedule(
        terms=terms,
        rows=tuple(rows),
        upfront_fees=_upfront_fees(terms.principal, terms.fees),
    )


def _due_date(terms: LoanTerms, number: int):
    if terms.disbursed_on is None:
        return None
    return add_months(terms.disbursed_on, number)


def _annuity_rows(terms: LoanTerms) -> list[ScheduleRow]:
    r = monthly_rate(terms.annual_rate_pct)
    payment = annuity_payment(terms.principal, terms.annual_rate_pct, terms.months)
    period_fees = _monthly_fees(terms.principal, terms.fees)

    # Точный аннуитетный платёж всегда строго больше процентов первого периода,
    # но после квантования до тенге разница может обнулиться (малая сумма +
    # длинный срок + высокая ставка). Тогда тело долга не убывает и график
    # уходит в бесконечность. Банки решают это округлением платежа вверх;
    # излишек забирает уменьшенный последний платёж.
    first_interest = to_tenge(terms.principal * r)
    if payment <= first_interest:
        payment = first_interest + 1

    balance = terms.principal
    rows: list[ScheduleRow] = []

    for n in range(1, terms.months + 1):
        interest = to_tenge(balance * r)
        scheduled_principal = payment - interest

        # Закрываем заём, если это последний период по договору или если
        # округлённый платёж перекрывает остаток. Второе возможно на
        # вырожденных условиях (малая сумма, длинный срок, высокая ставка):
        # без ограничения остаток уходит в минус, проценты становятся
        # отрицательными и график расходится.
        if n == terms.months or scheduled_principal >= balance:
            principal_part = balance
            actual_payment = balance + interest
        else:
            principal_part = scheduled_principal
            actual_payment = payment

        balance -= principal_part
        rows.append(
            ScheduleRow(
                number=n,
                due_on=_due_date(terms, n),
                payment=actual_payment,
                interest=interest,
                principal_part=principal_part,
                fees=period_fees,
                balance_after=balance,
            )
        )

        if balance == ZERO:
            break

    return rows


def _differentiated_rows(terms: LoanTerms) -> list[ScheduleRow]:
    r = monthly_rate(terms.annual_rate_pct)
    base_principal = to_tenge(terms.principal / terms.months)
    period_fees = _monthly_fees(terms.principal, terms.fees)

    balance = terms.principal
    rows: list[ScheduleRow] = []

    for n in range(1, terms.months + 1):
        interest = to_tenge(balance * r)
        is_last = n == terms.months
        principal_part = balance if is_last else base_principal
        balance -= principal_part

        rows.append(
            ScheduleRow(
                number=n,
                due_on=_due_date(terms, n),
                payment=principal_part + interest,
                interest=interest,
                principal_part=principal_part,
                fees=period_fees,
                balance_after=balance,
            )
        )

    return rows
