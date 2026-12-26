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
    3: "3 секунды",
    5: "5 секунд",
    10: "10 секунд",
    15: "15 секунд",
    30: "30 секунд",
    60: "1 минута",
    120: "2 минуты",
}

DURATIONS = {
    300: "5 минут",
    900: "15 минут",
    1800: "30 минут",
    3600: "1 час",
    7200: "2 часа",
    21600: "6 часов",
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
        ["🔎 Найти объявления", "🎯 Снайпер предметов"],
        ["🚀 Запустить", "⛔ Остановить"],
        ["🧪 Тест мониторинга", "⚙️ Настройки"],
        ["📋 Мои фильтры", "⏱ Длительность"],
        ["💰 Финансовый учёт"],
    ],
    resize_keyboard=True,
    is_persistent=True,
    input_field_placeholder="Выбери действие",
)

SETTINGS_MENU = ReplyKeyboardMarkup(
    [
        ["💰 Изменить цену", "📦 Изменить количество"],
        ["🔄 Интервал обновления"],
        ["⬅️ Главное меню"],
    ],
    resize_keyboard=True,
    is_persistent=True,
)

DURATION_MENU = ReplyKeyboardMarkup(
    [
        ["5 минут", "15 минут"],
        ["30 минут", "1 час"],
        ["2 часа", "6 часов"],
        ["⬅️ Главное меню"],
    ],
    resize_keyboard=True,
)

INTERVAL_MENU = ReplyKeyboardMarkup(
    [
        ["3 секунды", "5 секунд"],
        ["10 секунд", "15 секунд"],
        ["30 секунд", "1 минута"],
        ["2 минуты"],
        ["⬅️ Главное меню"],
    ],
    resize_keyboard=True,
)

# ============================================================
# БАЗА ДАННЫХ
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

        # Пересчитываем сохранённую прибыль успешных сделок с финальным вычетом 3%.
        # Формула основана на выручке и расходах, поэтому повторные запуски не
        # применяют скидку повторно.
        db.execute("""
            UPDATE finance_deals
            SET profit = (revenue - expense) * 0.97
            WHERE outcome = 'success'
        """)

        # Обновляем только старые значения по умолчанию, не трогая настройки пользователя.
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
        raise ValueError("Недопустимое поле настройки")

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
# ФИНАНСОВЫЙ УЧЁТ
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


async def send_finance_outcome_question(bot, user_id, pending_id, offer_id, gold_amount):
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Успешная", callback_data=f"finout:{pending_id}:success"),
            InlineKeyboardButton("➖ Нейтральная", callback_data=f"finout:{pending_id}:neutral"),
        ],
        [
            InlineKeyboardButton("↩️ Возврат", callback_data=f"finout:{pending_id}:refund"),
        ],
    ])
    await bot.send_message(
        chat_id=user_id,
        text=(
            "💰 <b>Финансовый учёт сделки</b>\n"
            f"Объявление: <code>{safe(offer_id)}</code>\n"
            f"Куплено: <b>{gold_amount:g} Gold</b>\n\n"
            "Чем закончилась эта покупка?"
        ),
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
    )


