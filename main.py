#!/usr/bin/env python3
"""
🤖 ChatBot Pro v2 — Telegram Activity Bot
Features: XP/Levels · Marriages · VRF Duels · Dice Games · Admin Panel · Markov Chain
New Bot API: Custom Emoji · Dice VRF · Reactions · Show-alert popups
Deploy: Railway.app | Set BOT_TOKEN env var
"""

import asyncio
import logging
import math
import os
import random
import re
import uuid
from datetime import datetime, timedelta
from functools import wraps
from typing import Optional, Tuple

import aiosqlite
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReactionTypeEmoji,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ══════════════════════════════════════════════════════
#                       CONFIG
# ══════════════════════════════════════════════════════

BOT_TOKEN: str = os.getenv("BOT_TOKEN", "")
DB_PATH:   str = os.getenv("DB_PATH", "chatbot.db")

# XP
XP_MSG_MIN         = 2
XP_MSG_MAX         = 8
XP_COOLDOWN        = 60
DAILY_BASE         = 150
DAILY_STREAK_BONUS = 50
MARRIAGE_XP_BONUS  = 15

# Fun
GIFT_COST          = 75
GIFT_AMOUNT        = 100
GIFT_PARTNER_BONUS = 50
GIFT_COOLDOWN_H    = 1
LOVE_XP            = 15
LOVE_PARTNER_XP    = 35
LOVE_COOLDOWN_M    = 30

# Cubes (dice game)
CUBES_DEFAULT_ROUNDS = 3
CUBES_DEFAULT_BET    = 50
CUBES_MIN_BET        = 10
CUBES_MAX_BET        = 1_000
CUBES_MAX_ROUNDS     = 10
CUBES_JOIN_TIMEOUT   = 120  # seconds to join

ADMIN_IDS: list[int] = [
    int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()
]

# ══════════════════════════════════════════════════════
#          CUSTOM EMOJI  (Bot API 6.0+ Premium Stickers)
# ══════════════════════════════════════════════════════

E_ACCEPT  = '<tg-emoji emoji-id="5206607081334906820">⭐️</tg-emoji>'   # duel accept
E_DECLINE = '<tg-emoji emoji-id="5210952531676504517">⭐️</tg-emoji>'   # duel decline
E_STARS   = '<tg-emoji emoji-id="5242392422427694330">⭐️</tg-emoji>'   # stars / bet
E_WIN1    = '<tg-emoji emoji-id="5217822164362739968">⭐️</tg-emoji>'   # winner 1
E_WIN2    = '<tg-emoji emoji-id="5461151367559141950">⭐️</tg-emoji>'   # winner 2
E_RING    = '<tg-emoji emoji-id="5337080053119336309">⭐️</tg-emoji>'   # marriage proposal
E_LOVE    = '<tg-emoji emoji-id="5253742260054409879">⭐️</tg-emoji>'   # love
E_ALERT   = '<tg-emoji emoji-id="5458603043203327669">⭐️</tg-emoji>'   # important

# ══════════════════════════════════════════════════════
#             IN-MEMORY GAME STATE
# ══════════════════════════════════════════════════════

duel_challenges: dict = {}  # f"{cid}:{c_id}:{o_id}" → data
dice_games: dict      = {}  # game_id (str) → data

# ══════════════════════════════════════════════════════
#                   LEVEL SYSTEM
# ══════════════════════════════════════════════════════

def xp_for_level(n: int) -> int:
    return 0 if n <= 1 else 50 * n * (n - 1)

def get_level(xp: int) -> int:
    if xp <= 0:
        return 1
    n = int((1 + math.sqrt(1 + 8 * xp / 50)) / 2)
    return max(1, min(n, 100))

def get_progress(xp: int) -> Tuple[int, int, int, float]:
    level = get_level(xp)
    curr  = xp_for_level(level)
    nxt   = xp_for_level(level + 1) if level < 100 else curr + 1
    pct   = (xp - curr) / max(1, nxt - curr)
    return level, curr, nxt, min(pct, 1.0)

def xp_bar(xp: int, length: int = 12) -> str:
    _, _, _, pct = get_progress(xp)
    filled = round(pct * length)
    return "█" * filled + "░" * (length - filled)

RANKS = [
    (1,   "🌱 Новичок"),
    (5,   "📖 Ученик"),
    (10,  "⚡ Активист"),
    (15,  "🌟 Звезда"),
    (20,  "💎 Знаток"),
    (25,  "🔥 Ветеран"),
    (30,  "👑 Авторитет"),
    (40,  "🏆 Легенда"),
    (50,  "🌙 Мастер"),
    (75,  "🚀 Сенсей"),
    (100, "⚜️ Бог чата"),
]
MILESTONES = {10, 20, 30, 40, 50, 75, 100}

def get_rank(level: int) -> str:
    result = RANKS[0][1]
    for lvl, name in RANKS:
        if level >= lvl:
            result = name
    return result

# ══════════════════════════════════════════════════════
#                     LOGGING
# ══════════════════════════════════════════════════════

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("chatbot")

# ══════════════════════════════════════════════════════
#                    DATABASE
# ══════════════════════════════════════════════════════

