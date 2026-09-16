import os

import sentry_sdk

import bot

SENTRY_DSN = os.getenv("SENTRY_DSN")
if SENTRY_DSN:
    sentry_sdk.init(dsn=SENTRY_DSN)

bot.client.run(bot.DISCORD_TOKEN, log_handler=None)
