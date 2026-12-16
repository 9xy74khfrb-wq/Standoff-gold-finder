import os
import re
import html
import sqlite3
import logging
import asyncio
import time
import secrets
import hashlib
from difflib import SequenceMatcher
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse, parse_qs

import requests
from bs4 import BeautifulSoup

from telegram import (
    Update,
    ReplyKeyboardMarkup,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ForceReply,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# ============================================================
# STANDOFF 2 GOLD FINDER + ITEM SNIPER
# ============================================================

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN")
OWNER_ID = int(os.getenv("OWNER_ID", "0"))

DB_NAME = os.getenv("DB_NAME", "settings.db")
CATEGORY_URL = "https://funpay.com/chips/140/"
ITEM_CATEGORY_URL = "https://funpay.com/lots/455/"

DEFAULT_CHECK_INTERVAL = 3
RECENT_SECONDS = 120
GOLD_SELL_RATE = 0.55

ITEM_DISCOUNT = 0.20
ITEM_SIMILARITY = 0.58
ITEM_MIN_GROUP = 3

CHECK_INTERVALS = {
    3: "3 ÑÐµÐºÑÐ½Ð´Ñ",
    5: "5 ÑÐµÐºÑÐ½Ð´",
    10: "10 ÑÐµÐºÑÐ½Ð´",
    15: "15 ÑÐµÐºÑÐ½Ð´",
    30: "30 ÑÐµÐºÑÐ½Ð´",
    60: "1 Ð¼Ð¸Ð½ÑÑÐ°",
    120: "2 Ð¼Ð¸Ð½ÑÑÑ",
}

DURATIONS = {
    300: "5 Ð¼Ð¸Ð½ÑÑ",
    900: "15 Ð¼Ð¸Ð½ÑÑ",
    1800: "30 Ð¼Ð¸Ð½ÑÑ",
    3600: "1 ÑÐ°Ñ",
    7200: "2 ÑÐ°ÑÐ°",
    21600: "6 ÑÐ°ÑÐ¾Ð²",
}

DURATION_LABELS = {
    label: seconds for seconds, label in DURATIONS.items()
}
INTERVAL_LABELS = {
    label: seconds for seconds, label in CHECK_INTERVALS.items()
}

MONITORS_KEY = "monitor_tasks"
STOPS_KEY = "monitor_stops"

MAIN_MENU = ReplyKeyboardMarkup(
    [
        ["ð ÐÐ°Ð¹ÑÐ¸ Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ñ", "ð¯ Ð¡Ð½Ð°Ð¹Ð¿ÐµÑ Ð¿ÑÐµÐ´Ð¼ÐµÑÐ¾Ð²"],
        ["ð ÐÐ°Ð¿ÑÑÑÐ¸ÑÑ", "â ÐÑÑÐ°Ð½Ð¾Ð²Ð¸ÑÑ"],
        ["ð§ª Ð¢ÐµÑÑ Ð¼Ð¾Ð½Ð¸ÑÐ¾ÑÐ¸Ð½Ð³Ð°", "âï¸ ÐÐ°ÑÑÑÐ¾Ð¹ÐºÐ¸"],
        ["ð ÐÐ¾Ð¸ ÑÐ¸Ð»ÑÑÑÑ", "â± ÐÐ»Ð¸ÑÐµÐ»ÑÐ½Ð¾ÑÑÑ"],
        ["ð° Ð¤Ð¸Ð½Ð°Ð½ÑÐ¾Ð²ÑÐ¹ ÑÑÑÑ"],
    ],
    resize_keyboard=True,
    is_persistent=True,
    input_field_placeholder="ÐÑÐ±ÐµÑÐ¸ Ð´ÐµÐ¹ÑÑÐ²Ð¸Ðµ",
)

SETTINGS_MENU = ReplyKeyboardMarkup(
    [
        ["ð° ÐÐ·Ð¼ÐµÐ½Ð¸ÑÑ ÑÐµÐ½Ñ", "ð¦ ÐÐ·Ð¼ÐµÐ½Ð¸ÑÑ ÐºÐ¾Ð»Ð¸ÑÐµÑÑÐ²Ð¾"],
        ["ð ÐÐ½ÑÐµÑÐ²Ð°Ð» Ð¾Ð±Ð½Ð¾Ð²Ð»ÐµÐ½Ð¸Ñ"],
        ["â¬ï¸ ÐÐ»Ð°Ð²Ð½Ð¾Ðµ Ð¼ÐµÐ½Ñ"],
    ],
    resize_keyboard=True,
    is_persistent=True,
)

DURATION_MENU = ReplyKeyboardMarkup(
    [
        ["5 Ð¼Ð¸Ð½ÑÑ", "15 Ð¼Ð¸Ð½ÑÑ"],
        ["30 Ð¼Ð¸Ð½ÑÑ", "1 ÑÐ°Ñ"],
        ["2 ÑÐ°ÑÐ°", "6 ÑÐ°ÑÐ¾Ð²"],
        ["â¬ï¸ ÐÐ»Ð°Ð²Ð½Ð¾Ðµ Ð¼ÐµÐ½Ñ"],
    ],
    resize_keyboard=True,
)

INTERVAL_MENU = ReplyKeyboardMarkup(
    [
        ["3 ÑÐµÐºÑÐ½Ð´Ñ", "5 ÑÐµÐºÑÐ½Ð´"],
        ["10 ÑÐµÐºÑÐ½Ð´", "15 ÑÐµÐºÑÐ½Ð´"],
        ["30 ÑÐµÐºÑÐ½Ð´", "1 Ð¼Ð¸Ð½ÑÑÐ°"],
        ["2 Ð¼Ð¸Ð½ÑÑÑ"],
        ["â¬ï¸ ÐÐ»Ð°Ð²Ð½Ð¾Ðµ Ð¼ÐµÐ½Ñ"],
    ],
    resize_keyboard=True,
)

# ============================================================
# ÐÐÐÐ ÐÐÐÐÐ«Ð¥
# ============================================================

def db_connect():
    return sqlite3.connect(DB_NAME, timeout=30)

def init_db():
    with db_connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                user_id INTEGER PRIMARY KEY,
                min_price REAL DEFAULT 0.01,
                max_price REAL DEFAULT 0.38,
                min_amount INTEGER DEFAULT 10,
                max_amount INTEGER DEFAULT 10000,
                check_interval INTEGER DEFAULT 3
            )
        """)

        columns = {
            row[1]
            for row in db.execute("PRAGMA table_info(settings)")
        }

        if "check_interval" not in columns:
            db.execute(
                "ALTER TABLE settings "
                "ADD COLUMN check_interval INTEGER DEFAULT 3"
            )

        db.execute("""
            CREATE TABLE IF NOT EXISTS seen_offers_v2 (
                user_id INTEGER NOT NULL,
                offer_id TEXT NOT NULL,
                first_seen TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, offer_id)
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS offer_prices (
                user_id INTEGER NOT NULL,
                offer_id TEXT NOT NULL,
                price REAL NOT NULL,
                PRIMARY KEY (user_id, offer_id)
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS access_keys (
                key_hash TEXT PRIMARY KEY,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS authorized_users (
                user_id INTEGER PRIMARY KEY,
                activated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS action_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                offer_id TEXT,
                action TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS finance_deals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                offer_id TEXT,
                gold_amount REAL NOT NULL,
                outcome TEXT NOT NULL,
                commission_covered INTEGER NOT NULL,
                expense REAL NOT NULL,
                revenue REAL NOT NULL,
                profit REAL NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS finance_pending (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                offer_id TEXT,
                gold_amount REAL NOT NULL,
                outcome TEXT,
                commission_covered INTEGER,
                expense_prompt_message_id INTEGER,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # ÐÐ±Ð½Ð¾Ð²Ð»ÑÐµÐ¼ ÑÐ¾Ð»ÑÐºÐ¾ ÑÑÐ°ÑÑÐµ Ð·Ð½Ð°ÑÐµÐ½Ð¸Ñ Ð¿Ð¾ ÑÐ¼Ð¾Ð»ÑÐ°Ð½Ð¸Ñ, Ð½Ðµ ÑÑÐ¾Ð³Ð°Ñ Ð½Ð°ÑÑÑÐ¾Ð¹ÐºÐ¸ Ð¿Ð¾Ð»ÑÐ·Ð¾Ð²Ð°ÑÐµÐ»Ñ.
        db.execute("UPDATE settings SET min_price=0.01 WHERE min_price=0.10")
        db.execute("UPDATE settings SET max_price=0.38 WHERE max_price=0.50")
        db.execute("UPDATE settings SET check_interval=3 WHERE check_interval=15")

def ensure_settings(user_id):
    with db_connect() as db:
        db.execute(
            "INSERT OR IGNORE INTO settings (user_id) VALUES (?)",
            (user_id,),
        )

def get_settings(user_id):
    ensure_settings(user_id)

    with db_connect() as db:
        return db.execute(
            """
            SELECT min_price, max_price, min_amount, max_amount
            FROM settings
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()

def get_check_interval(user_id):
    ensure_settings(user_id)

    with db_connect() as db:
        row = db.execute(
            "SELECT check_interval FROM settings WHERE user_id = ?",
            (user_id,),
        ).fetchone()

    interval = row[0] if row else DEFAULT_CHECK_INTERVAL

    return (
        interval
        if interval in CHECK_INTERVALS
        else DEFAULT_CHECK_INTERVAL
    )

def save_setting(user_id, field, value):
    allowed = {
        "min_price",
        "max_price",
        "min_amount",
        "max_amount",
        "check_interval",
    }

    if field not in allowed:
        raise ValueError("ÐÐµÐ´Ð¾Ð¿ÑÑÑÐ¸Ð¼Ð¾Ðµ Ð¿Ð¾Ð»Ðµ Ð½Ð°ÑÑÑÐ¾Ð¹ÐºÐ¸")

    ensure_settings(user_id)

    with db_connect() as db:
        db.execute(
            f"UPDATE settings SET {field} = ? WHERE user_id = ?",
            (value, user_id),
        )

def allowed_user(user_id):
    if user_id == OWNER_ID:
        return True

    with db_connect() as db:
        return db.execute(
            "SELECT 1 FROM authorized_users WHERE user_id = ?",
            (user_id,),
        ).fetchone() is not None

def key_digest(value):
    return hashlib.sha256(
        value.encode("utf-8")
    ).hexdigest()

def log_action(user_id, offer_id, action):
    with db_connect() as db:
        db.execute(
            """
            INSERT INTO action_history
            (user_id, offer_id, action)
            VALUES (?, ?, ?)
            """,
            (user_id, str(offer_id or ""), action),
        )

def is_seen(user_id, offer_id):
    with db_connect() as db:
        return db.execute(
            """
            SELECT 1 FROM seen_offers_v2
            WHERE user_id = ? AND offer_id = ?
            """,
            (user_id, offer_id),
        ).fetchone() is not None

def mark_seen(user_id, offer_id):
    with db_connect() as db:
        db.execute(
            """
            INSERT OR IGNORE INTO seen_offers_v2
            (user_id, offer_id)
            VALUES (?, ?)
            """,
            (user_id, offer_id),
        )

def mark_many_seen(user_id, offers):
    with db_connect() as db:
        db.executemany(
            """
            INSERT OR IGNORE INTO seen_offers_v2
            (user_id, offer_id)
            VALUES (?, ?)
            """,
            [
                (user_id, offer["id"])
                for offer in offers
            ],
        )

def get_offer_price(user_id, offer_id):
    with db_connect() as db:
        row = db.execute(
            """
            SELECT price FROM offer_prices
            WHERE user_id = ? AND offer_id = ?
            """,
            (user_id, str(offer_id)),
        ).fetchone()

    return row[0] if row else None

def save_offer_price(user_id, offer_id, price):
    with db_connect() as db:
        db.execute(
            """
            INSERT INTO offer_prices
            (user_id, offer_id, price)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id, offer_id)
            DO UPDATE SET price = excluded.price
            """,
            (user_id, str(offer_id), float(price)),
        )

def save_many_offer_prices(user_id, offers):
    with db_connect() as db:
        db.executemany(
            """
            INSERT INTO offer_prices
            (user_id, offer_id, price)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id, offer_id)
            DO UPDATE SET price = excluded.price
            """,
            [
                (
                    user_id,
                    str(offer["id"]),
                    float(offer["price"]),
                )
                for offer in offers
            ],
        )


# ============================================================
# Ð¤ÐÐÐÐÐ¡ÐÐÐ«Ð Ð£Ð§ÐÐ¢
# ============================================================

def create_finance_pending(user_id, offer):
    with db_connect() as db:
        cursor = db.execute(
            """
            INSERT INTO finance_pending (user_id, offer_id, gold_amount)
            VALUES (?, ?, ?)
            """,
            (user_id, str(offer.get("id", "")), float(offer["amount"])),
        )
        return cursor.lastrowid


async def ask_finance_outcome(bot, user_id, offer):
    pending_id = create_finance_pending(user_id, offer)
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("â Ð£ÑÐ¿ÐµÑÐ½Ð°Ñ", callback_data=f"finout:{pending_id}:success"),
            InlineKeyboardButton("â ÐÐµÐ¹ÑÑÐ°Ð»ÑÐ½Ð°Ñ", callback_data=f"finout:{pending_id}:neutral"),
        ],
        [
            InlineKeyboardButton("â©ï¸ ÐÐ¾Ð·Ð²ÑÐ°Ñ", callback_data=f"finout:{pending_id}:refund"),
        ],
    ])
    await bot.send_message(
        chat_id=user_id,
        text=(
            "ð° <b>Ð¤Ð¸Ð½Ð°Ð½ÑÐ¾Ð²ÑÐ¹ ÑÑÑÑ ÑÐ´ÐµÐ»ÐºÐ¸</b>\n"
            f"ÐÐ±ÑÑÐ²Ð»ÐµÐ½Ð¸Ðµ: <code>{safe(offer.get('id', ''))}</code>\n"
            f"ÐÐ¾Ð»Ð¸ÑÐµÑÑÐ²Ð¾: <b>{float(offer['amount']):g} Gold</b>\n\n"
            "Ð§ÐµÐ¼ Ð·Ð°ÐºÐ¾Ð½ÑÐ¸Ð»Ð°ÑÑ ÑÑÐ° Ð¿Ð¾ÐºÑÐ¿ÐºÐ°?"
        ),
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
    )


def finance_period_clause(period):
    clauses = {
        "day": "datetime(created_at) >= datetime('now', '-1 day')",
        "week": "datetime(created_at) >= datetime('now', '-7 days')",
        "month": "datetime(created_at) >= datetime('now', '-30 days')",
        "all": "1=1",
    }
    return clauses.get(period, clauses["all"])


async def show_finance(message, user_id, period="all"):
    period = period if period in {"day", "week", "month", "all"} else "all"
    clause = finance_period_clause(period)
    with db_connect() as db:
        total, success, neutral, refunds = db.execute(
            f"""
            SELECT COUNT(*),
                   SUM(CASE WHEN outcome='success' THEN 1 ELSE 0 END),
                   SUM(CASE WHEN outcome='neutral' THEN 1 ELSE 0 END),
                   SUM(CASE WHEN outcome='refund' THEN 1 ELSE 0 END)
            FROM finance_deals
            WHERE user_id=? AND {clause}
            """,
            (user_id,),
        ).fetchone()
        revenue, expenses, profit, avg_expense = db.execute(
            f"""
            SELECT COALESCE(SUM(revenue),0),
                   COALESCE(SUM(expense),0),
                   COALESCE(SUM(profit),0),
                   COALESCE(AVG(expense),0)
            FROM finance_deals
            WHERE user_id=? AND outcome!='refund' AND {clause}
            """,
            (user_id,),
        ).fetchone()
        covered, not_covered = db.execute(
            f"""
            SELECT COALESCE(SUM(CASE WHEN commission_covered=1 THEN 1 ELSE 0 END),0),
                   COALESCE(SUM(CASE WHEN commission_covered=0 THEN 1 ELSE 0 END),0)
            FROM finance_deals
            WHERE user_id=? AND outcome!='refund' AND {clause}
            """,
            (user_id,),
        ).fetchone()
        history = db.execute(
            f"""
            SELECT offer_id, gold_amount, outcome, expense, revenue, profit, created_at
            FROM finance_deals
            WHERE user_id=? AND {clause}
            ORDER BY id DESC LIMIT 8
            """,
            (user_id,),
        ).fetchall()

    periods = [
        ("day", "ÐÐµÐ½Ñ"),
        ("week", "ÐÐµÐ´ÐµÐ»Ñ"),
        ("month", "ÐÐµÑÑÑ"),
        ("all", "ÐÑÑ Ð²ÑÐµÐ¼Ñ"),
    ]
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton(label, callback_data=f"finperiod:{key}") for key, label in periods]
    ])
    labels = {"day": "Ð·Ð° Ð´ÐµÐ½Ñ", "week": "Ð·Ð° Ð½ÐµÐ´ÐµÐ»Ñ", "month": "Ð·Ð° Ð¼ÐµÑÑÑ", "all": "Ð·Ð° Ð²ÑÑ Ð²ÑÐµÐ¼Ñ"}
    outcome_labels = {"success": "ÑÑÐ¿ÐµÑÐ½Ð°Ñ", "neutral": "Ð½ÐµÐ¹ÑÑÐ°Ð»ÑÐ½Ð°Ñ", "refund": "Ð²Ð¾Ð·Ð²ÑÐ°Ñ"}
    lines = [
        "ð° <b>Ð¤ÐÐÐÐÐ¡ÐÐÐ«Ð Ð£Ð§ÐÐ¢</b>",
        f"<i>{labels[period]}</i>",
        "ââââââââââââââââââ",
        f"ð¦ Ð¡Ð´ÐµÐ»Ð¾Ðº: <b>{total or 0}</b>",
        f"â Ð£ÑÐ¿ÐµÑÐ½ÑÑ: <b>{success or 0}</b>",
        f"â ÐÐµÐ¹ÑÑÐ°Ð»ÑÐ½ÑÑ: <b>{neutral or 0}</b>",
        f"â©ï¸ ÐÐ¾Ð·Ð²ÑÐ°ÑÐ¾Ð²: <b>{refunds or 0}</b>",
        "ââââââââââââââââââ",
        f"ð ÐÑÑÑÑÐºÐ°: <b>{revenue:.2f} â½</b>",
        f"ð§¾ Ð Ð°ÑÑÐ¾Ð´Ñ: <b>{expenses:.2f} â½</b>",
        f"{'ð¢' if profit >= 0 else 'ð´'} ÐÑÐ¸Ð±ÑÐ»Ñ/ÑÐ±ÑÑÐ¾Ðº: <b>{profit:+.2f} â½</b>",
        f"ð Ð¡ÑÐµÐ´Ð½Ð¸Ð¹ ÑÐ°ÑÑÐ¾Ð´ Ð½Ð° ÑÐ´ÐµÐ»ÐºÑ: <b>{avg_expense:.2f} â½</b>",
        f"ÐÐ¾Ð¼Ð¸ÑÑÐ¸Ñ Ð¾Ð¿Ð»Ð°ÑÐ¸Ð» Ð¿ÑÐ¾Ð´Ð°Ð²ÐµÑ: <b>{covered}</b>",
        f"ÐÐ¾Ð¼Ð¸ÑÑÐ¸Ñ Ð¾Ð¿Ð»Ð°ÑÐ¸Ð» Ð¿Ð¾ÐºÑÐ¿Ð°ÑÐµÐ»Ñ: <b>{not_covered}</b>",
        "ââââââââââââââââââ",
        "<b>ÐÐ¾ÑÐ»ÐµÐ´Ð½Ð¸Ðµ ÑÐ´ÐµÐ»ÐºÐ¸:</b>",
    ]
    if history:
        for offer_id, gold, outcome, expense, rev, net, created in history:
            lines.append(
                f"â¢ {safe(created)} Â· {outcome_labels.get(outcome, outcome)} Â· "
                f"{gold:g} Gold Â· ÑÐ°ÑÑÐ¾Ð´ {expense:.2f} â½ Â· Ð¸ÑÐ¾Ð³ {net:+.2f} â½"
            )
    else:
        lines.append("ÐÐ¾ÐºÐ° Ð·Ð°Ð¿Ð¸ÑÐµÐ¹ Ð½ÐµÑ.")
    await message.reply_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
    )


async def finance_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = update.effective_user.id
    if not allowed_user(user_id):
        await query.answer("ÐÐµÑ Ð´Ð¾ÑÑÑÐ¿Ð°.", show_alert=True)
        return
    data = query.data or ""

    if data.startswith("finperiod:"):
        await query.answer()
        period = data.split(":", 1)[1]
        await show_finance(query.message, user_id, period)
        return

    parts = data.split(":")
    if len(parts) != 3:
        await query.answer("ÐÐµÐºÐ¾ÑÑÐµÐºÑÐ½ÑÐ¹ Ð·Ð°Ð¿ÑÐ¾Ñ.", show_alert=True)
        return
    action, pending_raw, value = parts
    try:
        pending_id = int(pending_raw)
    except ValueError:
        await query.answer("ÐÐµÐºÐ¾ÑÑÐµÐºÑÐ½ÑÐ¹ Ð·Ð°Ð¿ÑÐ¾Ñ.", show_alert=True)
        return

    if action == "finout":
        if value not in {"success", "neutral", "refund"}:
            await query.answer("ÐÐµÐºÐ¾ÑÑÐµÐºÑÐ½ÑÐ¹ Ð²Ð°ÑÐ¸Ð°Ð½Ñ.", show_alert=True)
            return
        with db_connect() as db:
            cursor = db.execute(
                """
                UPDATE finance_pending SET outcome=?
                WHERE id=? AND user_id=? AND outcome IS NULL
                """,
                (value, pending_id, user_id),
            )
        if cursor.rowcount != 1:
            await query.answer("Ð­ÑÐ° Ð°Ð½ÐºÐµÑÐ° ÑÐ¶Ðµ Ð·Ð°Ð¿Ð¾Ð»Ð½ÐµÐ½Ð° Ð¸Ð»Ð¸ ÑÑÑÐ°ÑÐµÐ»Ð°.", show_alert=True)
            return
        await query.answer()
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("ÐÐ°, Ð¿ÑÐ¾Ð´Ð°Ð²ÐµÑ", callback_data=f"finfee:{pending_id}:yes"),
            InlineKeyboardButton("ÐÐµÑ, ÑÐ°Ð¼", callback_data=f"finfee:{pending_id}:no"),
        ]])
        await query.message.reply_text(
            "ÐÑÐ¾ Ð¾Ð¿Ð»Ð°ÑÐ¸Ð» ÐºÐ¾Ð¼Ð¸ÑÑÐ¸Ñ FunPay?",
            reply_markup=keyboard,
        )
        return

    if action == "finfee":
        if value not in {"yes", "no"}:
            await query.answer("ÐÐµÐºÐ¾ÑÑÐµÐºÑÐ½ÑÐ¹ Ð²Ð°ÑÐ¸Ð°Ð½Ñ.", show_alert=True)
            return
        covered = 1 if value == "yes" else 0
        with db_connect() as db:
            row = db.execute(
                """
                SELECT gold_amount FROM finance_pending
                WHERE id=? AND user_id=? AND outcome IS NOT NULL
                  AND commission_covered IS NULL
                """,
                (pending_id, user_id),
            ).fetchone()
            if not row:
                await query.answer("Ð­ÑÐ° Ð°Ð½ÐºÐµÑÐ° ÑÐ¶Ðµ Ð·Ð°Ð¿Ð¾Ð»Ð½ÐµÐ½Ð° Ð¸Ð»Ð¸ ÑÑÑÐ°ÑÐµÐ»Ð°.", show_alert=True)
                return
            updated = db.execute(
                """
                UPDATE finance_pending SET commission_covered=?
                WHERE id=? AND user_id=? AND commission_covered IS NULL
                """,
                (covered, pending_id, user_id),
            )
            if updated.rowcount != 1:
                await query.answer("Ð­ÑÐ° Ð°Ð½ÐºÐµÑÐ° ÑÐ¶Ðµ Ð·Ð°Ð¿Ð¾Ð»Ð½ÐµÐ½Ð°.", show_alert=True)
                return
        await query.answer()
        prompt = await query.message.reply_text(
            f"ÐÐ²ÐµÐ´Ð¸ Ð¾Ð±ÑÑÑ ÑÑÐ¼Ð¼Ñ ÑÐ°ÑÑÐ¾Ð´Ð¾Ð² Ð½Ð° ÑÑÑ Ð¿Ð¾ÐºÑÐ¿ÐºÑ Ð² ÑÑÐ±Ð»ÑÑ.\n"
            f"ÐÐ¾Ð»Ð¸ÑÐµÑÑÐ²Ð¾: {row[0]:g} Gold.\n"
            "ÐÐ¾Ð¶Ð½Ð¾ Ð½Ð°Ð¿Ð¸ÑÐ°ÑÑ, Ð½Ð°Ð¿ÑÐ¸Ð¼ÐµÑ: 40 Ð¸Ð»Ð¸ 40,50.",
            reply_markup=ForceReply(selective=True, input_field_placeholder="Ð¡ÑÐ¼Ð¼Ð° Ð² â½"),
        )
        with db_connect() as db:
            db.execute(
                """
                UPDATE finance_pending SET expense_prompt_message_id=?
                WHERE id=? AND user_id=?
                """,
                (prompt.message_id, pending_id, user_id),
            )
        return


async def handle_finance_expense(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    if not message or not message.reply_to_message:
        return False
    user_id = update.effective_user.id
    reply_id = message.reply_to_message.message_id
    with db_connect() as db:
        pending = db.execute(
            """
            SELECT id, offer_id, gold_amount, outcome, commission_covered
            FROM finance_pending
            WHERE user_id=? AND expense_prompt_message_id=?
            """,
            (user_id, reply_id),
        ).fetchone()
    if not pending:
        return False

    raw = (message.text or "").strip().replace(",", ".").replace(" ", "")
    try:
        expense = float(raw)
        if not (expense >= 0 and expense < float("inf")):
            raise ValueError
    except ValueError:
        await message.reply_text("ÐÐ²ÐµÐ´Ð¸ Ð½ÐµÐ¾ÑÑÐ¸ÑÐ°ÑÐµÐ»ÑÐ½ÑÑ ÑÑÐ¼Ð¼Ñ, Ð½Ð°Ð¿ÑÐ¸Ð¼ÐµÑ 40 Ð¸Ð»Ð¸ 40,50.")
        return True

    pending_id, offer_id, gold_amount, outcome, covered = pending
    remaining_gold = gold_amount * (0.8 if covered else 0.64)
    revenue = remaining_gold * GOLD_SELL_RATE
    profit = revenue - expense

    with db_connect() as db:
        # ÐÐ¾Ð²ÑÐ¾ÑÐ½ÑÐ¹ Ð¾ÑÐ²ÐµÑ Ð½Ðµ ÑÐ¾Ð·Ð´Ð°ÑÑ Ð²ÑÐ¾ÑÑÑ Ð·Ð°Ð¿Ð¸ÑÑ: ÑÐ´Ð°Ð»ÐµÐ½Ð¸Ðµ Ð¸ Ð²ÑÑÐ°Ð²ÐºÐ° Ð² Ð¾Ð´Ð½Ð¾Ð¹ ÑÑÐ°Ð½Ð·Ð°ÐºÑÐ¸Ð¸.
        current = db.execute(
            "SELECT id FROM finance_pending WHERE id=? AND user_id=?",
            (pending_id, user_id),
        ).fetchone()
        if not current:
            await message.reply_text("Ð­ÑÐ° Ð°Ð½ÐºÐµÑÐ° ÑÐ¶Ðµ Ð¾Ð±ÑÐ°Ð±Ð¾ÑÐ°Ð½Ð°.")
            return True
        db.execute(
            """
            INSERT INTO finance_deals
            (user_id, offer_id, gold_amount, outcome, commission_covered,
             expense, revenue, profit)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (user_id, offer_id, gold_amount, outcome, covered, expense, revenue, profit),
        )
        db.execute(
            "DELETE FROM finance_pending WHERE id=? AND user_id=?",
            (pending_id, user_id),
        )

    if outcome == "refund":
        result_text = "ÐÐ¾Ð·Ð²ÑÐ°Ñ ÑÐ¾ÑÑÐ°Ð½ÑÐ½ Ð¾ÑÐ´ÐµÐ»ÑÐ½Ð¾ Ð¸ Ð½Ðµ Ð²ÐºÐ»ÑÑÑÐ½ Ð² ÑÐ¸Ð½Ð°Ð½ÑÐ¾Ð²ÑÐµ Ð¸ÑÐ¾Ð³Ð¸."
    else:
        result_text = (
            f"Ð Ð°ÑÑÑÑ: {remaining_gold:.2f} Gold Ã {GOLD_SELL_RATE:.2f} â½ = "
            f"{revenue:.2f} â½ Ð²ÑÑÑÑÐºÐ¸.\n"
            f"ÐÑÐ¾Ð³: <b>{profit:+.2f} â½</b>."
        )
    await message.reply_text(
        "â Ð¡Ð´ÐµÐ»ÐºÐ° Ð·Ð°Ð¿Ð¸ÑÐ°Ð½Ð°.\n" + result_text,
        parse_mode=ParseMode.HTML,
        reply_markup=MAIN_MENU,
    )
    return True


# ============================================================
# Ð¤ÐÐ ÐÐÐ¢ÐÐ ÐÐÐÐÐÐ
# ============================================================

def fmt(value):
    return (
        f"{value:.3f}"
        .rstrip("0")
        .rstrip(".")
        .replace(".", ",")
    )

def safe(value):
    return html.escape(
        str(value or "ÐÐµ ÑÐºÐ°Ð·Ð°Ð½"),
        quote=True,
    )

def settings_text(user_id, context):
    min_p, max_p, min_a, max_a = get_settings(user_id)

    tasks = context.application.bot_data.setdefault(
        MONITORS_KEY, {}
    )

    task = tasks.get(user_id)
    running = task is not None and not task.done()

    duration = context.user_data.get(
        "monitor_duration", 21600
    )

    interval = get_check_interval(user_id)

    duration_text = DURATIONS.get(
        duration, DURATIONS[21600]
    )

    status_text = (
        f"ð¢ Ð Ð°Ð±Ð¾ÑÐ°ÐµÑ ({duration_text})"
        if running
        else "âª ÐÑÑÐ°Ð½Ð¾Ð²Ð»ÐµÐ½"
    )

    return (
        "âï¸ <b>Ð¢ÐÐÐ ÐÐÐ¡Ð¢Ð ÐÐÐÐ</b>\n"
        "ââââââââââââââââââ\n"
        f"ð° Ð¦ÐµÐ½Ð° Ð·Ð° 1 Gold: "
        f"<b>{fmt(min_p)}â{fmt(max_p)} â½</b>\n"
        f"ð¦ ÐÐ¾Ð»Ð¸ÑÐµÑÑÐ²Ð¾: "
        f"<b>{min_a}â{max_a} Gold</b>\n"
        f"â± ÐÐ»Ð¸ÑÐµÐ»ÑÐ½Ð¾ÑÑÑ: <b>{duration_text}</b>\n"
        f"ð ÐÐ½ÑÐµÑÐ²Ð°Ð»: "
        f"<b>{CHECK_INTERVALS[interval]}</b>\n"
        f"ð¡ ÐÐ¾Ð½Ð¸ÑÐ¾ÑÐ¸Ð½Ð³: <b>{status_text}</b>"
    )

# ============================================================
# ÐÐ ÐÐÐ¯ ÐÐ£ÐÐÐÐÐÐ¦ÐÐ
# ============================================================

def parse_published_time(value):
    if not value:
        return None

    value = str(value).strip()

    if re.fullmatch(r"\d{10,13}", value):
        try:
            number = int(value)

            if number > 10**12:
                number /= 1000

            return float(number)

        except (ValueError, OverflowError):
            return None

    try:
        parsed = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )

        if parsed.tzinfo is None:
            parsed = parsed.replace(
                tzinfo=timezone.utc
            )

        return parsed.timestamp()

    except ValueError:
        pass

    for date_format in (
        "%d.%m.%Y %H:%M",
        "%d.%m.%Y, %H:%M",
        "%Y-%m-%d %H:%M:%S",
    ):
        try:
            parsed = datetime.strptime(
                value, date_format
            )

            parsed = parsed.replace(
                tzinfo=timezone.utc
            )

            return parsed.timestamp()

        except ValueError:
            continue

    normalized = value.lower().replace("Ñ", "Ðµ")

    if "ÑÐ¾Ð»ÑÐºÐ¾ ÑÑÐ¾" in normalized or "ÑÐµÐ¹ÑÐ°Ñ" in normalized:
        return time.time()

    match = re.search(
        r"(\d+)\s*(ÑÐµÐºÑÐ½Ð´\w*|ÑÐµÐº\.?|Ð¼Ð¸Ð½ÑÑ\w*|Ð¼Ð¸Ð½\.?|"
        r"ÑÐ°Ñ\w*|Ð´Ð½\w*|Ð´ÐµÐ½Ñ)\s*Ð½Ð°Ð·Ð°Ð´",
        normalized,
    )

    if match:
        number = int(match.group(1))
        unit = match.group(2)

        if unit.startswith("ÑÐµÐº"):
            seconds = number
        elif unit.startswith("Ð¼Ð¸Ð½"):
            seconds = number * 60
        elif unit.startswith("ÑÐ°Ñ"):
            seconds = number * 3600
        else:
            seconds = number * 86400

        return time.time() - seconds

    return None

def extract_published_time(row):
    candidates = []

    for attribute in (
        "data-time",
        "data-timestamp",
        "data-created-at",
        "data-date",
        "datetime",
        "title",
    ):
        value = row.get(attribute)

        if value:
            candidates.append(value)

    for element in row.select(
        "time, [data-time], [data-timestamp], "
        "[data-created-at], [datetime]"
    ):
        for attribute in (
            "datetime",
            "data-time",
            "data-timestamp",
            "data-created-at",
            "title",
        ):
            value = element.get(attribute)

            if value:
                candidates.append(value)

        text_value = element.get_text(
            " ", strip=True
        )

        if text_value:
            candidates.append(text_value)

    card_text = row.get_text(" ", strip=True)

    match = re.search(
        r"(ÑÐ¾Ð»ÑÐºÐ¾ ÑÑÐ¾|\d+\s*(?:ÑÐµÐºÑÐ½Ð´\w*|ÑÐµÐº\.?|"
        r"Ð¼Ð¸Ð½ÑÑ\w*|Ð¼Ð¸Ð½\.?|ÑÐ°Ñ\w*|Ð´Ð½\w*|Ð´ÐµÐ½Ñ)\s*Ð½Ð°Ð·Ð°Ð´)",
        card_text.lower().replace("Ñ", "Ðµ"),
    )

    if match:
        candidates.append(match.group(1))

    for candidate in candidates:
        timestamp = parse_published_time(candidate)

        if timestamp is not None:
            return timestamp

    return None

def is_published_recently(
    offer,
    seconds=RECENT_SECONDS,
):
    published_at = offer.get("published_at")

    if published_at is None:
        return False

    age = time.time() - published_at

    return 0 <= age <= seconds

# ============================================================
# ÐÐÐ Ð¡ÐÐÐ FUNPAY GOLD
# ============================================================

def parse_number(text):
    if not text:
        return None

    cleaned = (
        text.replace("\xa0", " ")
        .replace(",", ".")
        .replace(" ", "")
    )

    match = re.search(
        r"\d+(?:\.\d+)?",
        cleaned,
    )

    if not match:
        return None

    try:
        return float(match.group())
    except ValueError:
        return None

def fetch_page():
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) "
            "Version/17.0 Mobile/15E148 Safari/604.1"
        ),
        "Accept-Language": "ru-RU,ru;q=0.9",
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
    }

    response = requests.get(
        CATEGORY_URL,
        headers=headers,
        cookies={
            "cy": "rub",
            "locale": "ru",
        },
        timeout=25,
    )

    response.raise_for_status()

    return response

