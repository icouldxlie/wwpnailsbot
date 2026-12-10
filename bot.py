"""
WWP nail studio — два Telegram-бота в одной программе.

@wwpnailsbot (клиенты)
  «💅 Открыть приложение» — запись; «📋 Мои записи» — посмотреть, отменить, перенести.
  Напоминания приходят за день и за 2 часа до визита.

@wwpnails_admin_bot (команда: 💅 мастер / 🛡 админ)
  Новые записи приходят с кнопками ✅ Подтвердить / ❌ Отклонить. Каждый день в 9:00 — сводка.
  /today                         — записи на сегодня
  /bookings                      — все ближайшие записи
  /schedule                      — рабочий график
  /day 2026-12-28 10:00-18:00    — добавить рабочий день (или поменять часы)
  /dayoff 2026-12-28             — сделать день выходным
  /block 2026-12-12 14:00        — закрыть окошко (например, личные дела)
  /unblock 2026-12-12 14:00      — открыть окошко обратно
  /free 2026-12-12 14:00         — удалить запись в это время
  /team                          — команда: роли и доступ (только админ)

График и занятые окошки бот публикует в busy.json на GitHub и передаёт в ссылке
на приложение — поэтому клиенты всегда видят актуальное свободное время.
"""
import asyncio
import base64
import html
import json
import logging
import os
import ssl
import uuid
from datetime import datetime, timedelta
from urllib.parse import urlencode

import aiohttp
import certifi
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import (CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton,
                           MenuButtonDefault, Message, ReplyKeyboardMarkup, WebAppInfo)
from dotenv import load_dotenv

HERE = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(HERE, ".env")
BOOKINGS_PATH = os.path.join(HERE, "bookings.json")
SCHEDULE_PATH = os.path.join(HERE, "schedule.json")
STATE_PATH = os.path.join(HERE, "state.json")
TEAM_PATH = os.path.join(HERE, "team.json")
load_dotenv(ENV_PATH)

GITHUB_REPO = "icouldxlie/wwpnailsbot"
WEBAPP_URL = os.environ.get("WEBAPP_URL", "https://icouldxlie.github.io/wwpnailsbot/")
MASTER_NAME = os.environ.get("MASTER_NAME", "Вера")
PROCEDURE_HOURS = 2          # сколько длится маникюр
DIGEST_HOUR = 9              # во сколько присылать утреннюю сводку
DEFAULT_SCHEDULE = {         # график на декабрь (дальше меняется командами /day и /dayoff)
    "2026-12-02": ["12:00", "20:00"], "2026-12-05": ["10:00", "20:00"], "2026-12-06": ["10:00", "20:00"],
    "2026-12-08": ["12:00", "20:00"], "2026-12-11": ["12:00", "20:00"], "2026-12-12": ["10:00", "18:00"],
    "2026-12-16": ["12:00", "20:00"], "2026-12-17": ["12:00", "20:00"], "2026-12-20": ["10:00", "18:00"],
    "2026-12-23": ["16:00", "21:00"],
}
ROLES = {"admin": "🛡 Админ", "master": "💅 Мастер"}
MOODS = {"silence": "☁️ хочет посидеть в тишине", "talk": "🌸 хочет поговорить с мастером"}
WD = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
MON = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
       "сентября", "октября", "ноября", "декабря"]
MY_BUTTON = "📋 Мои записи"
e = html.escape


