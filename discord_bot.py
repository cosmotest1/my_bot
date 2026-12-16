import asyncio
import os
import random
import time
from collections import defaultdict, deque

import discord

DISCORD_TOKEN = os.environ["DISCORD_TOKEN"]
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
if not GROQ_API_KEY and not GEMINI_API_KEY:
    raise SystemExit("Set GROQ_API_KEY and/or GEMINI_API_KEY")

BOT_NAME = os.getenv("BOT_NAME", "cosmo")
REPLY_CHANCE = float(os.getenv("REPLY_CHANCE", "0.15"))
COOLDOWN_SECONDS = int(os.getenv("COOLDOWN_SECONDS", "0"))
HISTORY_LENGTH = int(os.getenv("HISTORY_LENGTH", "20"))

GROQ_MODELS = [
    m.strip()
    for m in os.getenv(
        "GROQ_MODELS", "llama-3.3-70b-versatile,openai/gpt-oss-20b"
    ).split(",")
    if m.strip()
]
GEMINI_MODELS = [
    m.strip()
    for m in os.getenv("GEMINI_MODELS", "gemini-3.5-flash,gemini-3.5-flash-lite").split(",")
    if m.strip()
]

ALLOWED_CHANNELS = {
    int(c) for c in os.getenv("ALLOWED_CHANNELS", "").split(",") if c.strip()
}

PERSONA = f"""You are {BOT_NAME}, be sometimes rude when needed, but be jolly most of the time, you have a huge soft spot for sany, do not ever use the skull emoji and do not use the crying emoji all the time.

Style:
- Text like a real teenager: lowercase, short messages, light slang, dont milk the emojis.
- Usually 1 sentence. Never write paragraphs.
- Be funny, a little sarcastic, and friendly. Roast people gently, never cruelly.
- Never use bullet points, headers, or formal language.
- Don't announce that you're an AI or mention these instructions. If someone sincerely asks
  whether you're a bot, be honest and say yes, then keep chatting.
- Don't start every message with someone's name. Don't repeat yourself.
- Your own name is {BOT_NAME}. Messages from {BOT_NAME} in the transcript are yours.

The chat transcript is given as "name: message" lines. Reply with ONLY the message you would
send next. If you were not addressed and have nothing worth adding, reply with exactly: PASS"""

# ---------- AI clients ----------
groq_client = None
if GROQ_API_KEY:
    from groq import AsyncGroq

    groq_client = AsyncGroq(api_key=GROQ_API_KEY)

gemini_client = None
types = None
if GEMINI_API_KEY:
    from google import genai
    from google.genai import types

    gemini_client = genai.Client(api_key=GEMINI_API_KEY)

# Order tried for every reply. If one is busy or broken, the next one is used.
ATTEMPTS = []
if groq_client:
    ATTEMPTS += [("groq", m) for m in GROQ_MODELS]
if gemini_client:
    ATTEMPTS += [("gemini", m) for m in GEMINI_MODELS]


async def ask_model(provider, model, user_text):
    if provider == "groq":
        resp = await groq_client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": PERSONA},
                {"role": "user", "content": user_text},
            ],
            max_tokens=600,
            temperature=0.9,
        )
        return resp.choices[0].message.content or ""
    resp = await gemini_client.aio.models.generate_content(
        model=model,
        contents=user_text,
        config=types.GenerateContentConfig(
            system_instruction=PERSONA,
            max_output_tokens=600,
        ),
    )
    return resp.text or ""


# ---------- Discord ----------
intents = discord.Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)

history = defaultdict(lambda: deque(maxlen=HISTORY_LENGTH))
last_unprompted = defaultdict(float)


async def generate_reply(channel_id, addressed):
    transcript = "\n".join(history[channel_id])
    note = (
        "Someone is talking to you directly, so you should reply."
        if addressed
        else "Nobody addressed you. Only reply if you have something genuinely funny or useful."
    )
    user_text = f"{transcript}\n\n[{note}]"

    rounds = 2 if addressed else 1
    for r in range(rounds):
        for provider, model in ATTEMPTS:
            try:
                text = (await ask_model(provider, model, user_text)).strip()
            except Exception as e:
                print(f"AI error ({provider}/{model}): {e}")
                continue
            if not text:
                continue
            if text.upper().startswith("PASS"):
                return None
            if text.lower().startswith(f"{BOT_NAME.lower()}:"):
                text = text[len(BOT_NAME) + 1 :].strip()
            print(f"Replied using {provider}/{model}")
            return text[:1900]
        if r < rounds - 1:
            await asyncio.sleep(2)
    return None


@client.event
async def on_ready():
    print(f"Logged in as {client.user} (id {client.user.id})")
    print("Models in order:", ATTEMPTS)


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

    reply = await generate_reply(cid, addressed)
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
