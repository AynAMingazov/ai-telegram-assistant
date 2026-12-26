"""Telegram entry point (aiogram 3) with L2 deterministic policy contour."""
from __future__ import annotations

import asyncio
import logging
import os
from collections import defaultdict

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import Message

from assistant.booking import BookingDraft
from assistant.catalog import Catalog
from assistant.llm import LLMClient, RU_SERVICE_NAMES
from assistant.storage import RequestStore

logging.basicConfig(level=logging.INFO)

catalog = Catalog.load(os.environ.get("CATALOG_PATH", "services.example.json"))
llm = LLMClient(catalog)
store = RequestStore(os.environ.get("DB_PATH", "requests.db"))
MANAGER_CHAT_ID = int(os.environ["MANAGER_CHAT_ID"])

history: dict[int, list[dict]] = defaultdict(list)
drafts: dict[int, BookingDraft] = defaultdict(BookingDraft)

dp = Dispatcher()

FIELD_NAMES = {
    "service": "услуга",
    "name": "имя",
    "phone": "телефон",
    "car": "модель авто",
    "time": "желаемое время",
}


@dp.message(CommandStart())
async def start(message: Message) -> None:
    history.pop(message.from_user.id, None)
    drafts.pop(message.from_user.id, None)
    await message.answer("Здравствуйте! Подскажу по услугам и ценам автосервиса и помогу записаться.")


@dp.message(F.text)
async def on_text(message: Message, bot: Bot) -> None:
    uid = message.from_user.id
    user_text = (message.text or "")[:1000]
    history[uid].append({"role": "user", "content": user_text})
    draft = drafts[uid]

    result = await llm.answer(history[uid], draft.to_dict())
    reply = result["reply"]

    if result["intent"] == "booking":
        problems = draft.update(result["booking"])
        if draft.car and not catalog.is_vehicle_supported(draft.car):
            reply = "К сожалению, мы не обслуживаем данный тип автомобиля."
            draft.car = None
        elif draft.service and not catalog.by_code(draft.service):
            draft.service = None
        if "phone" in problems:
            reply += "\nПроверьте номер телефона, например: +7 900 123-45-67."
        if draft.is_complete():
            service = catalog.by_code(draft.service)
            ru_name = RU_SERVICE_NAMES.get(service.code, service.name)
            req_id = store.add(uid, "booking", draft.to_dict())
            reply = (
                f"Заявка #{req_id} создана: {ru_name} (от {service.price_from} руб.), "
                f"{draft.car}, {draft.time}. Менеджер позвонит на {draft.phone} для подтверждения времени."
            )
            await bot.send_message(MANAGER_CHAT_ID, f"New booking #{req_id}\n{draft.to_dict()}\n@{message.from_user.username}")
            drafts.pop(uid, None)
        elif draft.missing():
            reply += "\n(Необходимо уточнить: " + ", ".join(FIELD_NAMES[f] for f in draft.missing()) + ")"

    elif result["intent"] == "escalate":
        req_id = store.add(uid, "escalation", {"text": user_text, "reason": result["escalation_reason"]})
        await bot.send_message(
            MANAGER_CHAT_ID,
            f"Escalation #{req_id} from @{message.from_user.username} (id {uid})\n"
            f"Reason: {result['escalation_reason']}\nMessage: {user_text}",
        )

    history[uid].append({"role": "assistant", "content": reply})
    await message.answer(reply)


async def main() -> None:
    bot = Bot(os.environ["TELEGRAM_BOT_TOKEN"])
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
