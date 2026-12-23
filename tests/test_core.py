import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from database import Database
from handlers.bot import person_name
from keyboards.menus import admin_menu, main_menu, profile_menu
from aiogram.types import InlineKeyboardMarkup, ReplyKeyboardMarkup
from utils.emoji import EMOJI_IDS, tg_emoji
from utils.fraud import risk_score
from utils.money import format_units, to_units


def db_at(tmp_path):
    return Database(tmp_path / "test.sqlite3")


def test_menu_is_reply_keyboard_and_profile_actions_are_inline():
    menu = main_menu()
    assert isinstance(menu, ReplyKeyboardMarkup)
    labels = {button.text for row in menu.keyboard for button in row}
    assert "👤 Профиль" in labels
    assert "💸 Вывод" in labels

    profile = profile_menu()
    assert isinstance(profile, InlineKeyboardMarkup)
    buttons = [button for row in profile.inline_keyboard for button in row]
    actions = {button.callback_data: button for button in buttons}
    assert "user:withdraw" in actions
    assert "user:history" in actions
    assert actions["user:withdraw"].icon_custom_emoji_id == EMOJI_IDS["withdraw"]
    assert actions["user:history"].icon_custom_emoji_id == EMOJI_IDS["history"]


def test_admin_menu_matches_supported_sections_and_limits_admin_management():
    regular_callbacks = {
        button.callback_data
        for row in admin_menu().inline_keyboard
        for button in row
    }
    master_callbacks = {
        button.callback_data
        for row in admin_menu(is_master=True).inline_keyboard
        for button in row
    }
    expected = {
        "admin:stats", "admin:users", "admin:sponsors", "admin:referrals",
        "admin:balances", "admin:withdrawals", "admin:settings", "admin:broadcast", "admin:fraud",
    }
    assert expected <= regular_callbacks
    assert "admin:admins" not in regular_callbacks
    assert "admin:admins" in master_callbacks


def test_premium_emoji_message_has_valid_emoji_alternative():
    assert tg_emoji("profile") == f'<tg-emoji emoji-id="{EMOJI_IDS["profile"]}">👤</tg-emoji>'
    assert "●" not in tg_emoji("captcha")


def test_money_precision_and_validation():
    assert to_units("1.234567") == 1_234_567
    assert format_units(1_234_567) == "1.234567"
    try:
        to_units("0")
    except ValueError:
        pass
    else:
        raise AssertionError("zero must be rejected")
    try:
        to_units("1.0000001")
    except ValueError:
        pass
    else:
        raise AssertionError("more than six decimals must be rejected")
    assert to_units("0", allow_zero=True) == 0


def test_captcha_must_be_passed_before_verification_and_each_new_attempt_replaces_it(tmp_path):
    db = db_at(tmp_path)
    db.upsert_user(10, "person", "Person", None)
    assert not db.set_verified(10)
    db.save_captcha(10, "12")
    assert not db.check_captcha(10, "11")
    db.save_captcha(10, "18")
    assert not db.check_captcha(10, "12")
    assert db.check_captcha(10, "18")
    assert db.set_verified(10)
    assert db.user(10)["verified"] == 1


def test_qualification_is_direct_and_idempotent(tmp_path):
    db = db_at(tmp_path)
    db.upsert_user(10, "owner", "Owner", None)
    assert db.upsert_user(20, "invitee", "Invitee", 10) is True
    assert db.upsert_user(20, "invitee", "Invitee", 10) is False
    assert db.referral(20)["inviter_id"] == 10
    assert db.qualify_referral(20, 0, [], 500_000) == "qualified"
    assert db.qualify_referral(20, 0, [], 500_000) == "qualified"
    assert db.user(10)["balance_units"] == 500_000
    assert db.user(10)["qualified"] == 1


def test_review_approval_applies_current_reward_once(tmp_path):
    db = db_at(tmp_path)
    db.upsert_user(10, "owner", "Owner", None)
    db.upsert_user(20, "invitee", "Invitee", 10)
    db.set_setting("referral_reward", str(900_000), 99)
    assert db.qualify_referral(20, 50, ["burst"], 900_000) == "review"
    assert db.approve_referral(20)
    assert not db.approve_referral(20)
    assert db.user(10)["balance_units"] == 900_000


def test_ledger_keeps_debt_and_new_credit_reduces_it(tmp_path):
    db = db_at(tmp_path)
    db.upsert_user(10, "owner", "Owner", None)
    db.add_ledger(10, -2_000_000, "referral_revoked", "reversal", "reversal:one")
    assert db.user(10)["balance_units"] == -2_000_000
    db.add_ledger(10, 1_250_000, "referral_reward", "reward", "reward:one")
    assert db.user(10)["balance_units"] == -750_000


def test_revoke_creates_negative_balance_and_is_once_only(tmp_path):
    db = db_at(tmp_path)
    db.upsert_user(1, "inviter", "Inviter", None)
    db.upsert_user(2, "invitee", "Invitee", 1)
    db.qualify_referral(2, 0, [], 1_000_000)
    ok, amount = db.revoke_referral(2, 99)
    assert ok and amount == 1_000_000
    assert db.user(1)["balance_units"] == 0
    assert db.revoke_referral(2, 99) == (False, 0)
    entries = db.history(1)
    assert [entry["amount_units"] for entry in entries] == [-1_000_000, 1_000_000]