async def ask_finance_outcome(bot, user_id, offer):
    pending_id = create_finance_pending(user_id, offer)
    offer_id = str(offer.get("id", ""))
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Успешно", callback_data=f"finout:{pending_id}:success"),
            InlineKeyboardButton("➖ Нейтрально", callback_data=f"finout:{pending_id}:neutral"),
        ],
        [
            InlineKeyboardButton("↩️ Возврат", callback_data=f"finout:{pending_id}:refund"),
        ],
    ])
    await bot.send_message(
        chat_id=user_id,
        text=(
            "💰 <b>Как прошла сделка?</b>\n"
            f"Объявление: <code>{safe(offer_id)}</code>\n\n"
            "Выбери результат сделки:"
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


async def show_finance(message, user_id, period="all", page=0):
    period = period if period in {"day", "week", "month", "all"} else "all"
    clause = finance_period_clause(period)
    page_size = 5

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
        history_total = db.execute(
            f"SELECT COUNT(*) FROM finance_deals WHERE user_id=? AND {clause}",
            (user_id,),
        ).fetchone()[0]
        max_page = max(0, (history_total - 1) // page_size)
        page = max(0, min(int(page), max_page))
        history = db.execute(
            f"""
            SELECT id, offer_id, gold_amount, outcome, expense, revenue, profit, created_at
            FROM finance_deals
            WHERE user_id=? AND {clause}
            ORDER BY id DESC LIMIT ? OFFSET ?
            """,
            (user_id, page_size, page * page_size),
        ).fetchall()

    periods = [
        ("day", "День"),
        ("week", "Неделя"),
        ("month", "Месяц"),
        ("all", "Всё время"),
    ]
    keyboard_rows = [
        [InlineKeyboardButton(label, callback_data=f"finperiod:{key}") for key, label in periods]
    ]
    labels = {"day": "за день", "week": "за неделю", "month": "за месяц", "all": "за всё время"}
    outcome_labels = {
        "success": ("✅", "УСПЕШНАЯ"),
        "neutral": ("➖", "НЕЙТРАЛЬНАЯ"),
        "refund": ("↩️", "ВОЗВРАТ"),
    }
    lines = [
        "💰 <b>ФИНАНСОВЫЙ УЧЁТ</b>",
        f"<i>{labels[period]}</i>",
        "━━━━━━━━━━━━━━━━━━",
        f"📦 Сделок: <b>{total or 0}</b>  ·  ✅ {success or 0}  ·  ➖ {neutral or 0}  ·  ↩️ {refunds or 0}",
        "━━━━━━━━━━━━━━━━━━",
        f"📈 Выручка: <b>{revenue:.2f} ₽</b>",
        f"🧾 Расходы: <b>{expenses:.2f} ₽</b>",
        f"{'🟢' if profit >= 0 else '🔴'} Чистая прибыль: <b>{profit:+.2f} ₽</b>",
        f"📊 Средний расход: <b>{avg_expense:.2f} ₽</b>",
        f"Комиссию оплатил продавец: <b>{covered}</b>  ·  покупатель: <b>{not_covered}</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"<b>Последние сделки · {page + 1}/{max_page + 1}</b>",
    ]

    for deal_id, offer_id, gold, outcome, expense, rev, net, created in history:
        icon, outcome_name = outcome_labels.get(outcome, ("•", str(outcome).upper()))
        # Показываем дату без секунд, чтобы список читался компактнее.
        date_label = str(created or "").replace("T", " ")[:16]
        lines.append(
            f"\n{icon} <b>{outcome_name}</b>  ·  <i>{safe(date_label)}</i>\n"
            f"🪙 {gold:g} Gold  ·  расходы {expense:.2f} ₽  ·  "
            f"<b>{net:+.2f} ₽</b>"
        )
        keyboard_rows.append([
            InlineKeyboardButton(
                f"Подробнее · {deal_id} · {outcome_name.title()}",
                callback_data=f"findetail:{deal_id}",
            )
        ])

    if not history:
        lines.append("Пока записей нет.")

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ Назад", callback_data=f"finpage:{period}:{page - 1}"))
    if page < max_page:
        nav.append(InlineKeyboardButton("Вперёд ➡️", callback_data=f"finpage:{period}:{page + 1}"))
    if nav:
        keyboard_rows.append(nav)
    keyboard_rows.append([
        InlineKeyboardButton("➕ Повторно записать старую сделку", callback_data="finold:list")
    ])
    keyboard_rows.append([
        InlineKeyboardButton("🗑 Сбросить финансовый учёт", callback_data="finreset:ask")
    ])

    await message.reply_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(keyboard_rows),
    )


async def finance_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = update.effective_user.id
    if not allowed_user(user_id):
        await query.answer("Нет доступа.", show_alert=True)
        return
    data = query.data or ""

    # Безопасный сброс только финансовых таблиц текущего пользователя.
    if data == "finreset:ask":
        await query.answer()
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("⚠️ Да, сбросить", callback_data="finreset:confirm")],
            [InlineKeyboardButton("Отмена", callback_data="finreset:cancel")],
        ])
        await query.message.reply_text(
            "⚠️ <b>Подтверждение сброса</b>\n\n"
            "Будут удалены все финансовые сделки и незавершённые финансовые анкеты. "
            "Настройки, предметный снайпер и история уведомлений останутся без изменений.\n\n"
            "Это действие нельзя отменить. Продолжить?",
            parse_mode=ParseMode.HTML, reply_markup=keyboard,
        )
        return

    if data == "finreset:cancel":
        await query.answer("Сброс отменён.")
        await query.message.reply_text("Сброс финансового учёта отменён.")
        return

    if data == "finreset:confirm":
        with db_connect() as db:
            db.execute("DELETE FROM finance_deals WHERE user_id=?", (user_id,))
            db.execute("DELETE FROM finance_pending WHERE user_id=?", (user_id,))
        await query.answer("Финансовый учёт сброшен.")
        await query.message.reply_text(
            "✅ <b>Финансовый учёт сброшен.</b>\nИстория сделок и текущие финансовые анкеты очищены. "
            "Остальные данные бота сохранены.",
            parse_mode=ParseMode.HTML,
        )
        return

    # Повторная запись сделки по ранее отправленному уведомлению.
    if data == "finold:list":
        with db_connect() as db:
            old_notifications = db.execute(
                """
                SELECT id, offer_id, action, created_at
                FROM action_history
                WHERE user_id=? AND action IN ('notified', 'price_changed')
                  AND offer_id IS NOT NULL AND offer_id != ''
                ORDER BY id DESC
                LIMIT 20
                """,
                (user_id,),
            ).fetchall()

        if not old_notifications:
            await query.answer()
            await query.message.reply_text(
                "Пока нет сохранённых старых уведомлений. "
                "Объявления, по которым бот отправлял уведомления, появятся здесь.",
                reply_markup=MAIN_MENU,
            )
            return

        buttons = []
        for history_id, offer_id, action_name, created_at in old_notifications:
            label = f"Объявление {offer_id} · {created_at}"
            if action_name == "price_changed":
                label = f"Изменение цены · {offer_id} · {created_at}"
            buttons.append([
                InlineKeyboardButton(
                    label[:60],
                    callback_data=f"finoldpick:{history_id}",
                )
            ])
        buttons.append([InlineKeyboardButton("⬅️ Назад", callback_data="finperiod:all")])
        await query.answer()
        await query.message.reply_text(
            "Выбери старое уведомление, которое хочешь заново внести в финансовый учёт:",
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        return

    if data.startswith("finoldpick:"):
        try:
            history_id = int(data.split(":", 1)[1])
        except (ValueError, IndexError):
            await query.answer("Некорректное объявление.", show_alert=True)
            return

        with db_connect() as db:
            old = db.execute(
                """
                SELECT offer_id FROM action_history
                WHERE id=? AND user_id=? AND action IN ('notified', 'price_changed')
                """,
                (history_id, user_id),
            ).fetchone()
            if not old:
                await query.answer("Старое уведомление не найдено.", show_alert=True)
                return

            offer_id = old[0]
            cursor = db.execute(
                """
                INSERT INTO finance_pending (user_id, offer_id, gold_amount)
                VALUES (?, ?, 0)
                """,
                (user_id, str(offer_id)),
            )
            pending_id = cursor.lastrowid

        keyboard = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("✅ Успешная", callback_data=f"finout:{pending_id}:success"),
                InlineKeyboardButton("➖ Нейтральная", callback_data=f"finout:{pending_id}:neutral"),
            ],
            [InlineKeyboardButton("↩️ Возврат", callback_data=f"finout:{pending_id}:refund")],
        ])
        await query.answer()
        await query.message.reply_text(
            "♻️ <b>Повторная запись старой сделки</b>\n"
            f"Объявление: <code>{safe(offer_id)}</code>\n\n"
            "Выбери результат сделки:",
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )
        return

    if data.startswith("findetail:"):
        try:
            deal_id = int(data.split(":", 1)[1])
        except (ValueError, IndexError):
            await query.answer("Некорректная сделка.", show_alert=True)
            return
        with db_connect() as db:
            deal = db.execute(
                """
                SELECT offer_id, gold_amount, outcome, commission_covered,
                       expense, revenue, profit, created_at
                FROM finance_deals WHERE id=? AND user_id=?
                """,
                (deal_id, user_id),
            ).fetchone()
        if not deal:
            await query.answer("Сделка не найдена.", show_alert=True)
            return
        offer_id, gold, outcome, covered, expense, revenue_value, profit_value, created = deal
        outcome_names = {"success": "Успешная", "neutral": "Нейтральная", "refund": "Возврат"}
        covered_text = "Продавец" if covered else "Покупатель"
        details = (
            "🧾 <b>Подробности сделки</b>\n"
            f"Дата: <b>{safe(str(created or '')[:19])}</b>\n"
            f"Результат: <b>{outcome_names.get(outcome, outcome)}</b>\n"
            f"Объявление: <code>{safe(str(offer_id or '—'))}</code>\n"
            f"Количество: <b>{gold:g} Gold</b>\n"
            f"Кто покрыл комиссию: <b>{covered_text}</b>\n"
            f"Выручка: <b>{revenue_value:.2f} ₽</b>\n"
            f"Расходы: <b>{expense:.2f} ₽</b>\n"
            f"Чистая прибыль: <b>{profit_value:+.2f} ₽</b>"
        )
        await query.answer()
        await query.message.reply_text(details, parse_mode=ParseMode.HTML)
        return

    if data.startswith("finpage:"):
        parts_page = data.split(":")
        if len(parts_page) != 3:
            await query.answer("Некорректная страница.", show_alert=True)
            return
        _, page_period, page_raw = parts_page
        try:
            page_number = int(page_raw)
        except ValueError:
            await query.answer("Некорректная страница.", show_alert=True)
            return
        await query.answer()
        await show_finance(query.message, user_id, page_period, page_number)
        return

    if data.startswith("finperiod:"):
        await query.answer()
        period = data.split(":", 1)[1]
        await show_finance(query.message, user_id, period)
        return

    parts = data.split(":")
    if len(parts) != 3:
        await query.answer("Некорректный запрос.", show_alert=True)
        return
    action, pending_raw, value = parts
    try:
        pending_id = int(pending_raw)
    except ValueError:
        await query.answer("Некорректный запрос.", show_alert=True)
        return

    if action == "finout":
        if value not in {"success", "neutral", "refund"}:
            await query.answer("Некорректный вариант.", show_alert=True)
            return

        # Нейтральная сделка и возврат сразу записываются без дополнительных вопросов.
        if value in {"neutral", "refund"}:
            with db_connect() as db:
                pending = db.execute(
                    """
                    SELECT offer_id, gold_amount FROM finance_pending
                    WHERE id=? AND user_id=? AND outcome IS NULL
                    """,
                    (pending_id, user_id),
                ).fetchone()
                if not pending:
                    await query.answer("Эта анкета уже заполнена или устарела.", show_alert=True)
                    return
                offer_id, gold_amount = pending
                db.execute(
                    """
                    INSERT INTO finance_deals
                    (user_id, offer_id, gold_amount, outcome, commission_covered,
                     expense, revenue, profit)
                    VALUES (?, ?, ?, ?, 0, 0, 0, 0)
                    """,
                    (user_id, offer_id, gold_amount, value),
                )
                db.execute(
                    "DELETE FROM finance_pending WHERE id=? AND user_id=?",
                    (pending_id, user_id),
                )
            await query.answer()
            confirmation = (
                "↩️ Возврат записан в учёт."
                if value == "refund"
                else "➖ Нейтральная сделка записана в учёт."
            )
            await query.message.reply_text(confirmation, reply_markup=MAIN_MENU)
            return

        # Количество Gold уточняется только для успешной сделки.
        with db_connect() as db:
            updated = db.execute(
                """
                UPDATE finance_pending SET outcome=?
                WHERE id=? AND user_id=? AND outcome IS NULL
                """,
                (value, pending_id, user_id),
            )
        if updated.rowcount != 1:
            await query.answer("Эта анкета уже заполнена или устарела.", show_alert=True)
            return

        await query.answer("Выбрана успешная сделка")
        prompt = await query.message.reply_text(
            "🪙 <b>Сколько Gold ты купил?</b>\n"
            "Введи количество вручную числом. Можно использовать дробное значение.",
            parse_mode=ParseMode.HTML,
            reply_markup=ForceReply(
                selective=True,
                input_field_placeholder="Количество Gold",
            ),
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

    if action == "finfee":
        if value not in {"yes", "no"}:
            await query.answer("Некорректный вариант.", show_alert=True)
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
                await query.answer("Эта анкета уже заполнена или устарела.", show_alert=True)
                return
            updated = db.execute(
                """
                UPDATE finance_pending SET commission_covered=?
                WHERE id=? AND user_id=? AND commission_covered IS NULL
                """,
                (covered, pending_id, user_id),
            )
            if updated.rowcount != 1:
                await query.answer("Эта анкета уже заполнена.", show_alert=True)
                return
        await query.answer()
        prompt = await query.message.reply_text(
            f"Введи общую сумму расходов на эту покупку в рублях.\n"
            f"Количество: {row[0]:g} Gold.\n"
            "Можно написать, например: 40 или 40,50.",
            reply_markup=ForceReply(selective=True, input_field_placeholder="Сумма в ₽"),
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


async def handle_finance_gold_amount(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    if not message or not message.text:
        return False

    user_id = update.effective_user.id
    raw = message.text.strip().replace(",", ".").replace(" ", "")
    try:
        gold_amount = float(raw)
        if not (gold_amount > 0 and gold_amount < float("inf")):
            raise ValueError
    except ValueError:
        return False

    with db_connect() as db:
        pending = None
        if message.reply_to_message:
            pending = db.execute(
                """
                SELECT id, offer_id, outcome FROM finance_pending
                WHERE user_id=? AND outcome='success'
                  AND commission_covered IS NULL
                  AND expense_prompt_message_id=?
                """,
                (user_id, message.reply_to_message.message_id),
            ).fetchone()

        if not pending:
            pending = db.execute(
                """
                SELECT id, offer_id, outcome FROM finance_pending
                WHERE user_id=? AND outcome='success'
                  AND commission_covered IS NULL
                  AND expense_prompt_message_id IS NOT NULL
                ORDER BY id DESC LIMIT 1
                """,
                (user_id,),
            ).fetchone()

        if not pending:
            return False

        pending_id, offer_id, outcome = pending
        updated = db.execute(
            """
            UPDATE finance_pending
            SET gold_amount=?, expense_prompt_message_id=NULL
            WHERE id=? AND user_id=? AND outcome IS NOT NULL
            """,
            (gold_amount, pending_id, user_id),
        )
        if updated.rowcount != 1:
            return False

        # Здесь обрабатывается только успешная сделка. Нейтральные сделки
        # и возвраты сохраняются непосредственно при нажатии соответствующей кнопки.
        if outcome != "success":
            return False

        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("Да, продавец", callback_data=f"finfee:{pending_id}:yes"),
            InlineKeyboardButton("Нет, сам", callback_data=f"finfee:{pending_id}:no"),
        ]])
        await message.reply_text(
            "Кто оплатил комиссию FunPay?",
            reply_markup=keyboard,
        )
    return True


