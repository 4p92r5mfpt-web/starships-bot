import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import sqlite3
import time
from urllib.parse import parse_qsl

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
    ReplyKeyboardMarkup,
    WebAppInfo,
)

try:
    from aiohttp import web

    HAS_AIOHTTP = True
except ImportError:
    web = None
    HAS_AIOHTTP = False

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("starships_bot")

BOT_TOKEN = os.environ["BOT_TOKEN"]
GAME_URL = os.environ.get("GAME_URL", "https://4p92r5mfpt-web.github.io/starships-bot/")
SUPPORT_URL = os.environ.get("SUPPORT_URL", "").strip()

DATA_DIR = Path(os.environ.get("DATA_DIR", "."))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "starships.db"
BACKUP_DIR = DATA_DIR / "backups"

BACKUP_KEEP = max(1, int(os.environ.get("BACKUP_KEEP", "7")))
AUTO_BACKUP_HOURS = max(0, int(os.environ.get("AUTO_BACKUP_HOURS", "6")))

API_HOST = os.environ.get("API_HOST", "0.0.0.0")
API_PORT = int(os.environ.get("PORT", os.environ.get("API_PORT", "0")) or "0")
ENABLE_SCORE_API = os.environ.get("ENABLE_SCORE_API", "1").strip() not in {"0", "false", "no"}
INIT_DATA_MAX_AGE_SEC = int(os.environ.get("INIT_DATA_MAX_AGE_SEC", "86400"))

ADMIN_IDS = {
    part.strip()
    for part in os.environ.get("ADMIN_IDS", "").split(",")
    if part.strip().isdigit()
}

DAILY_BASE_REWARD = 50
DAILY_STREAK_STEP = 15
DAILY_MAX_REWARD = 140

WEBAPP_COOLDOWN_SEC = 12
_last_webapp_ts: dict[str, float] = {}

BUG_COOLDOWN_SEC = 60
_last_bug_ts: dict[str, float] = {}

PROMO_WINDOW_SEC = 60
PROMO_MAX_ATTEMPTS = 5
_promo_attempts: dict[str, list[float]] = {}

ALLOWED_MODES = {"normal", "turbo", "boss_rush"}
MODE_LABELS = {
    "normal": "Обычный",
    "turbo": "Турбо",
    "boss_rush": "Босс-раш",
}
ALLOWED_SKINS = {"neon", "phoenix", "stealth"}

DONATE_PACKS = {
    "vip_pack_25": {
        "stars": 25,
        "credits": 150,
        "title": None,
        "label": "VIP-пак пилота",
    },
    "vip_pack_75": {
        "stars": 75,
        "credits": 500,
        "title": "Vanguard",
        "label": "Эскадрилья + титул Vanguard",
    },
    "title_ace": {
        "stars": 50,
        "credits": 250,
        "title": "Ace",
        "label": "Титул Ace + 250 🪙",
    },
    "title_nova": {
        "stars": 120,
        "credits": 700,
        "title": "Nova",
        "label": "Титул Nova + 700 🪙",
    },
}

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


def is_admin(uid: str) -> bool:
    return bool(ADMIN_IDS and uid in ADMIN_IDS)


def current_season_key(now: datetime | None = None) -> str:
    dt = now or datetime.now(timezone.utc)
    year, week, _ = dt.isocalendar()
    return f"{year}-W{week:02d}"


def previous_season_key(now: datetime | None = None) -> str:
    dt = (now or datetime.now(timezone.utc)) - timedelta(days=7)
    return current_season_key(dt)


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS players (
                user_id TEXT PRIMARY KEY,
                name TEXT NOT NULL DEFAULT 'Пилот',
                best INTEGER NOT NULL DEFAULT 0,
                wave INTEGER NOT NULL DEFAULT 1,
                kills INTEGER NOT NULL DEFAULT 0,
                credits INTEGER NOT NULL DEFAULT 0,
                achievements INTEGER NOT NULL DEFAULT 0,
                skin TEXT NOT NULL DEFAULT 'neon',
                title TEXT,
                vip_stars INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS mode_records (
                user_id TEXT NOT NULL,
                mode TEXT NOT NULL,
                best_score INTEGER NOT NULL DEFAULT 0,
                max_wave INTEGER NOT NULL DEFAULT 1,
                runs INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, mode)
            );

            CREATE TABLE IF NOT EXISTS season_records (
                season TEXT NOT NULL,
                user_id TEXT NOT NULL,
                best_score INTEGER NOT NULL DEFAULT 0,
                max_wave INTEGER NOT NULL DEFAULT 1,
                runs INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (season, user_id)
            );

            CREATE TABLE IF NOT EXISTS season_winners (
                season TEXT NOT NULL,
                place INTEGER NOT NULL,
                user_id TEXT NOT NULL,
                best_score INTEGER NOT NULL,
                closed_at TEXT NOT NULL,
                PRIMARY KEY (season, place)
            );

            CREATE TABLE IF NOT EXISTS duels (
                challenger_id TEXT NOT NULL,
                rival_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                beaten_notified INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (challenger_id, rival_id)
            );

            CREATE TABLE IF NOT EXISTS promo_codes (
                code TEXT PRIMARY KEY,
                credits INTEGER NOT NULL,
                title TEXT,
                max_uses INTEGER NOT NULL DEFAULT 1,
                uses_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS promo_claims (
                code TEXT NOT NULL,
                user_id TEXT NOT NULL,
                claimed_at TEXT NOT NULL,
                PRIMARY KEY (code, user_id)
            );

            CREATE TABLE IF NOT EXISTS daily_claims (
                user_id TEXT PRIMARY KEY,
                claim_date TEXT NOT NULL,
                streak INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS payments (
                charge_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                payload TEXT NOT NULL,
                stars INTEGER NOT NULL,
                credits_granted INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(players);").fetchall()}
        if "title" not in cols:
            conn.execute("ALTER TABLE players ADD COLUMN title TEXT;")
        check = conn.execute("PRAGMA integrity_check;").fetchone()
        log.info("SQLite integrity_check: %s", check[0] if check else "unknown")


def rotate_backups() -> None:
    if not BACKUP_DIR.exists():
        return
    files = sorted(BACKUP_DIR.glob("starships_*.db"))
    if len(files) <= BACKUP_KEEP:
        return
    for old_file in files[:-BACKUP_KEEP]:
        try:
            old_file.unlink()
            log.info("Removed old backup: %s", old_file.name)
        except OSError as exc:
            log.warning("Failed to remove old backup %s: %s", old_file.name, exc)


def create_db_backup() -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    dst_path = BACKUP_DIR / f"starships_{stamp}.db"
    with get_conn() as src, sqlite3.connect(dst_path) as dst:
        src.backup(dst)
    rotate_backups()
    return dst_path


async def auto_backup_loop() -> None:
    if AUTO_BACKUP_HOURS <= 0:
        return
    interval = AUTO_BACKUP_HOURS * 3600
    while True:
        await asyncio.sleep(interval)
        try:
            path = create_db_backup()
            log.info("Auto-backup created: %s", path.name)
        except Exception as exc:
            log.error("Auto-backup failed: %s", exc)


def main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🚀 Играть в Starships", web_app=WebAppInfo(url=GAME_URL))],
            [
                KeyboardButton(text="🏆 Топ игроков"),
                KeyboardButton(text="🛸 Профиль"),
                KeyboardButton(text="🎁 Бонус"),
                KeyboardButton(text="⭐ Поддержать"),
            ],
            [KeyboardButton(text="💬 Саппорт")],
        ],
        resize_keyboard=True,
    )


def support_keyboard() -> InlineKeyboardMarkup | None:
    if SUPPORT_URL:
        return InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="✉️ Написать в саппорт", url=SUPPORT_URL)]]
        )
    first_admin = next(iter(sorted(ADMIN_IDS)), None)
    if first_admin:
        return InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="✉️ Написать админу", url=f"tg://user?id={first_admin}")]]
        )
    return None


