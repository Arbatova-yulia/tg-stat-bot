import os
import asyncio
from datetime import datetime

import aiosqlite
from aiogram import Bot, Dispatcher, F
from aiogram.types import Message
from aiogram.filters import Command

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))

DB_PATH = "bot.db"
STARTED_AT = "2025-12-15"
DEFAULT_CHAT_PERCENT = 15.0

dp = Dispatcher()


# ---------- helpers ----------
def rub_to_kop(rub: float) -> int:
    return int(round(rub * 100))


def kop_to_rub_str(kop: int) -> str:
    rub = kop / 100.0
    s = f"{rub:,.2f}".replace(",", " ")
    if s.endswith(".00"):
        s = s[:-3]
    return f"{s}₽"


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript("""
        PRAGMA journal_mode=WAL;

        CREATE TABLE IF NOT EXISTS chats(
            chat_id INTEGER PRIMARY KEY,
            title TEXT,
            chat_type TEXT NOT NULL,         -- group/supergroup/private/channel
            percent REAL NOT NULL DEFAULT 15.0,
            started_at TEXT NOT NULL
        );

        -- сделки/поступления: фиксируем % и долю НА МОМЕНТ СДЕЛКИ
        CREATE TABLE IF NOT EXISTS income(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,         -- копейки
            applied_percent REAL NOT NULL,   -- процент на момент сделки
            chat_share INTEGER NOT NULL,     -- начислено в "ожидаем" (копейки)
            note TEXT,
            created_at TEXT NOT NULL
        );

        -- выплаты: только вручную
        CREATE TABLE IF NOT EXISTS payouts(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,         -- копейки
            note TEXT,
            created_at TEXT NOT NULL
        );
        """)
        await db.commit()


async def ensure_chat(db, chat_id: int, title: str, chat_type: str):
    await db.execute("""
        INSERT OR IGNORE INTO chats(chat_id, title, chat_type, percent, started_at)
        VALUES(?, ?, ?, ?, ?)
    """, (chat_id, title, chat_type, DEFAULT_CHAT_PERCENT, STARTED_AT))
    await db.execute("UPDATE chats SET title=?, chat_type=? WHERE chat_id=?", (title, chat_type, chat_id))
    await db.commit()


async def get_chat_percent(db, chat_id: int) -> float:
    cur = await db.execute("SELECT percent FROM chats WHERE chat_id=?", (chat_id,))
    row = await cur.fetchone()
    return float(row[0]) if row else DEFAULT_CHAT_PERCENT


async def set_chat_percent(db, chat_id: int, percent: float):
    await db.execute("UPDATE chats SET percent=? WHERE chat_id=?", (percent, chat_id))
    await db.commit()


async def list_groups(db):
    cur = await db.execute("""
        SELECT chat_id, COALESCE(title,'(без названия)') as title, percent
        FROM chats
        WHERE chat_type IN ('group','supergroup')
        ORDER BY title
    """)
    return await cur.fetchall()


async def list_channels(db):
    cur = await db.execute("""
        SELECT chat_id, COALESCE(title,'(без названия)') as title
        FROM chats
        WHERE chat_type = 'channel'
        ORDER BY title
    """)
    return await cur.fetchall()


async def stats_for_chat(db, chat_id: int) -> dict:
    cur = await db.execute("SELECT COALESCE(SUM(amount),0) FROM income WHERE chat_id=?", (chat_id,))
    total_income = int((await cur.fetchone())[0])

    cur = await db.execute("SELECT COALESCE(SUM(chat_share),0) FROM income WHERE chat_id=?", (chat_id,))
    accrued = int((await cur.fetchone())[0])

    cur = await db.execute("SELECT COALESCE(SUM(amount),0) FROM payouts WHERE chat_id=?", (chat_id,))
    paid = int((await cur.fetchone())[0])

    expected = max(accrued - paid, 0)
    to_pay = expected

    percent_current = await get_chat_percent(db, chat_id)

    return {
        "percent_current": percent_current,
        "expected": expected,
        "to_pay": to_pay,
        "paid": paid,
        "total_income": total_income,
    }


async def save_income(db, chat_id: int, amount_kop: int, note: str | None):
    p = await get_chat_percent(db, chat_id)
    chat_share = int(round(amount_kop * (p / 100.0)))
    await db.execute(
        "INSERT INTO income(chat_id, amount, applied_percent, chat_share, note, created_at) VALUES(?,?,?,?,?,?)",
        (chat_id, amount_kop, p, chat_share, note, datetime.now().isoformat(timespec="seconds"))
    )
    await db.commit()
    return p, chat_share