def fetch_offers():
    response = fetch_page()

    soup = BeautifulSoup(
        response.text,
        "html.parser",
    )

    rows = soup.select("a.tc-item")
    offers = []
    skipped_currency = 0

    logger.info(
        "FunPay Gold: ÐºÐ°ÑÑÐ¾ÑÐµÐº Ð½Ð°Ð¹Ð´ÐµÐ½Ð¾: %s",
        len(rows),
    )

    for row in rows:
        price_element = row.select_one(".tc-price")
        amount_element = row.select_one(".tc-amount")

        if not price_element or not amount_element:
            continue

        price_text = price_element.get_text(
            " ", strip=True
        )

        normalized = price_text.lower()

        is_rub = (
            "â½" in price_text
            or "rub" in normalized
            or "ÑÑÐ±" in normalized
        )

        if not is_rub:
            skipped_currency += 1
            continue

        price = parse_number(price_text)

        amount = parse_number(
            amount_element.get_text(
                " ", strip=True
            )
        )

        if price is None or amount is None:
            continue

        href = row.get("href")

        if not href:
            continue

        link = urljoin(CATEGORY_URL, href)
        parsed = urlparse(link)

        if (
            parsed.scheme not in ("http", "https")
            or parsed.netloc.lower() not in (
                "funpay.com",
                "www.funpay.com",
            )
        ):
            continue

        query = parse_qs(parsed.query)

        offer_id = (
            query.get("id", [None])[0]
            or parsed.path.rstrip("/")
            + (
                "?" + parsed.query
                if parsed.query
                else ""
            )
        )

        seller_element = row.select_one(
            ".media-user-name"
        )

        seller = (
            seller_element.get_text(
                " ", strip=True
            )
            if seller_element
            else "ÐÐµ ÑÐºÐ°Ð·Ð°Ð½"
        )

        seller_link = None

        if seller_element:
            seller_anchor = (
                seller_element
                if seller_element.name == "a"
                else seller_element.find_parent("a")
            )

            if (
                seller_anchor
                and seller_anchor.get("href")
            ):
                candidate = urljoin(
                    CATEGORY_URL,
                    seller_anchor["href"],
                )

                parsed_seller = urlparse(candidate)

                if (
                    parsed_seller.scheme
                    in ("http", "https")
                    and parsed_seller.netloc.lower()
                    in ("funpay.com", "www.funpay.com")
                    and parsed_seller.path.startswith("/users/")
                ):
                    seller_link = candidate

        platform_element = (
            row.select_one(".tc-server")
            or row.select_one(".tc-side")
            or row.select_one(".tc-desc-text")
        )

        platform = (
            platform_element.get_text(
                " ", strip=True
            )
            if platform_element
            else "ÐÐµ ÑÐºÐ°Ð·Ð°Ð½Ð°"
        )

        offers.append({
            "id": str(offer_id),
            "price": price,
            "amount": int(amount),
            "platform": platform,
            "seller": seller,
            "seller_link": seller_link,
            "link": link,
            "published_at": extract_published_time(row),
        })

    logger.info(
        "FunPay Gold: ÑÑÐ±Ð»ÑÐ²ÑÑ Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ð¹: %s; "
        "Ð¿ÑÐ¾Ð¿ÑÑÐµÐ½Ð¾ Ð¸Ð·-Ð·Ð° Ð²Ð°Ð»ÑÑÑ: %s",
        len(offers),
        skipped_currency,
    )

    if not offers and rows and skipped_currency:
        raise ValueError(
            "FunPay Ð²ÐµÑÐ½ÑÐ» ÑÐµÐ½Ñ Ð½Ðµ Ð² ÑÑÐ±Ð»ÑÑ. "
            "ÐÑÐ¾Ð²ÐµÑÑ Ð²Ð°Ð»ÑÑÑ ÑÑÑÐ°Ð½Ð¸ÑÑ FunPay."
        )

    return offers