def mode_top_keyboard(active_mode: str = "normal") -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(
            text=f"{'• ' if k == active_mode else ''}{label}",
            callback_data=f"mtop:{k}",
        )
        for k, label in MODE_LABELS.items()
    ]
    return InlineKeyboardMarkup(inline_keyboard=[buttons])


def donate_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=f"⭐ {pack['stars']} — {pack['label']}",
                callback_data=f"buy:{key}",
            )
        ]
        for key, pack in DONATE_PACKS.items()
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def share_duel_keyboard(duel_link: str, share_text: str) -> InlineKeyboardMarkup | None:
    if not duel_link:
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⚔️ Поделиться вызовом", switch_inline_query=share_text)],
            [InlineKeyboardButton(text="🔗 Ссылка дуэли", url=duel_link)],
        ]
    )


def format_pilot_name(row: sqlite3.Row) -> str:
    title = f"[{row['title']}] " if row["title"] else ""
    vip = " ⭐" if int(row["vip_stars"]) > 0 else ""
    return f"{title}{row['name']}{vip}"


def render_mode_top(mode: str) -> str:
    mode_key = mode if mode in ALLOWED_MODES else "normal"
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT p.name, p.title, p.vip_stars, m.best_score, m.max_wave, m.runs
            FROM mode_records m
            JOIN players p ON p.user_id = m.user_id
            WHERE m.mode = ? AND m.best_score > 0
            ORDER BY m.best_score DESC, m.max_wave DESC
            LIMIT 10
            """,
            (mode_key,),
        ).fetchall()

    title = MODE_LABELS.get(mode_key, mode_key)
    if not rows:
        return f"🏁 **Топ ({title}):** пока пусто. Сыграй первый заезд!"

    lines = [f"🏁 **Топ ({title}):**"]
    for idx, r in enumerate(rows, start=1):
        lines.append(
            f"{idx}. {format_pilot_name(r)} — **{int(r['best_score'])}** "
            f"(волна {int(r['max_wave'])}, {int(r['runs'])} выл.)"
        )
    return "\n".join(lines)


def ensure_player(conn: sqlite3.Connection, uid: str, name: str, now_iso: str) -> None:
    conn.execute(
        """
        INSERT INTO players (user_id, name, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            name = excluded.name,
            updated_at = excluded.updated_at
        """,
        (uid, name, now_iso),
    )


def verify_init_data(init_data: str, bot_token: str) -> dict | None:
    if not init_data:
        return None
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = pairs.pop("hash", None)
    if not received_hash:
        return None

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    computed_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(computed_hash, received_hash):
        return None

    auth_date_raw = pairs.get("auth_date", "0")
    try:
        auth_date = int(auth_date_raw)
    except ValueError:
        return None
    if int(time.time()) - auth_date > INIT_DATA_MAX_AGE_SEC:
        return None

    user_raw = pairs.get("user")
    if not user_raw:
        return None
    try:
        user_obj = json.loads(user_raw)
    except Exception:
        return None
    return user_obj if isinstance(user_obj, dict) else None


async def record_game_score(uid: str, name: str, payload: dict, count_run: bool = True) -> dict:
    mode = str(payload.get("mode", "normal"))
    if mode not in ALLOWED_MODES:
        mode = "normal"

    score = max(0, min(5_000_000, int(payload.get("score", 0))))
    wave = max(1, min(999, int(payload.get("wave", 1))))
    kills = max(0, min(100_000, int(payload.get("kills", 0))))
    credits = max(0, min(5_000_000, int(payload.get("credits", 0))))
    achievements = max(0, min(50, int(payload.get("achievements", 0))))
    skin = str(payload.get("skin", "neon"))[:16]
    if skin not in ALLOWED_SKINS:
        skin = "neon"

    if score > 250_000 and kills < 20:
        log.warning("Suspicious score uid=%s mode=%s score=%s kills=%s wave=%s", uid, mode, score, kills, wave)

    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    season = current_season_key(now)
    run_inc = 1 if count_run else 0
    notify_rivals: list[tuple[str, str, int]] = []

    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE;")
        ensure_player(conn, uid, name, now_iso)
        prev = conn.execute("SELECT * FROM players WHERE user_id = ?", (uid,)).fetchone()

        old_best = int(prev["best"])
        best = max(old_best, score)
        max_wave = max(int(prev["wave"]), wave)
        total_kills = int(prev["kills"]) + kills
        max_credits = max(int(prev["credits"]), credits)
        max_achievements = max(int(prev["achievements"]), achievements)

        conn.execute(
            """
            UPDATE players
            SET best = ?,
                wave = ?,
                kills = ?,
                credits = ?,
                achievements = ?,
                skin = ?,
                updated_at = ?
            WHERE user_id = ?
            """,
            (best, max_wave, total_kills, max_credits, max_achievements, skin, now_iso, uid),
        )

        conn.execute(
            """
            INSERT INTO mode_records (user_id, mode, best_score, max_wave, runs)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id, mode) DO UPDATE SET
                best_score = MAX(mode_records.best_score, excluded.best_score),
                max_wave = MAX(mode_records.max_wave, excluded.max_wave),
                runs = mode_records.runs + excluded.runs
            """,
            (uid, mode, score, wave, run_inc),
        )

        conn.execute(
            """
            INSERT INTO season_records (season, user_id, best_score, max_wave, runs)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(season, user_id) DO UPDATE SET
                best_score = MAX(season_records.best_score, excluded.best_score),
                max_wave = MAX(season_records.max_wave, excluded.max_wave),
                runs = season_records.runs + excluded.runs
            """,
            (season, uid, score, wave, run_inc),
        )

        if best > old_best:
            open_duels = conn.execute(
                """
                SELECT d.rival_id, p.best
                FROM duels d
                JOIN players p ON p.user_id = d.rival_id
                WHERE d.challenger_id = ? AND d.beaten_notified = 0 AND ? > p.best
                """,
                (uid, best),
            ).fetchall()
            for d_row in open_duels:
                notify_rivals.append((d_row["rival_id"], name, best))
                conn.execute(
                    "UPDATE duels SET beaten_notified = 1 WHERE challenger_id = ? AND rival_id = ?",
                    (uid, d_row["rival_id"]),
                )

        mode_row = conn.execute(
            "SELECT best_score FROM mode_records WHERE user_id = ? AND mode = ?",
            (uid, mode),
        ).fetchone()
        mode_best = int(mode_row["best_score"]) if mode_row else score

        ranked_ids = [
            r["user_id"]
            for r in conn.execute("SELECT user_id FROM players ORDER BY best DESC, wave DESC").fetchall()
        ]
        rank = ranked_ids.index(uid) + 1 if uid in ranked_ids else len(ranked_ids)
        conn.commit()

    for rival_id, challenger_name, new_best in notify_rivals:
        try:
            await bot.send_message(
                int(rival_id),
                f"⚔️ **Реванш!** Пилот **{challenger_name}** побил твой рекорд в дуэли — теперь у него **{new_best}**.",
                parse_mode="Markdown",
            )
        except Exception:
            pass

    return {
        "mode": mode,
        "season": season,
        "score": score,
        "mode_best": mode_best,
        "best": best,
        "wave": wave,
        "kills": kills,
        "credits": max_credits,
        "achievements": max_achievements,
        "skin": skin,
        "rank": rank,
    }


async def send_donate_invoice(chat_id: int, pack_key: str) -> None:
    pack = DONATE_PACKS.get(pack_key) or DONATE_PACKS["vip_pack_25"]
    title_note = f" Титул: {pack['title']}." if pack.get("title") else ""
    await bot.send_invoice(
        chat_id=chat_id,
        title=f"Starships Arcade — {pack['label']}",
        description=(
            f"Добровольный донат в Telegram Stars. "
            f"Даёт VIP-статус и +{pack['credits']} бонусных кредитов.{title_note}"
        ),
        payload=pack_key,
        currency="XTR",
        prices=[LabeledPrice(label=pack["label"], amount=int(pack["stars"]))],
    )


@dp.message(Command("support"))
@dp.message(F.text == "💬 Саппорт")
async def cmd_support(message: Message):
    kb = support_keyboard()
    uid = str(message.from_user.id) if message.from_user else "unknown"
    text = (
        "💬 **Поддержка Starships Arcade**\n"
        "Если возникла проблема с оплатой Stars, синхронизацией или багом — "
        "напиши нам или отправь отчёт прямо сюда командой `/bug <описание>`.\n"
        f"Твой ID: `{uid}`"
    )
    if kb:
        await message.answer(text, parse_mode="Markdown", reply_markup=kb)
    else:
        await message.answer(text, parse_mode="Markdown", reply_markup=main_keyboard())


@dp.message(Command("bug"))
async def cmd_bug(message: Message):
    uid = str(message.from_user.id) if message.from_user else "unknown"
    name = (message.from_user.full_name or "Пилот")[:32] if message.from_user else "Пилот"

    now_ts = time.monotonic()
    if now_ts - _last_bug_ts.get(uid, 0.0) < BUG_COOLDOWN_SEC:
        await message.answer("Подожди минуту перед следующим баг-репортом.")
        return

    parts = (message.text or "").split(maxsplit=1)
    report = parts[1].strip() if len(parts) > 1 else ""
    if len(report) < 5:
        await message.answer("Использование: `/bug <опиши проблему подробнее>`", parse_mode="Markdown")
        return

    _last_bug_ts[uid] = now_ts
    delivered = 0
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                int(admin_id),
                f"🐞 **Баг-репорт** от {name} (`{uid}`):\n{report[:1500]}",
                parse_mode="Markdown",
            )
            delivered += 1
        except Exception:
            pass

    if delivered:
        await message.answer("✅ Отчёт отправлен администраторам. Спасибо!", reply_markup=main_keyboard())
    else:
        await message.answer("Отчёт сохранён в логах (админы не настроены).", reply_markup=main_keyboard())


@dp.message(CommandStart())
async def cmd_start(message: Message):
    parts = (message.text or "").split(maxsplit=1)
    arg = parts[1].strip() if len(parts) > 1 else ""
    now_iso = datetime.now(timezone.utc).isoformat()

    if arg.startswith("duel_") and message.from_user:
        rival_id = arg.removeprefix("duel_").strip()
        uid = str(message.from_user.id)
        name = (message.from_user.full_name or "Пилот")[:32]
        with get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            ensure_player(conn, uid, name, now_iso)
            rival = conn.execute(
                "SELECT name, title, vip_stars, best, wave FROM players WHERE user_id = ?",
                (rival_id,),
            ).fetchone()
            me_row = conn.execute("SELECT best FROM players WHERE user_id = ?", (uid,)).fetchone()
            if rival and rival_id != uid:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO duels (challenger_id, rival_id, created_at, beaten_notified)
                    VALUES (?, ?, ?, 0)
                    """,
                    (uid, rival_id, now_iso),
                )
            conn.commit()

        if rival and rival_id != uid:
            my_best = int(me_row["best"]) if me_row else 0
            diff = max(0, int(rival["best"]) - my_best + 1)
            await message.answer(
                f"⚔️ **Вызов принят!**\n"
                f"Соперник: **{format_pilot_name(rival)}** — **{int(rival['best'])}** (волна {int(rival['wave'])})\n"
                f"Твой рекорд: **{my_best}** · Нужно обойти на: **{diff}**",
                parse_mode="Markdown",
                reply_markup=main_keyboard(),
            )
            return

    me = await bot.get_me()
    duel_link = (
        f"https://t.me/{me.username}?start=duel_{message.from_user.id}"
        if (me.username and message.from_user)
        else ""
    )
    pilot_name = (
        (message.from_user.first_name or message.from_user.full_name or "Пилот")[:32]
        if message.from_user
        else "Пилот"
    )
    season = current_season_key()
    duel_block = f"\n⚔️ Твоя ссылка для дуэли: `{duel_link}`" if duel_link else ""

    welcome_text = (
        f"🚀 **Добро пожаловать на борт, {pilot_name}!**\n"
        f"Сезон `{season}` активен — открывай ангар, выбивай рекорды и забирай ежедневные бонусы.\n\n"
        f"• **Режимы:** `/mode_top` · **Сезон:** `/season` · **Профиль:** `/stats`\n"
        f"• **Промокоды:** `/redeem <КОД>` · **Покупки Stars:** `/purchases`\n"
        f"• **Помощь и баги:** кнопка **💬 Саппорт** или `/bug <описание>`"
        f"{duel_block}"
    )

    await message.answer(
        welcome_text,
        parse_mode="Markdown",
        reply_markup=main_keyboard(),
    )


