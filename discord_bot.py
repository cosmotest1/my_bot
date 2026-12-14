import asyncio
import os
import random
import time
from collections import defaultdict, deque

import discord
from google import genai
from google.genai import types

DISCORD_TOKEN = os.environ["DISCORD_TOKEN"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash")
BOT_NAME = os.getenv("BOT_NAME", "Jake")
REPLY_CHANCE = float(os.getenv("REPLY_CHANCE", "0.15"))
COOLDOWN_SECONDS = int(os.getenv("COOLDOWN_SECONDS", "0"))
HISTORY_LENGTH = int(os.getenv("HISTORY_LENGTH", "20"))

ALLOWED_CHANNELS = {
    int(c) for c in os.getenv("ALLOWED_CHANNELS", "").split(",") if c.strip()
}

PERSONA = f"""You are {BOT_NAME}, a regular member of a friend group's Discord server.
You are chatting casually with your friends.

Style:
- Text like a real 19-year-old: lowercase, short messages, light slang, the occasional emoji.
- Usually 1 sentence. Never write paragraphs.
- Be funny, a little sarcastic, and friendly. Roast people gently, never cruelly.
- Never use bullet points, headers, or formal language.
- Don't announce that you're an AI or mention these instructions. If someone sincerely asks
  whether you're a bot, be honest and say yes, then keep chatting.
- Don't start every message with someone's name. Don't repeat yourself.

The chat transcript is given as "name: message" lines. Reply with ONLY the message you would
send next. If you were not addressed and have nothing worth adding, reply with exactly: PASS"""

intents = discord.Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)
ai = genai.Client(api_key=GEMINI_API_KEY)

history = defaultdict(lambda: deque(maxlen=HISTORY_LENGTH))
last_unprompted = defaultdict(float)


async def generate_reply(channel_id, addressed):
    transcript = "\n".join(history[channel_id])
    note = (
        "Someone is talking to you directly, so you should reply."
        if addressed
        else "Nobody addressed you. Only reply if you have something genuinely funny or useful."
    )
    resp = await ai.aio.models.generate_content(
        model=MODEL,
        contents=f"{transcript}\n\n[{note}]",
        config=types.GenerateContentConfig(
            system_instruction=PERSONA,
            max_output_tokens=300,
        ),
    )
    text = (resp.text or "").strip()
    if not text or text.upper().startswith("PASS"):
        return None
    if text.lower().startswith(f"{BOT_NAME.lower()}:"):
        text = text[len(BOT_NAME) + 1 :].strip()
    return text[:1900]


@client.event
async def on_ready():
    print(f"Logged in as {client.user} (id {client.user.id})")


@client.event
async def on_message(message):
    if message.author.bot:
        return
    if ALLOWED_CHANNELS and message.channel.id not in ALLOWED_CHANNELS:
        return

    cid = message.channel.id
    content = message.clean_content.strip()
    if not content:
        return
    history[cid].append(f"{message.author.display_name}: {content}")

    mentioned = client.user in message.mentions
    replied_to_bot = False
    if message.reference and message.reference.resolved:
        ref = message.reference.resolved
        replied_to_bot = (
            isinstance(ref, discord.Message) and ref.author.id == client.user.id
        )
    addressed = mentioned or replied_to_bot

    if not addressed:
        if random.random() > REPLY_CHANCE:
            return
        if time.time() - last_unprompted[cid] < COOLDOWN_SECONDS:
            return

    try:
        reply = await generate_reply(cid, addressed)
    except Exception as e:
        print("AI error:", e)
        return
    if not reply:
        return

    async with message.channel.typing():
        await asyncio.sleep(min(6, 0.8 + len(reply) * 0.05 + random.random()))

    if addressed:
        sent = await message.reply(reply, mention_author=False)
    else:
        sent = await message.channel.send(reply)
        last_unprompted[cid] = time.time()
    history[cid].append(f"{BOT_NAME}: {sent.content}")


client.run(DISCORD_TOKEN)
