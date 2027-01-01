"""Counting commands and the existing moderator cleanup command."""
from collections import Counter
import logging

import discord
from discord import app_commands
from discord.ext import commands

from .moderation import controls
from .health import log

logger = logging.getLogger(__name__)


class CountingCommands(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        bot.tree.on_error = self.command_error

    async def available(self, interaction):
        if not self.bot.operational or interaction.guild_id != self.bot.config.guild_id:
            await interaction.response.send_message("Não tenho acesso ao canal da contagem.", ephemeral=True)
            return False
        return True

    @app_commands.command(name="ping", description="Mostra a latência do bot")
    async def ping(self, interaction: discord.Interaction):
        await interaction.response.send_message(f"Pong! {round(self.bot.latency * 1000)} ms")

    @app_commands.command(name="ola", description="O bot cumprimenta-te")
    async def ola(self, interaction: discord.Interaction):
        await interaction.response.send_message(f"Olá, {interaction.user.mention}!")

    @app_commands.command(name="verificar", description="Mostra o estado e os erros da contagem")
    @app_commands.guild_only()
    async def verificar(self, interaction: discord.Interaction):
        if not await self.available(interaction):
            return
        await interaction.response.defer()
        async with self.bot.lock:
            await self.bot.catch_up()
            await self.bot.audit_history()
            attempts = self.bot.store.attempts(self.bot.scope)
            count = self.bot.store.count(self.bot.scope, self.bot.meta)
            errors = [a for a in attempts if a.result != "certo" and not a.deleted and not a.dismissed]
            changed = [a for a in attempts if a.result == "certo" and (a.deleted or a.edited)]
            lines = [f"📊 A contagem vai em **{count.atual}** de {count.meta}."]
            if count.atual < count.meta:
                lines.append(f"Próximo número: **{count.esperado}**.")
            else:
                lines.append("🎉 Contagem concluída.")
            lines.append(f"Erros por resolver: **{len(errors)}**.")
            shown = errors[-8:]
            for i, a in enumerate(shown, 1):
                link = self.bot.channel.get_partial_message(a.message_id).jump_url
                lines.append(f"{i}. <@{a.author_id}> — esperado **{a.expected}** ([ver]({link}))")
            if changed:
                lines.append(f"⚠️ Números aceites editados/apagados: **{len(changed)}** (não alteram a contagem).")
            view = controls(shown)
        kwargs = {"allowed_mentions": discord.AllowedMentions.none()}
        if view:
            kwargs["view"] = view
        await interaction.followup.send("\n".join(lines), **kwargs)

    @app_commands.command(name="ranking", description="Quem contou mais e quem errou mais")
    @app_commands.guild_only()
    async def ranking(self, interaction: discord.Interaction):
        if not await self.available(interaction):
            return
        async with self.bot.lock:
            attempts = self.bot.store.attempts(self.bot.scope)
            count = self.bot.store.count(self.bot.scope, self.bot.meta)
            prediction = self.bot.prediction(attempts, count.atual)
        lines = [f"📊 A contagem vai em **{count.atual}** de {count.meta}."]
        for title, correct in (("🏆 **Mais números**", True), ("💀 **Mais erros**", False)):
            lines.append(title)
            top = Counter(a.author_id for a in attempts if (a.result == "certo") == correct).most_common(10)
            lines.extend(f"{i}. <@{author}>: {n}" for i, (author, n) in enumerate(top, 1))
            if not top:
                lines.append("Ninguém, por enquanto.")
        if prediction:
            lines.append(f"📅 {prediction}")
        await interaction.response.send_message("\n".join(lines), allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="stats", description="Precisão e melhor sequência")
    @app_commands.describe(pessoa="De quem queres ver (tu, por omissão)")
    @app_commands.guild_only()
    async def stats(self, interaction: discord.Interaction, pessoa: discord.Member | None = None):
        if not await self.available(interaction):
            return
        pessoa = pessoa or interaction.user
        async with self.bot.lock:
            attempts = self.bot.store.attempts(self.bot.scope)
        played = [a.result == "certo" for a in attempts if a.author_id == pessoa.id]
        if not played:
            text = f"{pessoa.mention} ainda não contou nada."
        else:
            correct = sum(played)
            best = current = 0
            for ok in played:
                current = current + 1 if ok else 0
                best = max(best, current)
            text = (f"📈 {pessoa.mention}\nNúmeros certos: **{correct}**\n"
                    f"Erros: **{len(played) - correct}**\nPrecisão: **{100 * correct / len(played):.1f}%**\n"
                    f"Melhor sequência sem erros: **{best}** (atual: {current})")
        await interaction.response.send_message(text, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="limpar", description="Apaga mensagens (fora do canal de contagem)")
    @app_commands.describe(quantidade="Quantas mensagens apagar (1 a 100)")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_messages=True)
    @app_commands.checks.has_permissions(manage_messages=True)
    @app_commands.checks.bot_has_permissions(manage_messages=True, read_message_history=True)
    async def limpar(self, interaction: discord.Interaction, quantidade: app_commands.Range[int, 1, 100]):
        if not await self.available(interaction):
            return
        if interaction.channel_id == self.bot.channel.id:
            return await interaction.response.send_message(
                "Usa os botões dos avisos para apagar erros neste canal.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        deleted = await interaction.channel.purge(limit=quantidade)
        log(logger, logging.INFO, "moderator_purge", channel_id=interaction.channel_id,
            moderator_id=interaction.user.id, deleted=len(deleted))
        await interaction.followup.send(f"{len(deleted)} mensagens apagadas.")

    async def command_error(self, interaction, error):
        if isinstance(error, app_commands.MissingPermissions):
            text = "Não tens permissão para usar este comando."
        elif isinstance(error, app_commands.BotMissingPermissions):
            text = "Faltam-me permissões neste canal."
        else:
            logger.error("command_failed", exc_info=error)
            text = "Ocorreu um erro. Tenta novamente mais tarde."
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)