@dp.message(Command("season"))
async def cmd_season(message: Message):
    season = current_season_key()
    uid = str(message.from_user.id) if message.from_user else ""
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT s.user_id, p.name, p.title, p.vip_stars, s.best_score, s.max_wave, s.runs
            FROM season_records s
            JOIN players p ON p.user_id = s.user_id
            WHERE s.season = ? AND s.best_score > 0
            ORDER BY s.best_score DESC, s.max_wave DESC
            LIMIT 10
            """,
            (season,),
        ).fetchall()
        my_row = (
            conn.execute(
                "SELECT best_score, max_wave, runs FROM season_records WHERE season = ? AND user_id = ?",
                (season, uid),
            ).fetchone()
            if uid
            else None
        )
        prev_season = previous_season_key()
        winners = conn.execute(
            """
            SELECT w.place, p.name, p.title, p.vip_stars, w.best_score
            FROM season_winners w
            JOIN players p ON p.user_id = w.user_id
            WHERE w.season = ?
            ORDER BY w.place ASC
            """,
            (prev_season,),
        ).fetchall()

    lines = [f"📅 **Сезонный топ ({season}):**"]
    if not rows:
        lines.append("Пока нет заездов. Открывай ангар и бери #1!")
    else:
        for idx, r in enumerate(rows, start=1):
            medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(idx, f"{idx}.")
            lines.append(
                f"{medal} {format_pilot_name(r)} — **{int(r['best_score'])}** "
                f"(волна {int(r['max_wave'])}, {int(r['runs'])} выл.)"
            )
    if my_row:
        lines.append(
            f"\nТвой результат в сезоне: **{int(my_row['best_score'])}** "
            f"(волна {int(my_row['max_wave'])}, {int(my_row['runs'])} выл.)"
        )
    if winners:
        lines.append(f"\n🏅 **Победители {prev_season}:**")
        for w in winners:
            medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(int(w["place"]), f"{w['place']}.")
            lines.append(f"{medal} {format_pilot_name(w)} — **{int(w['best_score'])}**")

    await message.answer("\n".join(lines), parse_mode="Markdown", reply_markup=main_keyboard())


@dp.message(Command("season_close"))
async def cmd_season_close(message: Message):
    uid = str(message.from_user.id) if message.from_user else ""
    if not is_admin(uid):
        await message.answer("Команда доступна только администраторам.", reply_markup=main_keyboard())
        return

    target_season = previous_season_key()
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE;")
        top3 = conn.execute(
            """
            SELECT user_id, best_score
            FROM season_records
            WHERE season = ? AND best_score > 0
            ORDER BY best_score DESC, max_wave DESC
            LIMIT 3
            """,
            (target_season,),
        ).fetchall()
        if not top3:
            conn.commit()
            await message.answer(f"В сезоне `{target_season}` нет записей для закрытия.", parse_mode="Markdown")
            return

        for idx, row in enumerate(top3, start=1):
            conn.execute(
                """
                INSERT INTO season_winners (season, place, user_id, best_score, closed_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(season, place) DO UPDATE SET
                    user_id = excluded.user_id,
                    best_score = excluded.best_score,
                    closed_at = excluded.closed_at
                """,
                (target_season, idx, row["user_id"], int(row["best_score"]), now_iso),
            )
        conn.commit()

    await message.answer(
        f"✅ Сезон `{target_season}` зафиксирован (топ-{len(top3)}).",
        parse_mode="Markdown",
        reply_markup=main_keyboard(),
    )


@dp.message(Command("mode_top"))
async def cmd_mode_top(message: Message):
    await message.answer(
        render_mode_top("normal"),
        parse_mode="Markdown",
        reply_markup=mode_top_keyboard("normal"),
    )


@dp.callback_query(F.data.startswith("mtop:"))
async def on_mode_top_callback(callback: CallbackQuery):
    mode_key = (callback.data or "").split(":", 1)[1]
    if mode_key not in ALLOWED_MODES:
        await callback.answer("Неизвестный режим", show_alert=False)
        return
    if callback.message:
        await callback.message.edit_text(
            render_mode_top(mode_key),
            parse_mode="Markdown",
            reply_markup=mode_top_keyboard(mode_key),
        )
    await callback.answer()


@dp.message(Command("top"))
@dp.message(F.text == "🏆 Топ игроков")
async def cmd_top(message: Message):
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT user_id, name, title, best, wave, achievements, vip_stars
            FROM players
            WHERE best > 0
            ORDER BY best DESC, wave DESC
            LIMIT 10
            """
        ).fetchall()

    if not rows:
        await message.answer("Пока рекордов нет. Сыграй первым!", reply_markup=main_keyboard())
        return

    lines = ["🏆 **Топ пилотов Starships:**"]
    for idx, row in enumerate(rows, start=1):
        lines.append(
            f"{idx}. {format_pilot_name(row)} — **{int(row['best'])}** "
            f"(волна {int(row['wave'])}, 🏅 {int(row['achievements'])})"
        )
    await message.answer("\n".join(lines), parse_mode="Markdown", reply_markup=main_keyboard())


