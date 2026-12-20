import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import time

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import (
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

BOT_TOKEN = os.environ["BOT_TOKEN"]
GAME_URL = os.environ.get("GAME_URL", "https://4p92r5mfpt-web.github.io/starships-bot/")

DATA_DIR = Path(os.environ.get("DATA_DIR", "."))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "starships.db"

DAILY_BASE_REWARD = 50
DAILY_STREAK_STEP = 15
DAILY_MAX_REWARD = 140

WEBAPP_COOLDOWN_SEC = 12
_last_webapp_ts: dict[str, float] = {}

ALLOWED_MODES = {"normal", "turbo", "boss_rush"}
MODE_LABELS = {
    "normal": "Обычный",
    "turbo": "Турбо",
    "boss_rush": "Босс-раш",
}
ALLOWED_SKINS = {"neon", "phoenix", "stealth"}

DONATE_PACKS = {
    "vip_pack_25": {"stars": 25, "credits": 150, "label": "VIP-пак пилота"},
    "vip_pack_75": {"stars": 75, "credits": 500, "label": "Эскадрилья"},
}

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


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
        ],
        resize_keyboard=True,
    )


def mode_top_keyboard(active_mode: str = "normal") -> InlineKeyboardMarkup:
    buttons = []
    for mode_key, label in MODE_LABELS.items():
        mark = "• " if mode_key == active_mode else ""
        buttons.append(
            InlineKeyboardButton(text=f"{mark}{label}", callback_data=f"mtop:{mode_key}")
        )
    return InlineKeyboardMarkup(inline_keyboard=[buttons])


