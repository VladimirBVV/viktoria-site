"""Редактор фільтра: одне повідомлення з кнопками, всі зміни — у чернетці FSM."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.buttons import MENU_BUTTONS
from core.filters import Filters, describe, fmt_num
from core.listing import PROPERTY_TYPES, SOURCES
from core.parse_input import parse_list, parse_range
from data.locations import ALL_TOWNS, KYIV_DISTRICTS, METRO_LINES, MICRODISTRICTS, OBLAST_RAIONS
from db import repo
from db.models import Subscription

router = Router(name="editor")


class Editor(StatesGroup):
    editing = State()
    input = State()


B = InlineKeyboardButton
PAGE = 20

# Списки з мультивибором: код -> (поле Filters, значення, підписи, екран «назад»)
_metro_lines = list(METRO_LINES.items())
LISTS: dict[str, tuple[str, list, list[str], str]] = {
    "ty": ("property_types", list(PROPERTY_TYPES), list(PROPERTY_TYPES.values()), "main"),
    "rm": ("rooms", [1, 2, 3, 4], ["1", "2", "3", "4+"], "main"),
    "sr": ("sources", list(SOURCES), list(SOURCES.values()), "main"),
    "ld": ("kyiv_districts", KYIV_DISTRICTS, KYIV_DISTRICTS, "loc"),
    "mk": ("microdistricts", list(MICRODISTRICTS), list(MICRODISTRICTS), "loc"),
    "tw": ("towns", ALL_TOWNS, ALL_TOWNS, "loc"),
    "rn": ("oblast_raions", list(OBLAST_RAIONS), list(OBLAST_RAIONS), "loc"),
    **{f"m{i}": ("metro", st, st, "mt") for i, (_, st) in enumerate(_metro_lines)},
}

TITLES = {
    "ty": "🏠 Оберіть тип нерухомості:",
    "rm": "🚪 Кількість кімнат (можна кілька):",
    "sr": "🌐 З яких сайтів надсилати оголошення:",
    "ld": "🏙 Райони Києва:",
    "mk": "🏘 Мікрорайони Києва:",
    "tw": "🌲 Міста та селища Київської області:",
    "rn": "🗺 Райони Київської області (усі населені пункти району):",
}

# Поля, що вводяться текстом: код -> (підказка, тип)
INPUTS: dict[str, tuple[str, str]] = {
    "price": ("💵 Введіть ціну в доларах, наприклад: <code>50000-80000</code>, <code>до 80к</code>, <code>від 40000</code>", "range"),
    "ppm2": ("💲 Ціна за м² у доларах, наприклад: <code>900-1400</code> або <code>до 1200</code>", "range"),
    "area": ("📐 Загальна площа в м², наприклад: <code>40-70</code> або <code>від 50</code>", "range"),
    "land": ("🌳 Площа ділянки в сотках, наприклад: <code>6-15</code>", "range"),
    "floor": ("🏢 Поверх, наприклад: <code>2-10</code> або <code>від 3</code>", "range"),
    "complexes": ("🏢 Назви ЖК через кому, наприклад: <code>Нова Англія, Комфорт Таун, Файна Таун</code>", "list"),
    "streets": ("🛣 Вулиці через кому, наприклад: <code>Драгоманова, Ахматової</code>", "list"),
    "keywords": ("🔑 Ключові слова через кому (оголошення має містити хоча б одне): <code>єОселя, торг, терміново</code>", "list"),
    "stopwords": ("⛔ Стоп-слова через кому (такі оголошення не надсилати): <code>переуступка, комісія, гуртожиток</code>", "list"),
    "name": ("✏️ Введіть назву фільтра, наприклад: <code>2-кімн. Оболонь до 80k$</code>", "text"),
}
RANGE_FIELDS = {
    "price": ("price_min", "price_max"),
    "ppm2": ("ppm2_min", "ppm2_max"),
    "area": ("area_min", "area_max"),
    "land": ("land_min", "land_max"),
    "floor": ("floor_min", "floor_max"),
}


def mark(on: bool) -> str:
    return "✅" if on else "▫️"


def auto_name(f: Filters) -> str:
    parts = []
    if f.rooms and f.property_types == ["flat"]:
        parts.append(",".join("4+" if r == 4 else str(r) for r in sorted(f.rooms)) + "-кімн.")
    parts.append("/".join(PROPERTY_TYPES[t].split()[0].lower() for t in f.property_types) or "нерухомість")
    loc = f.kyiv_districts + f.microdistricts + f.towns + f.complexes + f.oblast_raions + f.metro
    if loc:
        parts.append(", ".join(loc[:2]) + ("…" if len(loc) > 2 else ""))
    elif f.kyiv_all and f.oblast_all:
        parts.append("Київ + область")
    elif f.kyiv_all:
        parts.append("Київ")
    elif f.oblast_all:
        parts.append("Київська обл.")
    if f.price_max:
        parts.append(f"до {fmt_num(f.price_max)}$")
    name = " ".join(parts)
    return name[:1].upper() + name[1:]


async def _draft(state: FSMContext) -> tuple[Filters, dict]:
    data = await state.get_data()
    return Filters.from_dict(data.get("draft")), data


KYIV_FIELDS = {"kyiv_districts", "microdistricts", "metro"}
OBLAST_FIELDS = {"towns", "oblast_raions"}


def _narrow(f: Filters, field: str) -> None:
    """Обрано конкретне місце — знімаємо загальні «Весь Київ» / «Вся область»,
    інакше вибір нічого не звузить."""
    if not getattr(f, field, None):
        return
    if field in KYIV_FIELDS:
        f.kyiv_all = False
    elif field in OBLAST_FIELDS:
        f.oblast_all = False
    elif field in ("complexes", "streets"):
        f.kyiv_all = f.oblast_all = False


async def _save_draft(state: FSMContext, f: Filters) -> None:
    await state.update_data(draft=f.to_dict())


# ---------- екрани ----------

def main_screen(f: Filters, name: str | None, is_new: bool) -> tuple[str, InlineKeyboardMarkup]:
    title = "➕ <b>Новий фільтр</b>" if is_new else "✏️ <b>Редагування фільтра</b>"
    text = f"{title}\n<b>Назва:</b> {name or auto_name(f)}\n\n{describe(f)}\n\nНатисніть кнопку, щоб змінити параметр."
    kb = [
        [B(text="🏠 Тип", callback_data="e:ls:ty:0"), B(text="📍 Локація", callback_data="e:loc")],
        [B(text="🚪 Кімнати", callback_data="e:ls:rm:0"), B(text="🏗 Ринок", callback_data="e:mr")],
        [B(text="💵 Ціна", callback_data="e:in:price"), B(text="💲 Ціна за м²", callback_data="e:in:ppm2")],
        [B(text="📐 Площа", callback_data="e:in:area"), B(text="🌳 Ділянка", callback_data="e:in:land")],
        [B(text="🏢 Поверх", callback_data="e:fl"), B(text="🌐 Джерела", callback_data="e:ls:sr:0")],
        [B(text="🔑 Ключові слова", callback_data="e:in:keywords"), B(text="⛔ Стоп-слова", callback_data="e:in:stopwords")],
        [
            B(text=f"📷 Лише з фото {mark(f.photos_only)}", callback_data="e:tg:photos_only"),
            B(text=f"🟡 Сумнівні {mark(f.include_yellow)}", callback_data="e:tg:include_yellow"),
        ],
        [B(text=f"🔁 Повторні публікації {'❌ приховати' if f.hide_reposts else '✅'}", callback_data="e:tg:hide_reposts"),
         B(text="✏️ Назва", callback_data="e:in:name")],
        [B(text="💾 Зберегти", callback_data="e:save"), B(text="✖️ Скасувати", callback_data="e:cancel")],
    ]
    return text, InlineKeyboardMarkup(inline_keyboard=kb)


def loc_screen(f: Filters) -> tuple[str, InlineKeyboardMarkup]:
    n = lambda lst: f" ({len(lst)})" if lst else ""  # noqa: E731
    text = (
        "📍 <b>Локація</b>\n\nМожна поєднувати кілька варіантів — оголошення надійде, якщо підходить "
        "під будь-який з них. Якщо нічого не обрано — Київ і вся область.\n"
        "Обравши район, метро чи ЖК, «Весь Київ» вимикається автоматично.\n\n" + describe(f).split("\n")[1]
    )
    kb = [
        [
            B(text=f"{mark(f.kyiv_all)} Весь Київ", callback_data="e:tg:kyiv_all"),
            B(text=f"{mark(f.oblast_all)} Вся Київська обл.", callback_data="e:tg:oblast_all"),
        ],
        [B(text="🏙 Райони Києва" + n(f.kyiv_districts), callback_data="e:ls:ld:0"),
         B(text="🏘 Мікрорайони" + n(f.microdistricts), callback_data="e:ls:mk:0")],
        [B(text="🚇 Метро" + n(f.metro), callback_data="e:mt"),
         B(text="🏢 ЖК" + n(f.complexes), callback_data="e:in:complexes")],
        [B(text="🌲 Міста області" + n(f.towns), callback_data="e:ls:tw:0"),
         B(text="🗺 Райони області" + n(f.oblast_raions), callback_data="e:ls:rn:0")],
        [B(text="🛣 Вулиці" + n(f.streets), callback_data="e:in:streets"),
         B(text="🧹 Очистити", callback_data="e:locclear")],
        [B(text="⬅️ Назад", callback_data="e:main")],
    ]
    return text, InlineKeyboardMarkup(inline_keyboard=kb)


def metro_screen(f: Filters) -> tuple[str, InlineKeyboardMarkup]:
    kb = []
    for i, (line, stations) in enumerate(_metro_lines):
        cnt = len(set(stations) & set(f.metro))
        kb.append([B(text=f"{line} лінія" + (f" ({cnt})" if cnt else ""), callback_data=f"e:ls:m{i}:0")])
    kb.append([B(text="⬅️ Назад", callback_data="e:loc")])
    sel = ", ".join(f.metro) or "не обрано"
    return f"🚇 <b>Метро</b>\nОбрано: {sel}", InlineKeyboardMarkup(inline_keyboard=kb)


def list_screen(f: Filters, code: str, page: int) -> tuple[str, InlineKeyboardMarkup]:
    field, values, labels, back = LISTS[code]
    selected = set(getattr(f, field))
    start = page * PAGE
    chunk = list(enumerate(zip(values, labels)))[start : start + PAGE]
    rows, row = [], []
    for idx, (v, lbl) in chunk:
        row.append(B(text=f"{mark(v in selected)} {lbl}", callback_data=f"e:lt:{code}:{idx}:{page}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    nav = []
    if page > 0:
        nav.append(B(text="◀️", callback_data=f"e:ls:{code}:{page - 1}"))
    if start + PAGE < len(values):
        nav.append(B(text="▶️", callback_data=f"e:ls:{code}:{page + 1}"))
    if nav:
        rows.append(nav)
    all_on = set(values) <= selected
    rows.append([
        B(text="☑️ Зняти всі" if all_on else "✅ Обрати всі", callback_data=f"e:la:{code}:{page}"),
        B(text="⬅️ Готово", callback_data=f"e:{back}"),
    ])
    title = TITLES.get(code) or f"🚇 {_metro_lines[int(code[1:])][0]} лінія:"
    if len(values) > PAGE:
        title += f"\nСторінка {page + 1}/{(len(values) - 1) // PAGE + 1}"
    return title, InlineKeyboardMarkup(inline_keyboard=rows)


def market_screen(f: Filters) -> tuple[str, InlineKeyboardMarkup]:
    opts = [("any", "Будь-який"), ("new", "Новобудова"), ("secondary", "Вторинка")]
    kb = [[B(text=("🔘 " if f.market == v else "⚪ ") + lbl, callback_data=f"e:mr:{v}")] for v, lbl in opts]
    kb.append([B(text="⬅️ Назад", callback_data="e:main")])
    return "🏗 <b>Ринок</b> (діє для квартир):", InlineKeyboardMarkup(inline_keyboard=kb)


def floor_screen(f: Filters) -> tuple[str, InlineKeyboardMarkup]:
    rng = "будь-який"
    if f.floor_min or f.floor_max:
        rng = f"{f.floor_min or 1}–{f.floor_max or '∞'}"
    kb = [
        [B(text=f"✍️ Діапазон: {rng}", callback_data="e:in:floor")],
        [B(text=f"{mark(f.not_first_floor)} Не перший", callback_data="e:tg:not_first_floor"),
         B(text=f"{mark(f.not_last_floor)} Не останній", callback_data="e:tg:not_last_floor")],
        [B(text="⬅️ Назад", callback_data="e:main")],
    ]
    return "🏢 <b>Поверх</b> (діє для квартир):", InlineKeyboardMarkup(inline_keyboard=kb)


async def render(target: Message | CallbackQuery, state: FSMContext, screen: str = "main", **kw) -> None:
    f, data = await _draft(state)
    if screen == "main":
        text, kb = main_screen(f, data.get("name"), data.get("sub_id") is None)
    elif screen == "loc":
        text, kb = loc_screen(f)
    elif screen == "mt":
        text, kb = metro_screen(f)
    elif screen == "mr":
        text, kb = market_screen(f)
    elif screen == "fl":
        text, kb = floor_screen(f)
    else:
        text, kb = list_screen(f, kw["code"], kw.get("page", 0))
    await state.set_state(Editor.editing)
    if isinstance(target, CallbackQuery):
        try:
            await target.message.edit_text(text, reply_markup=kb)
        except Exception:  # noqa: BLE001 — «message is not modified» тощо
            pass
        await target.answer()
    else:
        await target.answer(text, reply_markup=kb)


async def start_editor(message: Message, state: FSMContext, sub: Subscription | None = None, clone: bool = False) -> None:
    await state.clear()
    if sub:
        await state.update_data(
            draft=sub.filters,
            name=(sub.name + " (копія)") if clone else sub.name,
            sub_id=None if clone else sub.id,
        )
    else:
        f = Filters(kyiv_all=True)
        await state.update_data(draft=f.to_dict(), name=None, sub_id=None)
    await render(message, state)


# ---------- обробники ----------

@router.callback_query(F.data.startswith("e:"), StateFilter(Editor.editing, Editor.input))
async def on_editor(cb: CallbackQuery, state: FSMContext) -> None:
    parts = cb.data.split(":")
    action = parts[1]
    f, data = await _draft(state)

    if action in ("main", "loc", "mt", "fl"):
        await render(cb, state, action)
    elif action == "mr":
        if len(parts) > 2:
            f.market = parts[2]
            await _save_draft(state, f)
            await render(cb, state, "main")
        else:
            await render(cb, state, "mr")
    elif action == "ls":
        await render(cb, state, "list", code=parts[2], page=int(parts[3]))
    elif action == "lt":
        code, idx, page = parts[2], int(parts[3]), int(parts[4])
        field, values, _, _ = LISTS[code]
        cur = list(getattr(f, field))
        v = values[idx]
        cur.remove(v) if v in cur else cur.append(v)
        setattr(f, field, cur)
        _narrow(f, field)
        await _save_draft(state, f)
        await render(cb, state, "list", code=code, page=page)
    elif action == "la":
        code, page = parts[2], int(parts[3])
        field, values, _, _ = LISTS[code]
        cur = list(getattr(f, field))
        if set(values) <= set(cur):
            cur = [v for v in cur if v not in values]
        else:
            cur += [v for v in values if v not in cur]
        setattr(f, field, cur)
        _narrow(f, field)
        await _save_draft(state, f)
        await render(cb, state, "list", code=code, page=page)
    elif action == "tg":
        field = parts[2]
        setattr(f, field, not getattr(f, field))
        await _save_draft(state, f)
        back = {"kyiv_all": "loc", "oblast_all": "loc", "not_first_floor": "fl", "not_last_floor": "fl"}.get(field, "main")
        await render(cb, state, back)
    elif action == "locclear":
        for fld in ("kyiv_districts", "microdistricts", "metro", "complexes", "towns", "oblast_raions", "streets"):
            setattr(f, fld, [])
        f.kyiv_all = f.oblast_all = False
        await _save_draft(state, f)
        await render(cb, state, "loc")
    elif action == "in":
        fld = parts[2]
        prompt, _ = INPUTS[fld]
        await state.set_state(Editor.input)
        await state.update_data(input_field=fld, editor_msg=cb.message.message_id)
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            B(text="🧹 Очистити", callback_data=f"e:clr:{fld}"),
            B(text="⬅️ Назад", callback_data="e:back"),
        ]])
        await cb.message.edit_text(prompt, reply_markup=kb)
        await cb.answer()
    elif action == "clr":
        fld = parts[2]
        if fld in RANGE_FIELDS:
            lo, hi = RANGE_FIELDS[fld]
            setattr(f, lo, None)
            setattr(f, hi, None)
        elif fld == "name":
            await state.update_data(name=None)
        else:
            setattr(f, fld, [])
        await _save_draft(state, f)
        await render(cb, state, _back_screen(fld))
    elif action == "back":
        await render(cb, state, _back_screen(data.get("input_field", "")))
    elif action == "save":
        await save(cb, state)
    elif action == "cancel":
        await state.clear()
        await cb.message.edit_text("Скасовано. Фільтр не змінено.")
        await cb.answer()


def _back_screen(fld: str) -> str:
    return {"complexes": "loc", "streets": "loc", "floor": "fl"}.get(fld, "main")


@router.message(Editor.input, F.text, ~F.text.in_(MENU_BUTTONS))
async def on_input(message: Message, state: FSMContext) -> None:
    f, data = await _draft(state)
    fld = data.get("input_field")
    _, kind = INPUTS.get(fld, ("", "text"))
    try:
        if kind == "range":
            lo, hi = parse_range(message.text)
            if fld == "floor":
                lo = int(lo) if lo is not None else None
                hi = int(hi) if hi is not None else None
            a, b = RANGE_FIELDS[fld]
            setattr(f, a, lo)
            setattr(f, b, hi)
        elif kind == "list":
            setattr(f, fld, parse_list(message.text))
            _narrow(f, fld)
        else:
            await state.update_data(name=message.text.strip()[:100])
    except ValueError:
        await message.answer("Не вдалося розпізнати 🙈 Спробуйте ще раз, наприклад: <code>50000-80000</code>")
        return
    await _save_draft(state, f)
    # Прибираємо старе повідомлення редактора, щоб не було плутанини.
    if data.get("editor_msg"):
        try:
            await message.bot.delete_message(message.chat.id, data["editor_msg"])
        except Exception:  # noqa: BLE001
            pass
    await render(message, state, _back_screen(fld))


async def save(cb: CallbackQuery, state: FSMContext) -> None:
    f, data = await _draft(state)
    if not f.property_types:
        await cb.answer("Оберіть хоча б один тип нерухомості", show_alert=True)
        return
    if not f.sources:
        await cb.answer("Оберіть хоча б одне джерело", show_alert=True)
        return
    name = data.get("name") or auto_name(f)
    async with repo.Session() as s:
        if data.get("sub_id"):
            sub = await s.get(Subscription, data["sub_id"])
            sub.filters, sub.name = f.to_dict(), name
        else:
            sub = Subscription(user_id=cb.from_user.id, name=name, filters=f.to_dict(), active=True)
            s.add(sub)
        await s.commit()
        sub_id = sub.id
    await state.clear()
    from bot.handlers.subs import sub_card  # локальний імпорт, щоб уникнути циклу

    text, kb = await sub_card(sub_id)
    await cb.message.edit_text("✅ Збережено!\n\n" + text, reply_markup=kb)
    await cb.answer("Збережено")