@dp.message(Command("stats"))
@dp.message(F.text == "🛸 Профиль")
async def cmd_stats(message: Message):
    uid = str(message.from_user.id) if message.from_user else "unknown"
    season = current_season_key()
    with get_conn() as conn:
        player = conn.execute("SELECT * FROM players WHERE user_id = ?", (uid,)).fetchone()
        if not player:
            await message.answer(
                "Статистики пока нет — сыграй первый заезд, результат отправится сам.",
                reply_markup=main_keyboard(),
            )
            return

        ranked_ids = [
            r["user_id"]
            for r in conn.execute("SELECT user_id FROM players ORDER BY best DESC, wave DESC").fetchall()
        ]
        total_players = len(ranked_ids)
        rank = ranked_ids.index(uid) + 1 if uid in ranked_ids else total_players

        gap_line = ""
        if rank > 1:
            prev_uid = ranked_ids[rank - 2]
            prev_best = conn.execute("SELECT best FROM players WHERE user_id = ?", (prev_uid,)).fetchone()
            if prev_best:
                gap_line = f"\n• До #{rank - 1}: **{max(0, int(prev_best['best']) - int(player['best']) + 1)}** очков"

        mode_rows = conn.execute(
            "SELECT mode, best_score, runs FROM mode_records WHERE user_id = ? ORDER BY best_score DESC",
            (uid,),
        ).fetchall()
        season_row = conn.execute(
            "SELECT best_score FROM season_records WHERE season = ? AND user_id = ?",
            (season, uid),
        ).fetchone()

    vip_stars = int(player["vip_stars"])
    vip_line = f"\n• Статус: **VIP-спонсор ({vip_stars} ⭐)**" if vip_stars > 0 else ""
    title_line = f"\n• Титул: **{player['title']}**" if player["title"] else ""
    season_line = f"\n• Сезон ({season}): **{int(season_row['best_score'])}**" if season_row else ""

    mode_lines = ""
    if mode_rows:
        parts = [
            f"{MODE_LABELS.get(r['mode'], r['mode'])}: {int(r['best_score'])} ({int(r['runs'])} выл.)"
            for r in mode_rows
        ]
        mode_lines = "\n• Режимы: " + " · ".join(parts)

    await message.answer(
        f"🛸 **Профиль: {player['name']}**{title_line}{vip_line}\n"
        f"• Место в топе: **#{rank} из {total_players}**{gap_line}\n"
        f"• Рекорд: **{int(player['best'])}**{season_line}\n"
        f"• Макс. волна: **{int(player['wave'])}**\n"
        f"• Всего сбито: **{int(player['kills'])}**\n"
        f"• Кредиты: **{int(player['credits'])}**\n"
        f"• Ачивок: **{int(player['achievements'])}**\n"
        f"• Скин: `{player['skin']}`{mode_lines}",
        parse_mode="Markdown",
        reply_markup=main_keyboard(),
    )