async def handle_finance_expense(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    if not message or not message.text:
        return False

    user_id = update.effective_user.id
    raw = message.text.strip().replace(",", ".").replace(" ", "")

    # Сначала проверяем, что пользователь действительно отправил сумму.
    # Это не позволяет перехватывать нажатия кнопок главного меню.
    try:
        expense = float(raw)
        if not (expense >= 0 and expense < float("inf")):
            raise ValueError
    except ValueError:
        return False

    with db_connect() as db:
        pending = None
        # Предпочитаем точный ответ на ForceReply, если Telegram передал reply_to_message.
        if message.reply_to_message:
            pending = db.execute(
                """
                SELECT id, offer_id, gold_amount, outcome, commission_covered
                FROM finance_pending
                WHERE user_id=? AND outcome='success' AND expense_prompt_message_id=?
                """,
                (user_id, message.reply_to_message.message_id),
            ).fetchone()

        # На некоторых клиентах Telegram число отправляется без reply-связи.
        # В таком случае привязываем его к последнему ожидающему ввода опросу.
        if not pending:
            pending = db.execute(
                """
                SELECT id, offer_id, gold_amount, outcome, commission_covered
                FROM finance_pending
                WHERE user_id=? AND expense_prompt_message_id IS NOT NULL
                  AND outcome='success' AND commission_covered IS NOT NULL
                ORDER BY id DESC LIMIT 1
                """,
                (user_id,),
            ).fetchone()

    if not pending:
        return False

    pending_id, offer_id, gold_amount, outcome, covered = pending
    remaining_gold = gold_amount * (0.8 if covered else 0.64)
    revenue = remaining_gold * GOLD_SELL_RATE
    preliminary_profit = revenue - expense
    profit = preliminary_profit * 0.97

    with db_connect() as db:
        # Повторный ответ не создаст вторую запись: удаление и вставка в одной транзакции.
        current = db.execute(
            "SELECT id FROM finance_pending WHERE id=? AND user_id=?",
            (pending_id, user_id),
        ).fetchone()
        if not current:
            await message.reply_text("Эта анкета уже обработана.")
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
        result_text = "Возврат сохранён отдельно и не включён в финансовые итоги."
    else:
        result_text = (
            f"Расчёт: {remaining_gold:.2f} Gold × {GOLD_SELL_RATE:.2f} ₽ = "
            f"{revenue:.2f} ₽ выручки.\\n"
            f"После расходов: {preliminary_profit:+.2f} ₽.\\n"
            f"Вычет 3%: {preliminary_profit * 0.03:.2f} ₽.\\n"
            f"Чистая прибыль: <b>{profit:+.2f} ₽</b>."
        )
    await message.reply_text(
        "✅ Сделка записана.\n" + result_text,
        parse_mode=ParseMode.HTML,
        reply_markup=MAIN_MENU,
    )
    return True


# ============================================================
# ФОРМАТИРОВАНИЕ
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
        str(value or "Не указан"),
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
        f"🟢 Работает ({duration_text})"
        if running
        else "⚪ Остановлен"
    )

    return (
        "⚙️ <b>ТВОИ НАСТРОЙКИ</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"💰 Цена за 1 Gold: "
        f"<b>{fmt(min_p)}–{fmt(max_p)} ₽</b>\n"
        f"📦 Количество: "
        f"<b>{min_a}–{max_a} Gold</b>\n"
        f"⏱ Длительность: <b>{duration_text}</b>\n"
        f"🔄 Интервал: "
        f"<b>{CHECK_INTERVALS[interval]}</b>\n"
        f"📡 Мониторинг: <b>{status_text}</b>"
    )

