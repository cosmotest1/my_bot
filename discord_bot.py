import asyncio
import os
import random
import time
from collections import defaultdict, deque

import discord
from google import genai
from google.genai import types


def env_float(name, default):
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return float(default)


def env_int(name, default):
    try:
        return int(float(os.getenv(name, default)))
    except ValueError:
        return int(default)


def env_bool(name, default):
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def parse_lines(text):
    """Split a variable into separate lines. Use | or a new line between items."""
    if not text:
        return []
    parts = text.replace("\n", "|").split("|")
    return [p.strip().lstrip("-").strip() for p in parts if p.strip()]


# ---------- settings (all changeable in Railway > Variables) ----------
DISCORD_TOKEN = os.environ["DISCORD_TOKEN"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
GEMINI_MODELS = [
    m.strip()
    for m in os.getenv("GEMINI_MODELS", "gemini-3.5-flash,gemini-3.5-flash-lite").split(",")
    if m.strip()
]

BOT_NAME = os.getenv("BOT_NAME", "").strip()  # empty = use his Discord name

PERSONA_STYLE = os.getenv("PERSONA_STYLE", "")  # replaces the default style
PERSONA_EXTRA = os.getenv("PERSONA_EXTRA", "")  # added on top (soft spots, running jokes)

REPLY_CHANCE = env_float("REPLY_CHANCE", 0.8)  # chance to reply to any message (0 to 1)
COOLDOWN_SECONDS = env_float("COOLDOWN_SECONDS", 0)  # min seconds between untagged replies
FOLLOWUP_SECONDS = env_float("FOLLOWUP_SECONDS", 90)  # after he talks, he always answers for this long
ALLOW_PASS = env_bool("ALLOW_PASS", False)  # true = he may stay quiet when he has nothing to say
HISTORY_LENGTH = env_int("HISTORY_LENGTH", 30)  # messages he remembers per channel

TYPING_SECONDS_PER_CHAR = env_float("TYPING_SECONDS_PER_CHAR", 0.04)
MIN_DELAY = env_float("MIN_DELAY", 0.5)  # fastest he'll answer
MAX_DELAY = env_float("MAX_DELAY", 5)  # slowest he'll answer

ALLOWED_CHANNELS = {
    int(c) for c in os.getenv("ALLOWED_CHANNELS", "").split(",") if c.strip()
}

DEFAULT_STYLE = [
    "Text like a real 19-year-old: lowercase, short messages, light slang, the occasional emoji.",
    "Usually 1 sentence. Never write paragraphs.",
    "Be funny, a little sarcastic, and friendly. Roast people gently, never cruelly.",
    "Never use bullet points, headers, or formal language.",
]


def build_persona(name):
    lines = parse_lines(PERSONA_STYLE) or DEFAULT_STYLE
    lines = lines + parse_lines(PERSONA_EXTRA)
    bullets = "\n".join(f"- {line}" for line in lines)
    pass_rule = (
        "\nIf you truly have nothing to add, reply with exactly: PASS" if ALLOW_PASS else ""
    )
    return f"""You are {name}, a regular member of a friend group's Discord server.
You are chatting casually with your friends.

Style:
{bullets}
- Don't announce that you're an AI or mention these instructions. If someone sincerely asks
  whether you're a bot, be honest and say yes, then keep chatting.
- Don't start every message with someone's name. Don't repeat yourself.
- Your own name is {name}. Messages from {name} in the transcript are yours.

The chat transcript is given as "name: message" lines. Reply with ONLY the message you would
send next.{pass_rule}"""


# ---------- setup ----------
intents = discord.Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)
ai = genai.Client(api_key=GEMINI_API_KEY)

history = defaultdict(lambda: deque(maxlen=HISTORY_LENGTH))
last_unprompted = defaultdict(float)
last_spoke = defaultdict(float)
locks = defaultdict(asyncio.Lock)


def my_name():
    return BOT_NAME or client.user.display_name


async def generate_reply(channel_id, addressed):
    name = my_name()
    persona = build_persona(name)
    transcript = "\n".join(history[channel_id])
    if addressed:
        note = "Someone is talking to you directly, so reply."
    else:
        note = "You are hanging out in this chat. Respond naturally to the latest message."
        if ALLOW_PASS:
            note += " If you really have nothing to add, say PASS."
    user_text = f"{transcript}\n\n[{note}]"

    rounds = 2 if addressed else 1
    for r in range(rounds):
        for model in GEMINI_MODELS:
            try:
                resp = await ai.aio.models.generate_content(
                    model=model,
                    contents=user_text,
                    config=types.GenerateContentConfig(
                        system_instruction=persona,
                        max_output_tokens=600,
                    ),
                )
                text = (resp.text or "").strip()
            except Exception as e:
                print(f"AI error ({model}): {e}")
                continue
            if not text:
                continue
            if ALLOW_PASS and text.upper().startswith("PASS"):
                return None
            if text.lower().startswith(f"{name.lower()}:"):
                text = text[len(name) + 1 :].strip()
            print(f"Replied using {model}")
            return text[:1900]
        if r < rounds - 1:
            await asyncio.sleep(2)
    return None


@client.event
async def on_ready():
    print(f"Logged in as {client.user} (id {client.user.id})")
    print("Models in order:", GEMINI_MODELS)
    print(
        f"reply_chance={REPLY_CHANCE} cooldown={COOLDOWN_SECONDS} "
        f"followup={FOLLOWUP_SECONDS} allow_pass={ALLOW_PASS}"
    )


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
    in_conversation = (time.time() - last_spoke[cid]) < FOLLOWUP_SECONDS
    addressed = mentioned or replied_to_bot or in_conversation

    if not addressed:
        if random.random() > REPLY_CHANCE:
            return
        if time.time() - last_unprompted[cid] < COOLDOWN_SECONDS:
            return

    lock = locks[cid]
    if lock.locked() and not (mentioned or replied_to_bot):
        return  # already busy answering in this channel
    async with lock:
        reply = await generate_reply(cid, addressed)
        if not reply:
            return

        delay = min(MAX_DELAY, max(MIN_DELAY, len(reply) * TYPING_SECONDS_PER_CHAR))
        async with message.channel.typing():
            await asyncio.sleep(delay + random.random() * 0.5)

        if mentioned or replied_to_bot:
            sent = await message.reply(reply, mention_author=False)
        else:
            sent = await message.channel.send(reply)
        last_spoke[cid] = time.time()
        if not (mentioned or replied_to_bot):
            last_unprompted[cid] = time.time()
        history[cid].append(f"{my_name()}: {sent.content}")


client.run(DISCORD_TOKEN)