# ============================================================
# Ð¤ÐÐÐ¬Ð¢Ð Ð« Ð Ð¡ÐÐÐÐ©ÐÐÐÐ¯ GOLD
# ============================================================

def matching_offers(user_id, offers):
    (
        min_price,
        max_price,
        min_amount,
        max_amount,
    ) = get_settings(user_id)

    result = [
        offer
        for offer in offers
        if (
            min_price <= offer["price"] <= max_price
            and min_amount <= offer["amount"] <= max_amount
        )
    ]

    result.sort(
        key=lambda item: item["price"]
    )

    return result

def offer_keyboard(offer):
    offer_id = str(offer["id"])[:40]

    return InlineKeyboardMarkup([[
        InlineKeyboardButton(
            "ð ÐÑÐºÑÑÑÑ Ð½Ð° FunPay",
            url=offer["link"],
        ),
        InlineKeyboardButton(
            "ÐÑÐ¾Ð¿ÑÑÑÐ¸ÑÑ",
            callback_data=f"skip:{offer_id}",
        ),
    ]])

def offer_message(
    offer,
    number=None,
    recent=False,
    old_price=None,
):
    if old_price is not None:
        heading = (
            "ð <b>ÐÐÐÐÐÐÐÐÐ Ð¦ÐÐÐ« ÐÐÐªÐ¯ÐÐÐÐÐÐ¯</b>"
        )
    elif recent:
        heading = (
            "ð <b>ÐÐÐªÐ¯ÐÐÐÐÐÐ ÐÐ ÐÐÐ¡ÐÐÐÐÐÐ 2 ÐÐÐÐ£Ð¢Ð«</b>"
        )
    elif number is not None:
        heading = (
            f"ð <b>ÐÐÐªÐ¯ÐÐÐÐÐÐ â{number}</b>"
        )
    else:
        heading = (
            "ðª <b>ÐÐÐÐÐ ÐÐÐªÐ¯ÐÐÐÐÐÐ FUNPAY</b>"
        )

    seller_name = safe(offer["seller"])
    seller_link = offer.get("seller_link")

    if seller_link:
        seller_text = (
            f'<a href="{html.escape(seller_link, quote=True)}">'
            f'{seller_name}</a>'
        )
    else:
        seller_text = seller_name

    if old_price is not None:
        price_text = (
            f"ð° ÐÑÐ»Ð¾: <b>{fmt(old_price)} â½</b>\n"
            f"ð Ð¡ÑÐ°Ð»Ð¾: "
            f"<b>{fmt(offer['price'])} â½ Ð·Ð° 1 Gold</b>"
        )
    else:
        price_text = (
            f"ð° Ð¦ÐµÐ½Ð°: "
            f"<b>{fmt(offer['price'])} â½ Ð·Ð° 1 Gold</b>"
        )

    return (
        f"{heading}\n"
        "ââââââââââââââââââ\n"
        f"{price_text}\n"
        f"ð¦ ÐÐ¾Ð»Ð¸ÑÐµÑÑÐ²Ð¾: "
        f"<b>{offer['amount']} Gold</b>\n"
        f"ð± ÐÐ»Ð°ÑÑÐ¾ÑÐ¼Ð°: "
        f"<b>{safe(offer['platform'])}</b>\n"
        f"ð¤ ÐÑÐ¾Ð´Ð°Ð²ÐµÑ: {seller_text}\n"
        "ââââââââââââââââââ\n"
        "ÐÐ°Ð¶Ð¼Ð¸ ÐºÐ½Ð¾Ð¿ÐºÑ, ÑÑÐ¾Ð±Ñ Ð¾ÑÐºÑÑÑÑ Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ðµ Ð½Ð° FunPay.\n"
        "ÐÐ¾ÐºÑÐ¿ÐºÑ Ð¸ Ð¾Ð¿Ð»Ð°ÑÑ ÑÑ Ð¿Ð¾Ð´ÑÐ²ÐµÑÐ¶Ð´Ð°ÐµÑÑ ÑÐ°Ð¼Ð¾ÑÑÐ¾ÑÑÐµÐ»ÑÐ½Ð¾."
    )

