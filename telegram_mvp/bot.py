import asyncio
import logging
import os
from datetime import datetime

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, Message, ReplyKeyboardMarkup
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from dotenv import load_dotenv

from storage import Storage


logging.basicConfig(level=logging.INFO)
load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_IDS = [int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()]
DB_PATH = os.getenv("DB_PATH", "bot.sqlite3")
TIMEZONE = os.getenv("TIMEZONE", "Europe/Moscow")

storage = Storage(DB_PATH)
storage.set_admins(ADMIN_IDS)

bot = Bot(BOT_TOKEN)
dp = Dispatcher()


class CreateCampaign(StatesGroup):
    name = State()
    description = State()
    channels = State()
    material_text = State()
    drive_link = State()


def main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📋 Доступные кампании")],
            [KeyboardButton(text="✅ Проверить выполнение условий")],
        ],
        resize_keyboard=True,
    )


@dp.message(Command("start"))
async def start(message: Message):
    storage.save_user(message.from_user.id, message.from_user.username, message.from_user.first_name)
    await message.answer(
        "Привет! Это MVP бота рассылок. Выберите действие в меню.",
        reply_markup=main_menu(),
    )


@dp.message(F.text == "📋 Доступные кампании")
async def campaigns_list(message: Message):
    campaigns = storage.list_active_campaigns()
    if not campaigns:
        await message.answer("Активных кампаний пока нет.")
        return

    for c in campaigns:
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="Показать каналы", callback_data=f"channels:{c['id']}")],
                [InlineKeyboardButton(text="Проверить условия", callback_data=f"check:{c['id']}")],
            ]
        )
        await message.answer(
            f"Кампания #{c['id']}: {c['name']}\n\n{c['description']}",
            reply_markup=keyboard,
        )


@dp.callback_query(F.data.startswith("channels:"))
async def show_channels(callback):
    campaign_id = int(callback.data.split(":")[1])
    channels = storage.get_campaign_channels(campaign_id)
    if not channels:
        await callback.message.answer("У этой кампании не указаны каналы.")
        return

    lines = ["Каналы для подписки:"]
    for ch in channels:
        if ch.startswith("@"):
            lines.append(f"• {ch} → https://t.me/{ch[1:]}")
        else:
            lines.append(f"• {ch}")

    await callback.message.answer("\n".join(lines))


async def check_campaign_requirements(user_id: int, campaign_id: int) -> list[str]:
    channels = storage.get_campaign_channels(campaign_id)
    missing = []

    for channel in channels:
        try:
            member = await bot.get_chat_member(chat_id=channel, user_id=user_id)
            if member.status not in {"member", "administrator", "creator"}:
                missing.append(channel)
        except TelegramBadRequest:
            missing.append(channel)

    return missing


async def deliver_campaign_material(user_id: int, campaign_id: int):
    campaign = storage.get_campaign(campaign_id)
    if not campaign:
        return

    text = f"✅ Условия кампании «{campaign['name']}» выполнены.\n\n{campaign['material_text']}"
    if campaign["drive_link"]:
        text += f"\n\nGoogle Drive: {campaign['drive_link']}"

    await bot.send_message(user_id, text)


@dp.message(F.text == "✅ Проверить выполнение условий")
async def check_all_campaigns(message: Message):
    campaigns = storage.list_active_campaigns()
    if not campaigns:
        await message.answer("Нет активных кампаний для проверки.")
        return

    for c in campaigns:
        missing = await check_campaign_requirements(message.from_user.id, c["id"])
        if missing:
            await message.answer(
                f"❌ Кампания #{c['id']} ({c['name']}): вы не подписаны на: " + ", ".join(missing)
            )
        else:
            storage.complete_campaign(message.from_user.id, c["id"])
            await message.answer(f"✅ Кампания #{c['id']} ({c['name']}): условия выполнены")
            await deliver_campaign_material(message.from_user.id, c["id"])


@dp.callback_query(F.data.startswith("check:"))
async def check_single_campaign(callback):
    campaign_id = int(callback.data.split(":")[1])
    missing = await check_campaign_requirements(callback.from_user.id, campaign_id)
    campaign = storage.get_campaign(campaign_id)

    if missing:
        await callback.message.answer(
            f"❌ Ошибка: вы не подписаны на {', '.join(missing)}. Условия не выполнены."
        )
        return

    storage.complete_campaign(callback.from_user.id, campaign_id)
    await callback.message.answer("✅ Успех — условия выполнены.")
    await deliver_campaign_material(callback.from_user.id, campaign_id)


@dp.message(Command("admin_new_campaign"))
async def admin_new_campaign(message: Message, state: FSMContext):
    if not storage.is_admin(message.from_user.id):
        await message.answer("Команда только для админов.")
        return

    await state.set_state(CreateCampaign.name)
    await message.answer("Название кампании:")


@dp.message(CreateCampaign.name)
async def campaign_name(message: Message, state: FSMContext):
    await state.update_data(name=message.text)
    await state.set_state(CreateCampaign.description)
    await message.answer("Описание кампании:")


