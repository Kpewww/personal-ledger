"""美元整数美分工具。所有记账均为 int，只有展示或均值才做舍入。"""
from decimal import Decimal, ROUND_HALF_UP

TEN_THOUSAND_DOLLARS = 1_000_000


def mean_cents(values: list[int]) -> int:
    """整数美分的算术平均，四舍五入（半数进位）到分。"""
    if not values:
        raise ValueError("mean of empty list")
    return int((Decimal(sum(values)) / len(values)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def fmt_usd(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}${cents // 100:,}.{cents % 100:02d}"
