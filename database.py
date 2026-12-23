from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from utils.money import format_units


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, timeout=15, isolation_level=None, factory=ClosingConnection)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        con.execute("PRAGMA busy_timeout=15000")
        return con

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        con = self.connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    def initialize(self) -> None:
        with self.connect() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript("""
            CREATE TABLE IF NOT EXISTS users(
              user_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT NOT NULL DEFAULT '',
              registered_at TEXT NOT NULL, verified INTEGER NOT NULL DEFAULT 0,
              captcha_passed INTEGER NOT NULL DEFAULT 0, last_seen TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS referrals(
              referee_id INTEGER PRIMARY KEY REFERENCES users(user_id),
              inviter_id INTEGER NOT NULL REFERENCES users(user_id), status TEXT NOT NULL DEFAULT 'pending',
              reward_units INTEGER NOT NULL DEFAULT 0, risk_score INTEGER NOT NULL DEFAULT 0,
              risk_reasons TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL,
              qualified_at TEXT, revoked_at TEXT
            );
            CREATE INDEX IF NOT EXISTS referrals_inviter_idx ON referrals(inviter_id, status);
            CREATE TABLE IF NOT EXISTS ledger(
              id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(user_id),
              amount_units INTEGER NOT NULL, kind TEXT NOT NULL, description TEXT NOT NULL,
              idempotency_key TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL, admin_id INTEGER
            );
            CREATE INDEX IF NOT EXISTS ledger_user_idx ON ledger(user_id, id DESC);
            CREATE TABLE IF NOT EXISTS sponsors(
              id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT NOT NULL UNIQUE,
              invite_url TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS withdrawals(
              id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(user_id),
              username TEXT NOT NULL, amount_units INTEGER NOT NULL, mode TEXT NOT NULL,
              status TEXT NOT NULL, check_id INTEGER, check_url TEXT, admin_id INTEGER,
              note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS withdrawals_status_idx ON withdrawals(status, id DESC);
            CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS admins(user_id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, created_by INTEGER);
            CREATE TABLE IF NOT EXISTS captcha(user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
              answer TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS audit(
              id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id INTEGER NOT NULL,
              action TEXT NOT NULL, details TEXT NOT NULL, created_at TEXT NOT NULL
            );
            """)
            user_columns = {row[1] for row in con.execute("PRAGMA table_info(users)")}
            if "captcha_passed" not in user_columns:
                con.execute("ALTER TABLE users ADD COLUMN captcha_passed INTEGER NOT NULL DEFAULT 0")
            defaults = {"referral_reward": "0", "min_withdrawal": "1000000", "payout_mode": "manual"}
            for key, value in defaults.items():
                con.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (key, value))

    def backup(self, destination: str | Path) -> None:
        dest = Path(destination)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as source, sqlite3.connect(dest) as target:
            source.backup(target)

    def ensure_admin(self, user_id: int, created_by: int | None = None) -> None:
        with self.transaction() as con:
            con.execute("INSERT OR IGNORE INTO admins(user_id,created_at,created_by) VALUES(?,?,?)", (user_id, now(), created_by))

    def is_admin(self, user_id: int) -> bool:
        with self.connect() as con:
            return con.execute("SELECT 1 FROM admins WHERE user_id=?", (user_id,)).fetchone() is not None

    def admin_ids(self) -> list[int]:
        with self.connect() as con:
            return [int(row[0]) for row in con.execute("SELECT user_id FROM admins")]

    def add_admin(self, user_id: int, actor: int) -> None:
        with self.transaction() as con:
            con.execute("INSERT OR IGNORE INTO admins(user_id,created_at,created_by) VALUES(?,?,?)", (user_id, now(), actor))
            self._audit(con, actor, "admin.add", str(user_id))

    def remove_admin(self, user_id: int, actor: int, master_id: int) -> bool:
        if user_id == master_id:
            return False
        with self.transaction() as con:
            con.execute("DELETE FROM admins WHERE user_id=?", (user_id,))
            self._audit(con, actor, "admin.remove", str(user_id))
        return True

    def upsert_user(self, user_id: int, username: str | None, first_name: str, inviter_id: int | None) -> bool:
        timestamp = now()
        with self.transaction() as con:
            existing = con.execute("SELECT user_id FROM users WHERE user_id=?", (user_id,)).fetchone()
            con.execute("""INSERT INTO users(user_id,username,first_name,registered_at,last_seen)
              VALUES(?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET username=excluded.username,
              first_name=excluded.first_name,last_seen=excluded.last_seen""", (user_id, username, first_name or "", timestamp, timestamp))
            if not existing and inviter_id and inviter_id != user_id:
                inviter = con.execute("SELECT 1 FROM users WHERE user_id=?", (inviter_id,)).fetchone()
                if inviter:
                    con.execute("INSERT OR IGNORE INTO referrals(referee_id,inviter_id,created_at) VALUES(?,?,?)", (user_id, inviter_id, timestamp))
                    return True
            return False

    def user(self, user_id: int) -> dict[str, Any] | None:
        with self.connect() as con:
            row = con.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
            if not row:
                return None
            result = dict(row)
            result["balance_units"] = con.execute("SELECT COALESCE(SUM(amount_units),0) n FROM ledger WHERE user_id=?", (user_id,)).fetchone()["n"]
            result["invited"] = con.execute("SELECT COUNT(*) n FROM referrals WHERE inviter_id=?", (user_id,)).fetchone()["n"]
            result["qualified"] = con.execute("SELECT COUNT(*) n FROM referrals WHERE inviter_id=? AND status='qualified'", (user_id,)).fetchone()["n"]
            result["earned_units"] = con.execute("SELECT COALESCE(SUM(amount_units),0) n FROM ledger WHERE user_id=? AND kind='referral_reward'", (user_id,)).fetchone()["n"]
            return result

    def search_user(self, query: str) -> dict[str, Any] | None:
        clean = query.strip().lstrip("@").lower()
        with self.connect() as con:
            if clean.isdigit():
                row = con.execute("SELECT user_id FROM users WHERE user_id=?", (int(clean),)).fetchone()
            else:
                row = con.execute("SELECT user_id FROM users WHERE lower(username)=?", (clean,)).fetchone()
        return self.user(row["user_id"]) if row else None

    def set_verified(self, user_id: int) -> bool:
        with self.transaction() as con:
            cur = con.execute("UPDATE users SET verified=1,last_seen=? WHERE user_id=? AND captcha_passed=1", (now(), user_id))
            return cur.rowcount == 1

    def save_captcha(self, user_id: int, answer: str) -> None:
        with self.transaction() as con:
            con.execute("UPDATE users SET captcha_passed=0 WHERE user_id=?", (user_id,))
            con.execute("INSERT INTO captcha(user_id,answer,attempts,created_at) VALUES(?,?,0,?) "
                        "ON CONFLICT(user_id) DO UPDATE SET answer=excluded.answer,attempts=0,created_at=excluded.created_at", (user_id, answer, now()))

    def check_captcha(self, user_id: int, answer: str) -> bool:
        with self.transaction() as con:
            row = con.execute("SELECT answer FROM captcha WHERE user_id=?", (user_id,)).fetchone()
            if row and row["answer"] == answer.strip().lower():
                con.execute("DELETE FROM captcha WHERE user_id=?", (user_id,))
                con.execute("UPDATE users SET captcha_passed=1 WHERE user_id=?", (user_id,))
                return True
            con.execute("UPDATE captcha SET attempts=attempts+1 WHERE user_id=?", (user_id,))
            return False

    def setting(self, key: str) -> str:
        with self.connect() as con:
            row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return row["value"] if row else ""

    def set_setting(self, key: str, value: str, actor: int) -> None:
        with self.transaction() as con:
            con.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
            self._audit(con, actor, f"setting.{key}", value)

    def add_sponsor(self, chat_id: str, invite_url: str, title: str) -> None:
        with self.transaction() as con:
            con.execute("INSERT INTO sponsors(chat_id,invite_url,title,created_at) VALUES(?,?,?,?)", (chat_id, invite_url, title, now()))

    def sponsors(self) -> list[dict[str, Any]]:
        with self.connect() as con:
            return [dict(row) for row in con.execute("SELECT * FROM sponsors ORDER BY id")]

    def delete_sponsor(self, sponsor_id: int) -> None:
        with self.transaction() as con:
            con.execute("DELETE FROM sponsors WHERE id=?", (sponsor_id,))

    def registrations_by_inviter_10m(self, inviter_id: int) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(timespec="seconds")
        with self.connect() as con:
            return con.execute("SELECT COUNT(*) n FROM referrals WHERE inviter_id=? AND created_at>=?", (inviter_id, cutoff)).fetchone()["n"]

    def previous_bad_referrals(self, inviter_id: int) -> int:
        """Count this inviter's previously rejected or revoked referrals."""
        with self.connect() as con:
            return con.execute(
                "SELECT COUNT(*) n FROM referrals WHERE inviter_id=? AND status IN ('rejected','revoked')",
                (inviter_id,),
            ).fetchone()["n"]

    def referral(self, referee_id: int) -> dict[str, Any] | None:
        with self.connect() as con:
            row = con.execute("SELECT * FROM referrals WHERE referee_id=?", (referee_id,)).fetchone()
            return dict(row) if row else None

    def qualify_referral(self, referee_id: int, score: int, reasons: list[str], reward_units: int) -> str:
        with self.transaction() as con:
            row = con.execute("SELECT * FROM referrals WHERE referee_id=?", (referee_id,)).fetchone()
            if not row or row["status"] != "pending":
                return "none" if not row else row["status"]
            status = "review" if score >= 40 else "qualified"
            con.execute("UPDATE referrals SET status=?,reward_units=?,risk_score=?,risk_reasons=?,qualified_at=? WHERE referee_id=?",
                        (status, reward_units, score, json.dumps(reasons, ensure_ascii=False), now() if status == "qualified" else None, referee_id))
            if status == "qualified" and reward_units:
                self._ledger(con, row["inviter_id"], reward_units, "referral_reward", f"Referral reward for {referee_id}", f"referral:{referee_id}")
                con.execute("UPDATE referrals SET reward_units=? WHERE referee_id=?", (reward_units, referee_id))
            return status

    def approve_referral(self, referee_id: int) -> bool:
        with self.transaction() as con:
            row = con.execute("SELECT * FROM referrals WHERE referee_id=?", (referee_id,)).fetchone()
            if not row or row["status"] != "review":
                return False
            reward = int(row["reward_units"])
            con.execute("UPDATE referrals SET status='qualified',qualified_at=?,reward_units=? WHERE referee_id=?", (now(), reward, referee_id))
            if reward:
                self._ledger(con, row["inviter_id"], reward, "referral_reward", f"Referral reward for {referee_id}", f"referral:{referee_id}")
            return True

    def reject_referral_review(self, referee_id: int, actor: int) -> bool:
        with self.transaction() as con:
            cur = con.execute("UPDATE referrals SET status='rejected' WHERE referee_id=? AND status='review'", (referee_id,))
            if cur.rowcount:
                self._audit(con, actor, "referral.review_reject", str(referee_id))
                return True
            return False

    def revoke_referral(self, referee_id: int, actor: int) -> tuple[bool, int]:
        with self.transaction() as con:
            row = con.execute("SELECT * FROM referrals WHERE referee_id=?", (referee_id,)).fetchone()
            if not row or row["status"] != "qualified":
                return False, 0
            reward = int(row["reward_units"])
            con.execute("UPDATE referrals SET status='revoked',revoked_at=? WHERE referee_id=?", (now(), referee_id))
            if reward:
                self._ledger(con, row["inviter_id"], -reward, "referral_revoked", f"Reward reversal for referral {referee_id}", f"revoke:{referee_id}", actor)
            self._audit(con, actor, "referral.revoke", str(referee_id))
            return True, reward

    @staticmethod
    def _ledger(con: sqlite3.Connection, user_id: int, amount_units: int, kind: str, description: str, key: str, admin_id: int | None = None) -> None:
        con.execute("INSERT INTO ledger(user_id,amount_units,kind,description,idempotency_key,created_at,admin_id) VALUES(?,?,?,?,?,?,?)",
                    (user_id, amount_units, kind, description, key, now(), admin_id))

    def add_ledger(self, user_id: int, amount_units: int, kind: str, description: str, key: str, admin_id: int | None = None) -> None:
        with self.transaction() as con:
            self._ledger(con, user_id, amount_units, kind, description, key, admin_id)

    def history(self, user_id: int, limit: int = 20) -> list[dict[str, Any]]:
        with self.connect() as con:
            return [dict(row) for row in con.execute("SELECT * FROM ledger WHERE user_id=? ORDER BY id DESC LIMIT ?", (user_id, limit))]

    def withdrawal_history(self, user_id: int, limit: int = 20) -> list[dict[str, Any]]:
        with self.connect() as con:
            return [dict(row) for row in con.execute("SELECT id,amount_units,status,created_at,updated_at,check_url FROM withdrawals WHERE user_id=? ORDER BY id DESC LIMIT ?", (user_id, limit))]

    def invitees(self, inviter_id: int) -> list[dict[str, Any]]:
        with self.connect() as con:
            return [dict(row) for row in con.execute("SELECT r.*,u.username,u.first_name FROM referrals r JOIN users u ON u.user_id=r.referee_id WHERE r.inviter_id=? ORDER BY r.created_at DESC LIMIT 50", (inviter_id,))]

    def request_withdrawal(self, user_id: int, amount_units: int, username: str, mode: str, risk: int = 0, risk_reason: str = "") -> int:
        with self.transaction() as con:
            balance = con.execute("SELECT COALESCE(SUM(amount_units),0) n FROM ledger WHERE user_id=?", (user_id,)).fetchone()["n"]
            if balance < amount_units:
                raise ValueError("insufficient balance")
            status = "review" if risk >= 40 else "pending"
            cursor = con.execute("INSERT INTO withdrawals(user_id,username,amount_units,mode,status,note,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                                 (user_id, username, amount_units, mode, status, f"Risk Score {risk}: {risk_reason}" if risk else "", now(), now()))
            wid = int(cursor.lastrowid)
            self._ledger(con, user_id, -amount_units, "withdrawal_hold", f"Withdrawal request #{wid}", f"withdraw:{wid}:hold")
            return wid

    def withdrawals_by_user_10m(self, user_id: int) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(timespec="seconds")
        with self.connect() as con:
            return con.execute("SELECT COUNT(*) n FROM withdrawals WHERE user_id=? AND created_at>=?", (user_id, cutoff)).fetchone()["n"]

    def withdrawal(self, wid: int) -> dict[str, Any] | None:
        with self.connect() as con:
            row = con.execute("SELECT * FROM withdrawals WHERE id=?", (wid,)).fetchone()
            return dict(row) if row else None

    def withdrawals(self, statuses: tuple[str, ...] = ("pending", "review", "processing", "check_created"), limit: int = 30) -> list[dict[str, Any]]:
        qmarks = ",".join("?" for _ in statuses)
        with self.connect() as con:
            return [dict(row) for row in con.execute(f"SELECT * FROM withdrawals WHERE status IN ({qmarks}) ORDER BY id DESC LIMIT ?", (*statuses, limit))]

    def transition_withdrawal(self, wid: int, expected: tuple[str, ...], status: str, admin_id: int | None = None,
                              check_id: int | None = None, check_url: str | None = None, note: str = "") -> bool:
        qmarks = ",".join("?" for _ in expected)
        with self.transaction() as con:
            cur = con.execute(f"UPDATE withdrawals SET status=?,admin_id=COALESCE(?,admin_id),check_id=COALESCE(?,check_id),check_url=COALESCE(?,check_url),note=?,updated_at=? WHERE id=? AND status IN ({qmarks})",
                              (status, admin_id, check_id, check_url, note, now(), wid, *expected))
            return cur.rowcount == 1

    def refund_withdrawal(self, wid: int, actor: int, reason: str) -> bool:
        with self.transaction() as con:
            row = con.execute("SELECT * FROM withdrawals WHERE id=?", (wid,)).fetchone()
            if not row or row["status"] not in ("pending", "review", "processing"):
                return False
            if row["status"] == "processing" and row["mode"] == "auto":
                # The external createCheck request may have succeeded even if its response was lost.
                # Keep the reservation until an administrator reconciles Crypto Pay.
                return False
            con.execute("UPDATE withdrawals SET status='rejected',admin_id=?,note=?,updated_at=? WHERE id=?", (actor, reason[:500], now(), wid))
            self._ledger(con, row["user_id"], row["amount_units"], "withdrawal_refund", f"Refund for withdrawal #{wid}", f"withdraw:{wid}:refund", actor)
            self._audit(con, actor, "withdrawal.reject", f"{wid}: {reason}")
            return True

    def refund_ambiguous_auto_withdrawal(self, wid: int, actor: int, audit_note: str) -> bool:
        """Refund only after an administrator checked Crypto Pay for an issued check/transfer."""
        with self.transaction() as con:
            row = con.execute("SELECT * FROM withdrawals WHERE id=?", (wid,)).fetchone()
            if not row or row["mode"] != "auto" or row["status"] != "processing":
                return False
            note = f"Admin reconciled Crypto Pay: {audit_note[:450]}"
            con.execute("UPDATE withdrawals SET status='rejected',admin_id=?,note=?,updated_at=? WHERE id=?", (actor, note, now(), wid))
            self._ledger(con, row["user_id"], row["amount_units"], "withdrawal_refund", f"Refund for withdrawal #{wid}", f"withdraw:{wid}:refund", actor)
            self._audit(con, actor, "withdrawal.refund_after_crypto_audit", f"{wid}: {note}")
            return True

    def check_activated(self, wid: int) -> bool:
        with self.transaction() as con:
            cur = con.execute("UPDATE withdrawals SET status='paid',updated_at=? WHERE id=? AND status='check_created'", (now(), wid))
            return cur.rowcount == 1

    def mark_manual_paid(self, wid: int, actor: int, reference: str) -> bool:
        with self.transaction() as con:
            cur = con.execute("UPDATE withdrawals SET status='paid',admin_id=?,note=?,updated_at=? WHERE id=? AND mode='manual' AND status='processing'",
                              (actor, reference[:500], now(), wid))
            if cur.rowcount:
                self._audit(con, actor, "withdrawal.manual_paid", f"{wid}: {reference}")
                return True
            return False

    def admin_stats(self) -> dict[str, int]:
        with self.connect() as con:
            return {"users": con.execute("SELECT COUNT(*) n FROM users").fetchone()["n"],
                    "verified": con.execute("SELECT COUNT(*) n FROM users WHERE verified=1").fetchone()["n"],
                    "qualified": con.execute("SELECT COUNT(*) n FROM referrals WHERE status='qualified'").fetchone()["n"],
                    "review": con.execute("SELECT COUNT(*) n FROM referrals WHERE status='review'").fetchone()["n"],
                    "withdrawals": con.execute("SELECT COUNT(*) n FROM withdrawals WHERE status IN ('pending','review','processing','check_created')").fetchone()["n"]}

    def pending_reviews(self) -> list[dict[str, Any]]:
        with self.connect() as con:
            return [dict(row) for row in con.execute("SELECT r.*,u.username,u.first_name FROM referrals r JOIN users u ON u.user_id=r.referee_id WHERE status='review' ORDER BY risk_score DESC LIMIT 30")]

    @staticmethod
    def _audit(con: sqlite3.Connection, actor: int, action: str, details: str) -> None:
        con.execute("INSERT INTO audit(actor_id,action,details,created_at) VALUES(?,?,?,?)", (actor, action, details, now()))
