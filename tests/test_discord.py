import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord

from counting_bot.client import CountingBot
from counting_bot.commands import CountingCommands
from counting_bot.config import Config
from counting_bot.moderation import ModerationButton, controls
from counting_bot.storage import Attempt


class DiscordTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        path = Path(self.folder.name)
        self.bot = CountingBot(Config("fake", 10, path/"db", path/"health"))
        self.bot.channel = MagicMock(id=20)
        self.bot.operational = True
        self.bot.channel.permissions_for.return_value.manage_messages = True
        self.bot.channel.get_partial_message.return_value.delete = AsyncMock()
        self.bot.store.record(self.bot.scope, 1, 30, 2, None, 100)

    async def asyncTearDown(self):
        # No Discord network connection is started.
        self.bot.store.close()
        self.folder.cleanup()

    async def test_commands_removed_dado(self):
        await self.bot.add_cog(CountingCommands(self.bot))
        self.assertEqual({c.name for c in self.bot.tree.get_commands()},
                         {"ping", "ola", "verificar", "ranking", "stats", "limpar"})

    def interaction(self, admin=True):
        i = MagicMock()
        i.client = self.bot
        i.guild.id = 10
        i.user = MagicMock(spec=discord.Member)
        i.user.id = 30
        self.bot.channel.permissions_for.return_value.manage_messages = admin
        i.response.defer = AsyncMock()
        i.response.send_message = AsyncMock()
        i.followup.send = AsyncMock()
        i.message = None
        return i

    async def test_dismiss_is_not_delete(self):
        i = self.interaction()
        await ModerationButton("dispensar", 1, "Dispensar").callback(i)
        self.assertTrue(self.bot.store.get(self.bot.scope, 1).dismissed)
        self.assertEqual(self.bot.store.count(self.bot.scope, 100).atual, 0)
        self.bot.channel.get_partial_message.return_value.delete.assert_not_awaited()

    async def test_delete_admin_only(self):
        i = self.interaction(admin=False)
        await ModerationButton("apagar", 1, "Apagar").callback(i)
        i.response.send_message.assert_awaited_once()
        self.assertFalse(self.bot.store.get(self.bot.scope, 1).deleted)
        self.bot.channel.get_partial_message.return_value.delete.assert_not_awaited()
        i = self.interaction()
        await ModerationButton("apagar", 1, "Apagar").callback(i)
        self.assertTrue(self.bot.store.get(self.bot.scope, 1).deleted)
        self.bot.channel.get_partial_message.return_value.delete.assert_awaited_once()

    async def test_buttons_persistent_and_only_errors(self):
        entry = self.bot.store.get(self.bot.scope, 1)
        view = controls([entry])
        self.assertTrue(view.is_persistent())
        self.assertEqual({b.custom_id for b in view.children}, {"apagar:1", "dispensar:1"})
        good = Attempt(2, 30, 1, None, "certo", 1, False, False, False, True)
        self.assertIsNone(controls([good]))
        self.bot.store.flag(self.bot.scope, 1, "dismissed")
        self.assertIsNone(controls([self.bot.store.get(self.bot.scope, 1)]))