# ---------- настройки и файлы ----------
def save_env(key: str, value: str):
    """Записывает или заменяет строку KEY=value в .env."""
    try:
        with open(ENV_PATH, encoding="utf-8") as f:
            lines = [l for l in f.read().splitlines() if l and not l.startswith(key + "=")]
    except FileNotFoundError:
        lines = []
    lines.append(f"{key}={value}")
    with open(ENV_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def ask(key: str, prompt: str) -> str:
    value = os.environ.get(key, "").strip()
    if not value:
        value = input(prompt).strip()
        save_env(key, value)
    return value


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


BOT_TOKEN = ask("BOT_TOKEN", "1/3 Вставьте токен бота @wwpnailsbot и нажмите Enter: ")
ADMIN_BOT_TOKEN = ask("ADMIN_BOT_TOKEN", "2/3 Вставьте токен бота уведомлений @wwpnails_admin_bot и нажмите Enter: ")
GITHUB_TOKEN = ask("GITHUB_TOKEN", "3/3 Вставьте ключ GitHub (github_pat_...) и нажмите Enter: ")


def load_team() -> dict:
    """Команда студии: {telegram_id: "admin" | "master"}."""
    data = read_json(TEAM_PATH, None)
    if data is not None:
        return {int(k): v for k, v in data.items()}
    old = (os.environ.get("ADMIN_IDS", "") + "," + os.environ.get("ADMIN_ID", "")).split(",")
    return {int(x): "admin" for x in old if x.strip().isdigit()}


def save_team():
    write_json(TEAM_PATH, {str(k): v for k, v in TEAM.items()})


TEAM = load_team()
save_team()

logging.basicConfig(level=logging.INFO)
bot = Bot(BOT_TOKEN)              # клиентский бот
admin_bot = Bot(ADMIN_BOT_TOKEN)  # бот команды
dp = Dispatcher()
admin_dp = Dispatcher()


# ---------- график ----------
def load_schedule() -> dict:
    s = read_json(SCHEDULE_PATH, None)
    if s is None:
        s = {"days": dict(DEFAULT_SCHEDULE), "blocked": []}
        write_json(SCHEDULE_PATH, s)
    return s


def to_min(t: str) -> int:
    return int(t[:2]) * 60 + int(t[3:5])


def hm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def parse_slot(slot: str) -> datetime:
    return datetime.strptime(slot, "%Y-%m-%dT%H:%M")


def day_starts(ds: str) -> list:
    h = load_schedule()["days"].get(ds)
    if not h:
        return []
    out, m = [], to_min(h[0])
    while m + PROCEDURE_HOURS * 60 <= to_min(h[1]):
        out.append(hm(m))
        m += PROCEDURE_HOURS * 60
    return out


def label(slot: str) -> str:
    d = parse_slot(slot)
    end = hm(d.hour * 60 + d.minute + PROCEDURE_HOURS * 60)
    return f"{WD[d.weekday()]}, {d.day} {MON[d.month - 1]} · {slot[11:]}–{end}"


def day_label(ds: str) -> str:
    d = datetime.strptime(ds, "%Y-%m-%d")
    return f"{WD[d.weekday()]}, {d.day} {MON[d.month - 1]}"


# ---------- записи ----------
def load_bookings() -> list:
    return read_json(BOOKINGS_PATH, [])


def save_bookings(items: list):
    write_json(BOOKINGS_PATH, items)


def find_booking(bid: str):
    return next((b for b in load_bookings() if b.get("id") == bid), None)


def update_booking(bid: str, **changes):
    items = load_bookings()
    for b in items:
        if b.get("id") == bid:
            b.update(changes)
    save_bookings(items)


def remove_booking(bid: str):
    save_bookings([b for b in load_bookings() if b.get("id") != bid])


def upcoming(user_id=None) -> list:
    now = datetime.now().strftime("%Y-%m-%dT%H:%M")
    items = [b for b in load_bookings() if b["slot"] >= now and (user_id is None or b.get("user_id") == user_id)]
    return sorted(items, key=lambda b: b["slot"])


def busy_slots(exclude_id=None) -> set:
    taken = {b["slot"] for b in upcoming() if b.get("id") != exclude_id}
    return taken | set(load_schedule()["blocked"])


def free_starts(ds: str, exclude_id=None) -> list:
    busy, soon = busy_slots(exclude_id), datetime.now() + timedelta(hours=1)
    return [t for t in day_starts(ds) if f"{ds}T{t}" not in busy and parse_slot(f"{ds}T{t}") > soon]


def free_days(exclude_id=None) -> list:
    today = datetime.now().strftime("%Y-%m-%d")
    return [d for d in sorted(load_schedule()["days"]) if d >= today and free_starts(d, exclude_id)]


def reminder_flags(slot: str) -> dict:
    """Если до визита уже меньше суток / 2 часов — соответствующее напоминание не нужно."""
    left = parse_slot(slot) - datetime.now()
    return {"r24": left < timedelta(hours=26), "r2": left < timedelta(hours=3)}


# ---------- публикация графика для приложения ----------
def public_state() -> dict:
    today = datetime.now().strftime("%Y-%m-%d")
    days = {d: h for d, h in load_schedule()["days"].items() if d >= today}
    return {"busy": sorted(busy_slots()), "schedule": days}


async def publish_busy():
    """Записывает график и занятые окошки в busy.json на GitHub, чтобы их видели все клиенты."""
    st = public_state()
    body = json.dumps({**st, "updated": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False)
    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/busy.json"
    headers = {"Authorization": f"Bearer {GITHUB_TOKEN}", "Accept": "application/vnd.github+json"}
    try:
        ctx = ssl.create_default_context(cafile=certifi.where())   # сертификаты для Python на Mac
        async with aiohttp.ClientSession(headers=headers, connector=aiohttp.TCPConnector(ssl=ctx)) as s:
            async with s.get(url) as r:
                sha = (await r.json()).get("sha") if r.status == 200 else None
            payload = {"message": "Обновить график и занятые окошки",
                       "content": base64.b64encode(body.encode()).decode()}
            if sha:
                payload["sha"] = sha
            async with s.put(url, json=payload) as r:
                if r.status not in (200, 201):
                    logging.warning("GitHub: не удалось обновить busy.json (%s): %s", r.status, await r.text())
                else:
                    logging.info("busy.json обновлён")
    except Exception as ex:  # noqa: BLE001 — запись не должна падать из-за GitHub
        logging.warning("GitHub недоступен: %s", ex)


def app_keyboard() -> ReplyKeyboardMarkup:
    # Ссылка несёт актуальный график и занятые окошки (на случай, если GitHub недоступен).
    # Именно reply-кнопка: только с неё приложение может вернуть заявку боту (sendData).
    st = public_state()
    params = {"s": ",".join(f"{d}_{h[0]}-{h[1]}" for d, h in sorted(st["schedule"].items())),
              "u": datetime.now().strftime("%Y%m%d%H%M%S")}   # когда данные в ссылке были свежими
    if st["busy"]:
        params["busy"] = ",".join(st["busy"])
    url = WEBAPP_URL + "?" + urlencode(params, safe=",:_-")
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="💅 Открыть приложение", web_app=WebAppInfo(url=url))],
                  [KeyboardButton(text=MY_BUTTON)]],
        resize_keyboard=True,
    )


# ---------- тексты и кнопки ----------
def client_line(b: dict) -> str:
    who = b.get("who", "")
    if who.startswith("@"):
        return e(who)
    return f'<a href="tg://user?id={b["user_id"]}">{e(who)}</a> (без юзернейма)'


