"""Persistent moderation controls. Neither action can advance the count."""
import logging

import discord

from .health import log

logger = logging.getLogger(__name__)


def controls(attempts):
    view = discord.ui.View(timeout=None)
    active = [a for a in attempts if not a.deleted and not a.dismissed and a.result != "certo"][-8:]
    for i, attempt in enumerate(active, 1):
        suffix = f" {i}" if len(active) > 1 else ""
        for action, label in (("apagar", "Apagar"), ("dispensar", "Dispensar")):
            view.add_item(ModerationButton(action, attempt.message_id, label + suffix))
    return view if view.children else None


class ModerationButton(discord.ui.DynamicItem[discord.ui.Button],
                       template=r"(?P<action>apagar|dispensar):(?P<id>\d+)"):
    def __init__(self, action, message_id, label):
        self.action, self.message_id = action, message_id
        super().__init__(discord.ui.Button(
            label=label,
            style=discord.ButtonStyle.danger if action == "apagar" else discord.ButtonStyle.secondary,
            custom_id=f"{action}:{message_id}",
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["action"], int(match["id"]), item.label)

    async def callback(self, interaction):
        bot = interaction.client
        # Both moderators and administrators have Manage Messages in the counting channel.
        if (not bot.operational or not interaction.guild
                or interaction.guild.id != bot.config.guild_id):
            return await interaction.response.send_message("Bot indisponível neste momento.", ephemeral=True)
        if not isinstance(interaction.user, discord.Member) or not bot.channel.permissions_for(interaction.user).manage_messages:
            return await interaction.response.send_message("Só um moderador pode usar este botão.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with bot.lock:
            a = bot.store.get(bot.scope, self.message_id)
            if not a or a.result == "certo":
                return await interaction.followup.send("Esta mensagem não é um erro da contagem.", ephemeral=True)
            if self.action == "apagar" and not a.deleted:
                try:
                    await bot.channel.get_partial_message(a.message_id).delete()
                except discord.NotFound:
                    pass
                except discord.HTTPException:
                    logger.exception("moderation_delete_failed")
                    return await interaction.followup.send("Não consegui apagar a mensagem. Confirma as permissões.", ephemeral=True)
                bot.store.flag(bot.scope, a.message_id, "deleted")
            elif self.action == "dispensar" and not a.dismissed:
                bot.store.flag(bot.scope, a.message_id, "dismissed")
            log(logger, logging.INFO, "moderation_action", action=self.action,
                guild_id=bot.scope[0], channel_id=bot.scope[1], message_id=a.message_id,
                moderator_id=interaction.user.id)
            # Update old or multi-error views without losing the remaining controls.
            if interaction.message:
                view = discord.ui.View(timeout=None)
                for row in interaction.message.components:
                    for button in row.children:
                        custom_id = getattr(button, "custom_id", "") or ""
                        action, _, msg_id = custom_id.partition(":")
                        if action not in {"apagar", "dispensar"} or not msg_id.isdecimal():
                            continue
                        entry = bot.store.get(bot.scope, int(msg_id))
                        if entry and entry.result != "certo" and not entry.deleted and not entry.dismissed:
                            view.add_item(ModerationButton(action, int(msg_id), button.label))
                try:
                    if view.children:
                        await interaction.message.edit(view=view)
                    else:
                        await interaction.message.edit(view=None)
                        # Close the bot's warning, never delete an offending message on dismiss.
                        await interaction.message.delete()
                except discord.NotFound:
                    pass
                except discord.HTTPException:
                    logger.exception("moderation_warning_update_failed")
        text = "Mensagem errada apagada." if self.action == "apagar" else "Aviso dispensado. A mensagem e a contagem não foram alteradas."
        await interaction.followup.send(text, ephemeral=True)

    async def on_error(self, interaction, error, item=None):
        logger.error("moderation_interaction_failed", exc_info=error)
        if not interaction.response.is_done():
            await interaction.response.send_message("Ocorreu um erro. Tenta novamente.", ephemeral=True)
        else:
            await interaction.followup.send("Ocorreu um erro. Tenta novamente.", ephemeral=True)