# ---------- commands ----------
@dp.message(Command("start"))
async def start(message: Message):
    title = message.chat.title or "чат"
    async with aiosqlite.connect(DB_PATH) as db:
        await ensure_chat(db, message.chat.id, title, message.chat.type)

    await message.answer(
        "Я бот статистики 📊\n\n"
        "В группе:\n"
        "• /stats — статистика группы\n"
        "• /income 1000 — добавить поступление (₽)\n"
        "• /payout 500 — добавить выплату (₽)\n\n"
        "В личке:\n"
        "• /setpercent <id_группы> <процент> — поменять % группы (без пересчёта старых сделок)\n"
        "• /groups — список групп\n"
        "• /channels — список каналов\n"
        "• /broadcastc текст — рассылка во все каналы (админ)\n\n"
        "Регистрация канала:\n"
        "• перешли мне в личку любой пост из канала\n"
        "• или напиши /register в канале (где я админ)\n"
    )


@dp.message(Command("stats"))
async def stats_cmd(message: Message):
    if message.chat.type not in ("group", "supergroup"):
        return await message.answer("Статистика считается для групп/супергрупп 🙂")

    title = message.chat.title or "чат"
    async with aiosqlite.connect(DB_PATH) as db:
        await ensure_chat(db, message.chat.id, title, message.chat.type)
        st = await stats_for_chat(db, message.chat.id)

    await message.answer(
        f"📆 Начало работы: {STARTED_AT}\n\n"
        f"📊 Статистика:\n\n"
        f"⚖️ Процент чата (текущий): {st['percent_current']:.1f}%\n"
        f"📲 Ожидаем: {kop_to_rub_str(st['expected'])}\n"
        f"💳 К выплате: {kop_to_rub_str(st['to_pay'])}\n"
        f"✅ Выплачено: {kop_to_rub_str(st['paid'])}\n"
        f"💴 Общая сумма: {kop_to_rub_str(st['total_income'])}"
    )


@dp.message(Command("income"))
async def income_cmd(message: Message):
    if message.chat.type not in ("group", "supergroup"):
        return await message.answer("Поступления добавляются в группе/супергруппе 🙂")

    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 2:
        return await message.answer("Формат: /income 1000 (сумма в ₽)")

    try:
        amount_rub = float(parts[1].replace(",", "."))
        if amount_rub < 0:
            raise ValueError
    except ValueError:
        return await message.answer("Сумма должна быть числом. Пример: /income 1000")

    note = parts[2] if len(parts) == 3 else None
    title = message.chat.title or "чат"

    async with aiosqlite.connect(DB_PATH) as db:
        await ensure_chat(db, message.chat.id, title, message.chat.type)
        p, chat_share = await save_income(db, message.chat.id, rub_to_kop(amount_rub), note)
        st = await stats_for_chat(db, message.chat.id)

    await message.answer(
        f"💴 Поступление добавлено: {amount_rub:g}₽\n"
        f"⚖️ Процент сделки: {p:.1f}%\n"
        f"📲 В ожидание начислено: {kop_to_rub_str(chat_share)}\n\n"
        f"📊 Теперь ожидаем: {kop_to_rub_str(st['expected'])}"
    )


@dp.message(Command("payout"))
async def payout_cmd(message: Message):
    if message.chat.type not in ("group", "supergroup"):
        return await message.answer("Выплаты добавляются в группе/супергруппе 🙂")

    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 2:
        return await message.answer("Формат: /payout 500 (сумма в ₽)")

    try:
        amount_rub = float(parts[1].replace(",", "."))
        if amount_rub < 0:
            raise ValueError
    except ValueError:
        return await message.answer("Сумма должна быть числом. Пример: /payout 500")

    note = parts[2] if len(parts) == 3 else None
    title = message.chat.title or "чат"

    async with aiosqlite.connect(DB_PATH) as db:
        await ensure_chat(db, message.chat.id, title, message.chat.type)
        await db.execute(
            "INSERT INTO payouts(chat_id, amount, note, created_at) VALUES(?,?,?,?)",
            (message.chat.id, rub_to_kop(amount_rub), note, datetime.now().isoformat(timespec="seconds"))
        )
        await db.commit()
        st = await stats_for_chat(db, message.chat.id)

    await message.answer(
        f"✅ Выплата добавлена: {amount_rub:g}₽\n"
        f"📲 Теперь ожидаем: {kop_to_rub_str(st['expected'])}"
    )