async def send_search_results(message, user_id):
    await message.reply_text(
        "ð ÐÐ©Ð£ ÐÐÐªÐ¯ÐÐÐÐÐÐ¯...\n"
        "ÐÑÐ¾Ð²ÐµÑÑÑ Ð¿ÑÐ±Ð»Ð¸ÑÐ½ÑÑ ÑÑÑÐ°Ð½Ð¸ÑÑ FunPay.",
        reply_markup=MAIN_MENU,
    )

    try:
        offers = await asyncio.to_thread(
            fetch_offers
        )

        matches = matching_offers(
            user_id,
            offers,
        )

    except Exception as error:
        logger.exception("ÐÑÐ¸Ð±ÐºÐ° Ð¿Ð¾Ð¸ÑÐºÐ°")

        await message.reply_text(
            f"â ï¸ ÐÑÐ¸Ð±ÐºÐ° Ð¿Ð¾Ð¸ÑÐºÐ°: "
            f"{type(error).__name__}: {safe(error)}",
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU,
        )

        return

    if not matches:
        await message.reply_text(
            "ð ÐÐ¾Ð´ÑÐ¾Ð´ÑÑÐ¸Ñ Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ð¹ Ð¿Ð¾ÐºÐ° Ð½ÐµÑ. "
            "ÐÐ¾Ð¿ÑÐ¾Ð±ÑÐ¹ Ð¸Ð·Ð¼ÐµÐ½Ð¸ÑÑ ÑÐ¸Ð»ÑÑÑÑ.",
            reply_markup=MAIN_MENU,
        )
        return

    await message.reply_text(
        f"â ÐÐ°Ð¹Ð´ÐµÐ½Ð¾ Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ð¹: {len(matches)}",
        reply_markup=MAIN_MENU,
    )

    for index, offer in enumerate(
        matches[:20],
        start=1,
    ):
        await message.reply_text(
            offer_message(offer, index),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            reply_markup=offer_keyboard(offer),
        )

# ============================================================
# Ð¡ÐÐÐÐÐÐ  ÐÐ ÐÐÐÐÐ¢ÐÐ FUNPAY
# ============================================================

def normalize_item_name(name):
    name = str(name or "").lower().replace("Ñ", "Ðµ")

    name = re.sub(r"https?://\S+", " ", name)
    name = re.sub(r"[^\w\s]", " ", name)
    name = re.sub(r"\s+", " ", name).strip()

    ignored = {
        "Ð¿ÑÐ¾Ð´Ð°Ð¼", "Ð¿ÑÐ¾Ð´Ð°Ð¶Ð°", "ÐºÑÐ¿Ð¸ÑÑ", "Ð¿Ð¾ÐºÑÐ¿ÐºÐ°",
        "Ð´ÐµÑÐµÐ²Ð¾", "ÑÐºÐ¸Ð´ÐºÐ°", "ÑÑÐ¾ÑÐ½Ð¾", "Ð¾Ð±Ð¼ÐµÐ½",
        "Ð¾ÑÐ´Ð°Ð¼", "Ð»Ð¾Ñ", "funpay", "Ð¿ÑÐ¾Ð´Ð°Ñ",
        "Ð°ÐºÐºÐ°ÑÐ½Ñ", "Ð°ÐºÐº", "ÑÐµÐ½Ð°", "ÑÑÐ±", "ÑÑÐ±Ð»ÐµÐ¹",
    }

    words = [
        word for word in name.split()
        if word not in ignored and len(word) > 1
    ]

    return " ".join(words)

def item_name_similarity(first, second):
    a = normalize_item_name(first)
    b = normalize_item_name(second)

    if not a or not b:
        return 0.0

    words_a = set(a.split())
    words_b = set(b.split())

    if not words_a or not words_b:
        return 0.0

    common = words_a & words_b
    union = words_a | words_b

    jaccard = len(common) / len(union)
    sequence = SequenceMatcher(None, a, b).ratio()

    score = 0.65 * jaccard + 0.35 * sequence

    if not common:
        score *= 0.5

    return score

def parse_item_price(text):
    if not text:
        return None

    text = (
        str(text)
        .replace("\xa0", " ")
        .replace("\u202f", " ")
        .strip()
    )

    match = re.search(
        r"\d[\d\s]*(?:[,.]\d+)?",
        text,
    )

    if not match:
        return None

    try:
        return float(
            match.group()
            .replace(" ", "")
            .replace(",", ".")
        )
    except ValueError:
        return None

def fetch_item_offers():
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/130.0.0.0 Safari/130.0.0.0"
        ),
        "Accept": (
            "text/html,application/xhtml+xml,"
            "application/xml;q=0.9,*/*;q=0.8"
        ),
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
        "Cache-Control": "no-cache",
    }

    session = requests.Session()
    session.headers.update(headers)

    response = session.get(
        ITEM_CATEGORY_URL,
        cookies={
            "cy": "rub",
            "locale": "ru",
        },
        timeout=30,
    )

    logger.info(
        "Ð¡Ð½Ð°Ð¹Ð¿ÐµÑ FunPay HTTP: %s",
        response.status_code,
    )

    logger.info(
        "Ð¡Ð½Ð°Ð¹Ð¿ÐµÑ FunPay URL: %s",
        response.url,
    )

    response.raise_for_status()

    host = urlparse(response.url).netloc.lower()

    if host not in (
        "funpay.com",
        "www.funpay.com",
    ):
        raise RuntimeError(
            "FunPay Ð¿ÐµÑÐµÐ½Ð°Ð¿ÑÐ°Ð²Ð¸Ð» Ð½Ð° Ð½ÐµÐ¾Ð¶Ð¸Ð´Ð°Ð½Ð½ÑÐ¹ Ð°Ð´ÑÐµÑ."
        )

    if not response.text.strip():
        raise RuntimeError(
            "FunPay Ð²ÐµÑÐ½ÑÐ» Ð¿ÑÑÑÑÑ HTML-ÑÑÑÐ°Ð½Ð¸ÑÑ."
        )

    soup = BeautifulSoup(
        response.text,
        "html.parser",
    )

    cards = soup.select("a.tc-item")

    logger.info(
        "Ð¡Ð½Ð°Ð¹Ð¿ÐµÑ: Ð½Ð°Ð¹Ð´ÐµÐ½Ð¾ ÐºÐ°ÑÑÐ¾ÑÐµÐº: %s",
        len(cards),
    )

    if not cards:
        logger.warning(
            "Ð¡Ð½Ð°Ð¹Ð¿ÐµÑ: ÐºÐ°ÑÑÐ¾ÑÐºÐ¸ a.tc-item Ð½Ðµ Ð½Ð°Ð¹Ð´ÐµÐ½Ñ. "
            "Ð Ð°Ð·Ð¼ÐµÑ HTML: %s",
            len(response.text),
        )

        logger.warning(
            "ÐÐ°ÑÐ°Ð»Ð¾ HTML FunPay: %s",
            response.text[:1000],
        )

        return []

    offers = []
    skipped = {
        "title": 0,
        "price": 0,
        "currency": 0,
        "link": 0,
        "duplicate": 0,
    }

    seen_links = set()

    for card in cards:
        title_element = (
            card.select_one(".tc-desc-text")
            or card.select_one(".tc-item-title")
            or card.select_one(".tc-title")
            or card.select_one("[class*='desc-text']")
            or card.select_one("[class*='item-title']")
            or card.select_one("[class*='title']")
        )

        title = ""

        if title_element:
            title = title_element.get_text(
                " ",
                strip=True,
            )

        if not title:
            title = (
                card.get("title")
                or card.get("aria-label")
                or ""
            ).strip()

        if not title:
            skipped["title"] += 1
            continue

        price_element = (
            card.select_one(".tc-price")
            or card.select_one("[class*='tc-price']")
            or card.select_one("[class*='price']")
        )

        if not price_element:
            skipped["price"] += 1
            continue

        price_text = price_element.get_text(
            " ",
            strip=True,
        )

        if not price_text:
            skipped["price"] += 1
            continue

        normalized_price_text = (
            price_text.lower()
            .replace("\xa0", " ")
            .replace("\u202f", " ")
        )

        has_other_currency = any(
            symbol in normalized_price_text
            for symbol in ("$", "â¬", "â´", "â¸", "Â¥")
        )

        is_rub = (
            "â½" in price_text
            or "ÑÑÐ±" in normalized_price_text
            or "rub" in normalized_price_text
        )

        if has_other_currency or not is_rub:
            skipped["currency"] += 1
            continue

        price = parse_item_price(price_text)

        if price is None or price <= 0:
            skipped["price"] += 1
            continue

        href = card.get("href")

        if not href:
            skipped["link"] += 1
            continue

        link = urljoin(
            ITEM_CATEGORY_URL,
            href,
        )

        parsed = urlparse(link)

        if (
            parsed.scheme not in ("http", "https")
            or parsed.netloc.lower()
            not in ("funpay.com", "www.funpay.com")
        ):
            skipped["link"] += 1
            continue

        if link in seen_links:
            skipped["duplicate"] += 1
            continue

        seen_links.add(link)

        normalized_title = normalize_item_name(title)

        if not normalized_title:
            skipped["title"] += 1
            continue

        offers.append({
            "id": link,
            "title": title,
            "normalized_title": normalized_title,
            "price": price,
            "link": link,
            "currency": "RUB",
        })

    logger.info(
        "Ð¡Ð½Ð°Ð¹Ð¿ÐµÑ: Ð¾Ð±ÑÐ°Ð±Ð¾ÑÐ°Ð½Ð¾ Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ð¹: %s",
        len(offers),
    )

    logger.info(
        "Ð¡Ð½Ð°Ð¹Ð¿ÐµÑ: Ð¿ÑÐ¾Ð¿ÑÑÐµÐ½Ð¾ â Ð½Ð°Ð·Ð²Ð°Ð½Ð¸Ðµ: %s, "
        "ÑÐµÐ½Ð°: %s, Ð²Ð°Ð»ÑÑÐ°: %s, ÑÑÑÐ»ÐºÐ°: %s, Ð´ÑÐ±Ð»Ð¸ÐºÐ°ÑÑ: %s",
        skipped["title"],
        skipped["price"],
        skipped["currency"],
        skipped["link"],
        skipped["duplicate"],
    )

    if not offers:
        first_card = cards[0]

        logger.warning(
            "Ð¡Ð½Ð°Ð¹Ð¿ÐµÑ: Ð¿ÑÐ¸Ð¼ÐµÑ HTML Ð¿ÐµÑÐ²Ð¾Ð¹ ÐºÐ°ÑÑÐ¾ÑÐºÐ¸: %s",
            str(first_card)[:2500],
        )

    return offers