@dp.message(Command("user"))
async def cmd_user(message: Message):
    uid = str(message.from_user.id) if message.from_user else ""
    if not is_admin(uid):
        await message.answer("Команда доступна только администраторам.", reply_markup=main_keyboard())
        return

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer("Использование: `/user <telegram_id>`", parse_mode="Markdown")
        return

    target_id = parts[1].strip()
    with get_conn() as conn:
        p = conn.execute("SELECT * FROM players WHERE user_id = ?", (target_id,)).fetchone()
        pays = conn.execute(
            "SELECT payload, stars, credits_granted, created_at FROM payments WHERE user_id = ? ORDER BY created_at DESC LIMIT 3",
            (target_id,),
        ).fetchall()

    if not p:
        await message.answer("Игрок не найден.")
        return

    pay_lines = "\n".join(
        f"  - {r['payload']}: {int(r['stars'])}⭐ (+{int(r['credits_granted'])}🪙) {r['created_at'][:10]}"
        for r in pays
    ) or "  - нет"

    await message.answer(
        f"🔎 **Игрок `{target_id}`**\n"
        f"• Имя: {format_pilot_name(p)}\n"
        f"• Рекорд: {int(p['best'])} · Волна: {int(p['wave'])} · Сбито: {int(p['kills'])}\n"
        f"• Кредиты: {int(p['credits'])} · VIP: {int(p['vip_stars'])}⭐ · Скин: `{p['skin']}`\n"
        f"• Покупки:\n{pay_lines}",
        parse_mode="Markdown",
    )


