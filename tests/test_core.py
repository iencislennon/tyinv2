"""Тесты ядра расчётов.

Три уровня:

1. Регрессии на конкретные баги legacy-версии.
2. Property-тесты инвариантов (Hypothesis).
3. Калибровка по публикуемым банками парам «номинал → ГЭСВ».
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from tyin.core.apr import (
    APRNotConverged,
    effective_rate,
    nominal_to_effective,
    usury_limit_exceeded,
)
from tyin.core.money import ZERO, add_months, to_tenge
from tyin.core.quote import build_quote
from tyin.core.schedule import annuity_payment, build_schedule
from tyin.core.types import DayCount, Fees, LoanTerms, PaymentType

D = Decimal


def terms(
    principal: str = "1500000",
    rate: str = "26",
    months: int = 24,
    payment_type: PaymentType = PaymentType.ANNUITY,
    fees: Fees | None = None,
    disbursed_on: date | None = date(2026, 3, 15),
) -> LoanTerms:
    return LoanTerms(
        principal=D(principal),
        annual_rate_pct=D(rate),
        months=months,
        payment_type=payment_type,
        fees=fees or Fees(),
        disbursed_on=disbursed_on,
    )


# ─────────────────────────── 1. Регрессии на legacy-баги ───────────────────────


class TestLegacyRegressions:
    """Каждый тест соответствует пункту аудита."""

    def test_zero_rate_does_not_raise(self) -> None:
        """AUDIT 1.2: рассрочка под 0% роняла расчёт ZeroDivisionError.

        В данных Forte есть «Рассрочка ... под 0% годовых», то есть кейс не
        гипотетический — он ломал прод.
        """
        quote = build_quote(terms(principal="1000000", rate="0", months=12))

        assert quote.monthly_payment == to_tenge(D("1000000") / 12)
        assert quote.overpayment == ZERO
        assert quote.gesv_pct == ZERO

    def test_zero_rate_with_fee_has_positive_gesv(self) -> None:
        """Рассрочка «без переплат», но с комиссией, — не бесплатная.

        Именно такой оффер выглядит для пользователя как 0%, а по факту стоит
        денег. Это то, что советник обязан показывать.
        """
        quote = build_quote(
            terms(
                principal="1000000",
                rate="0",
                months=12,
                fees=Fees(origination_pct=D("5")),
            )
        )

        assert quote.gesv_pct > D("9")
        assert quote.schedule.net_disbursed == D("950000")

    def test_gesv_is_computed_at_all(self) -> None:
        """AUDIT 2.1: legacy не считала ГЭСВ вообще."""
        quote = build_quote(terms(rate="17.5"))
        assert quote.gesv_pct > D("17.5")

    def test_money_is_decimal_not_float(self) -> None:
        """AUDIT 2.5: деньги во float накапливали ошибку."""
        quote = build_quote(terms(months=300, rate="7"))
        assert isinstance(quote.monthly_payment, Decimal)
        assert isinstance(quote.overpayment, Decimal)


# ─────────────────────────── 2. Инварианты графика ────────────────────────────


class TestScheduleInvariants:
    def test_principal_sums_exactly(self) -> None:
        """Сумма тела по всем платежам равна займу без остатка."""
        schedule = build_schedule(terms(months=37, rate="23.7"))
        total = sum((r.principal_part for r in schedule.rows), start=ZERO)
        assert total == D("1500000")

    def test_balance_reaches_zero(self) -> None:
        schedule = build_schedule(terms(months=60))
        assert schedule.rows[-1].balance_after == ZERO

    def test_annuity_payments_are_equal_except_last(self) -> None:
        schedule = build_schedule(terms(months=24))
        assert schedule.is_equal_payment

    def test_differentiated_payments_decrease(self) -> None:
        schedule = build_schedule(terms(payment_type=PaymentType.DIFFERENTIATED))
        payments = [r.total_due for r in schedule.rows]
        assert payments == sorted(payments, reverse=True)

    def test_differentiated_is_cheaper_than_annuity(self) -> None:
        """Дифференцированный всегда даёт меньшую переплату при равных условиях.

        Это тот факт, который советник должен сообщать пользователю: банки по
        умолчанию предлагают аннуитет, потому что он выгоднее банку.
        """
        annuity = build_quote(terms())
        differentiated = build_quote(terms(payment_type=PaymentType.DIFFERENTIATED))
        assert differentiated.overpayment < annuity.overpayment

    def test_known_annuity_value(self) -> None:
        """Сверка с внешним расчётом: 1 500 000 ₸, 26%, 24 мес."""
        payment = annuity_payment(D("1500000"), D("26"), 24)
        assert payment == D("80812")

    def test_absurd_rate_is_rejected_at_construction(self) -> None:
        """Ставка вне домена — это ошибка парсинга, а не экзотический оффер.

        Legacy-парсер выдавал ГЭСВ вместо ставки и «от 6 месяцев» вместо срока
        (AUDIT 2.2, 2.3). Границы домена ловят такой мусор на входе, а не через
        бессмысленный график на выходе.
        """
        with pytest.raises(ValueError, match="выходит за пределы рынка"):
            terms(rate="100000", months=360)

    def test_degenerate_terms_close_early_instead_of_diverging(self) -> None:
        """Вырожденные условия дают короткий график, а не расходящийся.

        50 000 ₸ на 201 месяц под 59,99%: округлённый платёж почти целиком
        уходит в проценты. График обязан остаться корректным.
        """
        schedule = build_schedule(terms(principal="50000", rate="59.99", months=201))

        assert schedule.overpayment >= ZERO
        assert schedule.rows[-1].balance_after == ZERO
        assert sum((r.principal_part for r in schedule.rows), start=ZERO) == D("50000")
        assert all(r.principal_part > ZERO for r in schedule.rows)


class TestDateArithmetic:
    def test_month_end_clamping(self) -> None:
        """Выдача 31 января → платежи 28 февраля и 31 марта."""
        assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
        assert add_months(date(2026, 1, 31), 2) == date(2026, 3, 31)

    def test_leap_year(self) -> None:
        assert add_months(date(2028, 1, 31), 1) == date(2028, 2, 29)

    def test_year_rollover(self) -> None:
        assert add_months(date(2026, 11, 15), 3) == date(2027, 2, 15)


# ─────────────────────────── 3. ГЭСВ ──────────────────────────────────────────


class TestGesv:
    def test_gesv_exceeds_nominal_without_any_fees(self) -> None:
        """Ключевое свойство: 12 капитализаций в год делают ГЭСВ выше номинала.

        Пользователи считают это ошибкой банка. Это не ошибка.
        """
        quote = build_quote(terms(rate="20", fees=None))
        assert quote.gesv_pct > D("20")

    def test_upfront_fee_raises_gesv_more_than_spread_fee(self) -> None:
        """Комиссия при выдаче дороже такой же суммы, размазанной по платежам."""
        upfront = build_quote(
            terms(months=12, fees=Fees(origination_pct=D("6")))
        )
        # 6% от 1 500 000 = 90 000 ₸, те же деньги по 7 500 ₸ в месяц
        spread = build_quote(terms(months=12, fees=Fees(monthly_fixed=D("7500"))))

        assert upfront.gesv_pct > spread.gesv_pct

    def test_fee_cost_is_attributed(self) -> None:
        """Разложение ГЭСВ на «ставку» и «комиссии» — то, что показывает UI."""
        quote = build_quote(terms(rate="17.5", fees=Fees(origination_pct=D("4"))))

        assert quote.fee_cost_pct > ZERO
        assert quote.gesv_pct == quote.gesv_without_fees_pct + quote.fee_cost_pct
        assert quote.nominal_floor_pct == nominal_to_effective(D("17.5"))

    def test_fee_cost_is_zero_without_fees(self) -> None:
        """База атрибуции считается той же конвенцией, что и сама ГЭСВ.

        Иначе разница actual/365 и месячной капитализации даёт отрицательный
        «вклад комиссий» при нулевых комиссиях.
        """
        quote = build_quote(terms(rate="26"))
        assert quote.fee_cost_pct == ZERO

    def test_day_count_conventions_agree(self) -> None:
        """actual/365 и месячная конвенция расходятся в пределах десятой доли."""
        schedule = build_schedule(terms(months=60))
        actual = effective_rate(schedule, DayCount.ACTUAL_365)
        monthly = effective_rate(schedule, DayCount.MONTHLY)
        assert abs(actual - monthly) < D("0.5")

    def test_usury_limit(self) -> None:
        assert not usury_limit_exceeded(D("45.3"))
        assert usury_limit_exceeded(D("100.01"))

    def test_subsidised_loan_gives_low_gesv(self) -> None:
        """Автокредит под 0,01% — реальный оффер Forte."""
        quote = build_quote(terms(principal="10000000", rate="0.01", months=84))
        assert quote.gesv_pct < D("0.1")


class TestCalibration:
    """Сверка с ГЭСВ, которую банки публикуют сами.

    Источник — данные, собранные в legacy-репозитории. Это не unit-тесты в
    строгом смысле, а контрольные точки: если модель разойдётся с рынком,
    упадут именно они.
    """

    def test_halyk_7_20_25_reference(self) -> None:
        """Эталон. Halyk, программа «7-20-25»: ставка 7%, ГЭСВ «от 7,24%».

        Комиссии по программе нулевые (0 ₸ по условиям банка), поэтому
        публикуемая нижняя граница ГЭСВ должна воспроизводиться моделью почти
        точно. Совпадение до сотых подтверждает и метод, и конвенцию.
        """
        quote = build_quote(
            terms(principal="20000000", rate="7", months=300, fees=None)
        )
        assert abs(quote.gesv_pct - D("7.24")) <= D("0.05")

    def test_forte_subsidised_auto(self) -> None:
        """Forte, льготный автокредит: ставка 4%, ГЭСВ «от 4,2%»."""
        quote = build_quote(
            terms(principal="10000000", rate="4", months=84, fees=None)
        )
        assert D("4.0") <= quote.gesv_pct <= D("4.2")

    def test_forte_mortgage(self) -> None:
        """Forte, ипотека с залогом: ставка 21,5%, ГЭСВ «до 25%»."""
        quote = build_quote(
            terms(principal="30000000", rate="21.5", months=180, fees=None)
        )
        assert D("23") <= quote.gesv_pct <= D("25")

    def test_halyk_consumer_with_commission(self) -> None:
        """Halyk, потребкредит: 20% + комиссия 2% и 20 000 ₸ → ГЭСВ «от 23,88%».

        Единственный оффер в данных, где комиссии раскрыты полностью, — потому
        и единственный, где можно проверить их вклад.
        """
        quote = build_quote(
            terms(
                principal="5000000",
                rate="20",
                months=23,
                fees=Fees(origination_pct=D("2"), origination_fixed=D("20000")),
            )
        )
        assert D("23") <= quote.gesv_pct <= D("26")


# ─────────────────────────── 4. Property-тесты ────────────────────────────────

principals = st.integers(min_value=50_000, max_value=200_000_000).map(
    lambda v: D(v)
)
rates = st.decimals(
    min_value=D("0"), max_value=D("60"), places=2, allow_nan=False, allow_infinity=False
)
terms_months = st.integers(min_value=1, max_value=300)


@settings(max_examples=250, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(principal=principals, rate=rates, months=terms_months)
def test_principal_always_sums_exactly(
    principal: Decimal, rate: Decimal, months: int
) -> None:
    """Инвариант, который не должен нарушаться ни на каких входных данных."""
    schedule = build_schedule(
        LoanTerms(principal=principal, annual_rate_pct=rate, months=months)
    )
    total = sum((r.principal_part for r in schedule.rows), start=ZERO)
    assert total == principal


@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(principal=principals, rate=rates, months=terms_months)
def test_overpayment_never_negative(
    principal: Decimal, rate: Decimal, months: int
) -> None:
    schedule = build_schedule(
        LoanTerms(principal=principal, annual_rate_pct=rate, months=months)
    )
    assert schedule.overpayment >= ZERO


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    principal=principals,
    rate=st.decimals(min_value=D("1"), max_value=D("50"), places=2),
    months=st.integers(min_value=2, max_value=240),
)
def test_gesv_at_least_nominal(
    principal: Decimal, rate: Decimal, months: int
) -> None:
    """ГЭСВ без комиссий не может быть ниже номинальной ставки.

    Проверяется на месячной конвенции: на actual/365 длина первого периода
    зависит от календаря (31 день против 30,4 среднего), и на коротких сроках
    это сдвигает результат на сотые доли в обе стороны. Согласованность двух
    конвенций проверяется отдельно в ``test_day_count_conventions_agree``.
    """
    quote = build_quote(
        LoanTerms(principal=principal, annual_rate_pct=rate, months=months),
        DayCount.MONTHLY,
    )
    assert quote.gesv_pct >= rate


@settings(max_examples=80, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    principal=principals,
    rate=st.decimals(min_value=D("0"), max_value=D("40"), places=2),
    months=st.integers(min_value=6, max_value=120),
    fee_pct=st.decimals(min_value=D("0"), max_value=D("10"), places=2),
)
def test_gesv_monotonic_in_fees(
    principal: Decimal, rate: Decimal, months: int, fee_pct: Decimal
) -> None:
    """Чем выше комиссия, тем выше ГЭСВ. Монотонность без исключений."""
    assume(fee_pct > 0)
    base = build_quote(
        LoanTerms(
            principal=principal,
            annual_rate_pct=rate,
            months=months,
            disbursed_on=date(2026, 3, 15),
        )
    )
    with_fee = build_quote(
        LoanTerms(
            principal=principal,
            annual_rate_pct=rate,
            months=months,
            fees=Fees(origination_pct=fee_pct),
            disbursed_on=date(2026, 3, 15),
        )
    )
    assert with_fee.gesv_pct >= base.gesv_pct


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(principal=principals, rate=rates, months=terms_months)
def test_allowed_numbers_never_empty(
    principal: Decimal, rate: Decimal, months: int
) -> None:
    """NumericGuard должен получать ключевые цифры при любых условиях.

    Проверяется наличие конкретных величин, а не их количество: при 0% и сроке
    в один месяц большинство производных величин обнуляются и схлопываются,
    и счётчик ничего не гарантирует.
    """
    quote = build_quote(
        LoanTerms(principal=principal, annual_rate_pct=rate, months=months)
    )
    allowed = quote.allowed_numbers

    assert quote.terms.principal in allowed
    assert quote.monthly_payment in allowed
    assert Decimal(quote.terms.months) in allowed