def booking_text(b: dict, title: str) -> str:
    day, _, hours = b["when"].partition(" · ")
    status = "✅ подтверждена" if b.get("status") == "confirmed" else "⏳ ждёт подтверждения"
    lines = [f"{title}\n",
             f"📅 Дата: <b>{e(day)}</b>",
             f"🕐 Время: <b>{e(hours)}</b>",
             f"👤 Клиент: {client_line(b)}\n"]
    lines += [f"💅 {e(i)}" for i in b.get("items", []) if not i.startswith("Атмосфера")]
    if b.get("mood") in MOODS:
        lines.append(f"Атмосфера: {MOODS[b['mood']]}")
    if b.get("total_text"):
        lines.append(f"Итого: <b>{e(b['total_text'])}</b>")
    lines.append(f"Комментарий: {e(b.get('comment') or '—')}")
    lines.append(f"Статус: {status}\n")
    lines.append(f'<a href="tg://user?id={b["user_id"]}">✉️ Написать клиенту</a>')
    return "\n".join(lines)


def team_kb(b: dict) -> InlineKeyboardMarkup:
    if b.get("status") == "confirmed":
        row = [InlineKeyboardButton(text="❌ Отменить запись", callback_data=f"tm:cancel:{b['id']}")]
    else:
        row = [InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"tm:ok:{b['id']}"),
               InlineKeyboardButton(text="❌ Отклонить", callback_data=f"tm:no:{b['id']}")]
    return InlineKeyboardMarkup(inline_keyboard=[row])


def my_kb(b: dict) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔁 Перенести", callback_data=f"my:move:{b['id']}"),
        InlineKeyboardButton(text="❌ Отменить", callback_data=f"my:cancel:{b['id']}"),
    ]])


def my_text(b: dict) -> str:
    status = "✅ подтверждена мастером" if b.get("status") == "confirmed" else "⏳ ждёт подтверждения мастера"
    items = "\n".join(f"• {i}" for i in b.get("items", []))
    total = f"Итого: {b['total_text']}\n" if b.get("total_text") else ""
    return f"🗓 {b['when']}\n{items}\n{total}{status}"


async def notify_team(text: str, roles=("admin", "master"), **kwargs):
    """Отправляет сообщение команде (по умолчанию — и мастерам, и админам)."""
    targets = [uid for uid, r in TEAM.items() if r in roles]
    if not targets:
        logging.warning("В боте команды ещё никого нет — нажмите там /start.")
    for uid in targets:
        try:
            await admin_bot.send_message(uid, text, parse_mode="HTML", **kwargs)
        except Exception as ex:  # noqa: BLE001
            logging.warning("Не удалось отправить сообщение %s: %s", uid, ex)


async def tell_client(user_id: int, text: str, **kwargs):
    try:
        await bot.send_message(user_id, text, **kwargs)
    except Exception as ex:  # noqa: BLE001
        logging.warning("Не удалось написать клиенту %s: %s", user_id, ex)


# ---------- клиентский бот ----------
@dp.message(CommandStart())
async def start(message: Message):
    await message.answer(
        "Добро пожаловать в WWP nail studio 🤍\n\n"
        f"Здесь можно записаться к мастеру {MASTER_NAME} на маникюр 💅\n"
        "А во время процедуры — расклад Таро или разбор матрицы судьбы, "
        "натальной карты, чакр в подарок 🔮\n\n"
        "💅 Открыть приложение — записаться\n"
        f"{MY_BUTTON} — посмотреть, перенести или отменить запись",
        reply_markup=app_keyboard(),
    )


@dp.message(F.web_app_data)
async def on_order(message: Message):
    try:
        data = json.loads(message.web_app_data.data)
        slot = data["slot"]
        parse_slot(slot)
    except (json.JSONDecodeError, KeyError, ValueError):
        await message.answer("Не получилось прочитать заявку, попробуйте ещё раз 🙏", reply_markup=app_keyboard())
        return

    ds, t = slot.split("T")
    if t not in free_starts(ds):
        await message.answer(
            "Ой, это время уже занято или недоступно 😔 Откройте приложение и выберите другое окошко.",
            reply_markup=app_keyboard(),
        )
        return

    u = message.from_user
    total = data.get("total")
    b = {
        "id": uuid.uuid4().hex[:8],
        "slot": slot,
        "when": label(slot),
        "user_id": u.id,
        "who": f"@{u.username}" if u.username else u.full_name,
        "items": data.get("items", []),
        "mood": data.get("mood"),
        "total_text": f"{total:,} ₽".replace(",", " ") if total else "уточнит мастер",
        "comment": (data.get("comment") or "")[:500],
        "status": "pending",
        "created": datetime.now().isoformat(timespec="seconds"),
        **reminder_flags(slot),
    }
    save_bookings(load_bookings() + [b])

    await message.answer(
        "Заявка отправлена мастеру 🤍\n\n" + my_text(b) +
        "\n\nКак только мастер подтвердит запись, я сразу напишу. "
        f"Перенести или отменить можно в «{MY_BUTTON}».",
        reply_markup=app_keyboard(),
    )
    await notify_team(booking_text(b, "🆕 <b>Новая запись</b>"), reply_markup=team_kb(b))
    await publish_busy()


@dp.message(Command("my"))
@dp.message(F.text == MY_BUTTON)
async def my_bookings(message: Message):
    items = upcoming(message.from_user.id)
    if not items:
        await message.answer("У вас пока нет записей. Нажмите «💅 Открыть приложение», чтобы записаться 🤍",
                             reply_markup=app_keyboard())
        return
    await message.answer("Ваши записи:", reply_markup=app_keyboard())
    for b in items:
        await message.answer(my_text(b), reply_markup=my_kb(b))