@dp.message(CreateCampaign.description)
async def campaign_description(message: Message, state: FSMContext):
    await state.update_data(description=message.text)
    await state.set_state(CreateCampaign.channels)
    await message.answer("Каналы через запятую (пример: @mychannel, -1001234567890):")


@dp.message(CreateCampaign.channels)
async def campaign_channels(message: Message, state: FSMContext):
    channels = [x.strip() for x in message.text.split(",") if x.strip()]
    await state.update_data(channels=channels)
    await state.set_state(CreateCampaign.material_text)
    await message.answer("Текст материала, который получит пользователь:")


@dp.message(CreateCampaign.material_text)
async def campaign_material_text(message: Message, state: FSMContext):
    await state.update_data(material_text=message.text)
    await state.set_state(CreateCampaign.drive_link)
    await message.answer("Ссылка Google Drive (или '-' если не нужна):")


@dp.message(CreateCampaign.drive_link)
async def campaign_drive_link(message: Message, state: FSMContext):
    data = await state.get_data()
    drive_link = "" if message.text.strip() == "-" else message.text.strip()
    campaign_id = storage.create_campaign(
        name=data["name"],
        description=data["description"],
        material_text=data["material_text"],
        drive_link=drive_link,
        created_by=message.from_user.id,
        channels=data["channels"],
    )
    await state.clear()
    await message.answer(f"Кампания #{campaign_id} создана.")


async def send_to_many(user_ids: list[int], text: str):
    for uid in user_ids:
        try:
            await bot.send_message(uid, text)
            await asyncio.sleep(0.05)
        except Exception:
            logging.exception("Не удалось отправить пользователю %s", uid)


@dp.message(Command("admin_broadcast_all"))
async def admin_broadcast_all(message: Message):
    if not storage.is_admin(message.from_user.id):
        await message.answer("Команда только для админов.")
        return
    text = message.text.replace("/admin_broadcast_all", "", 1).strip()
    await send_to_many(storage.get_all_user_ids(), text)
    await message.answer("Рассылка всем отправлена.")


@dp.message(Command("admin_broadcast_campaign"))
async def admin_broadcast_campaign(message: Message):
    if not storage.is_admin(message.from_user.id):
        await message.answer("Команда только для админов.")
        return

    payload = message.text.replace("/admin_broadcast_campaign", "", 1).strip()
    first_space = payload.find(" ")
    if first_space == -1:
        await message.answer("Формат: /admin_broadcast_campaign <campaign_id> <текст>")
        return

    campaign_id = int(payload[:first_space])
    text = payload[first_space + 1 :]
    user_ids = storage.get_completed_user_ids(campaign_id)
    await send_to_many(user_ids, text)
    await message.answer(f"Рассылка по кампании #{campaign_id} отправлена.")


@dp.message(Command("admin_schedule_all"))
async def admin_schedule_all(message: Message):
    if not storage.is_admin(message.from_user.id):
        await message.answer("Команда только для админов.")
        return

    payload = message.text.replace("/admin_schedule_all", "", 1).strip()
    if "|" not in payload:
        await message.answer("Формат: /admin_schedule_all YYYY-MM-DD HH:MM | текст")
        return

    run_at, text = [x.strip() for x in payload.split("|", 1)]
    storage.add_scheduled_message(None, "all", text, run_at, message.from_user.id)
    await message.answer("Отложенная рассылка для всех создана.")


@dp.message(Command("admin_schedule_campaign"))
async def admin_schedule_campaign(message: Message):
    if not storage.is_admin(message.from_user.id):
        await message.answer("Команда только для админов.")
        return

    payload = message.text.replace("/admin_schedule_campaign", "", 1).strip()
    if "|" not in payload:
        await message.answer("Формат: /admin_schedule_campaign <campaign_id> YYYY-MM-DD HH:MM | текст")
        return

    before_text, text = [x.strip() for x in payload.split("|", 1)]
    campaign_id_str, run_at = before_text.split(" ", 1)
    campaign_id = int(campaign_id_str)
    storage.add_scheduled_message(campaign_id, "campaign", text, run_at, message.from_user.id)
    await message.answer(f"Отложенная рассылка для кампании #{campaign_id} создана.")


async def process_scheduled_messages():
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    due = storage.get_due_scheduled_messages(now)
    for item in due:
        if item["target_type"] == "all":
            user_ids = storage.get_all_user_ids()
        else:
            user_ids = storage.get_completed_user_ids(item["campaign_id"])
        await send_to_many(user_ids, item["text_content"])
        storage.mark_scheduled_done(item["id"])


async def main():
    scheduler = AsyncIOScheduler(timezone=TIMEZONE)
    scheduler.add_job(process_scheduled_messages, "interval", minutes=1)
    scheduler.start()
    await dp.start_polling(bot)


if __name__ == "__main__":
    if not BOT_TOKEN:
        raise RuntimeError("Set BOT_TOKEN in .env")
    asyncio.run(main())
