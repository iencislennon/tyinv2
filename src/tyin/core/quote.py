"""Расчёт (Quote) — единственный источник цифр для пользователя.

Ключевое архитектурное решение проекта: LLM **не производит числа**. Она
получает готовый ``Quote`` и формулирует объяснение. После генерации
``NumericGuard`` извлекает из текста все числа и сверяет с
``Quote.allowed_numbers``; расхождение означает галлюцинацию и отправляет ответ
на регенерацию.

В legacy-версии цифры считались детерминированно, но затем передавались в
промпт, и итоговый текст писала модель без какой-либо сверки (AUDIT 2.7).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal

from tyin.core.apr import effective_rate, nominal_to_effective, usury_limit_exceeded
from tyin.core.money import HUNDRED, ZERO, to_tenge
from tyin.core.schedule import build_schedule
from tyin.core.types import DayCount, Fees, LoanTerms, Schedule


@dataclass(frozen=True, slots=True)
class Quote:
    """Полный детерминированный расчёт по одним условиям займа."""

    terms: LoanTerms
    schedule: Schedule
    gesv_pct: Decimal
    """ГЭСВ — главная цифра для сравнения офферов."""
    gesv_without_fees_pct: Decimal
    """ГЭСВ того же займа с обнулёнными комиссиями.

    База для атрибуции: считается той же конвенцией дисконтирования, что и
    основная ГЭСВ. Аналитическая ``nominal_to_effective`` для этого не годится —
    она даёт месячную капитализацию, а основной расчёт идёт на actual/365, и
    разница конвенций (десятые доли) маскируется под вклад комиссий.
    """

    nominal_floor_pct: Decimal
    """Аналитическая (1 + i/12)^12 − 1. Используется как проверка результата
    IRR, а не как база для атрибуции."""

    @property
    def monthly_payment(self) -> Decimal:
        """Ежемесячный платёж. Для дифференцированного — первый (наибольший)."""
        return self.schedule.first_payment

    @property
    def total_paid(self) -> Decimal:
        return self.schedule.total_paid

    @property
    def overpayment(self) -> Decimal:
        return self.schedule.overpayment

    @property
    def overpayment_pct(self) -> Decimal:
        """Переплата как доля тела займа — понятнее, чем абсолютная сумма."""
        return (self.overpayment / self.terms.principal * HUNDRED).quantize(
            Decimal("0.1")
        )

    @property
    def fee_cost_pct(self) -> Decimal:
        """Сколько процентных пунктов ГЭСВ добавили комиссии.

        Именно эта величина отвечает на вопрос «а сколько стоит сама комиссия»,
        который пользователь по рекламе банка задать не может.
        """
        return self.gesv_pct - self.gesv_without_fees_pct

    @property
    def exceeds_usury_limit(self) -> bool:
        return usury_limit_exceeded(self.gesv_pct)

    @property
    def allowed_numbers(self) -> frozenset[Decimal]:
        """Множество чисел, которые LLM разрешено называть.

        Включает все производные величины, которые может захотеть упомянуть
        советник, — иначе guard будет отклонять корректные ответы. Числа
        меньше 1000 и целые до 1000 (сроки, проценты, количество месяцев)
        проверяются guard'ом отдельно по своим правилам.
        """
        values: set[Decimal] = {
            self.terms.principal,
            Decimal(self.terms.months),
            self.terms.annual_rate_pct,
            self.gesv_pct,
            self.gesv_without_fees_pct,
            self.fee_cost_pct,
            self.monthly_payment,
            self.schedule.last_payment,
            self.total_paid,
            self.overpayment,
            self.overpayment_pct,
            self.schedule.total_interest,
            self.schedule.total_fees,
            self.schedule.upfront_fees,
            self.schedule.net_disbursed,
            to_tenge(self.overpayment / self.terms.months),
        }
        values.discard(ZERO)
        return frozenset(values)

    def as_prompt_context(self) -> dict[str, str]:
        """Плоский словарь для подстановки в промпт.

        Строки, а не числа: так в промпт попадает ровно то форматирование,
        которое затем ожидает увидеть guard.
        """
        return {
            "principal": f"{self.terms.principal:,.0f}".replace(",", " "),
            "months": str(self.terms.months),
            "nominal_rate": f"{self.terms.annual_rate_pct}",
            "gesv": f"{self.gesv_pct}",
            "gesv_without_fees": f"{self.gesv_without_fees_pct}",
            "fee_cost_pp": f"{self.fee_cost_pct}",
            "monthly_payment": f"{self.monthly_payment:,.0f}".replace(",", " "),
            "total_paid": f"{self.total_paid:,.0f}".replace(",", " "),
            "overpayment": f"{self.overpayment:,.0f}".replace(",", " "),
            "overpayment_pct": f"{self.overpayment_pct}",
            "net_disbursed": f"{self.schedule.net_disbursed:,.0f}".replace(",", " "),
            "payment_type": self.terms.payment_type.value,
        }


def build_quote(terms: LoanTerms, day_count: DayCount = DayCount.ACTUAL_365) -> Quote:
    """Посчитать всё по условиям займа."""
    schedule = build_schedule(terms)
    gesv = effective_rate(schedule, day_count)

    if terms.fees.is_empty():
        # Второй прогон IRR не нужен и, что важнее, дал бы тот же результат:
        # база совпадает с самой ГЭСВ.
        gesv_clean = gesv
    else:
        clean_terms = replace(terms, fees=Fees())
        gesv_clean = effective_rate(build_schedule(clean_terms), day_count)

    return Quote(
        terms=terms,
        schedule=schedule,
        gesv_pct=gesv,
        gesv_without_fees_pct=gesv_clean,
        nominal_floor_pct=nominal_to_effective(terms.annual_rate_pct),
    )
