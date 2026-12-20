import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup, WebAppInfo

BOT_TOKEN = os.environ["BOT_TOKEN"]
GAME_URL = "https://4p92r5mfpt-web.github.io/starships-bot/"
SCORES_FILE = Path("scores.json")
DAILY_FILE = Path("daily_claims.json")
DAILY_REWARD = 50

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


def load_json_dict(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_json_dict(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🚀 Играть в Starships", web_app=WebAppInfo(url=GAME_URL))],
            [
                KeyboardButton(text="🏆 Топ игроков"),
                KeyboardButton(text="🛸 Профиль"),
                KeyboardButton(text="🎁 Бонус"),
            ],
        ],
        resize_keyboard=True,
    )


@dp.message(CommandStart())
async def cmd_start(message: Message):
    await message.answer(
        "Бот запущен и работает 24/7. Жми кнопку, чтобы открыть Starships Arcade:",
        reply_markup=main_keyboard(),
    )


@dp.message(Command("top"))
@dp.message(F.text == "🏆 Топ игроков")
async def cmd_top(message: Message):
    scores = load_json_dict(SCORES_FILE)
    if not scores:
        await message.answer("Пока рекордов нет. Сыграй первым!", reply_markup=main_keyboard())
        return

    ranked = sorted(scores.values(), key=lambda x: int(x.get("best", 0)), reverse=True)[:10]
    lines = ["🏆 **Топ пилотов Starships:**"]
    for idx, row in enumerate(ranked, start=1):
        lines.append(
            f"{idx}. {row.get('name', 'Пилот')} — **{int(row.get('best', 0))}** "
            f"(волна {int(row.get('wave', 1))}, 🏅 {int(row.get('achievements', 0))})"
        )
    await message.answer("\n".join(lines), parse_mode="Markdown", reply_markup=main_keyboard())


@dp.message(Command("stats"))
@dp.message(F.text == "🛸 Профиль")
async def cmd_stats(message: Message):
    uid = str(message.from_user.id) if message.from_user else "unknown"
    row = load_json_dict(SCORES_FILE).get(uid)
    if not row:
        await message.answer(
            "Статистики пока нет — сыграй первый заезд, результат отправится сам.",
            reply_markup=main_keyboard(),
        )
        return

    await message.answer(
        f"🛸 **Профиль: {row.get('name', 'Пилот')}**\n"
        f"• Рекорд: **{int(row.get('best', 0))}**\n"
        f"• Макс. волна: **{int(row.get('wave', 1))}**\n"
        f"• Всего сбито: **{int(row.get('kills', 0))}**\n"
        f"• Кредиты: **{int(row.get('credits', 0))}**\n"
        f"• Ачивок: **{int(row.get('achievements', 0))}**\n"
        f"• Скин: `{row.get('skin', 'neon')}`",
        parse_mode="Markdown",
        reply_markup=main_keyboard(),
    )


@dp.message(Command("bonus"))
@dp.message(F.text == "🎁 Бонус")
async def cmd_bonus(message: Message):
    uid = str(message.from_user.id) if message.from_user else "unknown"
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    claims = load_json_dict(DAILY_FILE)
    if claims.get(uid) == today:
        await message.answer(
            "Сегодня ты уже забрал бонус. Возвращайся завтра (по UTC).",
            reply_markup=main_keyboard(),
        )
        return

    claims[uid] = today
    save_json_dict(DAILY_FILE, claims)

    scores = load_json_dict(SCORES_FILE)
    row = scores.get(uid, {
        "name": (message.from_user.full_name if message.from_user else "Пилот")[:32],
        "best": 0,
        "wave": 1,
        "kills": 0,
        "credits": 0,
        "achievements": 0,
        "skin": "neon",
    })
    row["credits"] = int(row.get("credits", 0)) + DAILY_REWARD
    scores[uid] = row
    save_json_dict(SCORES_FILE, scores)

    await message.answer(
        f"🎁 Получено **+{DAILY_REWARD} кредитов**! На балансе: **{row['credits']}**.",
        parse_mode="Markdown",
        reply_markup=main_keyboard(),
    )


@dp.message(F.web_app_data)
async def handle_web_app_data(message: Message):
    try:
        payload = json.loads(message.web_app_data.data)
    except Exception:
        await message.answer("Не удалось прочитать данные игры.", reply_markup=main_keyboard())
        return

    if not isinstance(payload, dict) or payload.get("action") != "game_score":
        return

    user = message.from_user
    uid = str(user.id) if user else "unknown"
    name = (user.full_name if user else "Пилот")[:32]

    score = max(0, int(payload.get("score", 0)))
    wave = max(1, int(payload.get("wave", 1)))
    kills = max(0, int(payload.get("kills", 0)))
    credits = max(0, int(payload.get("credits", 0)))
    achievements = max(0, int(payload.get("achievements", 0)))
    skin = str(payload.get("skin", "neon"))[:16]

    scores = load_json_dict(SCORES_FILE)
    prev = scores.get(uid, {})

    best = max(int(prev.get("best", 0)), score)
    max_wave = max(int(prev.get("wave", 1)), wave)
    total_kills = int(prev.get("kills", 0)) + kills
    max_credits = max(int(prev.get("credits", 0)), credits)
    max_achievements = max(int(prev.get("achievements", 0)), achievements)

    scores[uid] = {
        "name": name,
        "best": best,
        "wave": max_wave,
        "kills": total_kills,
        "credits": max_credits,
        "achievements": max_achievements,
        "skin": skin,
    }
    save_json_dict(SCORES_FILE, scores)

    await message.answer(
        f"Результат сохранён!\n"
        f"• Счёт: **{score}**\n"
        f"• Рекорд: **{best}**\n"
        f"• Волна: **{wave}**\n"
        f"• Сбито целей: **{kills}**\n"
        f"• Кредиты: **{max_credits}**\n"
        f"• Ачивок: **{max_achievements}**\n"
        f"• Скин: `{skin}`",
        parse_mode="Markdown",
        reply_markup=main_keyboard(),
    )


async def main():
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