def group_similar_item_offers(offers):
    groups = []

    for offer in offers:
        best_group = None
        best_score = 0.0

        for group in groups:
            scores = [
                item_name_similarity(
                    offer["title"],
                    member["title"],
                )
                for member in group
            ]

            score = max(scores, default=0.0)

            if score > best_score:
                best_score = score
                best_group = group

        if (
            best_group is not None
            and best_score >= ITEM_SIMILARITY
        ):
            best_group.append(offer)
        else:
            groups.append([offer])

    return groups

def find_item_deals(offers):
    groups = group_similar_item_offers(offers)

    deals = []
    suitable_groups = 0

    for group in groups:
        if len(group) < ITEM_MIN_GROUP:
            continue

        suitable_groups += 1

        for offer in group:
            peer_prices = [
                item["price"]
                for item in group
                if item["id"] != offer["id"]
                and item["price"] > 0
            ]

            if len(peer_prices) < ITEM_MIN_GROUP - 1:
                continue

            peer_prices.sort()
            middle = len(peer_prices) // 2

            if len(peer_prices) % 2:
                median = peer_prices[middle]
            else:
                median = (
                    peer_prices[middle - 1]
                    + peer_prices[middle]
                ) / 2

            if median <= 0:
                continue

            discount = (
                1 - offer["price"] / median
            ) * 100

            if discount >= ITEM_DISCOUNT * 100:
                result = dict(offer)
                result["market_median"] = round(median, 2)
                result["discount_percent"] = round(discount, 1)
                result["similar_count"] = len(group)

                deals.append(result)

    logger.info(
        "Ð¡Ð½Ð°Ð¹Ð¿ÐµÑ: Ð²ÑÐµÐ³Ð¾ Ð³ÑÑÐ¿Ð¿ %d, "
        "Ð³ÑÑÐ¿Ð¿ Ð¼Ð¸Ð½Ð¸Ð¼ÑÐ¼ Ð¸Ð· %d Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ð¹: %d, "
        "Ð²ÑÐ³Ð¾Ð´Ð½ÑÑ Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ð¹: %d",
        len(groups),
        ITEM_MIN_GROUP,
        suitable_groups,
        len(deals),
    )

    return sorted(
        deals,
        key=lambda item: item["discount_percent"],
        reverse=True,
    )

async def scan_items(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    user_id = update.effective_user.id

    if not allowed_user(user_id):
        return

    await update.message.reply_text(
        "ð¯ <b>Ð¡ÐÐÐÐÐÐ  ÐÐ ÐÐÐÐÐ¢ÐÐ ÐÐÐÐ£Ð©ÐÐ</b>\n"
        "ââââââââââââââââââ\n"
        "ÐÑÐ¾Ð²ÐµÑÑÑ Ð¿ÑÐ±Ð»Ð¸ÑÐ½ÑÐµ Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ñ FunPay.\n"
        "Ð¡ÑÐ°Ð²Ð½Ð¸Ð²Ð°Ñ Ð¿Ð¾ÑÐ¾Ð¶Ð¸Ðµ Ð½Ð°Ð·Ð²Ð°Ð½Ð¸Ñ Ð¸ ÑÐµÐ½Ñ...",
        parse_mode=ParseMode.HTML,
        reply_markup=MAIN_MENU,
    )

    try:
        offers = await asyncio.to_thread(
            fetch_item_offers
        )

        deals = find_item_deals(
            offers
        )

    except Exception as error:
        logger.exception(
            "ÐÑÐ¸Ð±ÐºÐ° ÑÐ½Ð°Ð¹Ð¿ÐµÑÐ° Ð¿ÑÐµÐ´Ð¼ÐµÑÐ¾Ð²"
        )

        await update.message.reply_text(
            "â ï¸ ÐÐµ ÑÐ´Ð°Ð»Ð¾ÑÑ Ð¿ÑÐ¾Ð²ÐµÑÐ¸ÑÑ ÐºÐ°ÑÐµÐ³Ð¾ÑÐ¸Ñ FunPay.\n"
            f"ÐÑÐ¸Ð±ÐºÐ°: {type(error).__name__}: {safe(error)}",
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU,
        )

        return

    if not offers:
        await update.message.reply_text(
            "ÐÐ±ÑÑÐ²Ð»ÐµÐ½Ð¸Ñ Ð½Ðµ Ð½Ð°Ð¹Ð´ÐµÐ½Ñ.\n"
            "ÐÐ¾Ð´ÑÐ¾Ð±Ð½Ð¾ÑÑÐ¸ Ð¿ÑÐ¾Ð²ÐµÑÐºÐ¸ Ð·Ð°Ð¿Ð¸ÑÐ°Ð½Ñ Ð² Ð»Ð¾Ð³ GitHub Actions.",
            reply_markup=MAIN_MENU,
        )

        return

    if not deals:
        await update.message.reply_text(
            "ð ÐÑÐ¾Ð²ÐµÑÐºÐ° Ð·Ð°Ð²ÐµÑÑÐµÐ½Ð°.\n"
            f"ÐÐ°ÑÑÐ¾ÑÐµÐº Ð½Ð°Ð¹Ð´ÐµÐ½Ð¾: {len(offers)}\n"
            f"ÐÐ¾ÐºÐ° Ð½ÐµÑ Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ð¹ Ð´ÐµÑÐµÐ²Ð»Ðµ Ð¿Ð¾ÑÐ¾Ð¶Ð¸Ñ Ð¿ÑÐµÐ´Ð»Ð¾Ð¶ÐµÐ½Ð¸Ð¹ "
            f"Ð½Ð° {int(ITEM_DISCOUNT * 100)}% Ð¸Ð»Ð¸ Ð±Ð¾Ð»ÑÑÐµ.",
            reply_markup=MAIN_MENU,
        )

        return

    await update.message.reply_text(
        "ð¯ <b>ÐÐÐÐÐÐÐ« ÐÐÐÐÐÐÐÐ ÐÐ«ÐÐÐÐÐ«Ð ÐÐÐªÐ¯ÐÐÐÐÐÐ¯</b>\n"
        "ââââââââââââââââââ\n"
        f"ÐÑÐ¾Ð²ÐµÑÐµÐ½Ð¾ ÐºÐ°ÑÑÐ¾ÑÐµÐº: <b>{len(offers)}</b>\n"
        f"ÐÐ°Ð¹Ð´ÐµÐ½Ð¾ ÑÐ¾Ð²Ð¿Ð°Ð´ÐµÐ½Ð¸Ð¹: <b>{len(deals)}</b>\n"
        "Ð¡ÑÐ°Ð²Ð½ÐµÐ½Ð¸Ðµ Ð²ÑÐ¿Ð¾Ð»Ð½ÐµÐ½Ð¾ Ð¿Ð¾ Ð¿Ð¾ÑÐ¾Ð¶Ð¸Ð¼ Ð½Ð°Ð·Ð²Ð°Ð½Ð¸ÑÐ¼ Ð¸ ÑÐµÐ½Ð°Ð¼.",
        parse_mode=ParseMode.HTML,
        reply_markup=MAIN_MENU,
    )

    for index, deal in enumerate(
        deals[:15],
        start=1,
    ):
        message = (
            f"ð¯ <b>ÐÐÐÐÐÐÐÐ ÐÐ«ÐÐÐÐÐÐ ÐÐÐªÐ¯ÐÐÐÐÐÐ â{index}</b>\n"
            "ââââââââââââââââââ\n"
            f"ð¦ ÐÐ°Ð·Ð²Ð°Ð½Ð¸Ðµ: <b>{safe(deal['title'])}</b>\n"
            f"ð° Ð¦ÐµÐ½Ð°: <b>{fmt(deal['price'])} â½</b>\n"
            f"ð ÐÐµÐ´Ð¸Ð°Ð½Ð½Ð°Ñ ÑÐµÐ½Ð° Ð¿Ð¾ÑÐ¾Ð¶Ð¸Ñ Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ð¹: "
            f"<b>{fmt(deal['market_median'])} â½</b>\n"
            f"ð ÐÐ¸Ð¶Ðµ Ð¼ÐµÐ´Ð¸Ð°Ð½Ñ Ð½Ð°: "
            f"<b>{deal['discount_percent']}%</b>\n"
            f"ð ÐÐ¾ÑÐ¾Ð¶Ð¸Ñ Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ð¹: "
            f"<b>{deal['similar_count']}</b>\n"
            "ââââââââââââââââââ\n"
            "ÐÑÐ¾Ð²ÐµÑÑ ÑÐ°ÑÐ°ÐºÑÐµÑÐ¸ÑÑÐ¸ÐºÐ¸ Ð¸ Ð¾Ð¿Ð¸ÑÐ°Ð½Ð¸Ðµ Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ñ "
            "ÑÐ°Ð¼Ð¾ÑÑÐ¾ÑÑÐµÐ»ÑÐ½Ð¾."
        )

        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton(
                "ÐÑÐºÑÑÑÑ Ð½Ð° FunPay",
                url=deal["link"],
            )
        ]])

        await update.message.reply_text(
            message,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            reply_markup=keyboard,
        )

# ============================================================
# ÐÐÐÐÐÐÐ¡Ð¢ÐÐÐ Ð Ð¢ÐÐ¡Ð¢
# ============================================================