@dp.message(Command("register"))
async def register_cmd(message: Message):
    title = message.chat.title or "(канал)"
    async with aiosqlite.connect(DB_PATH) as db:
        await ensure_chat(db, message.chat.id, title, message.chat.type)

    if message.chat.type == "channel":
        await message.answer("✅ Канал зарегистрирован для рассылок.")
    else:
        await message.answer("Для каналов: добавь меня админом в канал и напиши там /register или перешли пост из канала мне в личку.")


@dp.message(Command("groups"))
async def groups_cmd(message: Message):
    if message.chat.type != "private":
        return await message.answer("Команда работает в личке 🙂")

    async with aiosqlite.connect(DB_PATH) as db:
        rows = await list_groups(db)

    if not rows:
        return await message.answer("Пока нет групп. Добавь бота в группу и напиши там /start или любое сообщение.")

    text = "📌 Группы:\n" + "\n".join([f"• {title} — {p:.1f}% (id: {cid})" for cid, title, p in rows])
    await message.answer(text)


@dp.message(Command("setpercent"))
async def setpercent_cmd(message: Message):
    if message.chat.type != "private":
        return await message.answer("Менять % нужно в личке 🙂")

    parts = (message.text or "").split()
    if len(parts) != 3:
        return await message.answer("Формат: /setpercent <id_группы> <процент>\nПример: /setpercent -1001234567890 15")

    try:
        chat_id = int(parts[1])
        p = float(parts[2].replace(",", "."))
        if not (0 <= p <= 100):
            raise ValueError
    except ValueError:
        return await message.answer("Проверь id и процент. Процент 0..100. Пример: /setpercent -1001234567890 15")

    async with aiosqlite.connect(DB_PATH) as db:
        await set_chat_percent(db, chat_id, p)

        cur = await db.execute("SELECT COALESCE(title,'(без названия)') FROM chats WHERE chat_id=?", (chat_id,))
        row = await cur.fetchone()
        title = row[0] if row else str(chat_id)

    await message.answer(f"✅ Готово! В группе «{title}» теперь {p:.1f}%.\nСтарые сделки НЕ пересчитаны.")


@dp.message(Command("channels"))
async def channels_cmd(message: Message):
    if message.chat.type != "private":
        return await message.answer("Команда работает в личке 🙂")

    async with aiosqlite.connect(DB_PATH) as db:
        rows = await list_channels(db)

    if not rows:
        return await message.answer(
            "Каналов пока нет.\n\n"
            "Как добавить:\n"
            "1) Добавь бота в канал админом (с правом публиковать)\n"
            "2) Перешли мне любой пост из канала в личку ИЛИ напиши /register в канале"
        )

    text = "📣 Каналы:\n" + "\n".join([f"• {title} (id: {cid})" for cid, title in rows])
    await message.answer(text)


@dp.message(Command("broadcastc"))
async def broadcast_channels_cmd(message: Message):
    if message.chat.type != "private":
        return await message.answer("Рассылку запускай из лички 🙂")
    if ADMIN_ID == 0 or (message.from_user and message.from_user.id != ADMIN_ID):
        return await message.answer("⛔️ Рассылка доступна только админу.")

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        return await message.answer("Формат: /broadcastc текст_рассылки")

    text = parts[1]

    async with aiosqlite.connect(DB_PATH) as db:
        channels = await list_channels(db)

    if not channels:
        return await message.answer("Нет зарегистрированных каналов. Добавь канал через /channels (инструкция).")

    sent, failed = 0, 0
    for cid, _title in channels:
        try:
            await message.bot.send_message(cid, text)
            sent += 1
            await asyncio.sleep(0.05)
        except Exception:
            failed += 1

    await message.answer(f"📣 Рассылка по каналам завершена.\n✅ Отправлено: {sent}\n⚠️ Ошибок: {failed}")


# регистрация канала через пересланный пост в личку
@dp.message(F.chat.type == "private")
async def private_forward_register(message: Message):
    fchat = message.forward_from_chat
    if fchat and fchat.type == "channel":
        async with aiosqlite.connect(DB_PATH) as db:
            await ensure_chat(db, fchat.id, fchat.title or "(канал)", "channel")
        return await message.answer(f"✅ Канал «{fchat.title or '(канал)'}» зарегистрирован для рассылок.")


# auto-save chats
@dp.message()
async def catch_all(message: Message):
    title = message.chat.title or "чат"
    async with aiosqlite.connect(DB_PATH) as db:
        await ensure_chat(db, message.chat.id, title, message.chat.type)


async def main():
    if not BOT_TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN. Пример: BOT_TOKEN=123:ABC")
    await init_db()
    bot = Bot(BOT_TOKEN)
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
