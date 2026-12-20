import asyncio
import json
import os
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup, WebAppInfo

BOT_TOKEN = os.environ["BOT_TOKEN"]
GAME_URL = "https://4p92r5mfpt-web.github.io/starships-bot/"
SCORES_FILE = Path("scores.json")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


def load_scores() -> dict:
    if not SCORES_FILE.exists():
        return {}
    try:
        return json.loads(SCORES_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_scores(data: dict) -> None:
    SCORES_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🚀 Играть в Starships", web_app=WebAppInfo(url=GAME_URL))],
            [KeyboardButton(text="🏆 Топ игроков")],
        ],
        resize_keyboard=True,
    )


@dp.message(CommandStart())
async def cmd_start(message: Message):
    await message.answer(
        "Бот запущен и работает 24/7. Жми кнопку, чтобы открыть обновлённую игру:",
        reply_markup=main_keyboard(),
    )


@dp.message(Command("top"))
@dp.message(F.text == "🏆 Топ игроков")
async def cmd_top(message: Message):
    scores = load_scores()
    if not scores:
        await message.answer("Пока рекордов нет. Сыграй первым!", reply_markup=main_keyboard())
        return

    ranked = sorted(scores.values(), key=lambda x: x.get("best", 0), reverse=True)[:10]
    lines = ["🏆 **Топ пилотов Starships:**"]
    for idx, row in enumerate(ranked, start=1):
        lines.append(
            f"{idx}. {row.get('name', 'Пилот')} — **{row.get('best', 0)}** (волна {row.get('wave', 1)})"
        )
    await message.answer("\n".join(lines), parse_mode="Markdown", reply_markup=main_keyboard())


@dp.message(F.web_app_data)
async def handle_web_app_data(message: Message):
    try:
        payload = json.loads(message.web_app_data.data)
    except Exception:
        await message.answer("Не удалось прочитать данные игры.", reply_markup=main_keyboard())
        return

    if payload.get("action") != "game_score":
        return

    user = message.from_user
    uid = str(user.id) if user else "unknown"
    name = (user.full_name if user else "Пилот")[:32]

    score = int(payload.get("score", 0))
    wave = int(payload.get("wave", 1))
    kills = int(payload.get("kills", 0))

    scores = load_scores()
    prev = scores.get(uid, {"name": name, "best": 0, "wave": 1, "kills": 0})
    best = max(int(prev.get("best", 0)), score)
    scores[uid] = {
        "name": name,
        "best": best,
        "wave": max(int(prev.get("wave", 1)), wave),
        "kills": int(prev.get("kills", 0)) + kills,
    }
    save_scores(scores)

    await message.answer(
        f"Результат сохранён!\n"
        f"• Счёт: **{score}**\n"
        f"• Рекорд: **{best}**\n"
        f"• Волна: **{wave}**\n"
        f"• Сбито целей: **{kills}**",
        parse_mode="Markdown",
        reply_markup=main_keyboard(),
    )


async def main():
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