def test_withdrawal_reservation_and_rejection_are_atomic(tmp_path):
    db = db_at(tmp_path)
    db.upsert_user(7, "payee", "Payee", None)
    db.add_ledger(7, 3_000_000, "admin_adjustment", "seed", "seed")
    wid = db.request_withdrawal(7, 2_000_000, "payee", "manual")
    assert db.user(7)["balance_units"] == 1_000_000
    assert db.refund_withdrawal(wid, 99, "review") is True
    assert db.user(7)["balance_units"] == 3_000_000
    assert db.refund_withdrawal(wid, 99, "duplicate") is False


def test_manual_withdrawal_needs_processing_and_is_idempotent(tmp_path):
    db = db_at(tmp_path)
    db.upsert_user(7, "payee", "Payee", None)
    db.add_ledger(7, 2_000_000, "admin_adjustment", "seed", "seed")
    wid = db.request_withdrawal(7, 1_000_000, "payee", "manual")
    assert db.transition_withdrawal(wid, ("pending",), "processing", 99)
    assert db.mark_manual_paid(wid, 99, "manual transaction ref")
    assert not db.mark_manual_paid(wid, 99, "duplicate")
    assert db.withdrawal(wid)["status"] == "paid"


def test_automatic_processing_is_not_refunded_on_ambiguous_api_result(tmp_path):
    db = db_at(tmp_path)
    db.upsert_user(7, "payee", "Payee", None)
    db.add_ledger(7, 2_000_000, "admin_adjustment", "seed", "seed")
    wid = db.request_withdrawal(7, 1_000_000, "payee", "auto")
    assert db.transition_withdrawal(wid, ("pending",), "processing")
    assert db.refund_withdrawal(wid, 99, "API timeout") is False
    assert db.user(7)["balance_units"] == 1_000_000
    assert db.refund_ambiguous_auto_withdrawal(wid, 99, "confirmed no check in Crypto Pay")
    assert db.user(7)["balance_units"] == 2_000_000
    assert not db.refund_ambiguous_auto_withdrawal(wid, 99, "duplicate")


def test_reviewed_referral_can_be_rejected_without_reward(tmp_path):
    db = db_at(tmp_path)
    db.upsert_user(1, "inviter", "Inviter", None)
    db.upsert_user(2, "invitee", "Invitee", 1)
    assert db.qualify_referral(2, 60, ["burst"], 500_000) == "review"
    assert db.reject_referral_review(2, 99)
    assert not db.reject_referral_review(2, 99)
    assert db.referral(2)["status"] == "rejected"
    assert db.user(1)["balance_units"] == 0


def test_previous_rejected_or_revoked_referrals_are_counted_for_extra_review(tmp_path):
    db = db_at(tmp_path)
    db.upsert_user(1, "inviter", "Inviter", None)
    db.upsert_user(2, "invitee", "Invitee", 1)
    db.upsert_user(3, "invitee2", "Invitee Two", 1)
    assert db.previous_bad_referrals(1) == 0
    assert db.qualify_referral(2, 60, ["burst"], 500_000) == "review"
    assert db.reject_referral_review(2, 99)
    assert db.qualify_referral(3, 0, [], 500_000) == "qualified"
    assert db.revoke_referral(3, 99) == (True, 500_000)
    assert db.previous_bad_referrals(1) == 2


def test_risk_score_has_explanations_and_is_bounded():
    score, reasons = risk_score(registrations_10m=9, username_missing=True, referral_age_seconds=1)
    assert score == 70
    assert len(reasons) == 3
    assert risk_score(registrations_10m=0, username_missing=False, referral_age_seconds=50)[0] == 0
    repeat_score, repeat_reasons = risk_score(
        registrations_10m=0,
        username_missing=False,
        referral_age_seconds=50,
        previous_bad_referrals=3,
    )
    assert repeat_score == 40
    assert "previously rejected or revoked referrals" in repeat_reasons[0]


def test_admin_roles_keep_master_protected_and_allow_master_to_revoke_admin(tmp_path):
    db = db_at(tmp_path)
    db.ensure_admin(1)
    db.add_admin(2, 1)
    assert db.is_admin(1) and db.is_admin(2)
    assert db.remove_admin(2, 1, 1)
    assert not db.is_admin(2)
    assert not db.remove_admin(1, 1, 1)
    assert db.is_admin(1)


def test_user_lookup_accepts_id_and_case_insensitive_username(tmp_path):
    db = db_at(tmp_path)
    db.upsert_user(42, "SomeUser", "Some User", None)
    assert db.search_user("42")["user_id"] == 42
    assert db.search_user("@someuser")["user_id"] == 42


def test_referral_notifications_use_first_name_with_a_safe_fallback():
    assert person_name("Егор") == "Егор"
    assert person_name("  ") == "Без имени"
    assert person_name(None) == "Без имени"