def own_booking(call: CallbackQuery, bid: str):
    b = find_booking(bid)
    return b if b and b.get("user_id") == call.from_user.id else None


@dp.callback_query(F.data.startswith("my:"))
async def on_my(call: CallbackQuery):
    _, action, bid = call.data.split(":", 2)
    b = own_booking(call, bid)
    if not b:
        await call.answer("Эта запись уже не активна", show_alert=True)
        return
    if action == "cancel":
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Да, отменить", callback_data=f"my:cancelok:{bid}"),
            InlineKeyboardButton(text="Нет", callback_data=f"my:back:{bid}"),
        ]])
        await call.message.edit_text(my_text(b) + "\n\nТочно отменить запись?", reply_markup=kb)
    elif action == "cancelok":
        remove_booking(bid)
        await call.message.edit_text(f"Запись на {b['when']} отменена.\nБудем рады видеть вас в другой раз 🤍")
        await notify_team(booking_text(b, "❌ <b>Клиент отменил запись</b>") + "\n\nОкошко снова свободно.")
        await publish_busy()
    elif action == "back":
        await call.message.edit_text(my_text(b), reply_markup=my_kb(b))
    elif action == "move":
        days = free_days(exclude_id=bid)[:12]
        if not days:
            await call.answer("Свободных окошек пока нет 😔", show_alert=True)
            return
        rows = [[InlineKeyboardButton(text=day_label(d), callback_data=f"mv:d:{bid}:{d}")
                 for d in days[i:i + 2]] for i in range(0, len(days), 2)]
        rows.append([InlineKeyboardButton(text="← Назад", callback_data=f"my:back:{bid}")])
        await call.message.edit_text(f"Сейчас: {b['when']}\n\nВыберите новый день:",
                                     reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await call.answer()


@dp.callback_query(F.data.startswith("mv:"))
async def on_move(call: CallbackQuery):
    _, kind, bid, value = call.data.split(":", 3)
    b = own_booking(call, bid)
    if not b:
        await call.answer("Эта запись уже не активна", show_alert=True)
        return
    if kind == "d":
        times = free_starts(value, exclude_id=bid)
        if not times:
            await call.answer("В этот день уже всё занято", show_alert=True)
            return
        rows = [[InlineKeyboardButton(text=f"{t}–{hm(to_min(t) + PROCEDURE_HOURS * 60)}",
                                      callback_data=f"mv:t:{bid}:{value}T{t}") for t in times[i:i + 2]]
                for i in range(0, len(times), 2)]
        rows.append([InlineKeyboardButton(text="← Другой день", callback_data=f"my:move:{bid}")])
        await call.message.edit_text(f"{day_label(value)} — выберите время:",
                                     reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    elif kind == "t":
        ds, t = value.split("T")
        if t not in free_starts(ds, exclude_id=bid):
            await call.answer("Это время только что заняли, выберите другое", show_alert=True)
            return
        old_when = b["when"]
        update_booking(bid, slot=value, when=label(value), status="pending", **reminder_flags(value))
        b = find_booking(bid)
        await call.message.edit_text("Готово! Запись перенесена 🤍\n\n" + my_text(b), reply_markup=my_kb(b))
        await notify_team(booking_text(b, f"🔁 <b>Перенос записи</b>\nБыло: {e(old_when)}"), reply_markup=team_kb(b))
        await publish_busy()
    await call.answer()


# ---------- бот команды ----------
def role_of(obj):
    return TEAM.get(obj.from_user.id)


def is_admin(obj) -> bool:
    return role_of(obj) == "admin"


def is_team(obj) -> bool:
    return role_of(obj) in ROLES


def help_text(role: str) -> str:
    text = (f"Ваша роль: {ROLES[role]}\n\nСюда приходят все новые записи 🤍 Каждый день в {DIGEST_HOUR}:00 — сводка.\n\n"
            "Пользуйтесь кнопками внизу 👇\n"
            f"{BTN_TODAY} — записи на сегодня\n"
            f"{BTN_ALL} — все записи (подтвердить / отменить)\n"
            f"{BTN_SCHED} — рабочие дни и окошки: закрыть, открыть, сделать выходным\n"
            f"{BTN_ADD} — добавить рабочий день\n"
            + (f"{BTN_TEAM} — роли и доступ\n" if role == "admin" else "") +
            "\nТо же самое командами:\n"
            "/today — записи на сегодня\n"
            "/bookings — все ближайшие записи\n"
            "/schedule — рабочий график\n"
            "/day 2026-12-28 10:00-18:00 — добавить рабочий день\n"
            "/dayoff 2026-12-28 — сделать день выходным\n"
            "/block 2026-12-12 14:00 — закрыть окошко\n"
            "/unblock 2026-12-12 14:00 — открыть окошко\n"
            "/free 2026-12-12 14:00 — удалить запись")
    if role == "admin":
        text += "\n/team — команда: роли и доступ"
    return text


BTN_TODAY, BTN_ALL, BTN_SCHED, BTN_ADD, BTN_TEAM = "📋 Сегодня", "🗓 Все записи", "⚙️ График", "➕ Рабочий день", "👥 Команда"
HOUR_PRESETS = [("10:00", "20:00"), ("12:00", "20:00"), ("10:00", "18:00"), ("16:00", "21:00")]


def team_menu(role: str) -> ReplyKeyboardMarkup:
    rows = [[KeyboardButton(text=BTN_TODAY), KeyboardButton(text=BTN_ALL)],
            [KeyboardButton(text=BTN_SCHED), KeyboardButton(text=BTN_ADD)]]
    if role == "admin":
        rows.append([KeyboardButton(text=BTN_TEAM)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


async def user_name(uid: int) -> str:
    try:
        ch = await admin_bot.get_chat(uid)
        return f"@{ch.username}" if ch.username else (ch.full_name or str(uid))
    except Exception:  # noqa: BLE001
        return str(uid)


@admin_dp.message(CommandStart())
@admin_dp.message(Command("help"))
async def admin_start(message: Message):
    u = message.from_user
    if not TEAM:  # самый первый человек становится админом
        TEAM[u.id] = "admin"
        save_team()
    if is_team(message):
        await message.answer(help_text(role_of(message)), reply_markup=team_menu(role_of(message)))
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="💅 Я мастер", callback_data="want:master"),
        InlineKeyboardButton(text="🛡 Я админ", callback_data="want:admin"),
    ]])
    await message.answer("Это бот команды студии WWP 🤍\nКто вы?", reply_markup=kb)


