"""Application entry point: python bot.py."""
import asyncio
import logging
import signal
import sys

from counting_bot.client import CountingBot
from counting_bot.config import Config
from counting_bot.health import configure_logging


async def run(config):
    bot = CountingBot(config)
    loop = asyncio.get_running_loop()
    shutdown_task = None

    def stop():
        nonlocal shutdown_task
        if shutdown_task is None:
            shutdown_task = asyncio.create_task(bot.close())

    try:
        loop.add_signal_handler(signal.SIGTERM, stop)
        loop.add_signal_handler(signal.SIGINT, stop)
    except NotImplementedError:
        pass  # Windows: asyncio.run handles Ctrl+C.
    try:
        async with bot:
            await bot.start(config.token, reconnect=True)
    finally:
        if shutdown_task:
            await shutdown_task
        else:
            await bot.close()
    return int(bot.fatal_error)


def main():
    try:
        config = Config.load()
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    configure_logging(config.log_level)
    try:
        return asyncio.run(run(config))
    except KeyboardInterrupt:
        return 0
    except Exception:
        logging.getLogger(__name__).exception("bot_crashed")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