@dp.message(Command("grant"))
async def cmd_grant(message: Message):
    uid = str(message.from_user.id) if message.from_user else ""
    if not is_admin(uid):
        await message.answer("Команда доступна только администраторам.", reply_markup=main_keyboard())
        return

    parts = (message.text or "").split()
    if len(parts) < 3 or not parts[1].strip().isdigit():
        await message.answer(
            "Использование: `/grant <telegram_id> <credits> [title|clear]`",
            parse_mode="Markdown",
        )
        return

    target_id = parts[1].strip()
    try:
        delta_credits = int(parts[2])
    except ValueError:
        await message.answer("Количество кредитов должно быть целым числом.")
        return

    title_arg = parts[3].strip()[:24] if len(parts) >= 4 else None
    now_iso = datetime.now(timezone.utc).isoformat()

    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE;")
        player = conn.execute("SELECT user_id, name, title FROM players WHERE user_id = ?", (target_id,)).fetchone()
        if not player:
            conn.commit()
            await message.answer("Игрок не найден в БД (он должен хотя бы раз открыть бота).")
            return

        if title_arg == "clear":
            conn.execute(
                """
                UPDATE players
                SET credits = MAX(0, credits + ?), title = NULL, updated_at = ?
                WHERE user_id = ?
                """,
                (delta_credits, now_iso, target_id),
            )
        elif title_arg:
            conn.execute(
                """
                UPDATE players
                SET credits = MAX(0, credits + ?), title = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (delta_credits, title_arg, now_iso, target_id),
            )
        else:
            conn.execute(
                """
                UPDATE players
                SET credits = MAX(0, credits + ?), updated_at = ?
                WHERE user_id = ?
                """,
                (delta_credits, now_iso, target_id),
            )

        updated = conn.execute(
            "SELECT credits, title FROM players WHERE user_id = ?",
            (target_id,),
        ).fetchone()
        conn.commit()

    title_info = (
        f" · титул: **{updated['title']}**"
        if updated["title"]
        else " · титул снят"
        if title_arg == "clear"
        else ""
    )
    await message.answer(
        f"✅ Выдано `{target_id}`: **{'+' if delta_credits >= 0 else ''}{delta_credits} 🪙** "
        f"(баланс: **{int(updated['credits'])}**){title_info}.",
        parse_mode="Markdown",
    )


@dp.message(Command("broadcast"))
async def cmd_broadcast(message: Message):
    uid = str(message.from_user.id) if message.from_user else ""
    if not is_admin(uid):
        await message.answer("Команда доступна только администраторам.", reply_markup=main_keyboard())
        return

    parts = (message.text or "").split(maxsplit=1)
    text = parts[1].strip() if len(parts) > 1 else ""
    if len(text) < 3:
        await message.answer("Использование: `/broadcast <текст объявления>`", parse_mode="Markdown")
        return

    with get_conn() as conn:
        user_ids = [r["user_id"] for r in conn.execute("SELECT user_id FROM players").fetchall()]

    if not user_ids:
        await message.answer("В базе пока нет игроков для рассылки.")
        return

    status_msg = await message.answer(f"📣 Начинаю рассылку по {len(user_ids)} игрокам...")
    sent = 0
    failed = 0

    for target_id in user_ids:
        if not target_id.isdigit():
            continue
        try:
            await bot.send_message(
                int(target_id),
                f"📣 **Объявление Starships Arcade:**\n{text[:2000]}",
                parse_mode="Markdown",
            )
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)

    await status_msg.edit_text(
        f"✅ Рассылка завершена: доставлено **{sent}**, ошибок/блок: **{failed}**.",
        parse_mode="Markdown",
    )


@dp.message(Command("health"))
async def cmd_health(message: Message):
    uid = str(message.from_user.id) if message.from_user else ""
    if not is_admin(uid):
        await message.answer("Команда доступна только администраторам.", reply_markup=main_keyboard())
        return

    db_size_kb = DB_PATH.stat().st_size / 1024 if DB_PATH.exists() else 0.0
    backups = sorted(BACKUP_DIR.glob("starships_*.db")) if BACKUP_DIR.exists() else []
    last_backup = backups[-1].name if backups else "нет"
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()

    with get_conn() as conn:
        players_cnt = conn.execute("SELECT COUNT(*) AS c FROM players").fetchone()["c"]
        pay_row = conn.execute(
            "SELECT COUNT(*) AS c, COALESCE(SUM(stars), 0) AS s FROM payments WHERE created_at >= ?",
            (cutoff,),
        ).fetchone()

    api_status = f"on (:{API_PORT})" if (HAS_AIOHTTP and ENABLE_SCORE_API and API_PORT > 0) else "off"
    await message.answer(
        f"🩺 **Health Check**\n"
        f"• БД: `{DB_PATH.name}` ({db_size_kb:.1f} KB)\n"
        f"• Бэкапов: **{len(backups)}/{BACKUP_KEEP}** (последний: `{last_backup}`)\n"
        f"• Игроков: **{players_cnt}**\n"
        f"• Оплат за 24ч: **{pay_row['c']}** ({pay_row['s']} ⭐)\n"
        f"• Score API: `{api_status}`",
        parse_mode="Markdown",
    )


@dp.message(Command("promo_create"))
async def cmd_promo_create(message: Message):
    uid = str(message.from_user.id) if message.from_user else ""
    if not is_admin(uid):
        await message.answer("Команда доступна только администраторам.", reply_markup=main_keyboard())
        return

    parts = (message.text or "").split()
    if len(parts) < 3:
        await message.answer("Использование: `/promo_create <КОД> <КРЕДИТЫ> [ЛИМИТ]`", parse_mode="Markdown")
        return

    code = parts[1].strip().upper()[:24]
    credits = max(1, min(100_000, int(parts[2])))
    max_uses = max(1, min(10_000, int(parts[3]))) if len(parts) >= 4 else 1
    now_iso = datetime.now(timezone.utc).isoformat()

    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO promo_codes (code, credits, title, max_uses, uses_count, created_at)
            VALUES (?, ?, NULL, ?, 0, ?)
            ON CONFLICT(code) DO UPDATE SET
                credits = excluded.credits,
                max_uses = excluded.max_uses
            """,
            (code, credits, max_uses, now_iso),
        )
        conn.commit()

    await message.answer(f"✅ Промокод `{code}` готов: **+{credits} 🪙**, лимит **{max_uses}**.", parse_mode="Markdown")


