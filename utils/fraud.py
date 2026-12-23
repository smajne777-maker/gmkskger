from __future__ import annotations


def risk_score(
    *,
    registrations_10m: int,
    username_missing: bool,
    referral_age_seconds: int,
    previous_bad_referrals: int = 0,
) -> tuple[int, list[str]]:
    """Heuristic review signal only; it is not proof of abuse."""
    score = 0
    reasons: list[str] = []
    if registrations_10m >= 8:
        score += 50
        reasons.append(f"{registrations_10m} referrals registered under one inviter in 10 minutes")
    elif registrations_10m >= 4:
        score += 30
        reasons.append(f"{registrations_10m} referrals registered under one inviter in 10 minutes")
    if username_missing:
        score += 10
        reasons.append("Telegram username is not set")
    if referral_age_seconds < 20:
        score += 10
        reasons.append("verification completed unusually quickly")
    if previous_bad_referrals >= 3:
        score += 40
        reasons.append(f"inviter has {previous_bad_referrals} previously rejected or revoked referrals")
    elif previous_bad_referrals >= 1:
        score += 15
        unit = "referral" if previous_bad_referrals == 1 else "referrals"
        reasons.append(f"inviter has {previous_bad_referrals} previously rejected or revoked {unit}")
    return min(score, 100), reasons


def withdrawal_risk(*, requests_10m: int, amount_units: int, min_units: int) -> tuple[int, list[str]]:
    score = 0
    reasons: list[str] = []
    current_request_count = requests_10m + 1
    if current_request_count >= 3:
        score += 50
        reasons.append(f"{current_request_count} withdrawal requests created in 10 minutes")
    if min_units > 0 and amount_units >= min_units * 50:
        score += 30
        reasons.append("requested amount is at least 50 times the minimum withdrawal")
    return min(score, 100), reasons
