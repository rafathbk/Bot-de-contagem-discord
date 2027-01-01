import asyncio
import logging
import sqlite3
import time
from datetime import timedelta

import discord
from discord.ext import commands

from .engine import META_PADRAO, ler_meta, ler_numero
from .health import log, write_health
from .moderation import ModerationButton, controls
from .storage import Store

logger = logging.getLogger(__name__)
VALID_TYPES = (discord.MessageType.default, discord.MessageType.reply)
MILESTONES = (100, 500, 1000)
SHAME_ROLE = "Vergonha da Contagem"


class CountingBot(commands.Bot):
    def __init__(self, config):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(command_prefix=commands.when_mentioned, intents=intents, help_command=None)
        self.config = config
        self.store = Store(config.database)
        self.channel = None
        self.meta = META_PADRAO
        self.lock = asyncio.Lock()
        self.role_lock = asyncio.Lock()
        self.operational = False
        self.gateway_connected = False
        self.heartbeat = None
        self.started = time.monotonic()
        self.last_event = None
        self.fatal_error = False

    @property
    def scope(self):
        return self.config.guild_id, self.channel.id

    async def setup_hook(self):
        from .commands import CountingCommands
        await self.add_cog(CountingCommands(self))
        self.add_dynamic_items(ModerationButton)
        guild = discord.Object(id=self.config.guild_id)
        self.tree.copy_global_to(guild=guild)
        synced = await self.tree.sync(guild=guild)
        log(logger, logging.INFO, "commands_synced", commands=[c.name for c in synced])
        self.heartbeat = asyncio.create_task(self.health_loop())

    def health(self):
        try:
            self.store.ping()
            store_ok = True
        except sqlite3.Error:
            store_ok = False
        latency = self.latency
        data = {
            "ready": self.operational and self.gateway_connected and self.is_ready() and not self.is_closed() and store_ok,
            "discord_connected": self.gateway_connected and self.is_ready() and not self.is_closed(),
            "database_ok": store_ok, "uptime_seconds": int(time.monotonic() - self.started),
            "latency_ms": round(latency * 1000) if 0 <= latency < 1000 else None,
            "guild_id": self.config.guild_id,
            "channel_id": self.channel.id if self.channel else None,
            "last_event": self.last_event,
        }
        try:
            if self.channel and store_ok:
                data["current"] = self.store.count(self.scope, self.meta).atual
                data["target"] = self.meta
                data["pending_warnings"] = len(self.store.pending(self.scope))
        except sqlite3.Error:
            data["ready"] = data["database_ok"] = False
        write_health(self.config.health_file, **data)
        return data

    async def health_loop(self):
        while True:
            try:
                data = self.health()
                log(logger, logging.INFO, "heartbeat", **data)
                if not data["database_ok"]:
                    self.fatal_error = True
                    await self.close()
                    return
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("health_check_failed")
            try:
                if self.gateway_connected and self.is_ready() and not self.operational:
                    await self.initialize()
                elif self.operational and self.is_ready():
                    async with self.lock:
                        await self.deliver_pending()
            except asyncio.CancelledError:
                raise
            except sqlite3.Error:
                logger.exception("database_failure")
                self.fatal_error = True
                await self.close()
                return
            except Exception:
                logger.exception("warning_retry_failed")
            await asyncio.sleep(30)

    async def close(self):
        if self.is_closed():
            return
        self.operational = False
        if self.heartbeat and self.heartbeat is not asyncio.current_task():
            self.heartbeat.cancel()
            await asyncio.gather(self.heartbeat, return_exceptions=True)
        # Close Discord first, then serialize storage shutdown against event handlers.
        await super().close()
        async with self.lock:
            try:
                self.health()
            except Exception:
                logger.exception("shutdown_health_write_failed")
            self.store.close()
        logger.info("bot_stopped")

    async def on_disconnect(self):
        self.gateway_connected = False
        self.operational = False
        logger.warning("discord_disconnected")
        if not self.is_closed():
            try:
                self.health()
            except Exception:
                logger.exception("disconnect_health_write_failed")

    async def on_ready(self):
        self.gateway_connected = True
        logger.info("discord_ready")
        await self.initialize()

    async def on_resumed(self):
        self.gateway_connected = True
        logger.info("discord_resumed")
        await self.initialize()

    async def initialize(self):
        async with self.lock:
            self.operational = False
            guild = self.get_guild(self.config.guild_id)
            if guild is None:
                logger.error("configured_guild_not_found")
                return
            if self.config.channel_id:
                channel = guild.get_channel(self.config.channel_id)
            elif self.channel and self.channel.guild.id == guild.id:
                channel = guild.get_channel(self.channel.id)
            else:
                channels = [c for c in guild.text_channels if "count-to-" in c.name]
                channel = max(channels, key=lambda x: (ler_meta(x.name), x.id), default=None)
                if len(channels) > 1:
                    logger.warning("multiple_counting_channels_use_channel_id")
            if not isinstance(channel, discord.TextChannel):
                logger.error("counting_channel_not_found")
                return
            self.channel, self.meta = channel, ler_meta(channel.name)
            p = channel.permissions_for(guild.me)
            missing = [k for k in ("view_channel", "read_message_history", "send_messages", "manage_messages") if not getattr(p, k)]
            if missing:
                log(logger, logging.ERROR, "missing_permissions", permissions=missing)
                return
            if not p.manage_roles:
                logger.warning("missing_manage_roles")
            try:
                await self.catch_up()
                self.operational = self.gateway_connected
                if self.operational:
                    await self.deliver_pending()
                log(logger, logging.INFO, "counting_ready", guild_id=guild.id, channel_id=channel.id,
                    current=self.store.count(self.scope, self.meta).atual, target=self.meta)
            except discord.HTTPException:
                logger.exception("history_sync_failed")
                self.operational = False

    async def catch_up(self):
        scope = self.scope
        initial = not self.store.state(scope, "initialized", 0)
        # Persist an initial cutoff before scanning, so interrupted first imports remain quiet.
        cutoff = self.store.state(scope, "bootstrap_cutoff")
        if initial and cutoff is None:
            legacy = self.store.legacy_state("ultima_vista")
            # A new empty DB imports existing history without pinging every historical error.
            cutoff = legacy or self.channel.last_message_id or 0
            if not cutoff:
                async for latest in self.channel.history(limit=1):
                    cutoff = latest.id
            self.store.set_state(scope, "bootstrap_cutoff", cutoff)
        cursor = self.store.cursor(scope)
        after = discord.Object(id=cursor) if cursor else None
        scanned = 0
        async for message in self.channel.history(limit=None, after=after, oldest_first=True):
            if self.valid(message):
                self.record(message, historical=initial and message.id <= cutoff)
                scanned += 1
        if initial:
            self.store.import_legacy(scope)
            self.store.set_state(scope, "initialized", 1)
        log(logger, logging.INFO, "history_sync_complete", imported=scanned, initial=initial)

    async def audit_history(self):
        """Detect missed edits/deletions without replaying or changing verdicts."""
        scope = self.scope
        known = {a.message_id: a for a in self.store.attempts(scope) if not a.deleted}
        seen = set()
        async for message in self.channel.history(limit=None, oldest_first=True):
            a = known.get(message.id)
            if a is None:
                continue
            seen.add(message.id)
            n, _ = ler_numero(message.content)
            if n != a.number and not a.edited:
                self.store.flag(scope, a.message_id, "edited")
                log(logger, logging.WARNING, "audit_edit_detected", message_id=a.message_id)
        for message_id in known.keys() - seen:
            self.store.flag(scope, message_id, "deleted")
            log(logger, logging.WARNING, "audit_deletion_detected", message_id=message_id)

    @staticmethod
    def valid(message):
        return not message.author.bot and message.type in VALID_TYPES

    def record(self, message, historical=False):
        n, reason = ler_numero(message.content)
        a = self.store.record(self.scope, message.id, message.author.id, n, reason, self.meta, historical)
        if a:
            self.last_event = discord.utils.utcnow().isoformat()
            if not historical:
                log(logger, logging.INFO, "count_attempt", channel_id=self.channel.id,
                    message_id=a.message_id, author_id=a.author_id,
                    number=a.number, result=a.result, expected=a.expected)
        return a

    async def on_message(self, message):
        if not self.valid(message) or not message.guild or message.guild.id != self.config.guild_id:
            return
        async with self.lock:
            if not self.operational or not self.channel or message.channel.id != self.channel.id:
                return
            a = self.record(message)
            if a is None:
                return
            if a.result != "certo":
                await self.deliver_pending()
                return
            if a.number in MILESTONES:
                prediction = self.prediction(self.store.attempts(self.scope), a.number)
                await self.send(f"🏆 Chegaram ao **{a.number}**! Faltam {self.meta - a.number}." +
                                (f" {prediction}" if prediction else ""))
            if a.number == self.meta:
                await self.send(f"🎉 Chegaram a **{self.meta}** sem números em falta!")

    async def send(self, content, *, reference=None, view=None, notify=False):
        try:
            kwargs = {"allowed_mentions": discord.AllowedMentions(everyone=False, roles=False, users=notify),
                      "mention_author": False}
            if view is not None:
                kwargs["view"] = view
            if reference is not None:
                kwargs["reference"] = reference
            return await self.channel.send(content, **kwargs)
        except discord.HTTPException:
            logger.exception("warning_send_failed")
            return None

    @staticmethod
    def explanation(a):
        if a.result == "seguida":
            return f"não podes contar duas vezes seguidas! O **{a.expected}** tem de ser outra pessoa."
        if a.result == "terminado":
            return "a contagem já acabou!"
        reason = f" ({a.reason})" if a.reason else ""
        return f"escreveste mal o número, agora era o **{a.expected}**!{reason}"

    async def deliver_pending(self):
        # Bounded batches; a failed notice stays pending for the heartbeat to retry.
        for a in self.store.pending(self.scope)[:8]:
            reference = self.channel.get_partial_message(a.message_id).to_reference(fail_if_not_exists=False)
            sent = await self.send(f"❌ <@{a.author_id}> {self.explanation(a)}",
                                   reference=reference, view=controls([a]), notify=True)
            if sent is None:
                break
            self.store.flag(self.scope, a.message_id, "notified")
            log(logger, logging.INFO, "warning_sent", message_id=a.message_id, warning_id=sent.id)
            await self.give_shame(a.author_id)

    async def give_shame(self, author_id):
        async with self.role_lock:
            guild = self.channel.guild
            try:
                role = discord.utils.get(guild.roles, name=SHAME_ROLE)
                if role is None:
                    role = await guild.create_role(name=SHAME_ROLE, colour=discord.Colour.dark_gold())
                previous = self.store.state(self.scope, "vergonha")
                if previous and previous != author_id:
                    try:
                        member = await guild.fetch_member(previous)
                        await member.remove_roles(role)
                    except discord.NotFound:
                        pass
                member = await guild.fetch_member(author_id)
                await member.add_roles(role)
                self.store.set_state(self.scope, "vergonha", author_id)
                log(logger, logging.INFO, "shame_role_assigned", author_id=author_id)
            except discord.HTTPException:
                logger.exception("shame_role_failed")

    async def on_guild_channel_update(self, before, after):
        async with self.lock:
            if self.channel and after.id == self.channel.id:
                self.channel = after
                if before.name != after.name and "count-to-" in after.name:
                    self.meta = ler_meta(after.name)
                    log(logger, logging.INFO, "target_changed", target=self.meta)

    async def on_raw_message_edit(self, payload):
        if "content" not in payload.data:
            return
        async with self.lock:
            if not self.channel or payload.channel_id != self.channel.id:
                return
            a = self.store.get(self.scope, payload.message_id)
            if not a:
                return
            n, _ = ler_numero(payload.data["content"])
            if n == a.number:
                return
            already = a.edited
            self.store.flag(self.scope, a.message_id, "edited")
            log(logger, logging.WARNING, "attempt_edited", message_id=a.message_id, result=a.result)
            if a.result == "certo" and not already:
                await self.send(f"⚠️ <@{a.author_id}> alteraste o número aceite **{a.number}**. "
                                "A contagem não foi alterada. Um moderador deve verificar.", notify=True)

    async def mark_deleted(self, channel_id, ids):
        async with self.lock:
            if not self.channel or channel_id != self.channel.id:
                return
            for message_id in ids:
                a = self.store.get(self.scope, message_id)
                if not a or a.deleted:
                    continue
                self.store.flag(self.scope, message_id, "deleted")
                log(logger, logging.WARNING if a.result == "certo" else logging.INFO,
                    "attempt_deleted", message_id=message_id, result=a.result)
                if a.result == "certo":
                    await self.send(f"⚠️ O número aceite **{a.number}** foi apagado. "
                                    "A contagem não foi alterada. Um moderador deve verificar.")

    async def on_raw_message_delete(self, payload):
        await self.mark_deleted(payload.channel_id, [payload.message_id])

    async def on_raw_bulk_message_delete(self, payload):
        await self.mark_deleted(payload.channel_id, payload.message_ids)

    def prediction(self, attempts, current):
        recent = [a for a in attempts if a.result == "certo"][-50:]
        if len(recent) < 2 or current >= self.meta:
            return None
        days = (discord.utils.utcnow() - discord.utils.snowflake_time(recent[0].message_id)).total_seconds() / 86400
        days *= (self.meta - current) / len(recent)
        if days > 3650:
            return "Ao ritmo atual, ainda faltam mais de 10 anos 💀"
        return f"Ao ritmo atual, acabam a {discord.utils.format_dt(discord.utils.utcnow() + timedelta(days=days), 'D')}."

    async def on_error(self, event_method, *args, **kwargs):
        import sys
        error = sys.exc_info()[1]
        logger.exception("discord_event_failed", extra={"fields": {"handler": event_method}})
        if isinstance(error, sqlite3.Error):
            self.fatal_error = True
            await self.close()