# ============================================================
# ВРЕМЯ ПУБЛИКАЦИИ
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

    normalized = value.lower().replace("ё", "е")

    if "только что" in normalized or "сейчас" in normalized:
        return time.time()

    match = re.search(
        r"(\d+)\s*(секунд\w*|сек\.?|минут\w*|мин\.?|"
        r"час\w*|дн\w*|день)\s*назад",
        normalized,
    )

    if match:
        number = int(match.group(1))
        unit = match.group(2)

        if unit.startswith("сек"):
            seconds = number
        elif unit.startswith("мин"):
            seconds = number * 60
        elif unit.startswith("час"):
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
        r"(только что|\d+\s*(?:секунд\w*|сек\.?|"
        r"минут\w*|мин\.?|час\w*|дн\w*|день)\s*назад)",
        card_text.lower().replace("ё", "е"),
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
# ПАРСИНГ FUNPAY GOLD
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
        "FunPay Gold: карточек найдено: %s",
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
            "₽" in price_text
            or "rub" in normalized
            or "руб" in normalized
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
            else "Не указан"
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
            else "Не указана"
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
        "FunPay Gold: рублёвых объявлений: %s; "
        "пропущено из-за валюты: %s",
        len(offers),
        skipped_currency,
    )

    if not offers and rows and skipped_currency:
        raise ValueError(
            "FunPay вернул цены не в рублях. "
            "Проверь валюту страницы FunPay."
        )

    return offers