@dp.message(Command("promo_list"))
async def cmd_promo_list(message: Message):
    uid = str(message.from_user.id) if message.from_user else ""
    if not is_admin(uid):
        await message.answer("Команда доступна только администраторам.", reply_markup=main_keyboard())
        return

    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT code, credits, title, uses_count, max_uses, created_at
            FROM promo_codes
            ORDER BY created_at DESC
            LIMIT 25
            """
        ).fetchall()

    if not rows:
        await message.answer("Промокодов пока нет. Создать: `/promo_create <КОД> <КРЕДИТЫ> [ЛИМИТ]`", parse_mode="Markdown")
        return

    lines = ["🎟️ **Промокоды (последние 25):**"]
    for r in rows:
        used = int(r["uses_count"])
        limit = int(r["max_uses"])
        status = "исчерпан" if used >= limit else "активен"
        title_part = f" · титул `{r['title']}`" if r["title"] else ""
        lines.append(
            f"• `{r['code']}`: **+{int(r['credits'])} 🪙**{title_part} · "
            f"**{used}/{limit}** ({status}) · `{str(r['created_at'])[:10]}`"
        )

    await message.answer("\n".join(lines), parse_mode="Markdown")


@dp.message(Command("promo_disable"))
async def cmd_promo_disable(message: Message):
    uid = str(message.from_user.id) if message.from_user else ""
    if not is_admin(uid):
        await message.answer("Команда доступна только администраторам.", reply_markup=main_keyboard())
        return

    parts = (message.text or "").split(maxsplit=1)
    code = parts[1].strip().upper()[:24] if len(parts) > 1 else ""
    if not code:
        await message.answer("Использование: `/promo_disable <КОД>`", parse_mode="Markdown")
        return

    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE;")
        row = conn.execute(
            "SELECT code, uses_count, max_uses FROM promo_codes WHERE code = ?",
            (code,),
        ).fetchone()
        if not row:
            conn.commit()
            await message.answer(f"Промокод `{code}` не найден.", parse_mode="Markdown")
            return

        limit = max(int(row["max_uses"]), int(row["uses_count"]))
        conn.execute(
            "UPDATE promo_codes SET max_uses = ?, uses_count = ? WHERE code = ?",
            (limit, limit, code),
        )
        conn.commit()

    await message.answer(f"🛑 Промокод `{code}` отключён.", parse_mode="Markdown")


@dp.message(Command("redeem"))
async def cmd_redeem(message: Message):
    uid = str(message.from_user.id) if message.from_user else "unknown"
    name = (message.from_user.full_name or "Пилот")[:32] if message.from_user else "Пилот"

    now_ts = time.monotonic()
    attempts = [t for t in _promo_attempts.get(uid, []) if now_ts - t < PROMO_WINDOW_SEC]
    if len(attempts) >= PROMO_MAX_ATTEMPTS:
        await message.answer("Слишком много попыток ввода промокода. Подожди минуту.")
        return
    attempts.append(now_ts)
    _promo_attempts[uid] = attempts

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer("Использование: `/redeem <КОД>`", parse_mode="Markdown")
        return

    code = parts[1].strip().upper()[:24]
    now_iso = datetime.now(timezone.utc).isoformat()

    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE;")
        promo = conn.execute("SELECT * FROM promo_codes WHERE code = ?", (code,)).fetchone()
        if not promo:
            conn.commit()
            await message.answer("Промокод не найден.")
            return

        already = conn.execute(
            "SELECT 1 FROM promo_claims WHERE code = ? AND user_id = ?",
            (code, uid),
        ).fetchone()
        if already:
            conn.commit()
            await message.answer("Ты уже активировал этот промокод.")
            return

        if int(promo["uses_count"]) >= int(promo["max_uses"]):
            conn.commit()
            await message.answer("Лимит активаций этого промокода исчерпан.")
            return

        ensure_player(conn, uid, name, now_iso)
        conn.execute(
            "INSERT INTO promo_claims (code, user_id, claimed_at) VALUES (?, ?, ?)",
            (code, uid, now_iso),
        )
        conn.execute("UPDATE promo_codes SET uses_count = uses_count + 1 WHERE code = ?", (code,))
        if promo["title"]:
            conn.execute(
                "UPDATE players SET credits = credits + ?, title = ?, updated_at = ? WHERE user_id = ?",
                (int(promo["credits"]), promo["title"], now_iso, uid),
            )
        else:
            conn.execute(
                "UPDATE players SET credits = credits + ?, updated_at = ? WHERE user_id = ?",
                (int(promo["credits"]), now_iso, uid),
            )
        balance = conn.execute("SELECT credits FROM players WHERE user_id = ?", (uid,)).fetchone()["credits"]
        conn.commit()

    await message.answer(
        f"🎟️ Промокод `{code}` активирован! **+{int(promo['credits'])} 🪙**, баланс: **{int(balance)}**.",
        parse_mode="Markdown",
        reply_markup=main_keyboard(),
    )


@dp.message(Command("purchases"))
async def cmd_purchases(message: Message):
    uid = str(message.from_user.id) if message.from_user else "unknown"
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT payload, stars, credits_granted, created_at
            FROM payments
            WHERE user_id = ?
            ORDER BY created_at DESC
            LIMIT 5
            """,
            (uid,),
        ).fetchall()

    if not rows:
        await message.answer("История покупок Stars пока пуста.", reply_markup=main_keyboard())
        return

    lines = ["🧾 **Последние покупки Stars:**"]
    for r in rows:
        pack = DONATE_PACKS.get(r["payload"], {}).get("label", r["payload"])
        lines.append(
            f"• {pack} — **{int(r['stars'])} ⭐** (+{int(r['credits_granted'])} 🪙) · `{r['created_at'][:10]}`"
        )
    await message.answer("\n".join(lines), parse_mode="Markdown", reply_markup=main_keyboard())


@dp.message(Command("backup"))
async def cmd_backup(message: Message):
    uid = str(message.from_user.id) if message.from_user else ""
    if not is_admin(uid):
        await message.answer("Команда доступна только администраторам.", reply_markup=main_keyboard())
        return

    backup_path = create_db_backup()
    data = backup_path.read_bytes()
    await message.answer_document(
        BufferedInputFile(data, filename=backup_path.name),
        caption=f"✅ Бэкап SQLite готов ({len(data)} байт, хранится до {BACKUP_KEEP}).",
    )


@dp.message(Command("bonus"))
@dp.message(F.text == "🎁 Бонус")
async def cmd_bonus(message: Message):
    uid = str(message.from_user.id) if message.from_user else "unknown"
    name = (message.from_user.full_name or "Пилот")[:32] if message.from_user else "Пилот"
    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
    now_iso = now.isoformat()

    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE;")
        claim = conn.execute("SELECT claim_date, streak FROM daily_claims WHERE user_id = ?", (uid,)).fetchone()
        if claim and claim["claim_date"] == today:
            conn.commit()
            await message.answer("Сегодня ты уже забрал бонус. Возвращайся завтра (по UTC).", reply_markup=main_keyboard())
            return

        prev_streak = int(claim["streak"]) if claim else 0
        streak = (prev_streak + 1) if (claim and claim["claim_date"] == yesterday) else 1
        reward = min(DAILY_MAX_REWARD, DAILY_BASE_REWARD + (streak - 1) * DAILY_STREAK_STEP)

        conn.execute(
            """
            INSERT INTO daily_claims (user_id, claim_date, streak)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                claim_date = excluded.claim_date,
                streak = excluded.streak
            """,
            (uid, today, streak),
        )
        ensure_player(conn, uid, name, now_iso)
        conn.execute(
            "UPDATE players SET credits = credits + ?, updated_at = ? WHERE user_id = ?",
            (reward, now_iso, uid),
        )
        balance = conn.execute("SELECT credits FROM players WHERE user_id = ?", (uid,)).fetchone()["credits"]
        conn.commit()

    await message.answer(
        f"🎁 Стрик **{streak} дн.** — получено **+{reward} кредитов**!\nНа балансе: **{int(balance)}**.",
        parse_mode="Markdown",
        reply_markup=main_keyboard(),
    )


@dp.message(Command("donate"))
@dp.message(F.text == "⭐ Поддержать")
async def cmd_donate(message: Message):
    await message.answer(
        "⭐ **Выбери пакет поддержки или титул в Telegram Stars:**",
        parse_mode="Markdown",
        reply_markup=donate_keyboard(),
    )


@dp.callback_query(F.data.startswith("buy:"))
async def on_buy_callback(callback: CallbackQuery):
    pack_key = (callback.data or "").split(":", 1)[1]
    if pack_key not in DONATE_PACKS or not callback.message:
        await callback.answer("Пакет недоступен", show_alert=False)
        return
    await send_donate_invoice(callback.message.chat.id, pack_key)
    await callback.answer()


