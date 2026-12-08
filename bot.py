import asyncio
import html
import os
import csv
import io
from aiogram.types import BufferedInputFile
from datetime import datetime, timedelta

import aiosqlite
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

import threading
from flask import Flask
import os

app = Flask(__name__)

@app.route('/')
def home():
    return "Bot is running!"

def run_web_server():
    port = int(os.environ.get("PORT", 8080))
    app.run(host='0.0.0.0', port=port)

threading.Thread(target=run_web_server, daemon=True).start()

BOT_TOKEN = os.getenv("BOT_TOKEN")
DB_PATH = "/data/finance.db"

CATEGORIES = {
    "expense": [
        "🍔 Еда", "🚗 Транспорт", "🏠 Жильё", "🎮 Развлечения",
        "💊 Здоровье", "👕 Одежда", "📱 Связь", "📦 Другое",
    ],
    "income": [
        "💰 Зарплата", "💻 Фриланс", "🎁 Подарки",
        "📈 Инвестиции", "📦 Другое",
    ],
}

PERIOD_LABELS = {
    "today": "сегодня", "week": "7 дней",
    "month": "30 дней", "all": "всё время",
}

router = Router()

async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                type TEXT NOT NULL CHECK (type IN ('income','expense')),
                amount INTEGER NOT NULL,
                category TEXT NOT NULL,
                comment TEXT,
                created_at TEXT NOT NULL
            )
        """)
        
        await db.execute("""
            CREATE TABLE IF NOT EXISTS fixed_expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                amount INTEGER NOT NULL
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS savings_goals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                amount INTEGER NOT NULL
            )
        """)

        try:
            await db.execute("ALTER TABLE transactions ADD COLUMN account_type TEXT DEFAULT 'card'")
        except aiosqlite.OperationalError:
            pass
        
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_user_date ON transactions (user_id, created_at)"
        )
        await db.commit()

def parse_amount(text: str) -> int | None:
    if not text:
        return None
    text = text.replace(",", ".").replace(" ", "").strip()
    try:
        v = float(text)
    except ValueError:
        return None
    if v <= 0:
        return None
    return int(round(v * 100))

def fmt(cents: int) -> str:
    return f"{cents / 100:.2f}"

def type_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="➖ Расход", callback_data="type:expense")
    kb.button(text="➕ Доход", callback_data="type:income")
    kb.adjust(2)
    return kb.as_markup()

def account_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="💳 Карта", callback_data="acc:card")
    kb.button(text="💵 Наличные", callback_data="acc:cash")
    kb.adjust(2)
    return kb.as_markup()

def categories_kb(ttype: str):
    kb = InlineKeyboardBuilder()
    for cat in CATEGORIES[ttype]:
        kb.button(text=cat, callback_data=f"cat:{cat}")
    kb.adjust(2)
    return kb.as_markup()

class TxForm(StatesGroup):
    choosing_type = State()
    choosing_account = State()
    entering_amount = State()
    choosing_category = State()
    entering_comment = State()
    
class FixedForm(StatesGroup):
    entering_name = State()
    entering_amount = State()

class GoalForm(StatesGroup):
    entering_name = State()
    entering_amount = State()

@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "👋 Привет! Я бот для учёта доходов и расходов.\n\n"
        "Команды:\n"
        "/add — добавить операцию\n"
        "/balance — текущий баланс\n"
        "/report — отчёт за период\n"
        "/history — последние операции\n"
        "/undo - удалить последнюю запись\n"
        "/export - выгрузить историю в Excel\n"
        "/fixed - обязательные платежи\n"
        "/save - сколько можно отложить\n"
        "/goals - мои цели накоплений\n"
        "/cancel — отменить текущий ввод\n"
        "/help — помощь"
    )

@router.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(
        "Как пользоваться:\n\n"
        "1. /add — выбираешь «расход» или «доход»\n"
        "2. Вводишь сумму (например 150 или 150.50)\n"
        "3. Выбираешь категорию\n"
        "4. Опционально — комментарий\n\n"
        "Аналитика:\n"
        "/balance — общий баланс\n"
        "/report — расходы/доходы по категориям\n"
        "/history — 10 последних операций"
    )

@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    if await state.get_state() is None:
        await message.answer("Нечего отменять.")
        return
    await state.clear()
    await message.answer("Отменено.")

@router.message(Command("add"))
async def cmd_add(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(TxForm.choosing_type)
    await message.answer("Что это — доход или расход?", reply_markup=type_kb())

@router.callback_query(TxForm.choosing_type, F.data.startswith("type:"))
async def cb_type(callback: CallbackQuery, state: FSMContext):
    ttype = callback.data.split(":", 1)[1]
    await state.update_data(type=ttype)
    await state.set_state(TxForm.choosing_account) # Переходим к выбору счета
    label = "расхода" if ttype == "expense" else "дохода"
    await callback.message.edit_text(f"Откуда {label}? Выбери счет:", reply_markup=account_kb())
    await callback.answer()

@router.callback_query(TxForm.choosing_account, F.data.startswith("acc:"))
async def cb_account(callback: CallbackQuery, state: FSMContext):
    acc = callback.data.split(":", 1)[1]
    await state.update_data(account_type=acc)
    await state.set_state(TxForm.entering_amount)
    
    data = await state.get_data()
    label = "расхода" if data["type"] == "expense" else "дохода"
    acc_name = "Карту" if acc == "card" else "Наличные"
    await callback.message.edit_text(f"Введи сумму {label} ({acc_name}):")
    await callback.answer()

@router.message(TxForm.entering_amount)
async def msg_amount(message: Message, state: FSMContext):
    cents = parse_amount(message.text or "")
    if cents is None:
        await message.answer("Не понял сумму. Введи положительное число, например 150 или 150.50")
        return
    data = await state.get_data()
    await state.update_data(amount=cents)
    await state.set_state(TxForm.choosing_category)
    await message.answer(
        f"Сумма: {fmt(cents)} ₽. Выбери категорию:",
        reply_markup=categories_kb(data["type"]),
    )

@router.callback_query(TxForm.choosing_category, F.data.startswith("cat:"))
async def cb_category(callback: CallbackQuery, state: FSMContext):
    category = callback.data.split(":", 1)[1]
    await state.update_data(category=category)
    await state.set_state(TxForm.entering_comment)
    kb = InlineKeyboardBuilder()
    kb.button(text="Пропустить", callback_data="skip_comment")
    await callback.message.edit_text(
        f"Категория: {category}\nДобавь комментарий или нажми «Пропустить»:",
        reply_markup=kb.as_markup(),
    )
    await callback.answer()

async def _save(user_id: int, state: FSMContext) -> dict:
    data = await state.get_data()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO transactions (user_id, type, amount, category, comment, created_at, account_type) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                user_id, data["type"], data["amount"], data["category"],
                data.get("comment"), datetime.now().isoformat(), data.get("account_type", "card")
            ),
        )
        await db.commit()
    return data

def _summary(data: dict) -> str:
    sign = "➕" if data["type"] == "income" else "➖"
    acc = data.get("account_type", "card")
    acc_icon = "💳 Карта" if acc == "card" else "💵 Наличные"
    line = f"✅ Записано: {sign} {fmt(data['amount'])} ₽ · {data['category']} ({acc_icon})"
    if data.get("comment"):
        line += f"\nКомментарий: {html.escape(data['comment'])}"
    return line

@router.callback_query(TxForm.entering_comment, F.data == "skip_comment")
async def cb_skip_comment(callback: CallbackQuery, state: FSMContext):
    data = await _save(callback.from_user.id, state)
    await state.clear()
    await callback.message.edit_text(_summary(data), parse_mode="HTML")
    await callback.answer()

@router.message(TxForm.entering_comment)
async def msg_comment(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Пришли текст комментария или нажми «Пропустить».")
        return
    await state.update_data(comment=message.text)
    data = await _save(message.from_user.id, state)
    await state.clear()
    await message.answer(_summary(data), parse_mode="HTML")

@router.message(Command("balance"))
async def cmd_balance(message: Message):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT account_type, type, COALESCE(SUM(amount), 0) FROM transactions "
            "WHERE user_id=? GROUP BY account_type, type",
            (message.from_user.id,),
        ) as cur:
            rows = await cur.fetchall()

    card_inc, card_exp, cash_inc, cash_exp = 0, 0, 0, 0
    
    for acc, ttype, amt in rows:
        if acc == 'card':
            if ttype == 'income': card_inc = amt
            else: card_exp = amt
        elif acc == 'cash':
            if ttype == 'income': cash_inc = amt
            else: cash_exp = amt

    card_bal = card_inc - card_exp
    cash_bal = cash_inc - cash_exp
    total_bal = card_bal + cash_bal

    emoji_total = "🟢" if total_bal >= 0 else "🔴"
    emoji_card = "🟢" if card_bal >= 0 else "🔴"
    emoji_cash = "🟢" if cash_bal >= 0 else "🔴"

    text = (
        f"💰 <b>Общий баланс:</b> {emoji_total} {fmt(total_bal)} ₽\n\n"
        f"💳 <b>Карта:</b> {emoji_card} {fmt(card_bal)} ₽\n"
        f"   (Доходы: {fmt(card_inc)} ₽ | Расходы: {fmt(card_exp)} ₽)\n\n"
        f"💵 <b>Наличные:</b> {emoji_cash} {fmt(cash_bal)} ₽\n"
        f"   (Доходы: {fmt(cash_inc)} ₽ | Расходы: {fmt(cash_exp)} ₽)"
    )

    await message.answer(text, parse_mode="HTML")

@router.message(Command("report"))
async def cmd_report(message: Message):
    kb = InlineKeyboardBuilder()
    kb.button(text="Сегодня", callback_data="rep:today")
    kb.button(text="7 дней", callback_data="rep:week")
    kb.button(text="30 дней", callback_data="rep:month")
    kb.button(text="Всё время", callback_data="rep:all")
    kb.adjust(2)
    await message.answer("За какой период?", reply_markup=kb.as_markup())

@router.callback_query(F.data.startswith("rep:"))
async def cb_report(callback: CallbackQuery):
    period = callback.data.split(":", 1)[1]
    now = datetime.now()
    start = None
    if period == "today":
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    elif period == "week":
        start = now - timedelta(days=7)
    elif period == "month":
        start = now - timedelta(days=30)

    user_id = callback.from_user.id
    async with aiosqlite.connect(DB_PATH) as db:
        if start:
            sql = (
                "SELECT type, category, SUM(amount) FROM transactions "
                "WHERE user_id=? AND created_at>=? GROUP BY type, category"
            )
            params = (user_id, start.isoformat())
        else:
            sql = (
                "SELECT type, category, SUM(amount) FROM transactions "
                "WHERE user_id=? GROUP BY type, category"
            )
            params = (user_id,)
        async with db.execute(sql, params) as cur:
            rows = await cur.fetchall()

    if not rows:
        await callback.message.edit_text(
            f"За период «{PERIOD_LABELS[period]}» записей нет."
        )
        await callback.answer()
        return

    expenses = sorted([r for r in rows if r[0] == "expense"], key=lambda r: -r[2])
    incomes = sorted([r for r in rows if r[0] == "income"], key=lambda r: -r[2])
    total_exp = sum(r[2] for r in expenses)
    total_inc = sum(r[2] for r in incomes)

    lines = [f"📊 <b>Отчёт за {PERIOD_LABELS[period]}</b>\n"]
    if expenses:
        lines.append(f"➖ <b>Расходы: {fmt(total_exp)} ₽</b>")
        for _, cat, amt in expenses:
            lines.append(f"   • {cat} — {fmt(amt)} ₽")
    if incomes:
        lines.append(f"\n➕ <b>Доходы: {fmt(total_inc)} ₽</b>")
        for _, cat, amt in incomes:
            lines.append(f"   • {cat} — {fmt(amt)} ₽")
    lines.append(f"\n💰 Итого: <b>{fmt(total_inc - total_exp)} ₽</b>")

    await callback.message.edit_text("\n".join(lines), parse_mode="HTML")
    await callback.answer()

@router.message(Command("history"))
async def cmd_history(message: Message):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT type, amount, category, comment, created_at, account_type FROM transactions "
            "WHERE user_id=? ORDER BY id DESC LIMIT 10",
            (message.from_user.id,),
        ) as cur:
            rows = await cur.fetchall()
    if not rows:
        await message.answer("Записей пока нет. Начни с /add")
        return
    lines = ["📜 <b>Последние 10 операций:</b>\n"]
    for t, amt, cat, comment, created_at, acc in rows:
        sign = "➕" if t == "income" else "➖"
        dt = datetime.fromisoformat(created_at).strftime("%d.%m %H:%M")
        acc_icon = "💳" if acc == "card" else "💵"
        suffix = f" — {html.escape(comment)}" if comment else ""
        lines.append(f"{sign} {fmt(amt)} ₽ · {cat} {acc_icon}{suffix} · <i>{dt}</i>")
    await message.answer("\n".join(lines), parse_mode="HTML")

@router.message(Command("undo"))
async def cmd_undo(message: Message):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, type, amount, category FROM transactions WHERE user_id=? ORDER BY id DESC LIMIT 1",
            (message.from_user.id,)
        ) as cur:
            row = await cur.fetchone()

        if not row:
            await message.answer("Нечего удалять. История пуста.")
            return

        tx_id, ttype, amt, cat = row
        # Удаляем её
        await db.execute("DELETE FROM transactions WHERE id=?", (tx_id,))
        await db.commit()

    sign = "➕" if ttype == "income" else "➖"
    await message.answer(f"🗑 Удалена последняя запись:\n{sign} {fmt(amt)} ₽ · {cat}")

@router.message(Command("export"))
async def cmd_export(message: Message):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT created_at, type, amount, category, comment, account_type FROM transactions WHERE user_id=? ORDER BY id DESC",
            (message.from_user.id,)
        ) as cur:
            rows = await cur.fetchall()

    if not rows:
        await message.answer("Нет данных для экспорта.")
        return

    output = io.StringIO()
    writer = csv.writer(output, delimiter=';')
    writer.writerow(["Дата", "Тип", "Сумма", "Категория", "Счет", "Комментарий"])

    for created_at, ttype, amount, category, comment, acc in rows:
        dt = datetime.fromisoformat(created_at).strftime("%d.%m.%Y %H:%M")
        ttype_ru = "Доход" if ttype == "income" else "Расход"
        acc_ru = "Карта" if acc == "card" else "Наличные"
        writer.writerow([dt, ttype_ru, f"{amount/100:.2f}", category, acc_ru, comment or ""])

    file_bytes = output.getvalue().encode('utf-8-sig')
    file = BufferedInputFile(file_bytes, filename="my_finance.csv")

    await message.answer_document(file, caption="📊 Ваша история операций в формате CSV (Excel)")
@router.message(Command("fixed"))
async def cmd_fixed(message: Message, state: FSMContext):
    await state.clear()
    kb = InlineKeyboardBuilder()
    kb.button(text="➕ Добавить платеж", callback_data="fixed_add")
    kb.button(text="📋 Список платежей", callback_data="fixed_list")
    kb.adjust(1)
    await message.answer(
        "💳 <b>Ежемесячные обязательные платежи</b>\nЗдесь ты можешь указать аренду, подписки, кредиты и т.д.",
        reply_markup=kb.as_markup(),
        parse_mode="HTML"
    )

@router.callback_query(F.data == "fixed_add")
async def cb_fixed_add(callback: CallbackQuery, state: FSMContext):
    await state.set_state(FixedForm.entering_name)
    await callback.message.edit_text("Как называется этот платеж? (например: Аренда, Netflix, Кредит)")
    await callback.answer()

@router.message(FixedForm.entering_name)
async def msg_fixed_name(message: Message, state: FSMContext):
    await state.update_data(name=message.text)
    await state.set_state(FixedForm.entering_amount)
    await message.answer("Введи сумму этого платежа (в рублях):")

@router.message(FixedForm.entering_amount)
async def msg_fixed_amount(message: Message, state: FSMContext):
    cents = parse_amount(message.text or "")
    if cents is None:
        await message.answer("Не понял сумму. Введи положительное число, например 1500 или 1500.50")
        return
    
    data = await state.get_data()
    name = data["name"]
    
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO fixed_expenses (user_id, name, amount) VALUES (?, ?, ?)",
            (message.from_user.id, name, cents)
        )
        await db.commit()
    
    await state.clear()
    await message.answer(f"✅ Обязательный платеж «{name}» на сумму {fmt(cents)} ₽ сохранен!")

@router.callback_query(F.data == "fixed_list")
async def cb_fixed_list(callback: CallbackQuery):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, name, amount FROM fixed_expenses WHERE user_id=?",
            (callback.from_user.id,)
        ) as cur:
            rows = await cur.fetchall()
            
    if not rows:
        await callback.message.edit_text("У тебя пока нет обязательных платежей.")
        await callback.answer()
        return
        
    kb = InlineKeyboardBuilder()
    lines = ["📋 <b>Твои обязательные платежи:</b>\n(Нажми на платеж, чтобы удалить его)\n"]
    total = 0
    for row_id, name, amount in rows:
        lines.append(f"• {name} — {fmt(amount)} ₽")
        total += amount
        kb.button(text=f"🗑 Удалить {name}", callback_data=f"fixed_del:{row_id}")
        
    lines.append(f"\n💸 <b>Итого в месяц: {fmt(total)} ₽</b>")
    kb.adjust(1)
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup(), parse_mode="HTML")
    await callback.answer()

# 👇 НОВЫЙ ОБРАБОТЧИК ДЛЯ УДАЛЕНИЯ ОБЯЗАТЕЛЬНЫХ ПЛАТЕЖЕЙ 👇
@router.callback_query(F.data.startswith("fixed_del:"))
async def cb_fixed_delete(callback: CallbackQuery):
    row_id = int(callback.data.split(":")[1])
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM fixed_expenses WHERE id=? AND user_id=?", (row_id, callback.from_user.id))
        await db.commit()
    await callback.message.edit_text("🗑 Платеж удален. Отправь /fixed, чтобы посмотреть обновленный список.")
    await callback.answer()

@router.message(Command("save"))
async def cmd_save(message: Message):
    now = datetime.now()
    start_of_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    
    async with aiosqlite.connect(DB_PATH) as db:
        # 1. Доходы
        async with db.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM transactions WHERE user_id=? AND type='income' AND created_at>=?",
            (message.from_user.id, start_of_month.isoformat())
        ) as cur:
            income = (await cur.fetchone())[0]
            
        # 2. Расходы
        async with db.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM transactions WHERE user_id=? AND type='expense' AND created_at>=?",
            (message.from_user.id, start_of_month.isoformat())
        ) as cur:
            expense = (await cur.fetchone())[0]
            
        # 3. Обязательные платежи
        async with db.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM fixed_expenses WHERE user_id=?",
            (message.from_user.id,)
        ) as cur:
            fixed = (await cur.fetchone())[0]

        # 4. Цели накоплений
        async with db.execute(
            "SELECT name, amount FROM savings_goals WHERE user_id=?",
            (message.from_user.id,)
        ) as cur:
            goals_rows = await cur.fetchall()
            
        # 5. Топ категория расходов
        async with db.execute(
            "SELECT category, SUM(amount) as s FROM transactions WHERE user_id=? AND type='expense' AND created_at>=? GROUP BY category ORDER BY s DESC LIMIT 1",
            (message.from_user.id, start_of_month.isoformat())
        ) as cur:
            top_cat_row = await cur.fetchone()

    free_money = income - expense - fixed
    total_goals = sum(amount for _, amount in goals_rows)
    money_after_goals = free_money - total_goals
    
    text = [
        "📊 <b>Анализ бюджета на текущий месяц</b>\n",
        f"➕ Доходы: {fmt(income)} ₽",
        f"➖ Переменные расходы: {fmt(expense)} ₽",
        f"💳 Обязательные платежи: {fmt(fixed)} ₽",
        "-------------------------"
    ]
    
    if income == 0:
        text.append("⚠️ У тебя пока нет записей о доходах в этом месяце. Добавь их через /add, чтобы анализ был точным!")
    elif free_money > 0:
        text.append(f"🟢 <b>Свободные средства: {fmt(free_money)} ₽</b>")
    else:
        text.append(f"🔴 <b>Дефицит бюджета: {fmt(abs(free_money))} ₽</b>")
        text.append("\n💡 <i>Совет: тебе не хватает денег. Пора урезать расходы.</i>")

    # Блок с целями
    if goals_rows:
        text.append("\n🎯 <b>Твои цели накоплений:</b>")
        for name, amount in goals_rows:
            text.append(f"   • {name}: {fmt(amount)} ₽")
        text.append(f"<b>Итого на цели: {fmt(total_goals)} ₽</b>\n")
        
        if money_after_goals >= 0:
            text.append(f"✅ После откладывания на цели у тебя останется: <b>{fmt(money_after_goals)} ₽</b> на повседневные нужды.")
        else:
            text.append(f"⚠️ <b>Внимание!</b> Твои цели превышают свободные средства на {fmt(abs(money_after_goals))} ₽. Придется урезать расходы или отложить покупку.")
        
    if top_cat_row:
        cat_name, cat_amt = top_cat_row
        text.append(f"\n📉 Больше всего в этом месяце ты потратил на категорию <b>{cat_name}</b> — {fmt(cat_amt)} ₽.")
        
    await message.answer("\n".join(text), parse_mode="HTML")

# ---------- Управление целями накоплений ----------
@router.message(Command("goals"))
async def cmd_goals(message: Message):
    kb = InlineKeyboardBuilder()
    kb.button(text="➕ Добавить цель", callback_data="goal_add")
    kb.button(text="📋 Список целей", callback_data="goal_list")
    kb.adjust(1)
    await message.answer(
        "🎯 <b>Твои цели накоплений</b>\nЗдесь ты можешь указать, на что копишь (например, Отпуск, Машина, Новый телефон).",
        reply_markup=kb.as_markup(),
        parse_mode="HTML"
    )

@router.callback_query(F.data == "goal_add")
async def cb_goal_add(callback: CallbackQuery, state: FSMContext):
    await state.set_state(GoalForm.entering_name)
    await callback.message.edit_text("На что ты копишь? (например: Отпуск, Новый телефон)")
    await callback.answer()

@router.message(GoalForm.entering_name)
async def msg_goal_name(message: Message, state: FSMContext):
    await state.update_data(name=message.text)
    await state.set_state(GoalForm.entering_amount)
    await message.answer("Сколько денег планируешь отложить на это в этом месяце? (в рублях):")

@router.message(GoalForm.entering_amount)
async def msg_goal_amount(message: Message, state: FSMContext):
    cents = parse_amount(message.text or "")
    if cents is None:
        await message.answer("Не понял сумму. Введи положительное число:")
        return
    
    data = await state.get_data()
    name = data["name"]
    
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO savings_goals (user_id, name, amount) VALUES (?, ?, ?)",
            (message.from_user.id, name, cents)
        )
        await db.commit()
    
    await state.clear()
    await message.answer(f"✅ Цель «{name}» на сумму {fmt(cents)} ₽ добавлена!")

@router.callback_query(F.data == "goal_list")
async def cb_goal_list(callback: CallbackQuery):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, name, amount FROM savings_goals WHERE user_id=?",
            (callback.from_user.id,)
        ) as cur:
            rows = await cur.fetchall()
            
    if not rows:
        await callback.message.edit_text("У тебя пока нет целей. Нажми /goals -> Добавить цель.")
        await callback.answer()
        return
        
    kb = InlineKeyboardBuilder()
    lines = ["🎯 <b>Твои цели:</b>\n(Нажми на цель, чтобы удалить её)\n"]
    total = 0
    for row_id, name, amount in rows:
        lines.append(f"• {name} — {fmt(amount)} ₽")
        total += amount
        kb.button(text=f"🗑 Удалить {name}", callback_data=f"goal_del:{row_id}")
        
    lines.append(f"\n💰 <b>Итого на цели: {fmt(total)} ₽</b>")
    kb.adjust(1)
    await callback.message.edit_text("\n".join(lines), reply_markup=kb.as_markup(), parse_mode="HTML")
    await callback.answer()

@router.callback_query(F.data.startswith("goal_del:"))
async def cb_goal_delete(callback: CallbackQuery):
    row_id = int(callback.data.split(":")[1])
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM savings_goals WHERE id=? AND user_id=?", (row_id, callback.from_user.id))
        await db.commit()
    await callback.message.edit_text("🗑 Цель удалена. Отправь /goals, чтобы посмотреть обновленный список.")
    await callback.answer()

async def main():
    await init_db()
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    print("Bot started")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