async def diagnostic(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    if not allowed_user(update.effective_user.id):
        return

    try:
        response = await asyncio.to_thread(
            fetch_page
        )

        soup = BeautifulSoup(
            response.text,
            "html.parser",
        )

        rows = soup.select("a.tc-item")

        report = [
            "ð¬ ÐÐÐÐÐÐÐ¡Ð¢ÐÐÐ FUNPAY",
            f"HTTP: {response.status_code}",
            f"ÐÐ´ÑÐµÑ: {response.url}",
            f"ÐÐ°ÑÑÐ¾ÑÐµÐº Ð½Ð°Ð¹Ð´ÐµÐ½Ð¾: {len(rows)}",
            "",
        ]

        for index, row in enumerate(
            rows[:5],
            start=1,
        ):
            price_element = row.select_one(
                ".tc-price"
            )

            amount_element = row.select_one(
                ".tc-amount"
            )

            price_text = (
                price_element.get_text(
                    " ",
                    strip=True,
                )
                if price_element
                else "Ð¦ÐµÐ½Ð½Ð¸Ðº Ð½Ðµ Ð½Ð°Ð¹Ð´ÐµÐ½"
            )

            amount_text = (
                amount_element.get_text(
                    " ",
                    strip=True,
                )
                if amount_element
                else "ÐÐ¾Ð»Ð¸ÑÐµÑÑÐ²Ð¾ Ð½Ðµ Ð½Ð°Ð¹Ð´ÐµÐ½Ð¾"
            )

            published_at = extract_published_time(
                row
            )

            report.append(
                f"ÐÐ°ÑÑÐ¾ÑÐºÐ° {index}: "
                f"ÑÐµÐ½Ð° {price_text!r}; "
                f"ÐºÐ¾Ð»Ð¸ÑÐµÑÑÐ²Ð¾ {amount_text!r}; "
                f"Ð²ÑÐµÐ¼Ñ: {published_at or 'Ð½Ðµ Ð½Ð°Ð¹Ð´ÐµÐ½Ð¾'}"
            )

        await update.message.reply_text(
            "\n".join(report)
        )

    except Exception as error:
        await update.message.reply_text(
            f"ÐÑÐ¸Ð±ÐºÐ° Ð´Ð¸Ð°Ð³Ð½Ð¾ÑÑÐ¸ÐºÐ¸: "
            f"{type(error).__name__}: {safe(error)}",
            parse_mode=ParseMode.HTML,
        )

async def test_monitor(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    user_id = update.effective_user.id

    await update.message.reply_text(
        "ð§ª ÐÑÐ¾Ð²ÐµÑÑÑ Ð¼Ð¾Ð½Ð¸ÑÐ¾ÑÐ¸Ð½Ð³, ÑÐ¸Ð»ÑÑÑÑ Ð¸ Ð¾ÑÐ¿ÑÐ°Ð²ÐºÑ Telegram...",
        reply_markup=MAIN_MENU,
    )

    try:
        offers = await asyncio.to_thread(
            fetch_offers
        )

        matches = matching_offers(
            user_id,
            offers,
        )

        recent = [
            offer
            for offer in offers
            if is_published_recently(offer)
        ]

        interval = get_check_interval(
            user_id
        )

        report = (
            "ð§ª <b>Ð ÐÐÐ£ÐÐ¬Ð¢ÐÐ¢ Ð¢ÐÐ¡Ð¢Ð</b>\n"
            "ââââââââââââââââââ\n"
            "ð¢ FunPay: ÑÑÑÐ°Ð½Ð¸ÑÐ° Ð´Ð¾ÑÑÑÐ¿Ð½Ð°\n"
            f"ð ÐÐ±ÑÑÐ²Ð»ÐµÐ½Ð¸Ð¹ Ð½Ð°Ð¹Ð´ÐµÐ½Ð¾: <b>{len(offers)}</b>\n"
            f"ð¯ ÐÐ¾Ð´ÑÐ¾Ð´Ð¸Ñ Ð¿Ð¾Ð´ ÑÐ¸Ð»ÑÑÑÑ: <b>{len(matches)}</b>\n"
            f"ð ÐÐ¿ÑÐ±Ð»Ð¸ÐºÐ¾Ð²Ð°Ð½Ð¾ Ð·Ð° 2 Ð¼Ð¸Ð½ÑÑÑ: <b>{len(recent)}</b>\n"
            f"ð ÐÑÐµÐ¼Ñ Ð¿ÑÐ±Ð»Ð¸ÐºÐ°ÑÐ¸Ð¸ Ð½Ð°Ð¹Ð´ÐµÐ½Ð¾ Ñ: "
            f"<b>{sum(1 for item in offers if item.get('published_at') is not None)}</b>\n"
            f"ð ÐÐ½ÑÐµÑÐ²Ð°Ð»: "
            f"<b>{CHECK_INTERVALS[interval]}</b>\n"
            "ââââââââââââââââââ\n"
            "ð¢ ÐÐ¾Ð»ÑÑÐµÐ½Ð¸Ðµ Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ð¹ ÑÐ°Ð±Ð¾ÑÐ°ÐµÑ.\n"
            "ð¢ Ð¤Ð¸Ð»ÑÑÑÑ Ð¿ÑÐ¾Ð²ÐµÑÐµÐ½Ñ."
        )

        await update.message.reply_text(
            report,
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU,
        )

        await context.bot.send_message(
            chat_id=user_id,
            text=(
                "ð¨ Ð¢ÐµÑÑÐ¾Ð²Ð¾Ðµ ÑÐ²ÐµÐ´Ð¾Ð¼Ð»ÐµÐ½Ð¸Ðµ: "
                "Ð¾ÑÐ¿ÑÐ°Ð²ÐºÐ° Telegram ÑÐ°Ð±Ð¾ÑÐ°ÐµÑ!"
            ),
        )

    except Exception as error:
        logger.exception(
            "ÐÑÐ¸Ð±ÐºÐ° ÑÐµÑÑÐ° Ð¼Ð¾Ð½Ð¸ÑÐ¾ÑÐ¸Ð½Ð³Ð°"
        )

        await update.message.reply_text(
            f"ð´ Ð¢ÐµÑÑ Ð½Ðµ Ð¿ÑÐ¾Ð¹Ð´ÐµÐ½: "
            f"{type(error).__name__}: {safe(error)}",
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU,
        )

# ============================================================
# ÐÐÐÐÐ¢ÐÐ ÐÐÐ GOLD
# ============================================================

async def monitor_loop(
    application,
    user_id,
    duration,
    interval,
    stop_event,
):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + duration

    try:
        initial = await asyncio.to_thread(
            fetch_offers
        )

        recent_initial = [
            offer
            for offer in initial
            if (
                is_published_recently(offer)
                and not is_seen(user_id, offer["id"])
            )
        ]

        mark_many_seen(
            user_id,
            initial,
        )

        save_many_offer_prices(
            user_id,
            initial,
        )

        recent_matches = matching_offers(
            user_id,
            recent_initial,
        )

        await application.bot.send_message(
            chat_id=user_id,
            text=(
                "ð¢ <b>ÐÐÐÐÐ¢ÐÐ ÐÐÐ ÐÐÐÐ£Ð©ÐÐ</b>\n"
                "ââââââââââââââââââ\n"
                f"â± ÐÐ»Ð¸ÑÐµÐ»ÑÐ½Ð¾ÑÑÑ: "
                f"<b>{DURATIONS[duration]}</b>\n"
                f"ð ÐÑÐ¾Ð²ÐµÑÐºÐ°: ÐºÐ°Ð¶Ð´ÑÐµ "
                f"<b>{CHECK_INTERVALS[interval]}</b>\n"
                f"ð Ð£Ð¶Ðµ ÑÑÑÐµÑÑÐ²ÑÑÑÐ¸Ñ Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ð¹: "
                f"<b>{len(initial)}</b>\n"
                f"ð ÐÐµÐ´Ð°Ð²Ð½Ð¸Ñ Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ð¹: "
                f"<b>{len(recent_initial)}</b>\n"
                "ð ÐÑÐ¾Ð²ÐµÑÑÑ Ð½Ð¾Ð²ÑÐµ Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ñ Ð¸ Ð¸Ð·Ð¼ÐµÐ½ÐµÐ½Ð¸Ñ ÑÐµÐ½."
            ),
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU,
        )

        for offer in recent_matches:
            if stop_event.is_set():
                break

            await application.bot.send_message(
                chat_id=user_id,
                text=offer_message(
                    offer,
                    recent=True,
                ),
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                reply_markup=offer_keyboard(offer),
            )
            await ask_finance_outcome(application.bot, user_id, offer)

        while (
            loop.time() < deadline
            and not stop_event.is_set()
        ):
            try:
                offers = await asyncio.to_thread(
                    fetch_offers
                )

                unique_offers = {
                    offer["id"]: offer
                    for offer in offers
                }

                new_offers = []
                changed_offers = []

                for offer in unique_offers.values():
                    offer_id = offer["id"]

                    if not is_seen(
                        user_id,
                        offer_id,
                    ):
                        new_offers.append(offer)
                        continue

                    old_price = get_offer_price(
                        user_id,
                        offer_id,
                    )

                    if old_price is None:
                        save_offer_price(
                            user_id,
                            offer_id,
                            offer["price"],
                        )
                        continue

                    if float(old_price) != float(
                        offer["price"]
                    ):
                        changed_offers.append(
                            (offer, old_price)
                        )

                matches = matching_offers(
                    user_id,
                    new_offers,
                )

                matching_ids = {
                    offer["id"]
                    for offer in matches
                }

                for offer in new_offers:
                    if stop_event.is_set():
                        break

                    if offer["id"] not in matching_ids:
                        save_offer_price(
                            user_id,
                            offer["id"],
                            offer["price"],
                        )
                        continue

                    await application.bot.send_message(
                        chat_id=user_id,
                        text=offer_message(offer),
                        parse_mode=ParseMode.HTML,
                        disable_web_page_preview=True,
                        reply_markup=offer_keyboard(offer),
                    )
                    await ask_finance_outcome(application.bot, user_id, offer)

                    log_action(
                        user_id,
                        offer["id"],
                        "notified",
                    )

                    mark_seen(
                        user_id,
                        offer["id"],
                    )

                    save_offer_price(
                        user_id,
                        offer["id"],
                        offer["price"],
                    )

                for offer, old_price in changed_offers:
                    if stop_event.is_set():
                        break

                    save_offer_price(
                        user_id,
                        offer["id"],
                        offer["price"],
                    )

                    if matching_offers(
                        user_id,
                        [offer],
                    ):
                        await application.bot.send_message(
                            chat_id=user_id,
                            text=offer_message(
                                offer,
                                old_price=old_price,
                            ),
                            parse_mode=ParseMode.HTML,
                            disable_web_page_preview=True,
                            reply_markup=offer_keyboard(offer),
                        )
                        await ask_finance_outcome(application.bot, user_id, offer)

                        log_action(
                            user_id,
                            offer["id"],
                            "price_changed",
                        )

            except Exception:
                logger.exception(
                    "ÐÑÐ¸Ð±ÐºÐ° Ð¿ÑÐ¾Ð²ÐµÑÐºÐ¸ FunPay"
                )

                await application.bot.send_message(
                    chat_id=user_id,
                    text=(
                        "â ï¸ ÐÑÐ¸Ð±ÐºÐ° Ð¿ÑÐ¾Ð²ÐµÑÐºÐ¸ FunPay. "
                        f"ÐÐ¾Ð²ÑÐ¾ÑÑ Ð¿Ð¾Ð¿ÑÑÐºÑ ÑÐµÑÐµÐ· "
                        f"{CHECK_INTERVALS[interval]}."
                    ),
                    reply_markup=MAIN_MENU,
                )

            remaining = deadline - loop.time()

            if remaining <= 0:
                break

            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=min(
                        interval,
                        remaining,
                    ),
                )

            except asyncio.TimeoutError:
                pass

        final_text = (
            "â <b>ÐÐÐÐÐ¢ÐÐ ÐÐÐ ÐÐ¡Ð¢ÐÐÐÐÐÐÐ</b>"
            if stop_event.is_set()
            else "ð <b>ÐÐ ÐÐÐ¯ ÐÐÐÐÐ¢ÐÐ ÐÐÐÐ ÐÐÐÐÐ Ð¨ÐÐÐÐ¡Ð¬</b>"
        )

        await application.bot.send_message(
            chat_id=user_id,
            text=final_text,
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU,
        )

    except Exception:
        logger.exception(
            "ÐÐµ ÑÐ´Ð°Ð»Ð¾ÑÑ Ð½Ð°ÑÐ°ÑÑ Ð¼Ð¾Ð½Ð¸ÑÐ¾ÑÐ¸Ð½Ð³"
        )

        await application.bot.send_message(
            chat_id=user_id,
            text=(
                "â ï¸ ÐÐµ ÑÐ´Ð°Ð»Ð¾ÑÑ Ð½Ð°ÑÐ°ÑÑ Ð¼Ð¾Ð½Ð¸ÑÐ¾ÑÐ¸Ð½Ð³. "
                "ÐÑÐ¾Ð²ÐµÑÑ /diagnostic."
            ),
            reply_markup=MAIN_MENU,
        )

    finally:
        tasks = application.bot_data.setdefault(
            MONITORS_KEY,
            {},
        )

        stops = application.bot_data.setdefault(
            STOPS_KEY,
            {},
        )

        if tasks.get(user_id) is asyncio.current_task():
            tasks.pop(user_id, None)
            stops.pop(user_id, None)

async def start_monitor(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    user_id = update.effective_user.id

    tasks = context.application.bot_data.setdefault(
        MONITORS_KEY,
        {},
    )

    stops = context.application.bot_data.setdefault(
        STOPS_KEY,
        {},
    )

    current_task = tasks.get(user_id)

    if current_task and not current_task.done():
        await update.message.reply_text(
            "â ï¸ Ð¢Ð²Ð¾Ð¹ Ð¼Ð¾Ð½Ð¸ÑÐ¾ÑÐ¸Ð½Ð³ ÑÐ¶Ðµ Ð·Ð°Ð¿ÑÑÐµÐ½. "
            "Ð¡Ð½Ð°ÑÐ°Ð»Ð° Ð¾ÑÑÐ°Ð½Ð¾Ð²Ð¸ ÐµÐ³Ð¾.",
            reply_markup=MAIN_MENU,
        )
        return

    duration = context.user_data.get(
        "monitor_duration",
        21600,
    )

    interval = get_check_interval(
        user_id
    )

    stop_event = asyncio.Event()
    stops[user_id] = stop_event

    task = context.application.create_task(
        monitor_loop(
            context.application,
            user_id,
            duration,
            interval,
            stop_event,
        )
    )

    tasks[user_id] = task

    await update.message.reply_text(
        f"â³ ÐÐ°Ð¿ÑÑÐºÐ°Ñ Ð¼Ð¾Ð½Ð¸ÑÐ¾ÑÐ¸Ð½Ð³ Ð½Ð° "
        f"{DURATIONS[duration]}. "
        f"ÐÐ½ÑÐµÑÐ²Ð°Ð»: {CHECK_INTERVALS[interval]}.",
        reply_markup=MAIN_MENU,
    )

async def stop_monitor(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    stops = context.application.bot_data.setdefault(
        STOPS_KEY,
        {},
    )

    stop_event = stops.get(
        update.effective_user.id
    )

    if stop_event:
        stop_event.set()

        await update.message.reply_text(
            "â³ ÐÑÑÐ°Ð½Ð°Ð²Ð»Ð¸Ð²Ð°Ñ ÑÐ²Ð¾Ð¹ Ð¼Ð¾Ð½Ð¸ÑÐ¾ÑÐ¸Ð½Ð³...",
            reply_markup=MAIN_MENU,
        )

    else:
        await update.message.reply_text(
            "Ð¡ÐµÐ¹ÑÐ°Ñ ÑÐ²Ð¾Ð¹ Ð¼Ð¾Ð½Ð¸ÑÐ¾ÑÐ¸Ð½Ð³ Ð½Ðµ Ð·Ð°Ð¿ÑÑÐµÐ½.",
            reply_markup=MAIN_MENU,
        )

# ============================================================
# ÐÐÐ¡Ð¢Ð ÐÐÐÐ
# ============================================================

async def begin_setting(
    update,
    context,
    setting,
):
    context.user_data["setting"] = setting
    context.user_data.pop("temp_min", None)

    if setting == "price_min":
        text = (
            "ð° ÐÐ²ÐµÐ´Ð¸ Ð¼Ð¸Ð½Ð¸Ð¼Ð°Ð»ÑÐ½ÑÑ ÑÐµÐ½Ñ Ð·Ð° 1 Gold.\n"
            "ÐÐ°Ð¿ÑÐ¸Ð¼ÐµÑ: 0.10\n"
            "ÐÐ»Ñ Ð¾ÑÐ¼ÐµÐ½Ñ Ð½Ð°Ð¶Ð¼Ð¸ Â«â¬ï¸ ÐÐ»Ð°Ð²Ð½Ð¾Ðµ Ð¼ÐµÐ½ÑÂ»."
        )

    elif setting == "amount_min":
        text = (
            "ð¦ ÐÐ²ÐµÐ´Ð¸ Ð¼Ð¸Ð½Ð¸Ð¼Ð°Ð»ÑÐ½Ð¾Ðµ ÐºÐ¾Ð»Ð¸ÑÐµÑÑÐ²Ð¾ Gold.\n"
            "ÐÐ°Ð¿ÑÐ¸Ð¼ÐµÑ: 10\n"
            "ÐÐ»Ñ Ð¾ÑÐ¼ÐµÐ½Ñ Ð½Ð°Ð¶Ð¼Ð¸ Â«â¬ï¸ ÐÐ»Ð°Ð²Ð½Ð¾Ðµ Ð¼ÐµÐ½ÑÂ»."
        )

    else:
        return

    await update.message.reply_text(
        text,
        reply_markup=SETTINGS_MENU,
    )

async def receive_setting_value(
    update,
    context,
):
    user_id = update.effective_user.id

    setting = context.user_data.get(
        "setting"
    )

    if not setting:
        return False

    raw = (
        update.message.text
        .strip()
        .replace(",", ".")
    )

    try:
        if setting.startswith("price"):
            value = float(raw)

            if value <= 0:
                raise ValueError

        else:
            value = int(raw)

            if value < 1:
                raise ValueError

    except ValueError:
        await update.message.reply_text(
            "â ÐÐ²ÐµÐ´Ð¸ ÐºÐ¾ÑÑÐµÐºÑÐ½Ð¾Ðµ Ð¿Ð¾Ð»Ð¾Ð¶Ð¸ÑÐµÐ»ÑÐ½Ð¾Ðµ ÑÐ¸ÑÐ»Ð¾."
        )
        return True

    if setting == "price_min":
        context.user_data["temp_min"] = value
        context.user_data["setting"] = "price_max"

        await update.message.reply_text(
            "Ð¢ÐµÐ¿ÐµÑÑ Ð²Ð²ÐµÐ´Ð¸ Ð¼Ð°ÐºÑÐ¸Ð¼Ð°Ð»ÑÐ½ÑÑ ÑÐµÐ½Ñ Ð·Ð° 1 Gold."
        )

    elif setting == "price_max":
        min_value = context.user_data["temp_min"]

        if value < min_value:
            await update.message.reply_text(
                "ÐÐ°ÐºÑÐ¸Ð¼Ð°Ð»ÑÐ½Ð°Ñ ÑÐµÐ½Ð° Ð½Ðµ Ð¼Ð¾Ð¶ÐµÑ Ð±ÑÑÑ "
                "Ð¼ÐµÐ½ÑÑÐµ Ð¼Ð¸Ð½Ð¸Ð¼Ð°Ð»ÑÐ½Ð¾Ð¹."
            )
            return True

        save_setting(
            user_id,
            "min_price",
            min_value,
        )

        save_setting(
            user_id,
            "max_price",
            value,
        )

        context.user_data.pop("setting", None)
        context.user_data.pop("temp_min", None)

        await update.message.reply_text(
            "â ÐÐ¸Ð°Ð¿Ð°Ð·Ð¾Ð½ ÑÐµÐ½Ñ ÑÐ¾ÑÑÐ°Ð½ÑÐ½!\n\n"
            + settings_text(user_id, context),
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU,
        )

    elif setting == "amount_min":
        context.user_data["temp_min"] = value
        context.user_data["setting"] = "amount_max"

        await update.message.reply_text(
            "Ð¢ÐµÐ¿ÐµÑÑ Ð²Ð²ÐµÐ´Ð¸ Ð¼Ð°ÐºÑÐ¸Ð¼Ð°Ð»ÑÐ½Ð¾Ðµ ÐºÐ¾Ð»Ð¸ÑÐµÑÑÐ²Ð¾ Gold."
        )

    elif setting == "amount_max":
        min_value = context.user_data["temp_min"]

        if value < min_value:
            await update.message.reply_text(
                "ÐÐ°ÐºÑÐ¸Ð¼Ð°Ð»ÑÐ½Ð¾Ðµ ÐºÐ¾Ð»Ð¸ÑÐµÑÑÐ²Ð¾ Ð½Ðµ Ð¼Ð¾Ð¶ÐµÑ Ð±ÑÑÑ "
                "Ð¼ÐµÐ½ÑÑÐµ Ð¼Ð¸Ð½Ð¸Ð¼Ð°Ð»ÑÐ½Ð¾Ð³Ð¾."
            )
            return True

        save_setting(
            user_id,
            "min_amount",
            min_value,
        )

        save_setting(
            user_id,
            "max_amount",
            value,
        )

        context.user_data.pop("setting", None)
        context.user_data.pop("temp_min", None)

        await update.message.reply_text(
            "â ÐÐ¾Ð»Ð¸ÑÐµÑÑÐ²Ð¾ ÑÐ¾ÑÑÐ°Ð½ÐµÐ½Ð¾!\n\n"
            + settings_text(user_id, context),
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU,
        )

    return True

# ============================================================
# ÐÐÐ¡Ð¢Ð£Ð Ð ÐÐÐÐÐÐÐ¡Ð¢Ð ÐÐ ÐÐÐÐÐÐ
# ============================================================

async def activate(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    user_id = update.effective_user.id

    if allowed_user(user_id):
        await update.message.reply_text(
            "Ð£ ÑÐµÐ±Ñ ÑÐ¶Ðµ ÐµÑÑÑ Ð´Ð¾ÑÑÑÐ¿."
        )
        return

    if not context.args:
        await update.message.reply_text(
            "Ð¤Ð¾ÑÐ¼Ð°Ñ: /activate Ð¢ÐÐÐ_ÐÐÐ®Ð§"
        )
        return

    digest = key_digest(
        context.args[0].strip()
    )

    with db_connect() as db:
        exists = db.execute(
            "SELECT 1 FROM access_keys WHERE key_hash = ?",
            (digest,),
        ).fetchone()

        if not exists:
            await update.message.reply_text(
                "â ÐÐ»ÑÑ Ð½ÐµÐ´ÐµÐ¹ÑÑÐ²Ð¸ÑÐµÐ»ÐµÐ½ Ð¸Ð»Ð¸ ÑÐ¶Ðµ Ð¸ÑÐ¿Ð¾Ð»ÑÐ·Ð¾Ð²Ð°Ð½."
            )
            return

        db.execute(
            "DELETE FROM access_keys WHERE key_hash = ?",
            (digest,),
        )

        db.execute(
            """
            INSERT OR IGNORE INTO authorized_users (user_id)
            VALUES (?)
            """,
            (user_id,),
        )

    ensure_settings(user_id)

    await update.message.reply_text(
        "â ÐÐ¾ÑÑÑÐ¿ Ð°ÐºÑÐ¸Ð²Ð¸ÑÐ¾Ð²Ð°Ð½! Ð¢ÐµÐ¿ÐµÑÑ Ð½Ð°Ð¶Ð¼Ð¸ /start.",
        reply_markup=MAIN_MENU,
    )

async def genkey(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    if update.effective_user.id != OWNER_ID:
        return

    key = secrets.token_urlsafe(9)

    with db_connect() as db:
        db.execute(
            "INSERT INTO access_keys (key_hash) VALUES (?)",
            (key_digest(key),),
        )

    await update.message.reply_text(
        f"ð ÐÐ´Ð½Ð¾ÑÐ°Ð·Ð¾Ð²ÑÐ¹ ÐºÐ»ÑÑ Ð´Ð¾ÑÑÑÐ¿Ð°:\n"
        f"<code>{safe(key)}</code>\n"
        "ÐÑÐ¿ÑÐ°Ð²Ñ ÐµÐ³Ð¾ ÑÐ¾Ð»ÑÐºÐ¾ ÑÐ¾Ð¼Ñ Ð¿Ð¾Ð»ÑÐ·Ð¾Ð²Ð°ÑÐµÐ»Ñ, "
        "ÐºÐ¾ÑÐ¾ÑÐ¾Ð¼Ñ Ð²ÑÐ´Ð°ÑÑÑ Ð´Ð¾ÑÑÑÐ¿.",
        parse_mode=ParseMode.HTML,
    )

async def users_list(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    if update.effective_user.id != OWNER_ID:
        return

    with db_connect() as db:
        rows = db.execute(
            """
            SELECT user_id, activated_at
            FROM authorized_users
            ORDER BY activated_at DESC
            """
        ).fetchall()

    if not rows:
        await update.message.reply_text(
            "ÐÐ¾ÐºÐ° Ð½ÐµÑ Ð°ÐºÑÐ¸Ð²Ð¸ÑÐ¾Ð²Ð°Ð½Ð½ÑÑ Ð¿Ð¾Ð»ÑÐ·Ð¾Ð²Ð°ÑÐµÐ»ÐµÐ¹."
        )
        return

    lines = [
        "ð¥ <b>ÐÐÐÐ¬ÐÐÐÐÐ¢ÐÐÐ Ð¡ ÐÐÐ¡Ð¢Ð£ÐÐÐ</b>"
    ]

    lines.extend(
        f"â¢ <code>{uid}</code> â {safe(activated)}"
        for uid, activated in rows
    )

    await update.message.reply_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
    )

async def revoke_user(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    if update.effective_user.id != OWNER_ID:
        return

    if not context.args:
        await update.message.reply_text(
            "Ð¤Ð¾ÑÐ¼Ð°Ñ: /revoke TELEGRAM_ID"
        )
        return

    try:
        target = int(context.args[0])

    except ValueError:
        await update.message.reply_text(
            "Telegram ID Ð´Ð¾Ð»Ð¶ÐµÐ½ Ð±ÑÑÑ ÑÐ¸ÑÐ»Ð¾Ð¼."
        )
        return

    if target == OWNER_ID:
        await update.message.reply_text(
            "ÐÐµÐ»ÑÐ·Ñ Ð¾ÑÐ·ÑÐ²Ð°ÑÑ Ð´Ð¾ÑÑÑÐ¿ Ñ Ð²Ð»Ð°Ð´ÐµÐ»ÑÑÐ°."
        )
        return

    with db_connect() as db:
        db.execute(
            "DELETE FROM authorized_users WHERE user_id = ?",
            (target,),
        )

    stops = context.application.bot_data.setdefault(
        STOPS_KEY,
        {},
    )

    if target in stops:
        stops[target].set()

    await update.message.reply_text(
        f"ÐÐ¾ÑÑÑÐ¿ Ð´Ð»Ñ {target} Ð¾ÑÐ¾Ð·Ð²Ð°Ð½."
    )

async def action_history(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    user_id = update.effective_user.id

    if not allowed_user(user_id):
        return

    with db_connect() as db:
        rows = db.execute(
            """
            SELECT offer_id, action, created_at
            FROM action_history
            WHERE user_id = ?
            ORDER BY id DESC
            LIMIT 10
            """,
            (user_id,),
        ).fetchall()

    if not rows:
        await update.message.reply_text(
            "ÐÑÑÐ¾ÑÐ¸Ñ Ð´ÐµÐ¹ÑÑÐ²Ð¸Ð¹ Ð¿Ð¾ÐºÐ° Ð¿ÑÑÑÐ°."
        )
        return

    lines = [
        "ð <b>ÐÐÐ¡ÐÐÐÐÐÐ ÐÐÐÐ¡Ð¢ÐÐÐ¯</b>"
    ]

    lines.extend(
        f"â¢ {safe(action)} Â· "
        f"Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ðµ <code>{safe(offer_id)}</code> Â· "
        f"{safe(created)}"
        for offer_id, action, created in rows
    )

    await update.message.reply_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
    )

async def skip_offer(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query

    await query.answer(
        "ÐÐ±ÑÑÐ²Ð»ÐµÐ½Ð¸Ðµ Ð¿ÑÐ¾Ð¿ÑÑÐµÐ½Ð¾."
    )

    offer_id = (
        query.data.split(":", 1)[1]
        if ":" in query.data
        else ""
    )

    log_action(
        update.effective_user.id,
        offer_id,
        "skip",
    )

    try:
        await query.edit_message_reply_markup(
            reply_markup=None
        )

    except Exception:
        pass

# ============================================================
# ÐÐ¡ÐÐÐÐÐ«Ð ÐÐÐÐÐÐÐ« Ð ÐÐÐÐ®
# ============================================================

async def start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    user_id = update.effective_user.id

    if not allowed_user(user_id):
        await update.message.reply_text(
            "ð ÐÐ¾ÑÑÑÐ¿ Ð·Ð°ÐºÑÑÑ.\n"
            "ÐÐ»Ñ Ð°ÐºÑÐ¸Ð²Ð°ÑÐ¸Ð¸ Ð²Ð²ÐµÐ´Ð¸: /activate ÐÐÐ®Ð§\n"
            "ÐÐ»ÑÑ Ð¼Ð¾Ð¶Ð½Ð¾ Ð¿Ð¾Ð»ÑÑÐ¸ÑÑ Ñ Ð°Ð´Ð¼Ð¸Ð½Ð¸ÑÑÑÐ°ÑÐ¾ÑÐ°."
        )
        return

    ensure_settings(user_id)

    context.user_data.setdefault(
        "monitor_duration",
        21600,
    )

    await update.message.reply_text(
        "ðª <b>STANDOFF 2 GOLD FINDER</b>\n"
        "ââââââââââââââââââ\n"
        "ð ÐÐ¾Ð¸ÑÐº Ð¿ÑÐ±Ð»Ð¸ÑÐ½ÑÑ Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ð¹ FunPay\n"
        "ð° Ð¤Ð¸Ð»ÑÑÑ Ð¿Ð¾ ÑÐµÐ½Ðµ\n"
        "ð¦ Ð¤Ð¸Ð»ÑÑÑ Ð¿Ð¾ ÐºÐ¾Ð»Ð¸ÑÐµÑÑÐ²Ñ Gold\n"
        "ð ÐÐ½Ð´Ð¸Ð²Ð¸Ð´ÑÐ°Ð»ÑÐ½ÑÐ¹ Ð¼Ð¾Ð½Ð¸ÑÐ¾ÑÐ¸Ð½Ð³\n"
        "ð ÐÐ¾Ð¸ÑÐº Ð½ÐµÐ´Ð°Ð²Ð½Ð¾ Ð¾Ð¿ÑÐ±Ð»Ð¸ÐºÐ¾Ð²Ð°Ð½Ð½ÑÑ Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ð¹\n"
        "ð Ð£Ð²ÐµÐ´Ð¾Ð¼Ð»ÐµÐ½Ð¸Ñ Ñ ÐºÐ½Ð¾Ð¿ÐºÐ¾Ð¹ Ð¿ÐµÑÐµÑÐ¾Ð´Ð° Ð½Ð° FunPay\n"
        "ð¯ Ð¡Ð½Ð°Ð¹Ð¿ÐµÑ Ð¿Ð¾ÑÐ¾Ð¶Ð¸Ñ Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ð¹ Ð¸ ÑÐµÐ½\n\n"
        "ÐÐ¾ÐºÑÐ¿ÐºÑ Ð¸ Ð¾Ð¿Ð»Ð°ÑÑ ÑÑ Ð¿Ð¾Ð´ÑÐ²ÐµÑÐ¶Ð´Ð°ÐµÑÑ ÑÐ°Ð¼Ð¾ÑÑÐ¾ÑÑÐµÐ»ÑÐ½Ð¾.",
        parse_mode=ParseMode.HTML,
        reply_markup=MAIN_MENU,
    )

async def status(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    user_id = update.effective_user.id

    if not allowed_user(user_id):
        return

    await update.message.reply_text(
        settings_text(user_id, context),
        parse_mode=ParseMode.HTML,
        reply_markup=MAIN_MENU,
    )

async def cancel(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    if not allowed_user(update.effective_user.id):
        return

    context.user_data.pop("setting", None)
    context.user_data.pop("temp_min", None)

    await update.message.reply_text(
        "ÐÐ°ÑÑÑÐ¾Ð¹ÐºÐ° Ð¾ÑÐ¼ÐµÐ½ÐµÐ½Ð°.",
        reply_markup=MAIN_MENU,
    )

async def handle_text(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    user_id = update.effective_user.id

    if not allowed_user(user_id):
        return

    text_value = update.message.text.strip()

    if await handle_finance_expense(update, context):
        return

    if text_value == "ð° Ð¤Ð¸Ð½Ð°Ð½ÑÐ¾Ð²ÑÐ¹ ÑÑÑÑ":
        context.user_data.pop("setting", None)
        await show_finance(update.message, user_id, "all")
        return

    if text_value == "ð ÐÐ°Ð¹ÑÐ¸ Ð¾Ð±ÑÑÐ²Ð»ÐµÐ½Ð¸Ñ":
        context.user_data.pop("setting", None)

        await send_search_results(
            update.message,
            user_id,
        )
        return

    if text_value == "ð¯ Ð¡Ð½Ð°Ð¹Ð¿ÐµÑ Ð¿ÑÐµÐ´Ð¼ÐµÑÐ¾Ð²":
        context.user_data.pop("setting", None)

        await scan_items(
            update,
            context,
        )
        return

    if text_value == "ð ÐÐ°Ð¿ÑÑÑÐ¸ÑÑ":
        context.user_data.pop("setting", None)

        await start_monitor(
            update,
            context,
        )
        return

    if text_value == "â ÐÑÑÐ°Ð½Ð¾Ð²Ð¸ÑÑ":
        context.user_data.pop("setting", None)

        await stop_monitor(
            update,
            context,
        )
        return

    if text_value == "ð§ª Ð¢ÐµÑÑ Ð¼Ð¾Ð½Ð¸ÑÐ¾ÑÐ¸Ð½Ð³Ð°":
        context.user_data.pop("setting", None)

        await test_monitor(
            update,
            context,
        )
        return

    if text_value == "âï¸ ÐÐ°ÑÑÑÐ¾Ð¹ÐºÐ¸":
        context.user_data.pop("setting", None)

        await update.message.reply_text(
            "ÐÑÐ±ÐµÑÐ¸, ÑÑÐ¾ ÑÐ¾ÑÐµÑÑ Ð¸Ð·Ð¼ÐµÐ½Ð¸ÑÑ:",
            reply_markup=SETTINGS_MENU,
        )
        return

    if text_value == "ð° ÐÐ·Ð¼ÐµÐ½Ð¸ÑÑ ÑÐµÐ½Ñ":
        await begin_setting(
            update,
            context,
            "price_min",
        )
        return

    if text_value == "ð¦ ÐÐ·Ð¼ÐµÐ½Ð¸ÑÑ ÐºÐ¾Ð»Ð¸ÑÐµÑÑÐ²Ð¾":
        await begin_setting(
            update,
            context,
            "amount_min",
        )
        return

    if text_value == "ð ÐÐ½ÑÐµÑÐ²Ð°Ð» Ð¾Ð±Ð½Ð¾Ð²Ð»ÐµÐ½Ð¸Ñ":
        context.user_data.pop("setting", None)

        current = get_check_interval(
            user_id
        )

        await update.message.reply_text(
            "ð <b>ÐÐÐ¢ÐÐ ÐÐÐ ÐÐÐÐÐÐÐÐÐÐ¯</b>\n\n"
            f"Ð¡ÐµÐ¹ÑÐ°Ñ: <b>{CHECK_INTERVALS[current]}</b>\n\n"
            "ÐÑÐ±ÐµÑÐ¸, ÐºÐ°Ðº ÑÐ°ÑÑÐ¾ Ð¿ÑÐ¾Ð²ÐµÑÑÑÑ FunPay:",
            parse_mode=ParseMode.HTML,
            reply_markup=INTERVAL_MENU,
        )
        return

    if text_value in INTERVAL_LABELS:
        interval = INTERVAL_LABELS[text_value]

        save_setting(
            user_id,
            "check_interval",
            interval,
        )

        context.user_data.pop("setting", None)

        await update.message.reply_text(
            f"â ÐÐ½ÑÐµÑÐ²Ð°Ð» ÑÑÑÐ°Ð½Ð¾Ð²Ð»ÐµÐ½: "
            f"<b>{text_value}</b>\n"
            "ÐÐ¾Ð²Ð°Ñ Ð½Ð°ÑÑÑÐ¾Ð¹ÐºÐ° Ð¿ÑÐ¸Ð¼ÐµÐ½Ð¸ÑÑÑ Ð¿ÑÐ¸ ÑÐ»ÐµÐ´ÑÑÑÐµÐ¼ "
            "Ð·Ð°Ð¿ÑÑÐºÐµ Ð¼Ð¾Ð½Ð¸ÑÐ¾ÑÐ¸Ð½Ð³Ð°.",
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU,
        )
        return

    if text_value == "â± ÐÐ»Ð¸ÑÐµÐ»ÑÐ½Ð¾ÑÑÑ":
        context.user_data.pop("setting", None)

        await update.message.reply_text(
            "â± ÐÑÐ±ÐµÑÐ¸ Ð´Ð»Ð¸ÑÐµÐ»ÑÐ½Ð¾ÑÑÑ Ð¼Ð¾Ð½Ð¸ÑÐ¾ÑÐ¸Ð½Ð³Ð°:",
            reply_markup=DURATION_MENU,
        )
        return

    if text_value in DURATION_LABELS:
        context.user_data["monitor_duration"] = (
            DURATION_LABELS[text_value]
        )

        await update.message.reply_text(
            f"â ÐÐ»Ð¸ÑÐµÐ»ÑÐ½Ð¾ÑÑÑ ÑÑÑÐ°Ð½Ð¾Ð²Ð»ÐµÐ½Ð°: "
            f"<b>{text_value}</b>\n"
            "Ð¢ÐµÐ¿ÐµÑÑ Ð½Ð°Ð¶Ð¼Ð¸ Â«ð ÐÐ°Ð¿ÑÑÑÐ¸ÑÑÂ».",
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU,
        )
        return

    if text_value == "ð ÐÐ¾Ð¸ ÑÐ¸Ð»ÑÑÑÑ":
        context.user_data.pop("setting", None)

        await update.message.reply_text(
            settings_text(user_id, context),
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU,
        )
        return

    if text_value == "â¬ï¸ ÐÐ»Ð°Ð²Ð½Ð¾Ðµ Ð¼ÐµÐ½Ñ":
        context.user_data.pop("setting", None)
        context.user_data.pop("temp_min", None)

        await update.message.reply_text(
            "ÐÐ»Ð°Ð²Ð½Ð¾Ðµ Ð¼ÐµÐ½Ñ:",
            reply_markup=MAIN_MENU,
        )
        return

    handled = await receive_setting_value(
        update,
        context,
    )

    if not handled:
        await update.message.reply_text(
            "ÐÑÐ±ÐµÑÐ¸ Ð´ÐµÐ¹ÑÑÐ²Ð¸Ðµ Ñ Ð¿Ð¾Ð¼Ð¾ÑÑÑ ÐºÐ½Ð¾Ð¿Ð¾Ðº "
            "Ð¿Ð¾Ð´ ÑÑÑÐ¾ÐºÐ¾Ð¹ Ð²Ð²Ð¾Ð´Ð°.",
            reply_markup=MAIN_MENU,
        )

# ============================================================
# ÐÐÐÐ£Ð¡Ð
# ============================================================

def main():
    if not BOT_TOKEN:
        raise RuntimeError(
            "ÐÐµ Ð·Ð°Ð´Ð°Ð½ BOT_TOKEN Ð² Ð¿ÐµÑÐµÐ¼ÐµÐ½Ð½ÑÑ Ð¾ÐºÑÑÐ¶ÐµÐ½Ð¸Ñ"
        )

    if not OWNER_ID:
        raise RuntimeError(
            "ÐÐµ Ð·Ð°Ð´Ð°Ð½ OWNER_ID Ð² Ð¿ÐµÑÐµÐ¼ÐµÐ½Ð½ÑÑ Ð¾ÐºÑÑÐ¶ÐµÐ½Ð¸Ñ"
        )

    init_db()

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .build()
    )

    app.add_handler(
        CommandHandler("start", start)
    )

    app.add_handler(
        CommandHandler("activate", activate)
    )

    app.add_handler(
        CommandHandler("genkey", genkey)
    )

    app.add_handler(
        CommandHandler("users", users_list)
    )

    app.add_handler(
        CommandHandler("revoke", revoke_user)
    )

    app.add_handler(
        CommandHandler("history", action_history)
    )

    app.add_handler(
        CommandHandler("status", status)
    )

    app.add_handler(
        CommandHandler("cancel", cancel)
    )

    app.add_handler(
        CommandHandler("diagnostic", diagnostic)
    )

    app.add_handler(
        CommandHandler("scanitems", scan_items)
    )

    app.add_handler(
        CallbackQueryHandler(
            finance_callback,
            pattern=r"^(finout:|finfee:|finperiod:)",
        )
    )

    app.add_handler(
        CallbackQueryHandler(
            skip_offer,
            pattern=r"^skip:",
        )
    )

    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            handle_text,
        )
    )

    logger.info(
        "Standoff 2 Gold Finder + Item Sniper Ð·Ð°Ð¿ÑÑÐµÐ½"
    )

    app.run_polling(
        drop_pending_updates=True
    )

if __name__ == "__main__":
    main()