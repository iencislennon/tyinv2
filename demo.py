"""Демонстрация: тот же запрос, что в тестах v1, — и что показывает v2."""
from datetime import date
from decimal import Decimal as D

from tyin.core.quote import build_quote
from tyin.core.types import Fees, LoanTerms, PaymentType

def show(title: str, terms: LoanTerms) -> None:
    q = build_quote(terms)
    print(f"\n{title}")
    print(f"  платёж         {q.monthly_payment:>12,.0f} ₸".replace(",", " "))
    print(f"  переплата      {q.overpayment:>12,.0f} ₸  ({q.overpayment_pct}% от тела)".replace(",", " "))
    print(f"  номинал        {terms.annual_rate_pct:>12}%")
    print(f"  ГЭСВ           {q.gesv_pct:>12}%   ← из них комиссии: {q.fee_cost_pct} п.п.")
    if q.exceeds_usury_limit:
        print("  ВНИМАНИЕ: ГЭСВ превышает лимит 100% (ст. 725-1 ГК РК)")

base = dict(principal=D("1500000"), months=24, disbursed_on=date(2026, 3, 15))

print("=" * 62)
print('Запрос из тестов v1: "Kaspi 1.5M на 24 мес под 26%"')
print("=" * 62)
print("\nv1 показывала: платёж 80 811,85 ₸, переплата 439 484,41 ₸. И всё.")

show("v2 — без комиссий:", LoanTerms(annual_rate_pct=D("26"), **base))
show("v2 — с комиссией за организацию 4% (типично для РК):",
     LoanTerms(annual_rate_pct=D("26"), fees=Fees(origination_pct=D("4")), **base))
show("v2 — дифференцированный вместо аннуитета:",
     LoanTerms(annual_rate_pct=D("26"), payment_type=PaymentType.DIFFERENTIATED, **base))

print("\n" + "=" * 62)
print("Кейс, на котором v1 падала: рассрочка 0%")
print("=" * 62)
show('"Рассрочка без переплат, 0% годовых" (Forte):',
     LoanTerms(principal=D("1000000"), annual_rate_pct=D("0"), months=12,
               disbursed_on=date(2026, 3, 15)))
show("Та же рассрочка, но с комиссией 5% при выдаче:",
     LoanTerms(principal=D("1000000"), annual_rate_pct=D("0"), months=12,
               fees=Fees(origination_pct=D("5")), disbursed_on=date(2026, 3, 15)))