@admin_dp.callback_query(F.data.startswith("want:"))
async def on_want(call: CallbackQuery):
    role = call.data.split(":")[1]
    u = call.from_user
    who = f"@{u.username}" if u.username else u.full_name
    await call.message.edit_text(f"Вы выбрали: {ROLES[role]}\nЗапрос отправлен админу студии — "
                                 "как только его одобрят, сюда начнут приходить записи.")
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Разрешить", callback_data=f"ok:{u.id}:{role}"),
        InlineKeyboardButton(text="✖️ Нет", callback_data=f"no:{u.id}"),
    ]])
    await notify_team(f"🔑 {e(who)} ({e(u.full_name)}) хочет в команду как <b>{ROLES[role]}</b>.",
                      roles=("admin",), reply_markup=kb)
    await call.answer()


@admin_dp.callback_query(F.data.startswith("ok:") | F.data.startswith("no:"))
async def on_access(call: CallbackQuery):
    if not is_admin(call):
        await call.answer("Это может сделать только админ", show_alert=True)
        return
    parts = call.data.split(":")
    uid = int(parts[1])
    if parts[0] == "ok":
        TEAM[uid] = parts[2]
        save_team()
        await call.message.edit_text(call.message.text + f"\n\n✅ Добавлен как {ROLES[parts[2]]}")
        try:
            await admin_bot.send_message(uid, "Доступ одобрен ✅\n\n" + help_text(parts[2]),
                                         reply_markup=team_menu(parts[2]))
        except Exception:  # noqa: BLE001
            pass
    else:
        await call.message.edit_text(call.message.text + "\n\n✖️ Отклонено")
    await call.answer()


async def team_view():
    rows, lines = [], []
    for uid, role in sorted(TEAM.items(), key=lambda x: x[1]):
        name = await user_name(uid)
        lines.append(f"{ROLES[role]} — {e(name)}")
        other = "master" if role == "admin" else "admin"
        rows.append([
            InlineKeyboardButton(text=f"{name}: сделать {ROLES[other]}", callback_data=f"role:{uid}:{other}"),
            InlineKeyboardButton(text="🗑", callback_data=f"del:{uid}"),
        ])
    return "Команда студии:\n\n" + "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


@admin_dp.message(Command("team"))
async def show_team(message: Message):
    if not is_admin(message):
        return
    text, kb = await team_view()
    await message.answer(text, reply_markup=kb)


@admin_dp.callback_query(F.data.startswith("role:") | F.data.startswith("del:"))
async def on_team_edit(call: CallbackQuery):
    if not is_admin(call):
        await call.answer("Это может сделать только админ", show_alert=True)
        return
    parts = call.data.split(":")
    uid = int(parts[1])
    new_team = dict(TEAM)
    if parts[0] == "role":
        new_team[uid] = parts[2]
    else:
        new_team.pop(uid, None)
    if "admin" not in new_team.values():
        await call.answer("В команде должен остаться хотя бы один админ", show_alert=True)
        return
    TEAM.clear()
    TEAM.update(new_team)
    save_team()
    text, kb = await team_view()
    await call.message.edit_text(text, reply_markup=kb)
    await call.answer("Готово ✅")


# --- меню кнопками ---
async def send_bookings(message: Message, items: list, title: str):
    if not items:
        await message.answer(f"{title}\n\nЗаписей нет.", parse_mode="HTML")
        return
    await message.answer(f"{title}: {len(items)}", parse_mode="HTML")
    for b in items:
        await message.answer(booking_text(b, "📌 <b>Запись</b>"), parse_mode="HTML", reply_markup=team_kb(b))


@admin_dp.message(F.text == BTN_TODAY)
async def btn_today(message: Message):
    if is_team(message):
        await send_bookings(message, sorted(today_items(), key=lambda b: b["slot"]), "📋 <b>Записи на сегодня</b>")


@admin_dp.message(F.text == BTN_ALL)
async def btn_all(message: Message):
    if is_team(message):
        await send_bookings(message, upcoming(), "🗓 <b>Все ближайшие записи</b>")


@admin_dp.message(F.text == BTN_TEAM)
async def btn_team(message: Message):
    await show_team(message)