async def db_init() -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                user_id    INTEGER,
                chat_id    INTEGER,
                username   TEXT    DEFAULT '',
                first_name TEXT    DEFAULT '',
                xp         INTEGER DEFAULT 0,
                level      INTEGER DEFAULT 1,
                msgs       INTEGER DEFAULT 0,
                last_xp    TEXT    DEFAULT NULL,
                last_daily TEXT    DEFAULT NULL,
                streak     INTEGER DEFAULT 0,
                last_streak TEXT   DEFAULT NULL,
                PRIMARY KEY (user_id, chat_id)
            );

            CREATE TABLE IF NOT EXISTS marriages (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                user1_id   INTEGER NOT NULL,
                user2_id   INTEGER NOT NULL,
                chat_id    INTEGER NOT NULL,
                married_at TEXT    NOT NULL,
                UNIQUE (user1_id, chat_id),
                UNIQUE (user2_id, chat_id)
            );

            CREATE TABLE IF NOT EXISTS proposals (
                proposer_id INTEGER NOT NULL,
                target_id   INTEGER NOT NULL,
                chat_id     INTEGER NOT NULL,
                created_at  TEXT    NOT NULL,
                PRIMARY KEY (proposer_id, chat_id)
            );

            CREATE TABLE IF NOT EXISTS cooldowns (
                user_id   INTEGER NOT NULL,
                chat_id   INTEGER NOT NULL,
                type      TEXT    NOT NULL,
                last_used TEXT    NOT NULL,
                PRIMARY KEY (user_id, chat_id, type)
            );

            CREATE TABLE IF NOT EXISTS admins (
                user_id    INTEGER PRIMARY KEY,
                username   TEXT    DEFAULT '',
                first_name TEXT    DEFAULT '',
                added_by   INTEGER,
                added_at   TEXT    NOT NULL
            );

            CREATE TABLE IF NOT EXISTS markov_words (
                chat_id   INTEGER NOT NULL,
                word      TEXT    NOT NULL,
                next_word TEXT    NOT NULL,
                count     INTEGER DEFAULT 1,
                PRIMARY KEY (chat_id, word, next_word)
            );
        """)
        await db.commit()
    log.info("Database initialised at %s", DB_PATH)


# ── Users ──────────────────────────────────────────────

async def db_ensure_user(uid: int, cid: int, username: str, first_name: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """INSERT INTO users (user_id, chat_id, username, first_name) VALUES (?,?,?,?)
               ON CONFLICT(user_id, chat_id) DO UPDATE SET
                 username=excluded.username, first_name=excluded.first_name""",
            (uid, cid, username or "", first_name or ""),
        )
        await db.commit()


async def db_get_user(uid: int, cid: int) -> Optional[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM users WHERE user_id=? AND chat_id=?", (uid, cid)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def db_add_xp(uid: int, cid: int, amount: int) -> Tuple[int, int, bool]:
    user = await db_get_user(uid, cid)
    if not user:
        return 0, 0, False
    old_xp, new_xp = user["xp"], user["xp"] + amount
    old_lvl, new_lvl = get_level(old_xp), get_level(new_xp)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE users SET xp=?,level=?,last_xp=? WHERE user_id=? AND chat_id=?",
            (new_xp, new_lvl, _now(), uid, cid),
        )
        await db.commit()
    return old_xp, new_xp, new_lvl > old_lvl


async def db_deduct_xp(uid: int, cid: int, amount: int) -> bool:
    user = await db_get_user(uid, cid)
    if not user or user["xp"] < amount:
        return False
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET xp=xp-? WHERE user_id=? AND chat_id=?", (amount, uid, cid))
        await db.commit()
    return True


async def db_bump_msgs(uid: int, cid: int) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET msgs=msgs+1 WHERE user_id=? AND chat_id=?", (uid, cid))
        await db.commit()


async def db_can_earn_xp(uid: int, cid: int) -> bool:
    user = await db_get_user(uid, cid)
    if not user or not user["last_xp"]:
        return True
    elapsed = (datetime.now() - datetime.fromisoformat(user["last_xp"])).total_seconds()
    return elapsed >= XP_COOLDOWN


# ── Marriages ──────────────────────────────────────────

async def db_get_marriage(uid: int, cid: int) -> Optional[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM marriages WHERE (user1_id=? OR user2_id=?) AND chat_id=?",
            (uid, uid, cid),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def db_get_proposal_to(target_id: int, cid: int) -> Optional[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM proposals WHERE target_id=? AND chat_id=?", (target_id, cid)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def db_create_marriage(uid1: int, uid2: int, cid: int) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO marriages (user1_id,user2_id,chat_id,married_at) VALUES(?,?,?,?)",
            (uid1, uid2, cid, _now()),
        )
        await db.execute(
            "DELETE FROM proposals WHERE chat_id=? AND (proposer_id IN(?,?) OR target_id IN(?,?))",
            (cid, uid1, uid2, uid1, uid2),
        )
        await db.commit()


async def db_delete_marriage(mid: int) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM marriages WHERE id=?", (mid,))
        await db.commit()


async def db_all_marriages(cid: int) -> list:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM marriages WHERE chat_id=? ORDER BY married_at DESC", (cid,)
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


# ── Cooldowns ──────────────────────────────────────────

async def db_check_cooldown(uid: int, cid: int, kind: str, seconds: int) -> Tuple[bool, int]:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT last_used FROM cooldowns WHERE user_id=? AND chat_id=? AND type=?",
            (uid, cid, kind),
        ) as cur:
            row = await cur.fetchone()
    if not row:
        return True, 0
    elapsed   = (datetime.now() - datetime.fromisoformat(row[0])).total_seconds()
    remaining = max(0, seconds - int(elapsed))
    return remaining == 0, remaining


async def db_set_cooldown(uid: int, cid: int, kind: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """INSERT INTO cooldowns(user_id,chat_id,type,last_used) VALUES(?,?,?,?)
               ON CONFLICT(user_id,chat_id,type) DO UPDATE SET last_used=excluded.last_used""",
            (uid, cid, kind, _now()),
        )
        await db.commit()


# ── Leaderboard ────────────────────────────────────────

async def db_top_users(cid: int, limit: int = 10) -> list:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM users WHERE chat_id=? ORDER BY xp DESC LIMIT ?", (cid, limit)
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def db_get_rank_pos(uid: int, cid: int) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            """SELECT COUNT(*)+1 FROM users
               WHERE chat_id=? AND xp>(SELECT xp FROM users WHERE user_id=? AND chat_id=?)""",
            (cid, uid, cid),
        ) as cur:
            row = await cur.fetchone()
            return row[0] if row else 1


async def db_count_users(cid: int) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT COUNT(*) FROM users WHERE chat_id=?", (cid,)) as cur:
            return (await cur.fetchone())[0]


async def db_count_marriages(cid: int) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT COUNT(*) FROM marriages WHERE chat_id=?", (cid,)) as cur:
            return (await cur.fetchone())[0]


async def db_total_msgs(cid: int) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT SUM(msgs) FROM users WHERE chat_id=?", (cid,)) as cur:
            row = await cur.fetchone()
            return row[0] or 0


async def db_find_user_by_username(username: str, cid: int) -> Optional[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM users WHERE LOWER(username)=? AND chat_id=?",
            (username.lower(), cid),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


# ── Admins ─────────────────────────────────────────────

async def db_add_admin(uid: int, username: str, first_name: str, added_by: int) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """INSERT OR REPLACE INTO admins(user_id,username,first_name,added_by,added_at)
               VALUES(?,?,?,?,?)""",
            (uid, username or "", first_name or "", added_by, _now()),
        )
        await db.commit()


async def db_remove_admin(uid: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("DELETE FROM admins WHERE user_id=?", (uid,))
        await db.commit()
        return cur.rowcount > 0


async def db_list_admins() -> list:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM admins ORDER BY added_at") as cur:
            return [dict(r) for r in await cur.fetchall()]


async def is_bot_admin(uid: int) -> bool:
    if uid in ADMIN_IDS:
        return True
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT 1 FROM admins WHERE user_id=?", (uid,)) as cur:
            return bool(await cur.fetchone())


async def is_group_or_bot_admin(update: Update) -> bool:
    uid = update.effective_user.id
    if await is_bot_admin(uid):
        return True
    try:
        member = await update.effective_chat.get_member(uid)
        return member.status in ("administrator", "creator")
    except TelegramError:
        return False


# ── Markov chain ───────────────────────────────────────

async def db_add_markov_pair(cid: int, w1: str, w2: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """INSERT INTO markov_words(chat_id,word,next_word,count) VALUES(?,?,?,1)
               ON CONFLICT(chat_id,word,next_word) DO UPDATE SET count=count+1""",
            (cid, w1, w2),
        )
        await db.commit()


async def db_markov_next(cid: int, word: str) -> Optional[str]:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT next_word, count FROM markov_words WHERE chat_id=? AND word=?",
            (cid, word),
        ) as cur:
            rows = await cur.fetchall()
    if not rows:
        return None
    total = sum(r[1] for r in rows)
    r = random.uniform(0, total)
    for nw, cnt in rows:
        r -= cnt
        if r <= 0:
            return nw
    return rows[-1][0]


async def db_markov_start(cid: int) -> Optional[str]:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT word FROM markov_words WHERE chat_id=? ORDER BY RANDOM() LIMIT 1", (cid,)
        ) as cur:
            row = await cur.fetchone()
    return row[0] if row else None


async def generate_markov(cid: int, max_words: int = 25) -> Optional[str]:
    start = await db_markov_start(cid)
    if not start:
        return None
    words = [start]
    current = start
    for _ in range(max_words - 1):
        nxt = await db_markov_next(cid, current)
        if not nxt:
            break
        words.append(nxt)
        current = nxt
    if len(words) < 4:
        return None
    sentence = " ".join(words)
    return sentence[0].upper() + sentence[1:] + ("." if not sentence.endswith(".") else "")


async def db_markov_count(cid: int) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(DISTINCT word) FROM markov_words WHERE chat_id=?", (cid,)
        ) as cur:
            row = await cur.fetchone()
            return row[0] if row else 0


async def db_markov_reset(cid: int) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM markov_words WHERE chat_id=?", (cid,))
        await db.commit()


# ══════════════════════════════════════════════════════
#                    HELPERS
# ══════════════════════════════════════════════════════

def _now() -> str:
    return datetime.now().isoformat()


def mention(uid: int, name: str) -> str:
    safe = str(name).replace("<", "&lt;").replace(">", "&gt;").replace("&", "&amp;")
    return f'<a href="tg://user?id={uid}">{safe}</a>'


def fmt(n: int) -> str:
    if n >= 1_000_000:
        return f"{n/1_000_000:.1f}M"
    if n >= 10_000:
        return f"{n/1_000:.1f}K"
    return f"{n:,}".replace(",", " ")


def days_ago(dt_str: str) -> int:
    return (datetime.now() - datetime.fromisoformat(dt_str)).days


def partner_id(marriage: dict, uid: int) -> int:
    return marriage["user2_id"] if marriage["user1_id"] == uid else marriage["user1_id"]


def fmt_cooldown(seconds: int) -> str:
    h, m, s = seconds // 3600, (seconds % 3600) // 60, seconds % 60
    if h:
        return f"{h}ч {m}м"
    if m:
        return f"{m}м {s}с"
    return f"{s}с"


MEDALS = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]


def only_groups(func):
    @wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if update.effective_chat.type == "private":
            await update.message.reply_text("❌ Эта команда работает только в групповых чатах.")
            return
        return await func(update, context)
    return wrapper


async def _react(update: Update, emoji: str = "🎉") -> None:
    """Set reaction on the triggering message (Bot API 7.0+)."""
    try:
        await update.message.react([ReactionTypeEmoji(emoji=emoji)])
    except TelegramError:
        pass


# ══════════════════════════════════════════════════════
#              BASE COMMANDS
# ══════════════════════════════════════════════════════

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_chat.type == "private":
        text = (
            "👋 <b>Привет! Я ChatBot Pro v2</b>\n\n"
            "Оживляю чаты системой активности!\n\n"
            "🎯 <b>Что умею:</b>\n"
            "• ⭐ XP и 100 уровней\n"
            "• 💒 Виртуальные браки\n"
            "• ⚔️ VRF-дуэли с кнопками принятия\n"
            "• 🎲 Игра в кости (несколько раундов)\n"
            "• 🧠 Марковская цепочка\n"
            "• 🛡️ Полноценная Админ-панель\n\n"
            "📌 Добавь меня в группу → /help"
        )
    else:
        u = update.effective_user
        await db_ensure_user(u.id, update.effective_chat.id, u.username or "", u.first_name)
        text = (
            f"👋 Привет, {mention(u.id, u.first_name)}!\n\n"
            "Уже готов к работе 🚀\n"
            "Пиши сообщения → зарабатывай XP → расти в уровне!\n\n"
            "💒 /marry — найди свою пару\n"
            "⚔️ /duel — вызови на дуэль\n"
            "🎲 /cubes — сыграй в кости\n"
            "📊 /top — рейтинг активных\n"
            "ℹ️ /help — все команды"
        )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (
        "📖 <b>ChatBot Pro v2 — Все команды</b>\n\n"

        "<b>👤 Профиль &amp; Активность</b>\n"
        "/profile — профиль и статистика\n"
        "/level — уровень, XP и прогресс\n"
        "/rank — твоя позиция в рейтинге\n"
        "/top — топ-10 активных участников\n"
        "/stats — общая статистика чата\n"
        "/daily — ежедневный бонус 🎁\n"
        "/bonus — статус всех бонусов\n\n"

        "<b>💒 Виртуальные браки</b>\n"
        "/marry — сделать предложение (ответ/@)\n"
        "/accept — принять предложение\n"
        "/reject — отклонить предложение\n"
        "/divorce — развестись\n"
        "/marriage — карточка вашего брака\n"
        "/marriages — все пары в чате\n"
        "/anniversary — годовщина\n\n"

        "<b>🎮 Активности</b>\n"
        "/gift — подарить XP (ответь на сообщение)\n"
        "/duel — VRF-дуэль с кнопками (ответь)\n"
        "/cubes [раунды] [ставка] — игра в кости\n"
        "/love — послать любовь ❤️ (ответь)\n\n"

        "<b>🧠 Марков</b>\n"
        "/markov — сгенерировать текст\n"
        "/markovstats — статистика базы слов\n\n"

        f"<b>ℹ️ Механика</b>\n"
        f"• Сообщения: {XP_MSG_MIN}–{XP_MSG_MAX} XP (кулдаун {XP_COOLDOWN}с)\n"
        f"• Брак: +{MARRIAGE_XP_BONUS}% XP за каждое сообщение\n"
        f"• Ежедневный бонус: {DAILY_BASE} XP + стрик до 7 дн.\n"
        f"• Дуэли и кости используют VRF (кости Telegram)\n\n"

        "<b>🛡️ Администраторы</b>\n"
        "/admin — панель администратора\n"
        "/addadmin — добавить бот-админа (реплай)\n"
        "/removeadmin — убрать бот-админа (реплай)\n"
        "/listadmins — список бот-админов\n"
        "/givexp &lt;кол-во&gt; — выдать XP (реплай)\n"
        "/resetxp — сбросить XP (реплай)\n"
        "/delmarriage — удалить брак (реплай)"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


# ══════════════════════════════════════════════════════
#          PROFILE & LEVELING COMMANDS
# ══════════════════════════════════════════════════════

@only_groups
async def cmd_profile(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message.reply_to_message and not update.message.reply_to_message.from_user.is_bot:
        target = update.message.reply_to_message.from_user
    else:
        target = update.effective_user

    cid = update.effective_chat.id
    await db_ensure_user(target.id, cid, target.username or "", target.first_name)
    u = await db_get_user(target.id, cid)
    if not u:
        await update.message.reply_text("❌ Пользователь не найден")
        return

    xp = u["xp"]
    lvl, c_xp, n_xp, pct = get_progress(xp)
    bar = xp_bar(xp)
    rank_name = get_rank(lvl)
    pos = await db_get_rank_pos(target.id, cid)

    m = await db_get_marriage(target.id, cid)
    if m:
        pid  = partner_id(m, target.id)
        pu   = await db_get_user(pid, cid)
        pname = pu["first_name"] if pu else "Партнёр"
        d    = days_ago(m["married_at"])
        m_line = f"💍 {mention(pid, pname)} · {d} дн."
    else:
        m_line = "💔 Свободен(а)"

    streak = u.get("streak") or 0
    uname  = f" @{u['username']}" if u["username"] else ""

    text = (
        f"👤 <b>{mention(target.id, u['first_name'])}</b>{uname}\n\n"
        f"🏅 Уровень: <b>{lvl}</b> — {rank_name}\n"
        f"⭐ XP: <b>{fmt(xp)}</b> / {fmt(n_xp)}\n"
        f"📊 [{bar}] {int(pct * 100)}%\n\n"
        f"💬 Сообщений: <b>{fmt(u['msgs'])}</b>\n"
        f"🏆 Место: <b>#{pos}</b>\n"
        f"🔥 Стрик: <b>{streak} дн.</b>\n\n"
        f"{m_line}"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


@only_groups
async def cmd_level(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    u_obj = update.effective_user
    cid   = update.effective_chat.id
    await db_ensure_user(u_obj.id, cid, u_obj.username or "", u_obj.first_name)
    u = await db_get_user(u_obj.id, cid)

    xp = u["xp"]
    lvl, c_xp, n_xp, pct = get_progress(xp)
    bar = xp_bar(xp, 15)
    rank_name = get_rank(lvl)
    to_next   = n_xp - xp

    text = (
        f"⭐ <b>Уровень: {mention(u_obj.id, u_obj.first_name)}</b>\n\n"
        f"🏅 Ур. <b>{lvl}</b> / 100 — {rank_name}\n\n"
        f"📊 [{bar}]\n"
        f"├ Накоплено: {fmt(xp)} XP\n"
        f"├ Текущий порог: {fmt(c_xp)}\n"
        f"├ Следующий: {fmt(n_xp)}\n"
        f"└ До ур. {lvl + 1}: <b>{fmt(to_next)} XP</b>"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


@only_groups
async def cmd_rank(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    u_obj = update.effective_user
    cid   = update.effective_chat.id
    await db_ensure_user(u_obj.id, cid, u_obj.username or "", u_obj.first_name)

    u     = await db_get_user(u_obj.id, cid)
    pos   = await db_get_rank_pos(u_obj.id, cid)
    total = await db_count_users(cid)
    lvl   = get_level(u["xp"])
    rank_name = get_rank(lvl)
    pct_top   = round((1 - (pos - 1) / max(1, total)) * 100)

    text = (
        f"🏆 <b>Рейтинг: {mention(u_obj.id, u_obj.first_name)}</b>\n\n"
        f"🥇 Позиция: <b>#{pos}</b> из {total}\n"
        f"📈 Топ {100 - pct_top}% участников\n"
        f"🏅 Уровень: <b>{lvl}</b> — {rank_name}\n"
        f"⭐ XP: <b>{fmt(u['xp'])}</b>"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


@only_groups
async def cmd_top(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cid   = update.effective_chat.id
    users = await db_top_users(cid, 10)
    if not users:
        await update.message.reply_text("😴 Пока нет активных участников")
        return

    lines = ["🏆 <b>Топ-10 активных участников</b>\n"]
    for i, u in enumerate(users):
        married   = "💍" if await db_get_marriage(u["user_id"], cid) else "  "
        lvl       = get_level(u["xp"])
        rank_name = get_rank(lvl)
        medal     = MEDALS[i] if i < len(MEDALS) else f"{i + 1}."
        lines.append(
            f"{medal} {married} {mention(u['user_id'], u['first_name'])}\n"
            f"     └ Ур.<b>{lvl}</b> · {fmt(u['xp'])} XP · {fmt(u['msgs'])} сообщ."
        )

    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


@only_groups
async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cid   = update.effective_chat.id
    chat  = update.effective_chat
    total_users    = await db_count_users(cid)
    total_marriages = await db_count_marriages(cid)
    total_msgs     = await db_total_msgs(cid)
    markov_words   = await db_markov_count(cid)

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM users WHERE chat_id=? ORDER BY xp DESC LIMIT 1", (cid,)
        ) as cur:
            top = await cur.fetchone()

    top_text = ""
    if top:
        t = dict(top)
        top_text = (
            f"\n\n👑 <b>Самый активный:</b>\n"
            f"{mention(t['user_id'], t['first_name'])} — "
            f"{fmt(t['xp'])} XP (ур. {get_level(t['xp'])})"
        )

    text = (
        f"📊 <b>Статистика чата</b>\n"
        f"💬 {chat.title or 'Этот чат'}\n\n"
        f"👥 Участников: <b>{total_users}</b>\n"
        f"💬 Сообщений: <b>{fmt(total_msgs)}</b>\n"
        f"💒 Браков: <b>{total_marriages}</b>\n"
        f"🧠 Слов в Маркове: <b>{markov_words}</b>"
        f"{top_text}"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


@only_groups
async def cmd_daily(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    u_obj = update.effective_user
    cid   = update.effective_chat.id
    await db_ensure_user(u_obj.id, cid, u_obj.username or "", u_obj.first_name)
    u     = await db_get_user(u_obj.id, cid)
    now   = datetime.now()
    cd_secs = 20 * 3600

    if u["last_daily"]:
        elapsed = (now - datetime.fromisoformat(u["last_daily"])).total_seconds()
        if elapsed < cd_secs:
            remaining = int(cd_secs - elapsed)
            await update.message.reply_text(
                f"⏰ Следующий бонус через <b>{fmt_cooldown(remaining)}</b>",
                parse_mode=ParseMode.HTML,
            )
            return

    streak = u.get("streak") or 0
    last_streak = u.get("last_streak")
    if last_streak:
        diff   = (now.date() - datetime.fromisoformat(last_streak).date()).days
        streak = streak + 1 if diff == 1 else 1
    else:
        streak = 1

    streak_bonus   = min(streak - 1, 6) * DAILY_STREAK_BONUS
    m = await db_get_marriage(u_obj.id, cid)
    base_xp        = DAILY_BASE + streak_bonus
    marriage_bonus = int(base_xp * MARRIAGE_XP_BONUS / 100) if m else 0
    total          = base_xp + marriage_bonus

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE users SET last_daily=?,streak=?,last_streak=? WHERE user_id=? AND chat_id=?",
            (_now(), streak, _now(), u_obj.id, cid),
        )
        await db.commit()

    _, new_xp, leveled_up = await db_add_xp(u_obj.id, cid, total)

    parts = [f"🎁 <b>Ежедневный бонус получен!</b>\n\n├ База: +{DAILY_BASE} XP"]
    if streak_bonus:
        parts.append(f"\n├ 🔥 Стрик {streak} дн.: +{streak_bonus} XP")
    if marriage_bonus:
        parts.append(f"\n├ 💍 Бонус брака: +{marriage_bonus} XP")
    parts.append(f"\n└ Итого: <b>+{total} XP</b>")
    parts.append(f"\n\n💰 Всего XP: <b>{fmt(new_xp)}</b>")
    if leveled_up:
        lvl = get_level(new_xp)
        parts.append(f"\n🎉 <b>Новый уровень: {lvl}!</b> {get_rank(lvl)}")
        await _react(update, "🎉")

    await update.message.reply_text("".join(parts), parse_mode=ParseMode.HTML)


@only_groups
async def cmd_bonus(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    u_obj = update.effective_user
    cid   = update.effective_chat.id
    await db_ensure_user(u_obj.id, cid, u_obj.username or "", u_obj.first_name)
    u = await db_get_user(u_obj.id, cid)

    daily_txt = "✅ Доступен"
    if u["last_daily"]:
        elapsed = (datetime.now() - datetime.fromisoformat(u["last_daily"])).total_seconds()
        rem = int(20 * 3600 - elapsed)
        if rem > 0:
            daily_txt = f"⏰ {fmt_cooldown(rem)}"

    can_gift, gift_rem = await db_check_cooldown(u_obj.id, cid, "gift", GIFT_COOLDOWN_H * 3600)
    can_love, love_rem = await db_check_cooldown(u_obj.id, cid, "love", LOVE_COOLDOWN_M * 60)
    gift_txt  = "✅ Доступен" if can_gift else f"⏰ {fmt_cooldown(gift_rem)}"
    love_txt  = "✅ Доступна" if can_love else f"⏰ {fmt_cooldown(love_rem)}"

    m = await db_get_marriage(u_obj.id, cid)
    marry_txt = f"✅ +{MARRIAGE_XP_BONUS}% XP" if m else "❌ Нет (женись!)"
    streak    = u.get("streak") or 0
    s_bonus   = min(streak - 1, 6) * DAILY_STREAK_BONUS if streak >= 1 else 0

    text = (
        f"🎁 <b>Бонусы: {mention(u_obj.id, u_obj.first_name)}</b>\n\n"
        f"📅 Ежедневный ({DAILY_BASE} XP): {daily_txt}\n"
        f"🔥 Стрик: {streak} дн. · +{s_bonus} XP\n"
        f"💑 Брак: {marry_txt}\n"
        f"🎀 Подарок (/gift): {gift_txt}\n"
        f"💕 Любовь (/love): {love_txt}\n\n"
        f"💬 Сообщения: {XP_MSG_MIN}–{XP_MSG_MAX} XP (раз в {XP_COOLDOWN}с)\n"
        f"⚔️ Дуэль /duel: VRF-кости\n"
        f"🎲 Кости /cubes: многораундовая игра"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


# ══════════════════════════════════════════════════════
#             MARRIAGE COMMANDS
# ══════════════════════════════════════════════════════

async def _resolve_target(update: Update, context: ContextTypes.DEFAULT_TYPE, cid: int):
    if update.message.reply_to_message:
        t = update.message.reply_to_message.from_user
        if not t.is_bot:
            return t, None

    if context.args:
        username = context.args[0].lstrip("@")
        row = await db_find_user_by_username(username, cid)
        if row:
            class _FakeUser:
                id = row["user_id"]
                first_name = row["first_name"]
                username = row["username"]
                is_bot = False
            return _FakeUser(), None
        return None, f"❌ Пользователь @{username} не найден в чате."

    return None, "❌ Укажи пользователя:\n• Ответь на его сообщение\n• Или: /marry @username"


@only_groups
async def cmd_marry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    proposer = update.effective_user
    cid      = update.effective_chat.id

    target, err = await _resolve_target(update, context, cid)
    if err:
        await update.message.reply_text(err)
        return
    if not target:
        await update.message.reply_text("❌ Укажи пользователя через ответ или @username")
        return

    if target.id == proposer.id:
        await update.message.reply_text("💘 Себялюбие — это хорошо, но жениться на себе нельзя!")
        return
    if await db_get_marriage(proposer.id, cid):
        await update.message.reply_text("💍 Ты уже в браке! Сначала /divorce")
        return
    if await db_get_marriage(target.id, cid):
        await update.message.reply_text(
            f"💔 {mention(target.id, target.first_name)} уже в браке!",
            parse_mode=ParseMode.HTML,
        )
        return

    await db_ensure_user(proposer.id, cid, proposer.username or "", proposer.first_name)
    await db_ensure_user(target.id, cid, getattr(target, "username", "") or "", target.first_name)

    # Mutual proposal → instant marriage
    prop = await db_get_proposal_to(proposer.id, cid)
    if prop and prop["proposer_id"] == target.id:
        await db_create_marriage(proposer.id, target.id, cid)
        await update.message.reply_text(
            f"{E_RING} <b>Взаимная любовь — Свадьба!</b>\n\n"
            f"💑 {mention(proposer.id, proposer.first_name)} ❤️ "
            f"{mention(target.id, target.first_name)}\n\n"
            f"🎊 Поздравляем молодожёнов!\n"
            f"💍 Активирован бонус +{MARRIAGE_XP_BONUS}% XP",
            parse_mode=ParseMode.HTML,
        )
        await _react(update, "🎊")
        return

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR REPLACE INTO proposals(proposer_id,target_id,chat_id,created_at) VALUES(?,?,?,?)",
            (proposer.id, target.id, cid, _now()),
        )
        await db.commit()

    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("💍 Да, согласен(а)!", callback_data=f"ma:{proposer.id}:{target.id}"),
        InlineKeyboardButton("💔 Нет",              callback_data=f"mr:{proposer.id}:{target.id}"),
    ]])

    phrase = random.choice([
        "делает предложение", "встаёт на одно колено перед",
        "признаётся в любви к", "хочет связать жизнь с", "дарит кольцо",
    ])

    await update.message.reply_text(
        f"{E_RING} {mention(proposer.id, proposer.first_name)} {phrase} "
        f"{mention(target.id, target.first_name)}!\n\nПримешь предложение?",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )


@only_groups
async def cmd_accept(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    u   = update.effective_user
    cid = update.effective_chat.id
    prop = await db_get_proposal_to(u.id, cid)

    if not prop:
        await update.message.reply_text("❌ У тебя нет входящих предложений")
        return
    if await db_get_marriage(u.id, cid) or await db_get_marriage(prop["proposer_id"], cid):
        await update.message.reply_text("❌ Один из вас уже в браке!")
        return

    pu    = await db_get_user(prop["proposer_id"], cid)
    pname = pu["first_name"] if pu else "Партнёр"
    await db_create_marriage(prop["proposer_id"], u.id, cid)
    await update.message.reply_text(
        f"💒 <b>Поздравляем с бракосочетанием!</b>\n\n"
        f"💑 {mention(prop['proposer_id'], pname)} ❤️ {mention(u.id, u.first_name)}\n\n"
        f"🎊 Желаем счастья и много XP!\n"
        f"💍 Бонус +{MARRIAGE_XP_BONUS}% XP активирован!",
        parse_mode=ParseMode.HTML,
    )
    await _react(update, "🎊")


@only_groups
async def cmd_reject(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    u   = update.effective_user
    cid = update.effective_chat.id
    prop = await db_get_proposal_to(u.id, cid)

    if not prop:
        await update.message.reply_text("❌ У тебя нет входящих предложений")
        return

    pu    = await db_get_user(prop["proposer_id"], cid)
    pname = pu["first_name"] if pu else "Пользователь"

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM proposals WHERE target_id=? AND chat_id=?", (u.id, cid))
        await db.commit()

    await update.message.reply_text(
        f"💔 {mention(u.id, u.first_name)} отклонил(а) предложение от "
        f"{mention(prop['proposer_id'], pname)}",
        parse_mode=ParseMode.HTML,
    )


@only_groups
async def cmd_divorce(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    u   = update.effective_user
    cid = update.effective_chat.id
    m   = await db_get_marriage(u.id, cid)

    if not m:
        await update.message.reply_text("💔 Ты не в браке")
        return

    pid   = partner_id(m, u.id)
    pu    = await db_get_user(pid, cid)
    pname = pu["first_name"] if pu else "Партнёр"
    d     = days_ago(m["married_at"])

    await db_delete_marriage(m["id"])
    await update.message.reply_text(
        f"💔 <b>Развод оформлен</b>\n\n"
        f"После <b>{d} дней</b> вместе...\n"
        f"{mention(u.id, u.first_name)} и {mention(pid, pname)} расстались.\n\n"
        f"😢 Бонус +{MARRIAGE_XP_BONUS}% к XP отключён",
        parse_mode=ParseMode.HTML,
    )


@only_groups
async def cmd_marriage(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    u   = update.effective_user
    cid = update.effective_chat.id
    await db_ensure_user(u.id, cid, u.username or "", u.first_name)
    m = await db_get_marriage(u.id, cid)

    if not m:
        prop = await db_get_proposal_to(u.id, cid)
        if prop:
            pu    = await db_get_user(prop["proposer_id"], cid)
            pname = pu["first_name"] if pu else "Кто-то"
            await update.message.reply_text(
                f"{E_RING} У тебя есть предложение от {mention(prop['proposer_id'], pname)}!\n\n"
                f"💍 /accept — принять\n💔 /reject — отклонить",
                parse_mode=ParseMode.HTML,
            )
        else:
            await update.message.reply_text(
                f"💔 Ты не в браке.\n\nИспользуй /marry @username!\n"
                f"💍 Брак даёт +{MARRIAGE_XP_BONUS}% XP"
            )
        return

    pid   = partner_id(m, u.id)
    pu    = await db_get_user(pid, cid)
    pname = pu["first_name"] if pu else "Партнёр"
    since = datetime.fromisoformat(m["married_at"])
    delta = datetime.now() - since
    d, h  = delta.days, delta.seconds // 3600

    text = (
        f"💑 <b>Ваш брак</b>\n\n"
        f"  {mention(u.id, u.first_name)}\n  ❤️\n  {mention(pid, pname)}\n\n"
        f"⏰ Вместе: <b>{d} дн. {h} ч.</b>\n"
        f"📅 С: <b>{since.strftime('%d.%m.%Y')}</b>\n\n"
        f"🎁 Бонус: <b>+{MARRIAGE_XP_BONUS}% XP</b> за каждое сообщение"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


@only_groups
async def cmd_anniversary(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    u   = update.effective_user
    cid = update.effective_chat.id
    m   = await db_get_marriage(u.id, cid)
    if not m:
        await update.message.reply_text("💔 Ты не в браке")
        return

    pid   = partner_id(m, u.id)
    pu    = await db_get_user(pid, cid)
    pname = pu["first_name"] if pu else "Партнёр"
    since = datetime.fromisoformat(m["married_at"])
    now   = datetime.now()
    total = (now - since).days
    years, months_r, days_r = total // 365, (total % 365) // 30, total % 30

    try:
        nxt = since.replace(year=now.year)
    except ValueError:
        nxt = since.replace(year=now.year, day=28)
    if nxt.date() <= now.date():
        try:
            nxt = nxt.replace(year=now.year + 1)
        except ValueError:
            nxt = nxt.replace(year=now.year + 1, day=28)
    days_left = (nxt.date() - now.date()).days

    text = (
        f"📅 <b>Годовщина брака</b>\n\n"
        f"💑 {mention(u.id, u.first_name)} & {mention(pid, pname)}\n\n"
        f"⏰ Вместе: <b>{years} лет, {months_r} мес., {days_r} дн.</b>\n"
        f"📆 Дата свадьбы: {since.strftime('%d.%m.%Y')}\n\n"
        f"🎂 До годовщины: <b>{days_left} дней</b>"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


@only_groups
async def cmd_marriages(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cid   = update.effective_chat.id
    all_m = await db_all_marriages(cid)
    if not all_m:
        await update.message.reply_text(
            "💔 В этом чате пока нет пар.\nИспользуй /marry чтобы найти свою половинку!"
        )
        return

    lines = [f"💑 <b>Пары чата ({len(all_m)})</b>\n"]
    shown = 0
    for m in all_m:
        u1 = await db_get_user(m["user1_id"], cid)
        u2 = await db_get_user(m["user2_id"], cid)
        if not u1 or not u2:
            continue
        d     = days_ago(m["married_at"])
        shown += 1
        lines.append(
            f"{shown}. {mention(m['user1_id'], u1['first_name'])} ❤️ "
            f"{mention(m['user2_id'], u2['first_name'])}\n   └ {d} дн. вместе"
        )
        if shown >= 15:
            break

    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


# ══════════════════════════════════════════════════════
#             FUN / ACTIVITY COMMANDS
# ══════════════════════════════════════════════════════

@only_groups
async def cmd_gift(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    sender = update.effective_user
    cid    = update.effective_chat.id

    if not update.message.reply_to_message or update.message.reply_to_message.from_user.is_bot:
        await update.message.reply_text("❌ Ответь на сообщение получателя!")
        return

    target = update.message.reply_to_message.from_user
    if target.id == sender.id:
        await update.message.reply_text("🎁 Нельзя дарить XP самому себе!")
        return

    await db_ensure_user(sender.id, cid, sender.username or "", sender.first_name)
    await db_ensure_user(target.id, cid, target.username or "", target.first_name)

    su = await db_get_user(sender.id, cid)
    if (su["xp"] or 0) < GIFT_COST:
        await update.message.reply_text(
            f"❌ Не хватает XP!\nНужно: {GIFT_COST} XP · Есть: {su['xp']} XP"
        )
        return

    can, rem = await db_check_cooldown(sender.id, cid, "gift", GIFT_COOLDOWN_H * 3600)
    if not can:
        await update.message.reply_text(f"⏰ Подарок можно отправить через {fmt_cooldown(rem)}")
        return

    if not await db_deduct_xp(sender.id, cid, GIFT_COST):
        await update.message.reply_text("❌ Недостаточно XP")
        return

    m     = await db_get_marriage(sender.id, cid)
    bonus = GIFT_PARTNER_BONUS if (m and partner_id(m, sender.id) == target.id) else 0
    total = GIFT_AMOUNT + bonus

    _, new_xp, leveled_up = await db_add_xp(target.id, cid, total)
    await db_set_cooldown(sender.id, cid, "gift")

    parts = [
        f"🎁 {mention(sender.id, sender.first_name)} дарит XP!\n",
        f"→ {mention(target.id, target.first_name)}\n",
        f"⭐ +{total} XP",
    ]
    if bonus:
        parts.append(f"\n💍 Бонус любви: +{bonus} XP")
    if leveled_up:
        parts.append(f"\n🎉 Новый уровень: {get_level(new_xp)}! {get_rank(get_level(new_xp))}")

    await update.message.reply_text("".join(parts), parse_mode=ParseMode.HTML)


# ── DUEL (with Accept/Decline buttons + VRF via Telegram Dice) ─────────────

@only_groups
async def cmd_duel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    challenger = update.effective_user
    cid        = update.effective_chat.id

    if not update.message.reply_to_message or update.message.reply_to_message.from_user.is_bot:
        await update.message.reply_text("⚔️ Ответь на сообщение соперника чтобы вызвать на дуэль!")
        return

    opponent = update.message.reply_to_message.from_user
    if opponent.id == challenger.id:
        await update.message.reply_text("⚔️ Нельзя вызвать самого себя на дуэль!")
        return

    await db_ensure_user(challenger.id, cid, challenger.username or "", challenger.first_name)
    await db_ensure_user(opponent.id, cid, opponent.username or "", opponent.first_name)

    cu = await db_get_user(challenger.id, cid)
    ou = await db_get_user(opponent.id, cid)
    stake = max(10, min((cu["xp"] or 0) // 20, (ou["xp"] or 0) // 20, 500))

    # Store challenge
    key = f"{cid}:{challenger.id}:{opponent.id}"
    duel_challenges[key] = {
        "cid":        cid,
        "c_id":       challenger.id,
        "c_name":     challenger.first_name,
        "o_id":       opponent.id,
        "o_name":     opponent.first_name,
        "stake":      stake,
    }

    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("⚔️ Принять",   callback_data=f"da:{challenger.id}:{opponent.id}"),
        InlineKeyboardButton("🏳️ Отклонить", callback_data=f"dd:{challenger.id}:{opponent.id}"),
    ]])

    await update.message.reply_text(
        f"⚔️ <b>ВЫЗОВ НА ДУЭЛЬ!</b>\n\n"
        f"{E_ALERT} {mention(challenger.id, challenger.first_name)} вызывает\n"
        f"{mention(opponent.id, opponent.first_name)}!\n\n"
        f"💰 Ставка: <b>{stake} XP</b>\n"
        f"🎲 Бросок определяется VRF (кости Telegram)\n\n"
        f"{mention(opponent.id, opponent.first_name)}, принимаешь вызов?",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )


async def _run_duel(context: ContextTypes.DEFAULT_TYPE, data: dict) -> None:
    """Execute duel after acceptance: roll VRF dice for both players."""
    cid    = data["cid"]
    c_id   = data["c_id"]
    c_name = data["c_name"]
    o_id   = data["o_id"]
    o_name = data["o_name"]
    stake  = data["stake"]

    await context.bot.send_message(
        cid,
        f"⚔️ Дуэль началась!\n🎲 {mention(c_id, c_name)} бросает кость...",
        parse_mode=ParseMode.HTML,
    )
    await asyncio.sleep(1)

    # VRF roll for challenger
    msg_c = await context.bot.send_dice(chat_id=cid, emoji="🎲")
    c_roll = msg_c.dice.value
    await asyncio.sleep(3)

    await context.bot.send_message(
        cid,
        f"🎲 {mention(o_id, o_name)} бросает кость...",
        parse_mode=ParseMode.HTML,
    )

    # VRF roll for opponent
    msg_o = await context.bot.send_dice(chat_id=cid, emoji="🎲")
    o_roll = msg_o.dice.value
    await asyncio.sleep(3)

    # Level bonus (1 pt per level)
    cu = await db_get_user(c_id, cid)
    ou = await db_get_user(o_id, cid)
    c_total = c_roll + (get_level(cu["xp"]) if cu else 1)
    o_total = o_roll + (get_level(ou["xp"]) if ou else 1)

    if c_total > o_total:
        winner_id, winner_name = c_id, c_name
        loser_id,  loser_name  = o_id, o_name
    elif o_total > c_total:
        winner_id, winner_name = o_id, o_name
        loser_id,  loser_name  = c_id, c_name
    else:
        await context.bot.send_message(
            cid,
            f"🤝 <b>НИЧЬЯ!</b>\n\n"
            f"{mention(c_id, c_name)}: {c_roll} (+lvl) = {c_total}\n"
            f"{mention(o_id, o_name)}: {o_roll} (+lvl) = {o_total}\n\n"
            f"Ставка {stake} XP возвращается обоим!",
            parse_mode=ParseMode.HTML,
        )
        return

    await db_deduct_xp(loser_id,  cid, stake)
    _, new_xp, leveled_up = await db_add_xp(winner_id, cid, stake)

    lvl_text = f"\n🎉 Новый уровень: {get_level(new_xp)}!" if leveled_up else ""

    await context.bot.send_message(
        cid,
        f"{E_WIN1} <b>ПОБЕДИТЕЛЬ!</b>\n\n"
        f"{mention(c_id, c_name)}: {c_roll} (+уровень) = <b>{c_total}</b>\n"
        f"{mention(o_id, o_name)}: {o_roll} (+уровень) = <b>{o_total}</b>\n\n"
        f"{E_WIN2} {mention(winner_id, winner_name)} побеждает!\n"
        f"💰 Получает: <b>+{stake} XP</b>{lvl_text}",
        parse_mode=ParseMode.HTML,
    )


# ── CUBES GAME (multi-round dice, VRF) ──────────────────────────────────────

@only_groups
async def cmd_cubes(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    host = update.effective_user
    cid  = update.effective_chat.id

    # Parse args: /cubes [rounds] [bet]
    rounds = CUBES_DEFAULT_ROUNDS
    bet    = CUBES_DEFAULT_BET
    args   = context.args or []

    try:
        if len(args) >= 1:
            rounds = int(args[0])
        if len(args) >= 2:
            bet = int(args[1])
    except ValueError:
        await update.message.reply_text("❌ Использование: /cubes [раунды 1-10] [ставка 10-1000]")
        return

    rounds = max(1, min(rounds, CUBES_MAX_ROUNDS))
    bet    = max(CUBES_MIN_BET, min(bet, CUBES_MAX_BET))

    await db_ensure_user(host.id, cid, host.username or "", host.first_name)
    hu = await db_get_user(host.id, cid)
    if hu["xp"] < bet:
        await update.message.reply_text(
            f"❌ Недостаточно XP для ставки!\n"
            f"Нужно: {bet} XP · Есть: {hu['xp']} XP"
        )
        return

    game_id = str(uuid.uuid4())[:8]
    dice_games[game_id] = {
        "host_id":    host.id,
        "host_name":  host.first_name,
        "opp_id":     None,
        "opp_name":   None,
        "cid":        cid,
        "rounds":     rounds,
        "bet":        bet,
        "state":      "waiting",
    }

    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton(f"🎲 Играть на {bet} XP ⭐", callback_data=f"cj:{game_id}"),
    ]])

    msg = await update.message.reply_text(
        f"🎲 <b>Игра в кости!</b>\n\n"
        f"{E_STARS} Организатор: {mention(host.id, host.first_name)}\n"
        f"📊 Раундов: <b>{rounds}</b>\n"
        f"💰 Ставка: <b>{bet} XP</b> с каждого\n"
        f"🏆 Победитель забирает: <b>{bet * 2} XP</b>\n\n"
        f"⏳ Ждём соперника...",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )

    # Auto-cancel after timeout
    bot = context.bot
    mid = msg.message_id

    async def auto_cancel():
        await asyncio.sleep(CUBES_JOIN_TIMEOUT)
        if game_id in dice_games and dice_games[game_id]["state"] == "waiting":
            del dice_games[game_id]
            try:
                await bot.edit_message_reply_markup(cid, mid, reply_markup=None)
                await bot.send_message(cid, "⏰ Игра в кости истекла — никто не присоединился.")
            except TelegramError:
                pass

    context.application.create_task(auto_cancel())


async def _run_cubes_game(context: ContextTypes.DEFAULT_TYPE, game: dict) -> None:
    """Execute the full dice game round by round after opponent joins."""
    cid    = game["cid"]
    host_id, host_name = game["host_id"], game["host_name"]
    opp_id, opp_name   = game["opp_id"],  game["opp_name"]
    rounds = game["rounds"]
    bet    = game["bet"]

    host_score = 0
    opp_score  = 0

    await context.bot.send_message(
        cid,
        f"🎲 <b>ИГРА В КОСТИ НАЧАЛАСЬ!</b>\n\n"
        f"{mention(host_id, host_name)} ⚔️ {mention(opp_id, opp_name)}\n"
        f"Раундов: {rounds} | Ставка: {bet} XP",
        parse_mode=ParseMode.HTML,
    )
    await asyncio.sleep(2)

    for r in range(1, rounds + 1):
        await context.bot.send_message(
            cid,
            f"🎲 <b>Раунд {r}/{rounds}</b>\n{mention(host_id, host_name)} бросает...",
            parse_mode=ParseMode.HTML,
        )
        msg_h = await context.bot.send_dice(chat_id=cid, emoji="🎲")
        h_val = msg_h.dice.value
        await asyncio.sleep(3)

        await context.bot.send_message(
            cid,
            f"{mention(opp_id, opp_name)} бросает...",
            parse_mode=ParseMode.HTML,
        )
        msg_o = await context.bot.send_dice(chat_id=cid, emoji="🎲")
        o_val = msg_o.dice.value
        await asyncio.sleep(3)

        host_score += h_val
        opp_score  += o_val

        if h_val > o_val:
            r_result = f"🏅 {mention(host_id, host_name)} берёт раунд!"
        elif o_val > h_val:
            r_result = f"🏅 {mention(opp_id, opp_name)} берёт раунд!"
        else:
            r_result = "🤝 Ничья в раунде!"

        await context.bot.send_message(
            cid,
            f"📊 <b>Раунд {r} итог:</b>\n"
            f"{mention(host_id, host_name)}: <b>{h_val}</b> | "
            f"{mention(opp_id, opp_name)}: <b>{o_val}</b>\n"
            f"{r_result}\n\n"
            f"Счёт: <b>{host_score} — {opp_score}</b>",
            parse_mode=ParseMode.HTML,
        )
        await asyncio.sleep(2)

    # Final result
    if host_score > opp_score:
        winner_id, winner_name = host_id, host_name
        loser_id,  loser_name  = opp_id,  opp_name
    elif opp_score > host_score:
        winner_id, winner_name = opp_id,  opp_name
        loser_id,  loser_name  = host_id, host_name
    else:
        # Tie — refund both
        await db_add_xp(host_id, cid, bet)
        await db_add_xp(opp_id,  cid, bet)
        await context.bot.send_message(
            cid,
            f"🤝 <b>НИЧЬЯ!</b>\n\n"
            f"Итог: {host_score} — {opp_score}\n"
            f"Каждый получает свою ставку {bet} XP обратно.",
            parse_mode=ParseMode.HTML,
        )
        return

    _, new_xp, leveled_up = await db_add_xp(winner_id, cid, bet * 2)
    lvl_text = f"\n🎉 Новый уровень: {get_level(new_xp)}! {get_rank(get_level(new_xp))}" if leveled_up else ""

    await context.bot.send_message(
        cid,
        f"{E_WIN1} <b>ПОБЕДИТЕЛЬ!</b>\n\n"
        f"🏆 {mention(winner_id, winner_name)}\n"
        f"📊 Финальный счёт: {host_score} — {opp_score}\n"
        f"💰 Выигрыш: <b>{bet * 2} XP</b>{lvl_text}\n\n"
        f"{E_WIN2} Поздравляем!",
        parse_mode=ParseMode.HTML,
    )


# ── LOVE ────────────────────────────────────────────────────────────────────

@only_groups
async def cmd_love(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    sender = update.effective_user
    cid    = update.effective_chat.id

    if not update.message.reply_to_message or update.message.reply_to_message.from_user.is_bot:
        await update.message.reply_text("❌ Ответь на сообщение того, кому хочешь отправить ❤️")
        return

    target = update.message.reply_to_message.from_user
    if target.id == sender.id:
        await update.message.reply_text("💘 Начни любить окружающих, а не только себя!")
        return

    can, rem = await db_check_cooldown(sender.id, cid, "love", LOVE_COOLDOWN_M * 60)
    if not can:
        await update.message.reply_text(f"⏰ Любовь можно слать через {fmt_cooldown(rem)}")
        return

    await db_ensure_user(sender.id, cid, sender.username or "", sender.first_name)
    await db_ensure_user(target.id, cid, target.username or "", target.first_name)

    m          = await db_get_marriage(sender.id, cid)
    is_partner = m and partner_id(m, sender.id) == target.id
    xp         = LOVE_PARTNER_XP if is_partner else LOVE_XP

    _, new_xp, leveled_up = await db_add_xp(target.id, cid, xp)
    await db_set_cooldown(sender.id, cid, "love")

    actions_normal  = ["отправляет улыбку 😊", "машет рукой 👋", "дарит цветочек 🌸", "шлёт привет ✨"]
    actions_partner = ["целует свою половинку 💋", "обнимает любимого(ую) 🤗", "дарит красную розу 🌹", "нежно берёт за руку 🤝"]
    action      = random.choice(actions_partner if is_partner else actions_normal)
    bonus_mark  = " 💍 (бонус партнёра)" if is_partner else ""

    parts = [
        f"{E_LOVE} {mention(sender.id, sender.first_name)} {action}\n",
        f"→ {mention(target.id, target.first_name)}\n",
        f"⭐ +{xp} XP{bonus_mark}",
    ]
    if leveled_up:
        parts.append(f"\n🎉 Новый уровень: {get_level(new_xp)}!")

    await update.message.reply_text("".join(parts), parse_mode=ParseMode.HTML)
    await _react(update, "❤️")


# ══════════════════════════════════════════════════════
#           MARKOV CHAIN COMMANDS
# ══════════════════════════════════════════════════════

@only_groups
async def cmd_markov(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cid  = update.effective_chat.id
    text = await generate_markov(cid)

    if not text:
        words = await db_markov_count(cid)
        await update.message.reply_text(
            f"🧠 <b>Марков</b>\n\n"
            f"Недостаточно данных для генерации текста.\n"
            f"Слов в базе: {words} / ~50 нужно минимум\n\n"
            f"Продолжайте писать сообщения в чате!",
            parse_mode=ParseMode.HTML,
        )
        return

    await update.message.reply_text(
        f"🧠 <b>Марковская цепочка говорит:</b>\n\n<i>{text}</i>",
        parse_mode=ParseMode.HTML,
    )


@only_groups
async def cmd_markovstats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cid   = update.effective_chat.id
    words = await db_markov_count(cid)
    await update.message.reply_text(
        f"🧠 <b>Марков — статистика чата</b>\n\n"
        f"📚 Уникальных слов в базе: <b>{words}</b>\n"
        f"💬 Данные собираются из сообщений\n"
        f"🔮 /markov — сгенерировать текст",
        parse_mode=ParseMode.HTML,
    )


# ══════════════════════════════════════════════════════
#              ADMIN COMMANDS
# ══════════════════════════════════════════════════════

@only_groups
async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await is_group_or_bot_admin(update):
        await update.message.reply_text("❌ Нет доступа — только для администраторов")
        return

    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📋 Все команды",     callback_data="ap:cmds"),
         InlineKeyboardButton("📊 Статистика",      callback_data="ap:stats")],
        [InlineKeyboardButton("🏆 Топ XP",          callback_data="ap:top"),
         InlineKeyboardButton("💑 Все браки",       callback_data="ap:marriages")],
        [InlineKeyboardButton("👮 Список бот-админов", callback_data="ap:admins"),
         InlineKeyboardButton("➕ Добавить",        callback_data="ap:addinfo")],
        [InlineKeyboardButton("🧠 Марков",          callback_data="ap:markov"),
         InlineKeyboardButton("🗑️ Сброс Маркова",  callback_data="ap:markov_reset")],
        [InlineKeyboardButton("❌ Закрыть",         callback_data="ap:close")],
    ])

    await update.message.reply_text(
        f"🛡️ <b>Панель администратора</b>\n\n"
        f"{E_ALERT} Используй кнопки ниже для управления чатом.",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )


@only_groups
async def cmd_addadmin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await is_group_or_bot_admin(update):
        await update.message.reply_text("❌ Нет доступа")
        return

    if not update.message.reply_to_message:
        await update.message.reply_text("❌ Ответь на сообщение пользователя которого хочешь сделать бот-администратором")
        return

    target = update.message.reply_to_message.from_user
    if target.is_bot:
        await update.message.reply_text("❌ Нельзя добавить бота")
        return

    await db_add_admin(
        target.id,
        target.username or "",
        target.first_name or "",
        update.effective_user.id,
    )
    await update.message.reply_text(
        f"✅ {mention(target.id, target.first_name)} добавлен как бот-администратор!\n"
        f"Теперь он может использовать /admin, /givexp, /resetxp",
        parse_mode=ParseMode.HTML,
    )


@only_groups
async def cmd_removeadmin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await is_group_or_bot_admin(update):
        await update.message.reply_text("❌ Нет доступа")
        return

    if not update.message.reply_to_message:
        await update.message.reply_text("❌ Ответь на сообщение пользователя")
        return

    target = update.message.reply_to_message.from_user
    removed = await db_remove_admin(target.id)
    if removed:
        await update.message.reply_text(
            f"✅ {mention(target.id, target.first_name)} удалён из бот-администраторов",
            parse_mode=ParseMode.HTML,
        )
    else:
        await update.message.reply_text(
            f"❌ {mention(target.id, target.first_name)} не является бот-администратором",
            parse_mode=ParseMode.HTML,
        )


@only_groups
async def cmd_listadmins(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await is_group_or_bot_admin(update):
        await update.message.reply_text("❌ Нет доступа")
        return

    admins = await db_list_admins()
    lines  = ["👮 <b>Бот-администраторы</b>\n"]

    for a in admins:
        uname = f" @{a['username']}" if a["username"] else ""
        added = a["added_at"][:10] if a["added_at"] else "?"
        lines.append(f"• {mention(a['user_id'], a['first_name'])}{uname} (с {added})")

    env_ids = [str(i) for i in ADMIN_IDS]
    if env_ids:
        lines.append(f"\n🔧 Env ADMIN_IDS: {', '.join(env_ids)}")

    if not admins and not ADMIN_IDS:
        lines.append("Нет бот-администраторов\n\nИспользуй /addadmin (реплай)")

    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


@only_groups
async def cmd_givexp(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await is_group_or_bot_admin(update):
        await update.message.reply_text("❌ Только для администраторов")
        return

    cid = update.effective_chat.id
    if not update.message.reply_to_message or not context.args:
        await update.message.reply_text("Использование: /givexp <кол-во> (ответь на сообщение)")
        return

    try:
        amount = int(context.args[0])
    except (ValueError, IndexError):
        await update.message.reply_text("❌ Укажи число: /givexp 500")
        return

    target = update.message.reply_to_message.from_user
    await db_ensure_user(target.id, cid, target.username or "", target.first_name)
    _, new_xp, leveled_up = await db_add_xp(target.id, cid, amount)

    text = (
        f"✅ Выдано <b>{amount} XP</b> → {mention(target.id, target.first_name)}\n"
        f"Итого: {fmt(new_xp)} XP | Ур. {get_level(new_xp)}"
    )
    if leveled_up:
        text += f" 🎉 (новый уровень!)"
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


@only_groups
async def cmd_resetxp(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await is_group_or_bot_admin(update):
        await update.message.reply_text("❌ Только для администраторов")
        return

    if not update.message.reply_to_message:
        await update.message.reply_text("Ответь на сообщение пользователя")
        return

    target = update.message.reply_to_message.from_user
    cid    = update.effective_chat.id

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE users SET xp=0,level=1,msgs=0,streak=0 WHERE user_id=? AND chat_id=?",
            (target.id, cid),
        )
        await db.commit()

    await update.message.reply_text(
        f"🔄 XP сброшен для {mention(target.id, target.first_name)}",
        parse_mode=ParseMode.HTML,
    )


@only_groups
async def cmd_delmarriage(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin: delete the marriage of the replied user."""
    if not await is_group_or_bot_admin(update):
        await update.message.reply_text("❌ Только для администраторов")
        return

    if not update.message.reply_to_message:
        await update.message.reply_text("❌ Ответь на сообщение одного из партнёров")
        return

    target = update.message.reply_to_message.from_user
    cid    = update.effective_chat.id
    m      = await db_get_marriage(target.id, cid)

    if not m:
        await update.message.reply_text(
            f"❌ {mention(target.id, target.first_name)} не в браке",
            parse_mode=ParseMode.HTML,
        )
        return

    pid   = partner_id(m, target.id)
    pu    = await db_get_user(pid, cid)
    pname = pu["first_name"] if pu else "Партнёр"
    await db_delete_marriage(m["id"])
    await update.message.reply_text(
        f"🗑️ Брак между {mention(target.id, target.first_name)} и "
        f"{mention(pid, pname)} удалён администратором.",
        parse_mode=ParseMode.HTML,
    )