# ============================================================
# ФИЛЬТРЫ И СООБЩЕНИЯ GOLD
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
            "🛒 Открыть на FunPay",
            url=offer["link"],
        ),
        InlineKeyboardButton(
            "Пропустить",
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
            "🔔 <b>ИЗМЕНЕНИЕ ЦЕНЫ ОБЪЯВЛЕНИЯ</b>"
        )
    elif recent:
        heading = (
            "🕑 <b>ОБЪЯВЛЕНИЕ ЗА ПОСЛЕДНИЕ 2 МИНУТЫ</b>"
        )
    elif number is not None:
        heading = (
            f"🆕 <b>ОБЪЯВЛЕНИЕ №{number}</b>"
        )
    else:
        heading = (
            "🪙 <b>НОВОЕ ОБЪЯВЛЕНИЕ FUNPAY</b>"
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
            f"💰 Было: <b>{fmt(old_price)} ₽</b>\n"
            f"🆕 Стало: "
            f"<b>{fmt(offer['price'])} ₽ за 1 Gold</b>"
        )
    else:
        price_text = (
            f"💰 Цена: "
            f"<b>{fmt(offer['price'])} ₽ за 1 Gold</b>"
        )

    return (
        f"{heading}\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"{price_text}\n"
        f"📦 Количество: "
        f"<b>{offer['amount']} Gold</b>\n"
        f"📱 Платформа: "
        f"<b>{safe(offer['platform'])}</b>\n"
        f"👤 Продавец: {seller_text}\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "Нажми кнопку, чтобы открыть объявление на FunPay.\n"
        "Покупку и оплату ты подтверждаешь самостоятельно."
    )