def schedule_view():
    s = load_schedule()
    today = datetime.now().strftime("%Y-%m-%d")
    days = [d for d in sorted(s["days"]) if d >= today]
    if not days:
        return "🗓 Рабочих дней нет. Нажмите «➕ Рабочий день», чтобы добавить.", None
    rows = [[InlineKeyboardButton(
        text=f"{day_label(d)} · {s['days'][d][0]}–{s['days'][d][1]} · свободно {len(free_starts(d))}/{len(day_starts(d))}",
        callback_data=f"sc:d:{d}")] for d in days]
    return "🗓 <b>Рабочие дни</b>\nНажмите на день, чтобы закрыть или открыть окошки:", InlineKeyboardMarkup(inline_keyboard=rows)


def day_view(ds: str):
    s = load_schedule()
    h = s["days"].get(ds)
    if not h:
        return f"{day_label(ds)} — выходной.", InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="← К графику", callback_data="sc:back")]])
    booked = {b["slot"]: b for b in load_bookings()}
    buttons = []
    for t in day_starts(ds):
        slot = f"{ds}T{t}"
        end = hm(to_min(t) + PROCEDURE_HOURS * 60)
        if slot in booked:
            mark = "👤"
        elif slot in s["blocked"]:
            mark = "🔒"
        else:
            mark = "🟢"
        buttons.append(InlineKeyboardButton(text=f"{mark} {t}–{end}", callback_data=f"sc:t:{slot}"))
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([InlineKeyboardButton(text="🚫 Сделать выходным", callback_data=f"sc:off:{ds}"),
                 InlineKeyboardButton(text="← К графику", callback_data="sc:back")])
    text = (f"<b>{day_label(ds)}</b> · работаем {h[0]}–{h[1]}\n\n"
            "🟢 свободно — нажмите, чтобы закрыть\n🔒 закрыто — нажмите, чтобы открыть\n👤 запись клиента — нажмите, чтобы открыть её")
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@admin_dp.message(F.text == BTN_SCHED)
async def btn_schedule(message: Message):
    if is_team(message):
        text, kb = schedule_view()
        await message.answer(text, parse_mode="HTML", reply_markup=kb)


@admin_dp.callback_query(F.data.startswith("sc:"))
async def on_schedule(call: CallbackQuery):
    if not is_team(call):
        await call.answer("Нет доступа", show_alert=True)
        return
    _, action, *rest = call.data.split(":", 2)
    value = rest[0] if rest else ""
    if action == "back":
        text, kb = schedule_view()
        await call.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    elif action == "d":
        text, kb = day_view(value)
        await call.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    elif action == "t":
        slot, s = value, load_schedule()
        b = next((x for x in load_bookings() if x["slot"] == slot), None)
        if b:
            await call.message.answer(booking_text(b, "📌 <b>Запись</b>"), parse_mode="HTML", reply_markup=team_kb(b))
            await call.answer()
            return
        if slot in s["blocked"]:
            s["blocked"].remove(slot)
            note = "Окошко открыто 🔓"
        else:
            s["blocked"].append(slot)
            note = "Окошко закрыто 🔒"
        write_json(SCHEDULE_PATH, s)
        await publish_busy()
        text, kb = day_view(slot[:10])
        await call.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
        await call.answer(note)
        return
    elif action == "off":
        has = [b for b in load_bookings() if b["slot"].startswith(value)]
        warn = f"\n\n⚠️ На этот день есть записи ({len(has)}) — они НЕ отменятся сами." if has else ""
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Да, выходной", callback_data=f"sc:offok:{value}"),
            InlineKeyboardButton(text="Нет", callback_data=f"sc:d:{value}")]])
        await call.message.edit_text(f"Сделать {day_label(value)} выходным?{warn}", reply_markup=kb)
    elif action == "offok":
        s = load_schedule()
        s["days"].pop(value, None)
        write_json(SCHEDULE_PATH, s)
        await publish_busy()
        text, kb = schedule_view()
        await call.message.edit_text(f"✅ {day_label(value)} теперь выходной.\n\n" + text, parse_mode="HTML", reply_markup=kb)
    await call.answer()