# ══════════════════════════════════════════════════════
#              CALLBACK HANDLER
# ══════════════════════════════════════════════════════

async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query    = update.callback_query
    data     = query.data
    cid      = query.message.chat_id
    responder = query.from_user

    # ── Marriage ────────────────────────────────────
    if data.startswith("ma:") or data.startswith("mr:"):
        parts           = data.split(":")
        action          = parts[0]
        proposer_id_int = int(parts[1])
        target_id_int   = int(parts[2])

        if responder.id != target_id_int:
            await query.answer("❌ Это предложение адресовано не тебе!", show_alert=True)
            return

        prop = await db_get_proposal_to(target_id_int, cid)
        if not prop or prop["proposer_id"] != proposer_id_int:
            await query.answer("❌ Предложение уже недействительно", show_alert=True)
            await query.edit_message_reply_markup(reply_markup=None)
            return

        pu    = await db_get_user(proposer_id_int, cid)
        pname = pu["first_name"] if pu else "Партнёр"

        if action == "ma":
            if await db_get_marriage(proposer_id_int, cid) or await db_get_marriage(target_id_int, cid):
                await query.answer("❌ Один из вас уже в браке!", show_alert=True)
                return
            await db_create_marriage(proposer_id_int, target_id_int, cid)
            await query.answer("💍 Поздравляем с браком!")
            await query.edit_message_text(
                f"💒 <b>Свадьба!</b>\n\n"
                f"💑 {mention(proposer_id_int, pname)} ❤️ {mention(target_id_int, responder.first_name)}\n\n"
                f"🎊 Поздравляем молодожёнов!\n"
                f"💍 Бонус +{MARRIAGE_XP_BONUS}% XP активирован!",
                parse_mode=ParseMode.HTML,
            )
        else:
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute("DELETE FROM proposals WHERE target_id=? AND chat_id=?", (target_id_int, cid))
                await db.commit()
            await query.answer("💔 Предложение отклонено")
            await query.edit_message_text(
                f"💔 {mention(target_id_int, responder.first_name)} отклонил(а) "
                f"предложение от {mention(proposer_id_int, pname)}",
                parse_mode=ParseMode.HTML,
            )
        return

    # ── Duel accept ─────────────────────────────────
    if data.startswith("da:") or data.startswith("dd:"):
        parts  = data.split(":")
        action = parts[0]
        c_id   = int(parts[1])
        o_id   = int(parts[2])
        key    = f"{cid}:{c_id}:{o_id}"

        if responder.id != o_id:
            await query.answer("❌ Вызов адресован не тебе!", show_alert=True)
            return

        if key not in duel_challenges:
            await query.answer("❌ Вызов уже недействителен", show_alert=True)
            await query.edit_message_reply_markup(reply_markup=None)
            return

        challenge_data = duel_challenges.pop(key)

        if action == "dd":
            await query.answer("🏳️ Ты отказался от дуэли")
            await query.edit_message_text(
                f"🏳️ {mention(o_id, responder.first_name)} отказался от дуэли!\n"
                f"{mention(c_id, challenge_data['c_name'])} остаётся непобеждённым.",
                parse_mode=ParseMode.HTML,
            )
            return

        # Accept — run duel
        await query.answer("⚔️ Дуэль принята!")
        await query.edit_message_text(
            f"⚔️ <b>ДУЭЛЬ ПРИНЯТА!</b>\n\n"
            f"{mention(c_id, challenge_data['c_name'])} ⚔️ "
            f"{mention(o_id, responder.first_name)}\n"
            f"💰 Ставка: {challenge_data['stake']} XP\n"
            f"🎲 Бросаем кости VRF...",
            parse_mode=ParseMode.HTML,
        )
        context.application.create_task(_run_duel(context, challenge_data))
        return

    # ── Cubes join ──────────────────────────────────
    if data.startswith("cj:"):
        game_id = data[3:]
        game    = dice_games.get(game_id)

        if not game:
            await query.answer("❌ Игра уже закончилась или не существует", show_alert=True)
            return

        if game["state"] != "waiting":
            await query.answer("❌ Игра уже началась", show_alert=True)
            return

        if responder.id == game["host_id"]:
            await query.answer("❌ Нельзя играть против самого себя!", show_alert=True)
            return

        cid = game["cid"]
        bet = game["bet"]

        await db_ensure_user(responder.id, cid, responder.username or "", responder.first_name)
        ou = await db_get_user(responder.id, cid)
        if ou["xp"] < bet:
            await query.answer(
                f"❌ Недостаточно XP! Нужно {bet} XP, есть {ou['xp']} XP",
                show_alert=True,
            )
            return

        # Deduct bet from both
        if not await db_deduct_xp(game["host_id"], cid, bet):
            await query.answer("❌ У организатора недостаточно XP", show_alert=True)
            return
        if not await db_deduct_xp(responder.id, cid, bet):
            # Refund host
            await db_add_xp(game["host_id"], cid, bet)
            await query.answer("❌ Недостаточно XP", show_alert=True)
            return

        game["opp_id"]   = responder.id
        game["opp_name"] = responder.first_name
        game["state"]    = "playing"

        await query.answer("🎲 Вступил в игру!")
        await query.edit_message_text(
            f"🎲 <b>Игра началась!</b>\n\n"
            f"{mention(game['host_id'], game['host_name'])} ⚔️ "
            f"{mention(responder.id, responder.first_name)}\n"
            f"Раундов: {game['rounds']} | Ставка: {bet} XP",
            parse_mode=ParseMode.HTML,
        )
        context.application.create_task(_run_cubes_game(context, game))
        return

    # ── Admin Panel ─────────────────────────────────
    if data.startswith("ap:"):
        # Verify admin
        uid = responder.id
        is_adm = await is_bot_admin(uid)
        if not is_adm:
            try:
                member = await query.message.chat.get_member(uid)
                is_adm = member.status in ("administrator", "creator")
            except TelegramError:
                pass
        if not is_adm:
            await query.answer("❌ Нет доступа — только для администраторов", show_alert=True)
            return

        action = data[3:]

        back_kb = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Назад", callback_data="ap:back")]])

        if action == "back":
            await query.answer()
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("📋 Все команды",     callback_data="ap:cmds"),
                 InlineKeyboardButton("📊 Статистика",      callback_data="ap:stats")],
                [InlineKeyboardButton("🏆 Топ XP",          callback_data="ap:top"),
                 InlineKeyboardButton("💑 Все браки",       callback_data="ap:marriages")],
                [InlineKeyboardButton("👮 Список бот-админов", callback_data="ap:admins"),
                 InlineKeyboardButton("➕ Добавить",        callback_data="ap:addinfo")],
                [InlineKeyboardButton("🧠 Марков",          callback_data="ap:markov"),
                 InlineKeyboardButton("🗑️ Сброс Маркова",  callback_data="ap:markov_reset")],
                [InlineKeyboardButton("❌ Закрыть",         callback_data="ap:close")],
            ])
            await query.edit_message_text(
                f"🛡️ <b>Панель администратора</b>\n\n{E_ALERT} Используй кнопки ниже.",
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )

        elif action == "close":
            await query.answer("Закрыто")
            await query.message.delete()

        elif action == "cmds":
            await query.answer()
            text = (
                "📋 <b>Все команды бота</b>\n\n"
                "<b>Пользователи:</b>\n"
                "/profile /level /rank /top /lb /stats\n"
                "/daily /bonus /marry /accept /reject\n"
                "/divorce /marriage /marriages /anniversary\n"
                "/gift /duel /cubes /love /markov /markovstats\n\n"
                "<b>Администраторы:</b>\n"
                "/admin /addadmin /removeadmin /listadmins\n"
                "/givexp &lt;n&gt; /resetxp /delmarriage\n"
            )
            await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=back_kb)

        elif action == "stats":
            await query.answer()
            total_users     = await db_count_users(cid)
            total_marriages = await db_count_marriages(cid)
            total_msgs      = await db_total_msgs(cid)
            markov_words    = await db_markov_count(cid)
            text = (
                f"📊 <b>Статистика чата</b>\n\n"
                f"👥 Участников: <b>{total_users}</b>\n"
                f"💬 Сообщений: <b>{fmt(total_msgs)}</b>\n"
                f"💒 Браков: <b>{total_marriages}</b>\n"
                f"🧠 Слов в Маркове: <b>{markov_words}</b>"
            )
            await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=back_kb)

        elif action == "top":
            await query.answer()
            users = await db_top_users(cid, 10)
            lines = ["🏆 <b>Топ-10 XP</b>\n"]
            for i, u in enumerate(users):
                medal = MEDALS[i] if i < len(MEDALS) else f"{i+1}."
                lvl   = get_level(u["xp"])
                lines.append(f"{medal} {mention(u['user_id'], u['first_name'])} — {fmt(u['xp'])} XP (ур.{lvl})")
            await query.edit_message_text("\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=back_kb)

        elif action == "marriages":
            await query.answer()
            all_m = await db_all_marriages(cid)
            lines = [f"💑 <b>Все браки ({len(all_m)})</b>\n"]
            for i, m in enumerate(all_m[:10]):
                u1 = await db_get_user(m["user1_id"], cid)
                u2 = await db_get_user(m["user2_id"], cid)
                n1 = u1["first_name"] if u1 else "?"
                n2 = u2["first_name"] if u2 else "?"
                d  = days_ago(m["married_at"])
                lines.append(f"{i+1}. {n1} ❤️ {n2} ({d} дн.)")
            await query.edit_message_text("\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=back_kb)

        elif action == "admins":
            await query.answer()
            admins = await db_list_admins()
            lines  = ["👮 <b>Бот-администраторы</b>\n"]
            for a in admins:
                uname = f" @{a['username']}" if a["username"] else ""
                lines.append(f"• {a['first_name']}{uname}")
            if ADMIN_IDS:
                lines.append(f"\n🔧 Env: {', '.join(map(str, ADMIN_IDS))}")
            if not admins and not ADMIN_IDS:
                lines.append("Нет бот-администраторов")
            await query.edit_message_text("\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=back_kb)

        elif action == "addinfo":
            await query.answer()
            await query.edit_message_text(
                "➕ <b>Как добавить бот-администратора</b>\n\n"
                "Ответь на сообщение пользователя и напиши:\n"
                "<code>/addadmin</code>\n\n"
                "Или для удаления:\n"
                "<code>/removeadmin</code>",
                parse_mode=ParseMode.HTML,
                reply_markup=back_kb,
            )

        elif action == "markov":
            await query.answer()
            words = await db_markov_count(cid)
            text  = await generate_markov(cid)
            gen   = f"\n\n<i>{text}</i>" if text else "\n\nНедостаточно данных"
            await query.edit_message_text(
                f"🧠 <b>Марков</b>\n"
                f"Слов в базе: {words}{gen}",
                parse_mode=ParseMode.HTML,
                reply_markup=back_kb,
            )

        elif action == "markov_reset":
            await db_markov_reset(cid)
            await query.answer("🗑️ База Маркова очищена!", show_alert=True)
            await query.edit_message_text(
                "🗑️ База Марковской цепочки для этого чата очищена.\n"
                "Данные начнут накапливаться заново.",
                reply_markup=back_kb,
            )

        return

    # fallback
    await query.answer()


# ══════════════════════════════════════════════════════
#           MESSAGE HANDLER (XP + Markov)
# ══════════════════════════════════════════════════════

async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    if update.effective_chat.type == "private":
        return

    u = update.effective_user
    if u.is_bot:
        return

    cid  = update.effective_chat.id
    text = update.message.text or ""

    await db_ensure_user(u.id, cid, u.username or "", u.first_name)
    await db_bump_msgs(u.id, cid)

    # Markov chain: collect word pairs
    if text and len(text) <= 500:
        words = re.findall(r"[а-яёa-z0-9]+", text.lower())
        if len(words) >= 2:
            for i in range(len(words) - 1):
                try:
                    await db_add_markov_pair(cid, words[i], words[i + 1])
                except Exception:
                    pass

    # XP gain
    if not await db_can_earn_xp(u.id, cid):
        return

    xp = random.randint(XP_MSG_MIN, XP_MSG_MAX)
    m  = await db_get_marriage(u.id, cid)
    if m:
        xp = int(xp * (1 + MARRIAGE_XP_BONUS / 100))

    old_xp, new_xp, leveled_up = await db_add_xp(u.id, cid, xp)

    if leveled_up:
        lvl       = get_level(new_xp)
        rank_name = get_rank(lvl)

        if lvl in MILESTONES:
            text_msg = (
                f"{E_ALERT} <b>ОСОБЫЙ РУБЕЖ!</b>\n\n"
                f"{mention(u.id, u.first_name)} достигает <b>{lvl} уровня</b>!\n"
                f"{rank_name}\n\n"
                f"🏆 Поздравляем с достижением!"
            )
        else:
            tpls = [
                f"🎉 {mention(u.id, u.first_name)} достиг <b>{lvl} уровня</b>! {rank_name}",
                f"⬆️ {mention(u.id, u.first_name)} — уровень <b>{lvl}</b>! {rank_name}",
                f"🌟 Новый уровень у {mention(u.id, u.first_name)}: <b>{lvl}</b>! {rank_name}",
            ]
            text_msg = random.choice(tpls)

        try:
            await update.message.reply_text(text_msg, parse_mode=ParseMode.HTML)
            await _react(update, "🎉")
        except TelegramError:
            pass


# ══════════════════════════════════════════════════════
#                       MAIN
# ══════════════════════════════════════════════════════

async def on_startup(app: Application) -> None:
    await db_init()
    log.info("ChatBot Pro v2 is online!")


def main() -> None:
    if not BOT_TOKEN:
        log.critical("BOT_TOKEN environment variable is not set!")
        raise SystemExit(1)

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(on_startup)
        .build()
    )

    # Core
    app.add_handler(CommandHandler("start",  cmd_start))
    app.add_handler(CommandHandler("help",   cmd_help))

    # Profile & levels
    app.add_handler(CommandHandler("profile", cmd_profile))
    app.add_handler(CommandHandler("level",   cmd_level))
    app.add_handler(CommandHandler("rank",    cmd_rank))
    app.add_handler(CommandHandler("top",     cmd_top))
    app.add_handler(CommandHandler(["leaderboard", "lb"], cmd_top))
    app.add_handler(CommandHandler("stats",   cmd_stats))
    app.add_handler(CommandHandler("daily",   cmd_daily))
    app.add_handler(CommandHandler("bonus",   cmd_bonus))

    # Marriage
    app.add_handler(CommandHandler("marry",       cmd_marry))
    app.add_handler(CommandHandler("accept",      cmd_accept))
    app.add_handler(CommandHandler("reject",      cmd_reject))
    app.add_handler(CommandHandler("divorce",     cmd_divorce))
    app.add_handler(CommandHandler("marriage",    cmd_marriage))
    app.add_handler(CommandHandler("marriages",   cmd_marriages))
    app.add_handler(CommandHandler("anniversary", cmd_anniversary))

    # Fun
    app.add_handler(CommandHandler("gift",  cmd_gift))
    app.add_handler(CommandHandler("duel",  cmd_duel))
    app.add_handler(CommandHandler("cubes", cmd_cubes))
    app.add_handler(CommandHandler("love",  cmd_love))

    # Markov
    app.add_handler(CommandHandler("markov",      cmd_markov))
    app.add_handler(CommandHandler("markovstats", cmd_markovstats))

    # Admin
    app.add_handler(CommandHandler("admin",        cmd_admin))
    app.add_handler(CommandHandler("addadmin",     cmd_addadmin))
    app.add_handler(CommandHandler("removeadmin",  cmd_removeadmin))
    app.add_handler(CommandHandler("listadmins",   cmd_listadmins))
    app.add_handler(CommandHandler("givexp",       cmd_givexp))
    app.add_handler(CommandHandler("resetxp",      cmd_resetxp))
    app.add_handler(CommandHandler("delmarriage",  cmd_delmarriage))

    # Callbacks & messages
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_message))

    log.info("Starting polling (drop_pending=True)...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
