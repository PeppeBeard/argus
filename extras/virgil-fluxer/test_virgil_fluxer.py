"""VIRGIL on Fluxer without Fluxer: commands, @mentions, cooldown, ask channels,
no mass pings, and a fake Ollama. No token, no network.

    python -m pip install -r requirements.txt
    python test_virgil_fluxer.py
"""
import asyncio
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import aiohttp           # noqa: E402
from aiohttp import web  # noqa: E402

import bot as vbot       # noqa: E402
import brain             # noqa: E402

BOT_ID = 900
FAILS = []


def check(cond, what):
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        FAILS.append(what)


class FakeMessage:
    def __init__(self, content, author_id=1, bot=False, mentions=(), channel_id=10, guild_id=5):
        self.content = content
        self.author = SimpleNamespace(id=author_id, bot=bot, display_name=f"member{author_id}")
        self.mentions = [SimpleNamespace(id=m) for m in mentions]
        self.channel_id = channel_id
        self.guild_id = guild_id
        self.replies = []

    async def reply(self, text=None, **kw):
        self.replies.append(text)


def test_brain():
    check("@\u200beveryone" in brain.clean("hi @everyone"), "clean defuses @everyone")
    check("@\u200bhere" in brain.clean("@HERE now").lower(), "clean defuses @here")
    check("<@&" not in brain.clean("ping <@&55>"), "clean defuses role pings")
    check(brain.clean("<think>secret</think>Answer") == "Answer", "clean drops <think>")
    check(len(brain.clean("x" * 5000)) <= brain.MAX_REPLY, "clean caps the length")
    check(brain.strip_mention("<@900> how?", 900) == "how?", "strip_mention")
    check(brain.strip_mention("<@!900>  hi", 900) == "hi", "strip_mention with !")

    t = [100.0]
    cd = brain.Cooldown(30, clock=lambda: t[0])
    check(cd.wait_left(1) == 0, "cooldown: first question free")
    cd.mark(1)
    t[0] += 10
    check(cd.wait_left(1) == 20, "cooldown: 20 s left")
    check(cd.wait_left(2) == 0, "cooldown: per member")
    t[0] += 21
    check(cd.wait_left(1) == 0, "cooldown: expires")

    s = brain.settings({"FLUXER_BOT_TOKEN": " abc ", "VIRGIL_ASK_CHANNELS": "1, 2,",
                        "VIRGIL_COOLDOWN": "nope", "OLLAMA_URL": "http://x:1/"})
    check(s["token"] == "abc" and s["ask_channels"] == {"1", "2"}, "settings parse")
    check(s["cooldown"] == 30 and s["ollama_url"] == "http://x:1", "settings defaults")
    check(s["message_content"] and s["prefix"] == "!" and not s["model"], "settings off by default")

    p = brain.chat_payload("qwen3:8b", "q" * 5000, "ann")
    check(p["messages"][0]["content"] == brain.PUBLIC_PERSONA, "public persona only")
    check(len(p["messages"][1]["content"]) < brain.MAX_QUESTION + 60, "question capped")
    for word in ("TorrentPi", "FLEET", "read_alerts", "virgil_notes"):
        check(word not in brain.PUBLIC_PERSONA, f"public persona has no board detail: {word}")
    check("ask" not in brain.help_text("!", False), "help hides !ask when asleep")
    check("!ask" in brain.help_text("!", True), "help shows !ask when awake")
    check("/v1.2/install.ps1" in brain.install_text("v1.2"), "install pins the tag")


async def fake_ollama(answer):
    async def chat(request):
        body = await request.json()
        chat.seen.append(body)
        return web.json_response({"message": {"role": "assistant", "content": answer}})
    chat.seen = []

    async def tags(request):
        return web.json_response({"models": [{"name": "qwen3:8b"}]})

    app = web.Application()
    app.router.add_post("/api/chat", chat)
    app.router.add_get("/api/tags", tags)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}", chat


async def run_bot(bot, msg):
    """Feed one message through every on_message handler, as the gateway would."""
    for h in bot._event_handlers.get("on_message", []):
        await h(msg)


async def test_bot():
    runner, url, chat = await fake_ollama("Good evening. Run the install line again. @everyone")
    try:
        cfg = brain.settings({"FLUXER_BOT_TOKEN": "t", "VIRGIL_MODEL": "qwen3:8b",
                              "OLLAMA_URL": url, "VIRGIL_ASK_CHANNELS": "10"})
        b = vbot.build(cfg)
        b._user = SimpleNamespace(id=BOT_ID, username="VIRGIL")

        m = FakeMessage("!ping")
        await run_bot(b, m)
        check(m.replies == ["Awake, and at your service."], "!ping answers once")

        m = FakeMessage("!help")
        await run_bot(b, m)
        check(m.replies and "!install" in m.replies[0] and "!ask" in m.replies[0], "!help lists commands")

        m = FakeMessage("!ask how do I update?")
        await run_bot(b, m)
        check(m.replies and m.replies[0].startswith("Good evening"), "!ask answers from Ollama")
        check(m.replies and "@\u200beveryone" in m.replies[0], "!ask answer has no mass ping")
        check(chat.seen and "how do I update?" in chat.seen[-1]["messages"][1]["content"],
              "question reaches Ollama")

        m = FakeMessage("!ask again?")
        await run_bot(b, m)
        check(m.replies and "seconds" in m.replies[0], "second !ask hits the cooldown")

        m = FakeMessage(f"<@{BOT_ID}> what is ARGUS?", author_id=2, mentions=[BOT_ID])
        await run_bot(b, m)
        check(len(m.replies) == 1 and m.replies[0].startswith("Good evening"), "@mention answers once")
        check("what is ARGUS?" in chat.seen[-1]["messages"][1]["content"], "mention stripped")

        m = FakeMessage("!ask hi", author_id=3, channel_id=99)
        await run_bot(b, m)
        check(m.replies and "<#10>" in m.replies[0], "!ask outside the ask channel is redirected")

        m = FakeMessage("!ask hi", author_id=4, channel_id=99, guild_id=None)
        await run_bot(b, m)
        check(m.replies and m.replies[0].startswith("Good evening"), "!ask works in DMs")

        m = FakeMessage("!ping", bot=True)
        await run_bot(b, m)
        check(m.replies == [], "other bots are ignored")

        m = FakeMessage("hello all")
        await run_bot(b, m)
        check(m.replies == [], "plain chat is ignored")

        async with aiohttp.ClientSession() as s:
            check((await brain.ollama_up(s, url, "qwen3:8b"))[0], "--check sees the model")
            check(not (await brain.ollama_up(s, url, "llama3"))[0], "--check spots a missing model")
        await b.close()

        asleep = vbot.build(brain.settings({"FLUXER_BOT_TOKEN": "t"}))
        asleep._user = SimpleNamespace(id=BOT_ID, username="VIRGIL")
        m = FakeMessage("!ask hi")
        await run_bot(asleep, m)
        check(m.replies and "not running" in m.replies[0], "no model: says he is asleep")

        down = vbot.build(brain.settings({"FLUXER_BOT_TOKEN": "t", "VIRGIL_MODEL": "qwen3:8b",
                                          "OLLAMA_URL": "http://127.0.0.1:9"}))
        down._user = SimpleNamespace(id=BOT_ID, username="VIRGIL")
        m = FakeMessage("!ask hi")
        await run_bot(down, m)
        check(m.replies and "not running" in m.replies[0], "Ollama down: says he is asleep")
        await down.close()
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    test_brain()
    asyncio.run(test_bot())
    print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
    sys.exit(1 if FAILS else 0)