@admin_dp.message(F.text == BTN_ADD)
async def btn_add_day(message: Message):
    if not is_team(message):
        return
    have = load_schedule()["days"]
    start = datetime.now()
    days = [(start + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(45)]
    days = [d for d in days if d not in have][:30]
    buttons = [InlineKeyboardButton(text=day_label(d), callback_data=f"ad:d:{d}") for d in days]
    rows = [buttons[i:i + 3] for i in range(0, len(buttons), 3)]
    await message.answer("Какой день сделать рабочим?", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@admin_dp.callback_query(F.data.startswith("ad:"))
async def on_add_day(call: CallbackQuery):
    if not is_team(call):
        await call.answer("Нет доступа", show_alert=True)
        return
    parts = call.data.split(":")
    ds = parts[2]
    if parts[1] == "d":
        rows = [[InlineKeyboardButton(text=f"{a}–{b}", callback_data=f"ad:h:{ds}:{a.replace(':', '')}{b.replace(':', '')}")
                 for a, b in HOUR_PRESETS[i:i + 2]] for i in range(0, len(HOUR_PRESETS), 2)]
        await call.message.edit_text(f"{day_label(ds)} — какие часы работы?\n"
                                     f"(другие часы можно задать командой /day {ds} 11:00-19:00)",
                                     reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    else:
        code = parts[3]
        a, b = f"{code[:2]}:{code[2:4]}", f"{code[4:6]}:{code[6:8]}"
        s = load_schedule()
        s["days"][ds] = [a, b]
        write_json(SCHEDULE_PATH, s)
        await publish_busy()
        text, kb = day_view(ds)
        await call.message.edit_text("✅ Рабочий день добавлен, клиенты уже могут записаться.\n\n" + text,
                                     parse_mode="HTML", reply_markup=kb)
    await call.answer()


# --- подтверждение / отклонение / отмена записей командой ---
@admin_dp.callback_query(F.data.startswith("tm:"))
async def on_team_booking(call: CallbackQuery):
    if not is_team(call):
        await call.answer("Нет доступа", show_alert=True)
        return
    _, action, bid = call.data.split(":", 2)
    b = find_booking(bid)
    if not b:
        await call.message.edit_reply_markup(reply_markup=None)
        await call.answer("Эта запись уже отменена или перенесена", show_alert=True)
        return
    if action == "ok":
        if b.get("status") != "confirmed":
            update_booking(bid, status="confirmed")
            b = find_booking(bid)
            await tell_client(b["user_id"], f"✅ Мастер подтвердил вашу запись!\n\n{my_text(b)}\n\nЖдём вас 🤍",
                              reply_markup=my_kb(b))
        await call.message.edit_text(booking_text(b, "🆕 <b>Запись</b>"), parse_mode="HTML", reply_markup=team_kb(b))
        await call.answer("Подтверждено ✅")
        return
    if action in ("no", "cancel"):
        word = "Отклонить" if action == "no" else "Отменить"
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text=f"Да, {word.lower()}", callback_data=f"tm:{action}ok:{bid}"),
            InlineKeyboardButton(text="Назад", callback_data=f"tm:back:{bid}"),
        ]])
        await call.message.edit_reply_markup(reply_markup=kb)
        await call.answer(f"{word} запись? Клиент получит сообщение.")
        return
    if action == "back":
        await call.message.edit_reply_markup(reply_markup=team_kb(b))
        await call.answer()
        return
    if action in ("nook", "cancelok"):
        remove_booking(bid)
        title = "❌ <b>Запись отклонена</b>" if action == "nook" else "❌ <b>Запись отменена</b>"
        await call.message.edit_text(booking_text(b, title).replace("Статус:", "Был статус:"), parse_mode="HTML")
        await tell_client(
            b["user_id"],
            f"😔 К сожалению, мастер не сможет принять вас {b['when']}.\n\n"
            "Пожалуйста, выберите другое время в приложении — будем рады вас видеть 🤍",
            reply_markup=app_keyboard(),
        )
        await publish_busy()
        await call.answer("Готово")


def bookings_text(items: list, title: str) -> str:
    if not items:
        return title + "\n\nЗаписей нет."
    parts = []
    for b in items:
        st = "✅" if b.get("status") == "confirmed" else "⏳"
        parts.append(f"{st} <b>{e(b['when'])}</b>\n👤 {client_line(b)}\n" +
                     "\n".join(e(i) for i in b.get("items", []) if not i.startswith("Атмосфера")))
    return title + "\n\n" + "\n\n".join(parts) + "\n\n✅ подтверждена · ⏳ ждёт подтверждения"


def today_items() -> list:
    today = datetime.now().strftime("%Y-%m-%d")
    return [b for b in load_bookings() if b["slot"].startswith(today)]


@admin_dp.message(Command("today"))
async def cmd_today(message: Message):
    if is_team(message):
        await send_bookings(message, sorted(today_items(), key=lambda b: b["slot"]), "📋 <b>Записи на сегодня</b>")


@admin_dp.message(Command("bookings"))
async def list_bookings(message: Message):
    if not is_team(message):
        return
    await send_bookings(message, upcoming(), "🗓 <b>Все ближайшие записи</b>")


def arg_slot(text: str):
    """«2026-12-12 14:00» → «2026-12-12T14:00» (или None)."""
    parts = (text or "").split()[1:]
    slot = "T".join(parts[:2]) if len(parts) >= 2 else (parts[0] if parts else "")
    try:
        parse_slot(slot)
        return slot
    except ValueError:
        return None


@admin_dp.message(Command("free"))
async def free_slot(message: Message):
    if not is_team(message):
        return
    slot = arg_slot(message.text)
    b = next((x for x in load_bookings() if x["slot"] == slot), None)
    if not b:
        await message.answer("Не нашёл запись в это время. Пример: /free 2026-12-12 14:00")
        return
    remove_booking(b["id"])
    await publish_busy()
    await message.answer(f"Запись {b['when']} удалена, окошко снова свободно ✅\n"
                         "Клиенту ничего не отправлено — при необходимости напишите ему сами.")


# --- график ---
@admin_dp.message(Command("schedule"))
async def show_schedule(message: Message):
    if not is_team(message):
        return
    s = load_schedule()
    today = datetime.now().strftime("%Y-%m-%d")
    days = [d for d in sorted(s["days"]) if d >= today]
    if not days:
        await message.answer("Рабочих дней в графике нет. Добавьте: /day 2026-12-28 10:00-18:00")
        return
    lines = []
    for d in days:
        starts = day_starts(d)
        free = free_starts(d)
        lines.append(f"• {day_label(d)}: {s['days'][d][0]}–{s['days'][d][1]} · свободно {len(free)} из {len(starts)}")
    blocked = [x for x in s["blocked"] if x >= today]
    text = "🗓 <b>Рабочий график</b>\n\n" + "\n".join(lines)
    if blocked:
        text += "\n\n🔒 Закрытые окошки:\n" + "\n".join(f"• {label(x)}" for x in sorted(blocked))
    text += "\n\nИзменить: /day 2026-12-28 10:00-18:00 · /dayoff 2026-12-28"
    await message.answer(text, parse_mode="HTML")


