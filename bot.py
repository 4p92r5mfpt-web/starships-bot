import json
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup, WebAppInfo

GAME_URL = "https://4p92r5mfpt-web.github.io/starships-bot/"

@dp.message(CommandStart())
async def cmd_start(message: Message):
    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🚀 Играть в Starships", web_app=WebAppInfo(url=GAME_URL))]
        ],
        resize_keyboard=True,
    )
    await message.answer(
        "Бот запущен и работает 24/7. Нажми кнопку, чтобы открыть игру:",
        reply_markup=keyboard,
    )

@dp.message(F.web_app_data)
async def handle_web_app_data(message: Message):
    payload = json.loads(message.web_app_data.data)
    if payload.get("action") == "game_score":
        score = payload.get("score", 0)
        await message.answer(f"Результат принят! Счёт: {score}")