@dp.pre_checkout_query()
async def on_pre_checkout(pre_checkout_query: PreCheckoutQuery):
    pack = DONATE_PACKS.get(pre_checkout_query.invoice_payload)
    if (
        pre_checkout_query.currency != "XTR"
        or not pack
        or int(pre_checkout_query.total_amount) != int(pack["stars"])
    ):
        await pre_checkout_query.answer(ok=False, error_message="Некорректный пакет или сумма.")
        return
    await pre_checkout_query.answer(ok=True)


@dp.message(F.successful_payment)
async def on_successful_payment(message: Message):
    payment = message.successful_payment
    if not payment:
        return

    uid = str(message.from_user.id) if message.from_user else "unknown"
    name = (message.from_user.full_name or "Пилот")[:32] if message.from_user else "Пилот"
    charge_id = payment.telegram_payment_charge_id
    payload = payment.invoice_payload
    stars_paid = int(payment.total_amount)
    pack = DONATE_PACKS.get(payload, {"credits": stars_paid * 6, "title": None})
    credits_granted = int(pack["credits"])
    granted_title = pack.get("title")
    now_iso = datetime.now(timezone.utc).isoformat()

    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE;")
        if conn.execute("SELECT charge_id FROM payments WHERE charge_id = ?", (charge_id,)).fetchone():
            conn.commit()
            await message.answer("Этот платёж уже был учтён ранее.", reply_markup=main_keyboard())
            return

        conn.execute(
            """
            INSERT INTO payments (charge_id, user_id, payload, stars, credits_granted, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (charge_id, uid, payload, stars_paid, credits_granted, now_iso),
        )
        ensure_player(conn, uid, name, now_iso)
        if granted_title:
            conn.execute(
                "UPDATE players SET vip_stars = vip_stars + ?, credits = credits + ?, title = ?, updated_at = ? WHERE user_id = ?",
                (stars_paid, credits_granted, granted_title, now_iso, uid),
            )
        else:
            conn.execute(
                "UPDATE players SET vip_stars = vip_stars + ?, credits = credits + ?, updated_at = ? WHERE user_id = ?",
                (stars_paid, credits_granted, now_iso, uid),
            )
        balance = conn.execute("SELECT credits FROM players WHERE user_id = ?", (uid,)).fetchone()["credits"]
        conn.commit()

    title_msg = f" Открыт титул **{granted_title}**!" if granted_title else ""
    await message.answer(
        f"⭐ Спасибо за поддержку! Начислено **+{credits_granted} кредитов**, VIP обновлён.{title_msg}\n"
        f"Баланс: **{int(balance)}**.",
        parse_mode="Markdown",
        reply_markup=main_keyboard(),
    )


@dp.message(F.web_app_data)
async def handle_web_app_data(message: Message):
    user = message.from_user
    uid = str(user.id) if user else "unknown"
    name = (user.full_name or "Пилот")[:32] if user else "Пилот"

    now_ts = time.monotonic()
    if now_ts - _last_webapp_ts.get(uid, 0.0) < WEBAPP_COOLDOWN_SEC:
        await message.answer("Слишком частая отправка — подожди пару секунд.", reply_markup=main_keyboard())
        return
    _last_webapp_ts[uid] = now_ts

    try:
        payload = json.loads(message.web_app_data.data)
    except Exception:
        await message.answer("Не удалось прочитать данные игры.", reply_markup=main_keyboard())
        return

    if not isinstance(payload, dict) or payload.get("action") != "game_score":
        return

    res = await record_game_score(uid, name, payload, count_run=True)

    me = await bot.get_me()
    duel_link = f"https://t.me/{me.username}?start=duel_{uid}" if me.username else ""
    share_text = f"Я выбил {res['score']} в Starships Arcade ({MODE_LABELS[res['mode']]}). Попробуешь обойти? {duel_link}"

    await message.answer(
        f"Результат сохранён! (Топ: **#{res['rank']}**, сезон `{res['season']}`, режим: **{MODE_LABELS[res['mode']]}**)\n"
        f"• Счёт: **{res['score']}** (лучший в режиме: **{res['mode_best']}**)\n"
        f"• Общий рекорд: **{res['best']}**\n"
        f"• Волна: **{res['wave']}**\n"
        f"• Сбито целей: **{res['kills']}**\n"
        f"• Кредиты: **{res['credits']}**\n"
        f"• Ачивок: **{res['achievements']}**\n"
        f"• Скин: `{res['skin']}`",
        parse_mode="Markdown",
        reply_markup=share_duel_keyboard(duel_link, share_text) or main_keyboard(),
    )


async def start_score_api() -> "web.AppRunner | None":
    if not (HAS_AIOHTTP and ENABLE_SCORE_API and API_PORT > 0):
        return None

    async def cors_preflight(request: "web.Request") -> "web.Response":
        return web.Response(
            status=204,
            headers={
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Methods": "POST, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type",
            },
        )

    async def api_score(request: "web.Request") -> "web.Response":
        headers = {"Access-Control-Allow-Origin": "*"}
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "invalid_json"}, status=400, headers=headers)

        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "invalid_body"}, status=400, headers=headers)

        tg_user = verify_init_data(str(body.get("initData", "")), BOT_TOKEN)
        if not tg_user or "id" not in tg_user:
            return web.json_response({"ok": False, "error": "unauthorized"}, status=401, headers=headers)

        uid = str(tg_user["id"])
        full_name = " ".join(
            p for p in [tg_user.get("first_name", ""), tg_user.get("last_name", "")] if p
        ).strip() or tg_user.get("username") or "Пилот"
        name = str(full_name)[:32]

        now_ts = time.monotonic()
        if now_ts - _last_webapp_ts.get(uid, 0.0) < 4:
            return web.json_response({"ok": False, "error": "rate_limited"}, status=429, headers=headers)
        _last_webapp_ts[uid] = now_ts

        reason = str(body.get("reason", "auto"))
        res = await record_game_score(uid, name, body, count_run=(reason != "auto"))
        return web.json_response({"ok": True, "data": res}, headers=headers)

    app = web.Application()
    app.router.add_options("/api/score", cors_preflight)
    app.router.add_post("/api/score", api_score)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, API_HOST, API_PORT)
    await site.start()
    log.info("Score API listening on http://%s:%s/api/score", API_HOST, API_PORT)
    return runner


async def main():
    init_db()
    backup_task = asyncio.create_task(auto_backup_loop())
    api_runner = await start_score_api()
    try:
        await dp.start_polling(bot)
    finally:
        backup_task.cancel()
        await asyncio.gather(backup_task, return_exceptions=True)
        if api_runner is not None:
            await api_runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