async def send_search_results(message, user_id):
    await message.reply_text(
        "🔎 ИЩУ ОБЪЯВЛЕНИЯ...\n"
        "Проверяю публичную страницу FunPay.",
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
        logger.exception("Ошибка поиска")

        await message.reply_text(
            f"⚠️ Ошибка поиска: "
            f"{type(error).__name__}: {safe(error)}",
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU,
        )

        return

    if not matches:
        await message.reply_text(
            "😕 Подходящих объявлений пока нет. "
            "Попробуй изменить фильтры.",
            reply_markup=MAIN_MENU,
        )
        return

    await message.reply_text(
        f"✅ Найдено объявлений: {len(matches)}",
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
# СНАЙПЕР ПРЕДМЕТОВ FUNPAY
# ============================================================

def normalize_item_name(name):
    name = str(name or "").lower().replace("ё", "е")

    name = re.sub(r"https?://\S+", " ", name)
    name = re.sub(r"[^\w\s]", " ", name)
    name = re.sub(r"\s+", " ", name).strip()

    ignored = {
        "продам", "продажа", "купить", "покупка",
        "дешево", "скидка", "срочно", "обмен",
        "отдам", "лот", "funpay", "продаю",
        "аккаунт", "акк", "цена", "руб", "рублей",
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
        "Снайпер FunPay HTTP: %s",
        response.status_code,
    )

    logger.info(
        "Снайпер FunPay URL: %s",
        response.url,
    )

    response.raise_for_status()

    host = urlparse(response.url).netloc.lower()

    if host not in (
        "funpay.com",
        "www.funpay.com",
    ):
        raise RuntimeError(
            "FunPay перенаправил на неожиданный адрес."
        )

    if not response.text.strip():
        raise RuntimeError(
            "FunPay вернул пустую HTML-страницу."
        )

    soup = BeautifulSoup(
        response.text,
        "html.parser",
    )

    cards = soup.select("a.tc-item")

    logger.info(
        "Снайпер: найдено карточек: %s",
        len(cards),
    )

    if not cards:
        logger.warning(
            "Снайпер: карточки a.tc-item не найдены. "
            "Размер HTML: %s",
            len(response.text),
        )

        logger.warning(
            "Начало HTML FunPay: %s",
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
            for symbol in ("$", "€", "₴", "₸", "¥")
        )

        is_rub = (
            "₽" in price_text
            or "руб" in normalized_price_text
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
        "Снайпер: обработано объявлений: %s",
        len(offers),
    )

    logger.info(
        "Снайпер: пропущено — название: %s, "
        "цена: %s, валюта: %s, ссылка: %s, дубликаты: %s",
        skipped["title"],
        skipped["price"],
        skipped["currency"],
        skipped["link"],
        skipped["duplicate"],
    )

    if not offers:
        first_card = cards[0]

        logger.warning(
            "Снайпер: пример HTML первой карточки: %s",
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
        "Снайпер: всего групп %d, "
        "групп минимум из %d объявлений: %d, "
        "выгодных объявлений: %d",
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
        "🎯 <b>СНАЙПЕР ПРЕДМЕТОВ ЗАПУЩЕН</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "Проверяю публичные объявления FunPay.\n"
        "Сравниваю похожие названия и цены...",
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
            "Ошибка снайпера предметов"
        )

        await update.message.reply_text(
            "⚠️ Не удалось проверить категорию FunPay.\n"
            f"Ошибка: {type(error).__name__}: {safe(error)}",
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU,
        )

        return

    if not offers:
        await update.message.reply_text(
            "Объявления не найдены.\n"
            "Подробности проверки записаны в лог GitHub Actions.",
            reply_markup=MAIN_MENU,
        )

        return

    if not deals:
        await update.message.reply_text(
            "🔎 Проверка завершена.\n"
            f"Карточек найдено: {len(offers)}\n"
            f"Пока нет объявлений дешевле похожих предложений "
            f"на {int(ITEM_DISCOUNT * 100)}% или больше.",
            reply_markup=MAIN_MENU,
        )

        return

    await update.message.reply_text(
        "🎯 <b>НАЙДЕНЫ ВОЗМОЖНО ВЫГОДНЫЕ ОБЪЯВЛЕНИЯ</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"Проверено карточек: <b>{len(offers)}</b>\n"
        f"Найдено совпадений: <b>{len(deals)}</b>\n"
        "Сравнение выполнено по похожим названиям и ценам.",
        parse_mode=ParseMode.HTML,
        reply_markup=MAIN_MENU,
    )

    for index, deal in enumerate(
        deals[:15],
        start=1,
    ):
        message = (
            f"🎯 <b>ВОЗМОЖНО ВЫГОДНОЕ ОБЪЯВЛЕНИЕ №{index}</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"📦 Название: <b>{safe(deal['title'])}</b>\n"
            f"💰 Цена: <b>{fmt(deal['price'])} ₽</b>\n"
            f"📊 Медианная цена похожих объявлений: "
            f"<b>{fmt(deal['market_median'])} ₽</b>\n"
            f"📉 Ниже медианы на: "
            f"<b>{deal['discount_percent']}%</b>\n"
            f"🔍 Похожих объявлений: "
            f"<b>{deal['similar_count']}</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "Проверь характеристики и описание объявления "
            "самостоятельно."
        )

        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton(
                "Открыть на FunPay",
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
# ДИАГНОСТИКА И ТЕСТ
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
            "🔬 ДИАГНОСТИКА FUNPAY",
            f"HTTP: {response.status_code}",
            f"Адрес: {response.url}",
            f"Карточек найдено: {len(rows)}",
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
                else "Ценник не найден"
            )

            amount_text = (
                amount_element.get_text(
                    " ",
                    strip=True,
                )
                if amount_element
                else "Количество не найдено"
            )

            published_at = extract_published_time(
                row
            )

            report.append(
                f"Карточка {index}: "
                f"цена {price_text!r}; "
                f"количество {amount_text!r}; "
                f"время: {published_at or 'не найдено'}"
            )

        await update.message.reply_text(
            "\n".join(report)
        )

    except Exception as error:
        await update.message.reply_text(
            f"Ошибка диагностики: "
            f"{type(error).__name__}: {safe(error)}",
            parse_mode=ParseMode.HTML,
        )

async def test_monitor(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    user_id = update.effective_user.id

    await update.message.reply_text(
        "🧪 Проверяю мониторинг, фильтры и отправку Telegram...",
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
            "🧪 <b>РЕЗУЛЬТАТ ТЕСТА</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "🟢 FunPay: страница доступна\n"
            f"📋 Объявлений найдено: <b>{len(offers)}</b>\n"
            f"🎯 Подходит под фильтры: <b>{len(matches)}</b>\n"
            f"🕑 Опубликовано за 2 минуты: <b>{len(recent)}</b>\n"
            f"🕒 Время публикации найдено у: "
            f"<b>{sum(1 for item in offers if item.get('published_at') is not None)}</b>\n"
            f"🔄 Интервал: "
            f"<b>{CHECK_INTERVALS[interval]}</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "🟢 Получение объявлений работает.\n"
            "🟢 Фильтры проверены."
        )

        await update.message.reply_text(
            report,
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU,
        )

        await context.bot.send_message(
            chat_id=user_id,
            text=(
                "📨 Тестовое уведомление: "
                "отправка Telegram работает!"
            ),
        )

    except Exception as error:
        logger.exception(
            "Ошибка теста мониторинга"
        )

        await update.message.reply_text(
            f"🔴 Тест не пройден: "
            f"{type(error).__name__}: {safe(error)}",
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU,
        )

# ============================================================
# МОНИТОРИНГ GOLD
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
                "🟢 <b>МОНИТОРИНГ ЗАПУЩЕН</b>\n"
                "━━━━━━━━━━━━━━━━━━\n"
                f"⏱ Длительность: "
                f"<b>{DURATIONS[duration]}</b>\n"
                f"🔄 Проверка: каждые "
                f"<b>{CHECK_INTERVALS[interval]}</b>\n"
                f"📋 Уже существующих объявлений: "
                f"<b>{len(initial)}</b>\n"
                f"🕑 Недавних объявлений: "
                f"<b>{len(recent_initial)}</b>\n"
                "🔔 Проверяю новые объявления и изменения цен."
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
                    "Ошибка проверки FunPay"
                )

                await application.bot.send_message(
                    chat_id=user_id,
                    text=(
                        "⚠️ Ошибка проверки FunPay. "
                        f"Повторю попытку через "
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
            "⛔ <b>МОНИТОРИНГ ОСТАНОВЛЕН</b>"
            if stop_event.is_set()
            else "🏁 <b>ВРЕМЯ МОНИТОРИНГА ЗАВЕРШИЛОСЬ</b>"
        )

        await application.bot.send_message(
            chat_id=user_id,
            text=final_text,
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU,
        )

    except Exception:
        logger.exception(
            "Не удалось начать мониторинг"
        )

        await application.bot.send_message(
            chat_id=user_id,
            text=(
                "⚠️ Не удалось начать мониторинг. "
                "Проверь /diagnostic."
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
            "⚠️ Твой мониторинг уже запущен. "
            "Сначала останови его.",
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
        f"⏳ Запускаю мониторинг на "
        f"{DURATIONS[duration]}. "
        f"Интервал: {CHECK_INTERVALS[interval]}.",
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
            "⏳ Останавливаю твой мониторинг...",
            reply_markup=MAIN_MENU,
        )

    else:
        await update.message.reply_text(
            "Сейчас твой мониторинг не запущен.",
            reply_markup=MAIN_MENU,
        )

# ============================================================
# НАСТРОЙКИ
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
            "💰 Введи минимальную цену за 1 Gold.\n"
            "Например: 0.10\n"
            "Для отмены нажми «⬅️ Главное меню»."
        )

    elif setting == "amount_min":
        text = (
            "📦 Введи минимальное количество Gold.\n"
            "Например: 10\n"
            "Для отмены нажми «⬅️ Главное меню»."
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
            "❌ Введи корректное положительное число."
        )
        return True

    if setting == "price_min":
        context.user_data["temp_min"] = value
        context.user_data["setting"] = "price_max"

        await update.message.reply_text(
            "Теперь введи максимальную цену за 1 Gold."
        )

    elif setting == "price_max":
        min_value = context.user_data["temp_min"]

        if value < min_value:
            await update.message.reply_text(
                "Максимальная цена не может быть "
                "меньше минимальной."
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
            "✅ Диапазон цены сохранён!\n\n"
            + settings_text(user_id, context),
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU,
        )

    elif setting == "amount_min":
        context.user_data["temp_min"] = value
        context.user_data["setting"] = "amount_max"

        await update.message.reply_text(
            "Теперь введи максимальное количество Gold."
        )

    elif setting == "amount_max":
        min_value = context.user_data["temp_min"]

        if value < min_value:
            await update.message.reply_text(
                "Максимальное количество не может быть "
                "меньше минимального."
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
            "✅ Количество сохранено!\n\n"
            + settings_text(user_id, context),
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU,
        )

    return True

# ============================================================
# ДОСТУП И АДМИНИСТРИРОВАНИЕ
# ============================================================

async def activate(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    user_id = update.effective_user.id

    if allowed_user(user_id):
        await update.message.reply_text(
            "У тебя уже есть доступ."
        )
        return

    if not context.args:
        await update.message.reply_text(
            "Формат: /activate ТВОЙ_КЛЮЧ"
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
                "❌ Ключ недействителен или уже использован."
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
        "✅ Доступ активирован! Теперь нажми /start.",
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
        f"🔑 Одноразовый ключ доступа:\n"
        f"<code>{safe(key)}</code>\n"
        "Отправь его только тому пользователю, "
        "которому выдаёшь доступ.",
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
            "Пока нет активированных пользователей."
        )
        return

    lines = [
        "👥 <b>ПОЛЬЗОВАТЕЛИ С ДОСТУПОМ</b>"
    ]

    lines.extend(
        f"• <code>{uid}</code> — {safe(activated)}"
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
            "Формат: /revoke TELEGRAM_ID"
        )
        return

    try:
        target = int(context.args[0])

    except ValueError:
        await update.message.reply_text(
            "Telegram ID должен быть числом."
        )
        return

    if target == OWNER_ID:
        await update.message.reply_text(
            "Нельзя отзывать доступ у владельца."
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
        f"Доступ для {target} отозван."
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
            "История действий пока пуста."
        )
        return

    lines = [
        "📜 <b>ПОСЛЕДНИЕ ДЕЙСТВИЯ</b>"
    ]

    lines.extend(
        f"• {safe(action)} · "
        f"объявление <code>{safe(offer_id)}</code> · "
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
        "Объявление пропущено."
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
# ОСНОВНЫЕ КОМАНДЫ И МЕНЮ
# ============================================================

async def start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    user_id = update.effective_user.id

    if not allowed_user(user_id):
        await update.message.reply_text(
            "🔐 Доступ закрыт.\n"
            "Для активации введи: /activate КЛЮЧ\n"
            "Ключ можно получить у администратора."
        )
        return

    ensure_settings(user_id)

    context.user_data.setdefault(
        "monitor_duration",
        21600,
    )

    await update.message.reply_text(
        "🪙 <b>STANDOFF 2 GOLD FINDER</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "🔎 Поиск публичных объявлений FunPay\n"
        "💰 Фильтр по цене\n"
        "📦 Фильтр по количеству Gold\n"
        "🚀 Индивидуальный мониторинг\n"
        "🕑 Поиск недавно опубликованных объявлений\n"
        "🔔 Уведомления с кнопкой перехода на FunPay\n"
        "🎯 Снайпер похожих объявлений и цен\n\n"
        "Покупку и оплату ты подтверждаешь самостоятельно.",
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
        "Настройка отменена.",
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

    if await handle_finance_gold_amount(update, context):
        return

    if await handle_finance_expense(update, context):
        return

    if text_value == "💰 Финансовый учёт":
        context.user_data.pop("setting", None)
        await show_finance(update.message, user_id, "all")
        return

    if text_value == "🔎 Найти объявления":
        context.user_data.pop("setting", None)

        await send_search_results(
            update.message,
            user_id,
        )
        return

    if text_value == "🎯 Снайпер предметов":
        context.user_data.pop("setting", None)

        await scan_items(
            update,
            context,
        )
        return

    if text_value == "🚀 Запустить":
        context.user_data.pop("setting", None)

        await start_monitor(
            update,
            context,
        )
        return

    if text_value == "⛔ Остановить":
        context.user_data.pop("setting", None)

        await stop_monitor(
            update,
            context,
        )
        return

    if text_value == "🧪 Тест мониторинга":
        context.user_data.pop("setting", None)

        await test_monitor(
            update,
            context,
        )
        return

    if text_value == "⚙️ Настройки":
        context.user_data.pop("setting", None)

        await update.message.reply_text(
            "Выбери, что хочешь изменить:",
            reply_markup=SETTINGS_MENU,
        )
        return

    if text_value == "💰 Изменить цену":
        await begin_setting(
            update,
            context,
            "price_min",
        )
        return

    if text_value == "📦 Изменить количество":
        await begin_setting(
            update,
            context,
            "amount_min",
        )
        return

    if text_value == "🔄 Интервал обновления":
        context.user_data.pop("setting", None)

        current = get_check_interval(
            user_id
        )

        await update.message.reply_text(
            "🔄 <b>ИНТЕРВАЛ ОБНОВЛЕНИЯ</b>\n\n"
            f"Сейчас: <b>{CHECK_INTERVALS[current]}</b>\n\n"
            "Выбери, как часто проверять FunPay:",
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
            f"✅ Интервал установлен: "
            f"<b>{text_value}</b>\n"
            "Новая настройка применится при следующем "
            "запуске мониторинга.",
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU,
        )
        return

    if text_value == "⏱ Длительность":
        context.user_data.pop("setting", None)

        await update.message.reply_text(
            "⏱ Выбери длительность мониторинга:",
            reply_markup=DURATION_MENU,
        )
        return

    if text_value in DURATION_LABELS:
        context.user_data["monitor_duration"] = (
            DURATION_LABELS[text_value]
        )

        await update.message.reply_text(
            f"✅ Длительность установлена: "
            f"<b>{text_value}</b>\n"
            "Теперь нажми «🚀 Запустить».",
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU,
        )
        return

    if text_value == "📋 Мои фильтры":
        context.user_data.pop("setting", None)

        await update.message.reply_text(
            settings_text(user_id, context),
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU,
        )
        return

    if text_value == "⬅️ Главное меню":
        context.user_data.pop("setting", None)
        context.user_data.pop("temp_min", None)

        await update.message.reply_text(
            "Главное меню:",
            reply_markup=MAIN_MENU,
        )
        return

    handled = await receive_setting_value(
        update,
        context,
    )

    if not handled:
        await update.message.reply_text(
            "Выбери действие с помощью кнопок "
            "под строкой ввода.",
            reply_markup=MAIN_MENU,
        )

# ============================================================
# ЗАПУСК
# ============================================================

def main():
    if not BOT_TOKEN:
        raise RuntimeError(
            "Не задан BOT_TOKEN в переменных окружения"
        )

    if not OWNER_ID:
        raise RuntimeError(
            "Не задан OWNER_ID в переменных окружения"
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
            pattern=r"^(finout:|finfee:|finperiod:|finpage:|findetail:|finreset:|finold:list$|finoldpick:)",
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
        "Standoff 2 Gold Finder + Item Sniper запущен"
    )

    app.run_polling(
        drop_pending_updates=True
    )

if __name__ == "__main__":
    main()