@admin_dp.message(Command("day"))
async def cmd_day(message: Message):
    if not is_team(message):
        return
    parts = (message.text or "").split()
    try:
        ds = parts[1]
        datetime.strptime(ds, "%Y-%m-%d")
        a, b = parts[2].split("-")
        to_min(a), to_min(b)
        if to_min(b) - to_min(a) < PROCEDURE_HOURS * 60:
            raise ValueError
    except (IndexError, ValueError):
        await message.answer("Пример: /day 2026-12-28 10:00-18:00 (рабочий день минимум на одну процедуру)")
        return
    s = load_schedule()
    s["days"][ds] = [a, b]
    write_json(SCHEDULE_PATH, s)
    await publish_busy()
    await message.answer(f"✅ {day_label(ds)}: работаем {a}–{b}. Окошки: {', '.join(day_starts(ds))}")


@admin_dp.message(Command("dayoff"))
async def cmd_dayoff(message: Message):
    if not is_team(message):
        return
    parts = (message.text or "").split()
    s = load_schedule()
    if len(parts) < 2 or parts[1] not in s["days"]:
        await message.answer("Такого рабочего дня нет в графике. Пример: /dayoff 2026-12-28 (см. /schedule)")
        return
    ds = parts[1]
    del s["days"][ds]
    write_json(SCHEDULE_PATH, s)
    await publish_busy()
    left = [b for b in load_bookings() if b["slot"].startswith(ds)]
    text = f"✅ {day_label(ds)} теперь выходной — клиенты не смогут на него записаться."
    if left:
        text += ("\n\n⚠️ На этот день уже есть записи, они НЕ отменены:\n" +
                 "\n".join(f"• {x['when']} — {x['who']}" for x in left) +
                 "\nОтмените их кнопкой в уведомлении или через /bookings.")
    await message.answer(text)


@admin_dp.message(Command("block"))
@admin_dp.message(Command("unblock"))
async def cmd_block(message: Message):
    if not is_team(message):
        return
    unblock = (message.text or "").startswith("/unblock")
    slot = arg_slot(message.text)
    if not slot:
        await message.answer("Пример: /block 2026-12-12 14:00")
        return
    s = load_schedule()
    if unblock:
        if slot not in s["blocked"]:
            await message.answer("Это окошко не было закрыто.")
            return
        s["blocked"].remove(slot)
        msg = f"🔓 Окошко {label(slot)} снова открыто для записи."
    else:
        ds, t = slot.split("T")
        if t not in day_starts(ds):
            await message.answer(f"В графике нет окошка {slot.replace('T', ' ')}. Посмотреть: /schedule")
            return
        if any(b["slot"] == slot for b in load_bookings()):
            await message.answer("На это время уже есть запись клиента. Чтобы её отменить — кнопка в уведомлении или /free.")
            return
        if slot not in s["blocked"]:
            s["blocked"].append(slot)
        msg = f"🔒 Окошко {label(slot)} закрыто — клиенты его не увидят."
    write_json(SCHEDULE_PATH, s)
    await publish_busy()
    await message.answer(msg)


# ---------- фоновые задачи: напоминания и утренняя сводка ----------
async def reminders_tick():
    now = datetime.now()
    items, changed = load_bookings(), False
    for b in items:
        left = parse_slot(b["slot"]) - now
        if left <= timedelta(0):
            continue
        if not b.get("r24") and left <= timedelta(hours=24):
            await tell_client(b["user_id"], f"🔔 Напоминаем: завтра у вас запись в WWP 💅\n\n{my_text(b)}",
                              reply_markup=my_kb(b))
            b["r24"] = changed = True
        if not b.get("r2") and left <= timedelta(hours=2):
            await tell_client(b["user_id"], f"🔔 Через 2 часа ждём вас в WWP 💅\n{b['when']}\n\nДо встречи 🤍")
            b["r2"] = changed = True
    if changed:
        save_bookings(items)

    state = read_json(STATE_PATH, {})
    today = now.strftime("%Y-%m-%d")
    if now.hour >= DIGEST_HOUR and state.get("digest") != today:
        state["digest"] = today
        write_json(STATE_PATH, state)
        items = sorted(today_items(), key=lambda b: b["slot"])
        title = f"☀️ <b>Доброе утро! Сегодня {day_label(today)}</b>"
        await notify_team(bookings_text(items, title))


async def background():
    while True:
        try:
            await reminders_tick()
        except Exception as ex:  # noqa: BLE001
            logging.warning("Фоновая задача: %s", ex)
        await asyncio.sleep(60)


def migrate_old_bookings():
    """Записи из прошлых версий бота получают номер и статус «подтверждена»."""
    items, changed = load_bookings(), False
    for b in items:
        if "id" not in b:
            b.update({"id": uuid.uuid4().hex[:8], "status": "confirmed", **reminder_flags(b["slot"])})
            changed = True
    if changed:
        save_bookings(items)


async def main():
    load_schedule()
    migrate_old_bookings()
    await bot.set_chat_menu_button(menu_button=MenuButtonDefault())
    await publish_busy()
    if not TEAM:
        print("👉 Откройте @wwpnails_admin_bot и нажмите «Старт» — первый человек станет админом.")
    print("Боты WWP запущены! Не закрывайте это окно. Остановить: Ctrl+C")
    await asyncio.gather(
        dp.start_polling(bot, handle_signals=False),
        admin_dp.start_polling(admin_bot, handle_signals=False),
        background(),
    )


if __name__ == "__main__":
    asyncio.run(main())
