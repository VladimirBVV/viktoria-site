"""Команди адміністратора."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from sqlalchemy import func, select

from config import Config
from core.listing import SOURCES
from db import repo
from db.models import AllowedUser, ListingRow, Notification, SourceState, Subscription, User, utcnow

router = Router(name="admin")


def _is_admin(cfg: Config, uid: int) -> bool:
    return uid in cfg.admin_ids


def _fmt_dt(dt) -> str:
    if not dt:
        return "—"
    mins = int((utcnow() - dt).total_seconds() // 60)
    return f"{mins} хв тому" if mins < 120 else f"{mins // 60} год тому"


@router.message(Command("status"))
async def cmd_status(message: Message, cfg: Config) -> None:
    if not _is_admin(cfg, message.from_user.id):
        return
    enabled = {"domria": cfg.domria_enabled, "olx": cfg.olx_enabled, "lun": cfg.lun_enabled, "rieltor": cfg.rieltor_enabled}
    lines = ["🛠 <b>Стан джерел</b>\n"]
    async with repo.Session() as s:
        for src, name in SOURCES.items():
            st = await s.get(SourceState, src)
            if not enabled.get(src):
                note = " (оголошення з Rieltor.ua бот бере через LUN)" if src == "rieltor" and cfg.lun_enabled else ""
                lines.append(f"⚪ <b>{name}</b>: вимкнено в .env{note}")
                continue
            if not st:
                lines.append(f"⏳ <b>{name}</b>: ще не запускався")
                continue
            ok = st.last_ok_at and (not st.last_error or st.last_ok_at >= (st.last_run_at or st.last_ok_at))
            icon = "🟢" if ok else "🔴"
            lines.append(
                f"{icon} <b>{name}</b>: остання успішна перевірка {_fmt_dt(st.last_ok_at)}, "
                f"отримано {st.last_count}, нових {st.new_count}"
                + (f"\n   ⚠️ {st.last_error[:300]}" if st.last_error and not ok else "")
            )
        total = await s.scalar(select(func.count()).select_from(ListingRow))
        day = await s.scalar(
            select(func.count()).select_from(ListingRow).where(ListingRow.first_seen_at >= utcnow() - timedelta(days=1))
        )
        sent = await s.scalar(
            select(func.count()).select_from(Notification).where(
                Notification.sent_at >= utcnow() - timedelta(days=1), Notification.skipped.is_(False)
            )
        )
        queue = await s.scalar(
            select(func.count()).select_from(Notification).where(
                Notification.sent_at.is_(None), Notification.skipped.is_(False)
            )
        )
    lines.append(f"\n📦 Оголошень у базі: {total} (за добу +{day})")
    lines.append(f"📨 Надіслано за добу: {sent}, у черзі: {queue}")
    await message.answer("\n".join(lines))


@router.message(Command("users"))
async def cmd_users(message: Message, cfg: Config) -> None:
    if not _is_admin(cfg, message.from_user.id):
        return
    async with repo.Session() as s:
        users = (await s.execute(select(User).order_by(User.created_at))).scalars().all()
        lines = ["👥 <b>Користувачі</b>"]
        for u in users:
            n = await s.scalar(select(func.count()).select_from(Subscription).where(Subscription.user_id == u.id))
            lines.append(f"• {u.name or '—'} <code>{u.id}</code> — підписок: {n}{' ⏸' if u.paused else ''}")
        allowed = (await s.execute(select(AllowedUser.id))).scalars().all()
    lines.append("\nДодані через /allow: " + (", ".join(f"<code>{a}</code>" for a in allowed) or "—"))
    lines.append("З .env: " + (", ".join(f"<code>{a}</code>" for a in sorted(cfg.allowed_user_ids | cfg.admin_ids)) or "—"))
    await message.answer("\n".join(lines))


@router.message(Command("allow"))
async def cmd_allow(message: Message, command: CommandObject, cfg: Config) -> None:
    if not _is_admin(cfg, message.from_user.id):
        return
    if not command.args or not command.args.strip().isdigit():
        return await message.answer("Використання: <code>/allow 123456789</code> (Telegram ID користувача)")
    uid = int(command.args.strip())
    async with repo.Session() as s:
        if not await s.get(AllowedUser, uid):
            s.add(AllowedUser(id=uid))
            await s.commit()
    await message.answer(f"✅ Користувачу <code>{uid}</code> надано доступ.")


@router.message(Command("deny"))
async def cmd_deny(message: Message, command: CommandObject, cfg: Config) -> None:
    if not _is_admin(cfg, message.from_user.id):
        return
    if not command.args or not command.args.strip().isdigit():
        return await message.answer("Використання: <code>/deny 123456789</code>")
    uid = int(command.args.strip())
    async with repo.Session() as s:
        row = await s.get(AllowedUser, uid)
        if row:
            await s.delete(row)
            await s.commit()
    note = " (але він є в .env — приберіть його звідти)" if uid in cfg.allowed_user_ids else ""
    await message.answer(f"🚫 Доступ для <code>{uid}</code> закрито{note}.")


@router.message(Command("check"))
async def cmd_check(message: Message, cfg: Config, scheduler) -> None:
    if not _is_admin(cfg, message.from_user.id):
        return
    for job in scheduler.get_jobs():
        if job.id.startswith("source:"):
            job.modify(next_run_time=datetime.now(timezone.utc))
    await message.answer("🔄 Запустив позачергову перевірку всіх джерел. Результат — у /status за пару хвилин.")