def render_mode_top(mode: str) -> str:
    mode_key = mode if mode in ALLOWED_MODES else "normal"
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT p.name, p.vip_stars, m.best_score, m.max_wave, m.runs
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
        vip = " ⭐" if int(r["vip_stars"]) > 0 else ""
        lines.append(
            f"{idx}. {r['name']}{vip} — **{int(r['best_score'])}** "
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


@dp.message(CommandStart())
async def cmd_start(message: Message):
    parts = (message.text or "").split(maxsplit=1)
    arg = parts[1].strip() if len(parts) > 1 else ""

    if arg.startswith("duel_") and message.from_user:
        target_uid = arg.removeprefix("duel_").strip()
        with get_conn() as conn:
            rival = conn.execute(
                "SELECT name, best, wave FROM players WHERE user_id = ?",
                (target_uid,),
            ).fetchone()
        if rival and target_uid != str(message.from_user.id):
            await message.answer(
                f"⚔️ **Вызов принят!**\n"
                f"Пилот **{rival['name']}** держит рекорд **{int(rival['best'])}** "
                f"(волна {int(rival['wave'])}). Сможешь перебить?",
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
    extra = f"\n\n⚔️ Ссылка для дуэли: `{duel_link}`" if duel_link else ""

    await message.answer(
        f"Бот готов к вылету. Выбирай режим в ангаре, бей рекорды и забирай бонусы:{extra}",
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
            SELECT user_id, name, best, wave, achievements, vip_stars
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
        vip = " ⭐" if int(row["vip_stars"]) > 0 else ""
        lines.append(
            f"{idx}. {row['name']}{vip} — **{int(row['best'])}** "
            f"(волна {int(row['wave'])}, 🏅 {int(row['achievements'])})"
        )
    await message.answer("\n".join(lines), parse_mode="Markdown", reply_markup=main_keyboard())


@dp.message(Command("stats"))
@dp.message(F.text == "🛸 Профиль")
async def cmd_stats(message: Message):
    uid = str(message.from_user.id) if message.from_user else "unknown"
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

    vip_stars = int(player["vip_stars"])
    vip_line = f"\n• Статус: **VIP-спонсор ({vip_stars} ⭐)**" if vip_stars > 0 else ""

    mode_lines = ""
    if mode_rows:
        parts = [
            f"{MODE_LABELS.get(r['mode'], r['mode'])}: {int(r['best_score'])} ({int(r['runs'])} выл.)"
            for r in mode_rows
        ]
        mode_lines = "\n• Режимы: " + " · ".join(parts)

    await message.answer(
        f"🛸 **Профиль: {player['name']}**{vip_line}\n"
        f"• Место в топе: **#{rank} из {total_players}**{gap_line}\n"
        f"• Рекорд: **{int(player['best'])}**\n"
        f"• Макс. волна: **{int(player['wave'])}**\n"
        f"• Всего сбито: **{int(player['kills'])}**\n"
        f"• Кредиты: **{int(player['credits'])}**\n"
        f"• Ачивок: **{int(player['achievements'])}**\n"
        f"• Скин: `{player['skin']}`{mode_lines}",
        parse_mode="Markdown",
        reply_markup=main_keyboard(),
    )


@dp.message(Command("bonus"))
@dp.message(F.text == "🎁 Бонус")
async def cmd_bonus(message: Message):
    uid = str(message.from_user.id) if message.from_user else "unknown"
    name = (message.from_user.full_name if message.from_user else "Пилот")[:32]
    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
    now_iso = now.isoformat()

    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE;")
        claim = conn.execute(
            "SELECT claim_date, streak FROM daily_claims WHERE user_id = ?",
            (uid,),
        ).fetchone()

        if claim and claim["claim_date"] == today:
            conn.commit()
            await message.answer(
                "Сегодня ты уже забрал бонус. Возвращайся завтра (по UTC).",
                reply_markup=main_keyboard(),
            )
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
        f"🎁 Стрик **{streak} дн.** — получено **+{reward} кредитов**!\n"
        f"На балансе: **{int(balance)}**.",
        parse_mode="Markdown",
        reply_markup=main_keyboard(),
    )


@dp.message(Command("donate"))
@dp.message(F.text == "⭐ Поддержать")
async def cmd_donate(message: Message):
    pack = DONATE_PACKS["vip_pack_25"]
    await message.answer_invoice(
        title="Поддержка Starships Arcade",
        description=(
            f"Добровольный донат в Telegram Stars. "
            f"Даёт VIP-статус в профиле и +{pack['credits']} бонусных кредитов."
        ),
        payload="vip_pack_25",
        currency="XTR",
        prices=[LabeledPrice(label=pack["label"], amount=pack["stars"])],
    )


@dp.pre_checkout_query()
async def on_pre_checkout(pre_checkout_query: PreCheckoutQuery):
    if pre_checkout_query.currency != "XTR" or pre_checkout_query.invoice_payload not in DONATE_PACKS:
        await pre_checkout_query.answer(ok=False, error_message="Неизвестный пакет поддержки.")
        return
    await pre_checkout_query.answer(ok=True)


@dp.message(F.successful_payment)
async def on_successful_payment(message: Message):
    payment = message.successful_payment
    if not payment:
        return

    uid = str(message.from_user.id) if message.from_user else "unknown"
    name = (message.from_user.full_name if message.from_user else "Пилот")[:32]
    charge_id = payment.telegram_payment_charge_id
    payload = payment.invoice_payload
    stars_paid = int(payment.total_amount)
    pack = DONATE_PACKS.get(payload, {"credits": stars_paid * 6})
    credits_granted = int(pack["credits"])
    now_iso = datetime.now(timezone.utc).isoformat()

    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE;")
        existing = conn.execute("SELECT charge_id FROM payments WHERE charge_id = ?", (charge_id,)).fetchone()
        if existing:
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
        conn.execute(
            """
            UPDATE players
            SET vip_stars = vip_stars + ?,
                credits = credits + ?,
                updated_at = ?
            WHERE user_id = ?
            """,
            (stars_paid, credits_granted, now_iso, uid),
        )
        balance = conn.execute("SELECT credits FROM players WHERE user_id = ?", (uid,)).fetchone()["credits"]
        conn.commit()

    await message.answer(
        f"⭐ Спасибо за поддержку! Начислено **+{credits_granted} кредитов**, VIP обновлён.\n"
        f"Баланс: **{int(balance)}**.",
        parse_mode="Markdown",
        reply_markup=main_keyboard(),
    )


@dp.message(F.web_app_data)
async def handle_web_app_data(message: Message):
    user = message.from_user
    uid = str(user.id) if user else "unknown"
    name = (user.full_name if user else "Пилот")[:32]

    now_ts = time.monotonic()
    prev_ts = _last_webapp_ts.get(uid, 0.0)
    if now_ts - prev_ts < WEBAPP_COOLDOWN_SEC:
        await message.answer(
            "Слишком частая отправка — подожди пару секунд и попробуй снова.",
            reply_markup=main_keyboard(),
        )
        return
    _last_webapp_ts[uid] = now_ts

    try:
        payload = json.loads(message.web_app_data.data)
    except Exception:
        await message.answer("Не удалось прочитать данные игры.", reply_markup=main_keyboard())
        return

    if not isinstance(payload, dict) or payload.get("action") != "game_score":
        return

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
        print(f"[WARN] suspicious web_app_data uid={uid} mode={mode} score={score} kills={kills} wave={wave}")

    now_iso = datetime.now(timezone.utc).isoformat()

    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE;")
        ensure_player(conn, uid, name, now_iso)
        prev = conn.execute("SELECT * FROM players WHERE user_id = ?", (uid,)).fetchone()

        best = max(int(prev["best"]), score)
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
            VALUES (?, ?, ?, ?, 1)
            ON CONFLICT(user_id, mode) DO UPDATE SET
                best_score = MAX(mode_records.best_score, excluded.best_score),
                max_wave = MAX(mode_records.max_wave, excluded.max_wave),
                runs = mode_records.runs + 1
            """,
            (uid, mode, score, wave),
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

    mode_label = MODE_LABELS.get(mode, mode)
    await message.answer(
        f"Результат сохранён! (Топ: **#{rank}**, режим: **{mode_label}**)\n"
        f"• Счёт: **{score}** (лучший в режиме: **{mode_best}**)\n"
        f"• Общий рекорд: **{best}**\n"
        f"• Волна: **{wave}**\n"
        f"• Сбито целей: **{kills}**\n"
        f"• Кредиты: **{max_credits}**\n"
        f"• Ачивок: **{max_achievements}**\n"
        f"• Скин: `{skin}`",
        parse_mode="Markdown",
        reply_markup=main_keyboard(),
    )


async def main():
    init_db()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
