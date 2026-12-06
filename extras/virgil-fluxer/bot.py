"""VIRGIL on Fluxer: the ARGUS butler in the community chat.

    python bot.py            run the bot (token from .env or FLUXER_BOT_TOKEN)
    python bot.py --check    check the settings and Ollama, then exit

Fixed commands always work. !ask and @mentions need VIRGIL_MODEL and a
running Ollama; without them he says he is asleep. See README.md.
"""
import asyncio
import logging
import sys

import aiohttp
import fluxer

import brain

log = logging.getLogger("virgil-fluxer")


class Virgil(fluxer.Bot):
    def __init__(self, cfg):
        intents = fluxer.Intents.default()
        if cfg["message_content"]:
            intents |= fluxer.Intents.MESSAGE_CONTENT
        super().__init__(command_prefix=cfg["prefix"], intents=intents,
                         api_url=cfg["api_url"])
        self.cfg = cfg
        self.cooldown = brain.Cooldown(cfg["cooldown"])
        self.thinking = asyncio.Semaphore(1)   # one Ollama answer at a time
        self.web = None

    async def session(self):
        if self.web is None or self.web.closed:
            self.web = aiohttp.ClientSession()
        return self.web

    async def close(self):
        if self.web and not self.web.closed:
            await self.web.close()
        await super().close()

    @property
    def ask_enabled(self):
        return bool(self.cfg["model"])

    async def answer(self, message, question):
        p = self.cfg["prefix"]
        if not self.ask_enabled:
            return await message.reply(brain.ASLEEP.format(p=p))
        if not question:
            return await message.reply(brain.EMPTY.format(p=p))
        chans = self.cfg["ask_channels"]
        if chans and message.guild_id and str(message.channel_id) not in chans:
            names = ", ".join(f"<#{c}>" for c in sorted(chans))
            return await message.reply(brain.WRONG_ROOM.format(chans=names))
        uid = message.author.id
        left = self.cooldown.wait_left(uid)
        if left:
            return await message.reply(brain.COOLDOWN.format(s=left))
        if self.thinking.locked():
            return await message.reply(brain.BUSY)
        async with self.thinking:
            self.cooldown.mark(uid)
            web = await self.session()
            try:
                text = await brain.ask_ollama(web, self.cfg["ollama_url"], self.cfg["model"],
                                              question, message.author.display_name)
            except aiohttp.ClientConnectorError:
                log.warning("Ollama not reachable at %s", self.cfg["ollama_url"])
                return await message.reply(brain.ASLEEP.format(p=p))
            except Exception:
                log.exception("Ollama call failed")
                return await message.reply(brain.FAILED)
        await message.reply(text)


def build(cfg):
    bot = Virgil(cfg)
    p = cfg["prefix"]

    @bot.event
    async def on_ready():
        log.info("VIRGIL is in, as %s (%d guilds). Ask: %s", bot.user.username,
                 len(bot.guilds), cfg["model"] or "off")

    @bot.event
    async def on_message(message):
        # Commands are handled by fluxer.Bot; this only catches @mentions.
        me = bot.user
        if me is None or message.author.bot or message.content.startswith(p):
            return
        if any(u.id == me.id for u in message.mentions):
            await bot.answer(message, brain.strip_mention(message.content, me.id))

    @bot.command()
    async def ping(ctx):
        await ctx.reply("Awake, and at your service.")

    @bot.command(name="help")
    async def help_(ctx):
        await ctx.reply(brain.help_text(p, bot.ask_enabled))

    @bot.command()
    async def about(ctx):
        await ctx.reply(brain.ABOUT)

    @bot.command()
    async def install(ctx):
        tag, _ = await brain.latest_release(await bot.session())
        await ctx.reply(brain.install_text(tag))

    @bot.command()
    async def version(ctx):
        tag, url = await brain.latest_release(await bot.session())
        if not tag:
            return await ctx.reply("I could not reach GitHub just now. " + brain.REPO + "/releases")
        await ctx.reply(f"The latest release is **{tag}**. {url or brain.REPO + '/releases'}")

    @bot.command()
    async def virgil(ctx):
        await ctx.reply(brain.VIRGIL_HOME)

    @bot.command()
    async def bug(ctx):
        await ctx.reply(brain.BUG)

    @bot.command()
    async def links(ctx):
        await ctx.reply(brain.LINKS)

    @bot.command()
    async def ask(ctx, *, question: str = ""):
        await bot.answer(ctx, question.strip())

    return bot


async def check(cfg):
    ok = True
    if not cfg["token"]:
        print("FLUXER_BOT_TOKEN is missing: put it in .env (see example.env).")
        ok = False
    else:
        print("Token: set.")
    if cfg["model"]:
        async with aiohttp.ClientSession() as web:
            up, why = await brain.ollama_up(web, cfg["ollama_url"], cfg["model"])
        print(f"Ask: {cfg['model']} at {cfg['ollama_url']}: {why}")
    else:
        print("Ask: off (no VIRGIL_MODEL). Fixed commands only.")
    print("Ask channels:", ", ".join(sorted(cfg["ask_channels"])) or "everywhere")
    return ok


def main(argv):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    brain.load_env()
    cfg = brain.settings()
    if "--check" in argv:
        return 0 if asyncio.run(check(cfg)) else 1
    if not cfg["token"]:
        print("FLUXER_BOT_TOKEN is missing: copy example.env to .env and paste the token.")
        return 1
    build(cfg).run(cfg["token"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
