from decimal import Decimal


def calculate_waiver(principal: float, interest: float, tier: str) -> float:
    principal_amount = Decimal(str(principal))
    interest_amount = Decimal(str(interest))
    total = principal_amount + interest_amount
    waiver_rate = Decimal("0.50") if tier == "VIP" else Decimal("0.10")
    waiver = total * waiver_rate if tier == "VIP" else interest_amount * waiver_rate
    return float(total - waiver)
