"""
extras.py - wocks shop add-on.
Put this file next to bot.py. bot.py loads it right before bot.run().
Adds: a much smarter /talk brain, /output and /pick.
"""
import ast
import asyncio
import io
import operator as op
import os
import random
import re
import time
import uuid
from typing import Optional

import discord
from discord import app_commands

import __main__ as m

_rng = random.SystemRandom()
PO = discord.PermissionOverwrite

# =====================================================================
#  SMARTER TALK
# =====================================================================
CHARS = {
    "sukuna": (
        "wockssukuna", "Sukuna Heian",
        "the Heian-era form of Ryomen Sukuna, the King of Curses from Jujutsu Kaisen",
        r"\bsukuna\b|\bryomen\b|\bheian\b",
    ),
    "mahoraga": (
        "wocksmahoraga", "Mahoraga",
        "Divine General Mahoraga, the Jujutsu Kaisen shikigami that adapts to whatever it faces",
        r"\bmahoraga\b|\bmaho\b|\bdivine general\b",
    ),
    "gojo": (
        "wocksgojo", "Gojo Shinjuku",
        "Satoru Gojo from the Shinjuku Showdown, the strongest sorcerer in Jujutsu Kaisen",
        r"\bgojo\b|\bsatoru\b|\bshinjuku\b",
    ),
    "garou": (
        "wocksgarou", "Garou",
        "Garou, the Hero Hunter from One Punch Man",
        r"\bgarou\b|\bhero hunter\b",
    ),
}

KB = []


def K(pattern, *answers, q=False):
    """A topic: regex, a few ways to say it, and whether it needs to look like a question."""
    KB.append((re.compile(pattern, re.I), list(answers), q))


# ---- what the accounts are ----
K(r"\bwhat('?s|\s+is|\s+are)\s+(an?\s+)?animemon\b|\bwhat\s+(game|is\s+this\s+game)\b|\bwhat\s+is\s+animemon\b",
  "Animemon is the game these accounts are for. The accounts we sell come loaded with strong characters like:\n{lines}",
  "These are Animemon accounts, ready to log into. Most of them come with:\n{lines}",
  "Animemon is the game, and we sell accounts for it. A lot of them come with:\n{lines}")

K(r"\b(difference|diff|vs|versus|compare|comparison)\b|\bwhich\s+(one\s+)?(is\s+)?(better|best)\b|\bwhich\s+(one\s+)?should\s+i\b|\bwhat\s+should\s+i\s+(get|buy|pick)\b",
  "Quick rundown:\n• **Maxed Account** ({maxed_price}): fully maxed, comes loaded\n• **Specific Animemon Account** ({specific_price}): you choose the Animemon\n• **Custom Order**: you tell us exactly what you want, staff quotes it\nIf you just want the strongest ready to go, Maxed is the move. If you want one certain Animemon, go Specific.",
  "Maxed ({maxed_price}) is fully maxed and ready to go. Specific ({specific_price}) is when you want one particular Animemon. Custom is for anything else, staff quotes it. Not sure? Tell us what you want and staff will point you to the right one.")

K(r"\bmaxed\b.*\b(mean|means|meaning|include|includes|included|come|comes|have|has|contain|contains|inside|worth|good|get|got|what)\b"
  r"|\bwhat\b.*\bmaxed\b|\bwhat\s+does\s+maxed\b|\bwhats?\s+a\s+maxed\b",
  "A **Maxed Account** is a fully maxed Animemon account, **{maxed_price}**. Most come loaded with:\n{lines}\nIt lands in your DMs once staff confirms payment.",
  "Maxed means the account is fully maxed out ({maxed_price}). Most of them come with:\n{lines}\nStaff can tell you more about the exact one you'd get, just ask here.",
  "The **Maxed Account** ({maxed_price}) is our fully maxed one. You'll usually find stuff like:\n{lines}\nWant one? Tell us here and staff will take it from there.")

K(r"\bspecific\b|\b(pick|choose|select|request)\s+(the\s+|my\s+|an?\s+)?(animemon|character|unit)\b",
  "The **Specific Animemon Account** ({specific_price}) is for when you want an account with the Animemon you choose. Tell us which one and staff will check it for you.",
  "With **Specific Animemon Account** ({specific_price}) you pick the Animemon you want. Say which one right here and staff will confirm if we can do it.",
  "Yep, you can choose the Animemon. Go with **Specific Animemon Account** ({specific_price}) and tell us which one you're after.")

K(r"\bcustom\b",
  "A **Custom Order** is for when you want something exact. Tell us what you want and staff will give you a price and let you know if it's possible.",
  "Custom orders are quoted by staff. Say exactly what you're after in this ticket and they'll get back to you with a price.",
  "For a **Custom Order**, describe what you want here and staff will work out the price with you.")

K(r"\bpay\s*to\s*win\b|\bptw\b|\bp2w\b",
  "Pay To Win accounts are one of the account types we stock (they show up in restocks). Ask here and staff will tell you exactly what's on them and the price.",
  "We carry Pay To Win accounts too. Staff can tell you what comes on them and what they cost, just ask in here.")

K(r"\bwhat\b.*\b(on|in|inside|with|comes?\s+with|included|include|loaded|have|has)\b.*\b(account|accounts|it)\b"
  r"|\bwhich\s+animemon\b|\bwhat\s+animemon\b|\bwhat\s+(units?|characters?)\b|\bwhats?\s+on\s+(the|a)\s+account",
  "Most accounts come loaded with:\n{lines}\nFor the exact list on one account, ask staff here.",
  "You'll usually find these on them:\n{lines}\nStaff can give you the full list if you want it.",
  "Popular ones on most accounts:\n{lines}\nWant to know about a certain Animemon? Ask and staff will check.")

K(r"\b(level|lvl|gems?|coins?|currency|rerolls?|stats?|items?|inventory|rank|progress)\b",
  "Good question. Staff can give you the exact breakdown of what's on an account, so ask here and they'll answer.",
  "For the exact details (levels, items and so on) staff will tell you what's on the account you're getting. Ask in here.",
  q=True)

K(r"\b(mobile|ios|iphone|android|pc|computer|laptop|ipad|tablet|console|xbox|playstation|ps5|switch)\b",
  "An account is just a username and password, so you log in on whatever device the game supports. If something doesn't work, tell us here.",
  "You log in with the username and password we DM you, on any device the game works on. Any trouble, say so here and staff will help.",
  q=True)

K(r"\b(fresh|unique|unused|shared|one\s+buyer|sold\s+twice|resold)\b.*\baccount|\baccount.*\b(fresh|unique|unused|shared|sold\s+twice|resold)\b",
  "Each account gets sent to just one buyer. Once it's delivered it's removed from our stock, so the same login isn't sold twice.",
  "Every account goes to one buyer only, it comes out of stock the moment it's delivered.")

K(r"\b(hacked|stolen|stole|illegal)\b",
  "That's one for staff, they can speak to it directly. Ask here and they'll answer you.",
  "Staff can answer that properly, so ask it here and they'll get back to you.")

K(r"\bemail\b.*\b(account|come|included|include|with)\b|\b(does|do)\b.*\b(have|come with)\b.*\bemail\b",
  "Staff can tell you what's included with the login, email or not. Ask here and they'll confirm.",
  "Good question for staff, they'll let you know exactly what you get with the account.")

# ---- real numbers from the shop ----
K(r"\bhow\s+many\b.*\b(sold|sales|orders|customers|buyers|accounts\s+(have|did)\s+you)\b",
  "{__orders__}")
K(r"\bhow\s+many\b.*\b(members|people|users)\b|\bmember\s*count\b",
  "{__members__}")
K(r"\bhow\s+many\b.*\b(maxed|specific|accounts?|stock)\b.*\b(left|stock|have|available)\b"
  r"|\b(in\s+stock|stock|available|availability|any\s+left|got\s+any|have\s+any)\b",
  "{__stock__}", q=True)

# ---- buying and paying ----
K(r"\b(i|ive|i've)\s*(just\s*)?(paid|sent|payed|sent\s+it)\b|\bpayment\s+(sent|done|made|complete)\b|\bi\s+paid\b",
  "Got it, thanks! Staff will check and confirm your payment here. As soon as it's confirmed the account goes to your DMs.",
  "Nice, staff will confirm your payment in this ticket. Keep your DMs open so the account can reach you.")

K(r"\b(do\s+you|u|can\s+i)\b.*\b(accept|take|use|pay\s+with)\b.*\b(paypal|cash\s*app|cashapp|crypto|bitcoin|btc|eth|venmo|zelle|card|gift\s*card|robux|apple\s*pay|google\s*pay)\b",
  "Staff goes over the payment options with you in this ticket, so ask them here and they'll tell you what works.",
  "The accepted payment methods get sorted with staff right here. Tell them what you'd like to use.")

K(r"\b(sell|buy|trade|swap|exchange)\b.*\b(my|your)\b.*\b(account|animemon)\b",
  "For trades or buying accounts from you, staff has to look at it. Tell them what you have here.",
  "That's a staff thing. Say what you've got in this ticket and they'll let you know.")

K(r"\b(resell|re-?sell|reselling|wholesale|reseller)\b",
  "For reselling or big orders, tell staff how many you want here and they'll work something out with you.")

K(r"\b(share|sharing|give)\b.*\b(account|login|password)\b.*\b(friend|someone|others?|anyone)\b",
  "Better not to. Keep your account info to yourself, sharing a login is how accounts get lost.")

K(r"\b(worth\s+it|is\s+it\s+good|good\s+deal|cheap|expensive|overpriced)\b",
  "That's up to you, but you can check what other buyers said in {vouches}, and staff can answer anything before you buy.",
  "Have a look at {vouches} to see how it went for other buyers, and ask us anything you want here before you decide.")

# ---- how the server works ----
K(r"\bhow\b.*\b(open|make|create|start)\b.*\bticket\b|\bwhere\b.*\bticket\b",
  "Tap the button in {ticket} to open a ticket, or pick what you want in {purchase} and one opens for you.")

K(r"\bhow\b.*\b(close|delete)\b.*\bticket\b",
  "Press the red **Close Ticket** button at the top of the ticket and it closes. Tickets nobody talks in for a couple of days close by themselves too.")

K(r"\b(how|where)\b.*\b(vouch|review|rate|feedback)\b|\bleave\s+a\s+(vouch|review)\b",
  "Drop it in {vouches}. Say what you bought, how it went and how many stars. We'll also DM you a reminder after your order.")

K(r"\b(rules?|allowed|not\s+allowed|ban(ned)?\s+for|get\s+banned\s+for)\b",
  "The rules are in {rules}. Short version: be respectful, no spam, links or invites, no scams, and listen to staff.",
  q=True)

K(r"\b(roles?|ping\s*roles?|get\s+pinged|notifications?|pings?)\b.*\b(how|where|get|want)\b|\bhow\b.*\b(get|pick)\b.*\b(role|ping)\b",
  "You can pick your ping roles (restocks, giveaways, updates, announcements) in {roles} by reacting.")

K(r"\bverify\b|\bverification\b",
  "If the server has verification on, go to the verify channel and press **Verify**, then answer the quick math question. That opens the rest of the server.")

K(r"\b(how\s+long|when)\b.*\b(staff|owner|admin|mod|someone)\b.*\b(reply|respond|answer|here|online|come|get\s+back)\b"
  r"|\b(staff|owner|admin)\b.*\b(offline|asleep|busy|slow|afk)\b",
  "Staff will reply here as soon as they're on, usually pretty quick. Tell us what you need in the meantime so they can jump right in.",
  "Hang tight, staff will answer in this ticket soon. Say what you need now so it's ready when they show up.")

K(r"\bwho('?s|\s+is)\b.*\b(owner|boss|in\s+charge|runs?\s+this|admin)\b",
  "{__owner__}")

K(r"\b(giveaway|giveaways|free\s+accounts?|free\s+stuff|win\s+an?\s+account)\b",
  "Giveaways run in {giveaways}. Tap **Enter** on one to join, and grab the **Giveaway Pings** role in {roles} so you don't miss any. The owner also gives accounts away himself, ask staff here to find out more.",
  "Free accounts drop in {giveaways}, so keep an eye there and pick up **Giveaway Pings** in {roles}. Got one from the owner? Choose **Free Account** in the menu above or tell staff.")

K(r"\b(help|assist|support)\b.*\b(me|please|pls|plz)\b|^(help|help\s+me|i\s+need\s+help|can\s+you\s+help(\s+me)?)\W*$",
  "Of course! Tell me what's going on. I can help with prices, what's on the accounts, how buying works and delivery, or I can grab staff.",
  "I'm here. What do you need? Prices, what the accounts come with, how to buy or something with your order, just say it.")

# ---- small talk ----
K(r"\bgood\s+(morning|afternoon|evening|night)\b|\bgn\b|\bgm\b",
  "Good one to you too! What can I help you with?",
  "Hey, hope your day's going well. What do you need?")
K(r"\b(how\s+old|your\s+age)\b",
  "Age doesn't really apply to a bot, but I've been on shift the whole time 😄")
K(r"\bwhere\s+(are\s+you|do\s+you)\s+(from|live)\b",
  "I live inside this Discord server. Best location there is.")
K(r"\b(do\s+you|you)\s+(sleep|eat)\b",
  "Nope, I'm always on. That's the perk of being a bot.")
K(r"\b(favou?rite|fav)\s+anime\b|\bbest\s+anime\b",
  "Hard to pick, but with Sukuna, Gojo and Garou on the accounts I clearly have taste 😄 What's yours?")
K(r"\b(wyd|what\s+are\s+you\s+doing)\b",
  "Just hanging out in tickets waiting to help. What do you need?")
K(r"\b(i'?m|im|i\s+am)\s+bored\b|\bentertain\s+me\b",
  "Ask me for a joke, a coin flip or a dice roll, or tell me what you're after and I'll help with that.")
K(r"\b(flip\s+a\s+coin|coin\s+flip|heads\s+or\s+tails)\b",
  "{__coin__}")
K(r"\broll\s+(a\s+)?(dice|die|d\d+)\b",
  "{__dice__}")
K(r"\bwhat('?s|\s+is)\s+the\s+(time|date)\b|\bwhat\s+time\s+is\s+it\b|\bwhat\s+day\s+is\s+it\b",
  "{__time__}")


def _ctx(guild):
    def ch(suffix, fallback):
        c = m.find_channel(guild, suffix) if guild else None
        return c.mention if c else fallback

    return {
        "{purchase}": ch("purchase", "the purchase channel"),
        "{pricing}": ch("pricing", "the pricing channel"),
        "{vouches}": ch("vouches", "the vouches channel"),
        "{ticket}": ch("create-ticket", "the ticket channel"),
        "{restocks}": ch("restocks", "the restocks channel"),
        "{roles}": ch("roles", "the roles channel"),
        "{giveaways}": ch("giveaways", "the giveaways channel"),
        "{rules}": ch("rules", "the rules channel"),
        "{faq}": ch("faq", "the faq channel"),
        "{maxed_price}": m.PRODUCTS.get("Maxed Account", ("$10",))[0],
        "{specific_price}": m.PRODUCTS.get("Specific Animemon Account", ("$15",))[0],
        "{lines}": m.showcase_lines(),
        "{row}": m.showcase_row(),
    }


def _fill(text, ctx):
    for k, v in ctx.items():
        text = text.replace(k, v)
    return text


# ---- math ----
_OPS = {
    ast.Add: op.add, ast.Sub: op.sub, ast.Mult: op.mul,
    ast.Div: op.truediv, ast.Mod: op.mod, ast.Pow: op.pow,
}
_MATH = re.compile(
    r"^(?:what(?:'s|s|\s+is)\s+|calc(?:ulate)?\s*:?\s*|solve\s+|=\s*)?([\d\s.+\-*/()%^x×÷]+?)\s*(?:=|\?)?$", re.I
)


def _ev(n):
    if isinstance(n, ast.Expression):
        return _ev(n.body)
    if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(n.value, bool):
        return n.value
    if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
        v = _ev(n.operand)
        return -v if isinstance(n.op, ast.USub) else v
    if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
        a, b = _ev(n.left), _ev(n.right)
        if isinstance(n.op, ast.Pow) and (abs(b) > 100 or abs(a) > 1e6):
            raise ValueError("too big")
        return _OPS[type(n.op)](a, b)
    raise ValueError("bad")


def math_answer(low: str) -> Optional[str]:
    mt = _MATH.match(low.strip())
    if not mt:
        return None
    expr = mt.group(1).strip().replace("×", "*").replace("÷", "/").replace("^", "**")
    expr = re.sub(r"(?<=[\d)])\s*x\s*(?=[\d(])", "*", expr)
    if not re.search(r"[\d)]\s*(\*\*|[+\-*/%])\s*[\d(]", expr):
        return None
    try:
        val = _ev(ast.parse(expr, mode="eval"))
    except ZeroDivisionError:
        return "You can't divide by zero 😅"
    except Exception:
        return None
    if isinstance(val, float):
        val = int(val) if val.is_integer() else round(val, 6)
    shown = f"{val:,}" if isinstance(val, int) else str(val)
    return _rng.choice([f"That's **{shown}**.", f"**{shown}**.", f"It comes out to **{shown}**."])


def _dynamic(tag: str, guild) -> str:
    if tag == "__coin__":
        return _rng.choice(["Heads 🪙", "Tails 🪙"]) + " (flipped fair and square)"
    if tag == "__dice__":
        return f"🎲 You rolled a **{_rng.randint(1, 6)}**."
    if tag == "__time__":
        now = discord.utils.utcnow()
        return f"It's **{now.strftime('%H:%M')} UTC** on {now.strftime('%A, %B %d, %Y')}."
    if tag == "__members__":
        n = guild.member_count if guild else None
        return f"There are **{n}** members in the server right now." if n else "Not sure on the exact number right now."
    if tag == "__owner__":
        if guild and guild.owner_id:
            return f"The owner of the server is <@{guild.owner_id}>."
        return "The owner runs the shop. Staff will tell you more if you ask here."
    if tag == "__orders__":
        if guild:
            mine = m.guild_orders(guild.id)
            if mine:
                accts = sum(o["amount"] for o in mine)
                return f"We've sent out **{len(mine)}** orders so far, **{accts}** accounts in total. You can see what buyers said in {_ctx(guild)['{vouches}']}."
        return f"Check {_ctx(guild)['{vouches}']} to see what buyers say. Staff can answer anything else here."
    if tag == "__stock__":
        try:
            c = m.stock_counts()
        except Exception:
            c = {}
        mx, sp = c.get("Maxed", 0), c.get("Specific", 0)
        ctx = _ctx(guild)
        if mx or sp:
            parts = []
            if mx:
                parts.append(f"**{mx}** Maxed")
            if sp:
                parts.append(f"**{sp}** Specific")
            return (
                "Right now we have " + " and ".join(parts) + f" in stock. Want one? Tell us here, or order in {ctx['{purchase}']}."
            )
        return (
            f"Stock is empty at the moment, but restocks get posted in {ctx['{restocks}']}. "
            f"Grab **Restock Pings** in {ctx['{roles}']} and you'll know the second it happens. You can also ask staff about a custom order."
        )
    return ""


def kb_answer(text: str, guild, channel_id: int = 0) -> Optional[str]:
    low = text.lower().strip()
    if not low or len(low) > 500:
        return None
    # math first
    ma = math_answer(low)
    if ma:
        return ma
    ctx = _ctx(guild)
    question = m.is_question(low)

    # characters
    hits = [k for k, (_, _, _, pat) in CHARS.items() if re.search(pat, low)]
    if hits:
        out = []
        for k in hits[:3]:
            key, name, desc, _ = CHARS[k]
            out.append(f"{m.et(key)} **{name}** is {desc}. It's one of the Animemon most accounts come with.")
        out.append(_rng.choice([
            "Ask staff here if you want to confirm it's on the account you're getting.",
            "Want to be sure it's on yours? Tell staff here and they'll check.",
        ]))
        return "\n".join(out)

    for pattern, answers, needs_q in KB:
        if needs_q and not question:
            continue
        if pattern.search(low):
            choice = m.pick(answers, channel_id)
            if choice.startswith("{__") and choice.endswith("__}"):
                return _dynamic(choice[1:-1], guild)
            return _fill(choice, ctx)
    return None


_orig_quick = m.quick_reply
_orig_talk_answer = m.talk_answer


def quick_reply(text: str, channel_id: int = 0):
    try:
        r = _orig_quick(text, channel_id)
        if r:
            return r
    except Exception as e:
        print("quick_reply error:", e)
    try:
        chan = m.bot.get_channel(channel_id)
        guild = chan.guild if chan is not None else None
        return kb_answer(text, guild, channel_id)
    except Exception as e:
        print("kb error:", e)
        return None


def talk_answer(text: str, guild, channel_id: int = 0):
    try:
        r = kb_answer(text, guild, channel_id)
        if r:
            return r
    except Exception as e:
        print("kb error:", e)
    try:
        return _orig_talk_answer(text, guild, channel_id)
    except Exception as e:
        print("talk_answer error:", e)
        return None


_orig_prompt = m.talk_system_prompt


def talk_system_prompt(guild):
    base = _orig_prompt(guild)
    try:
        c = m.stock_counts()
        stock = f"Right now in stock: {c.get('Maxed', 0)} Maxed, {c.get('Specific', 0)} Specific."
    except Exception:
        stock = ""
    chars = "\n".join(f"- {n}: {d}" for _, n, d, _ in CHARS.values())
    extra = (
        "\n\nMORE SHOP KNOWLEDGE (use it, never contradict it):\n"
        "- Maxed Account: a fully maxed Animemon account, sent to DMs after payment is confirmed.\n"
        "- Specific Animemon Account: the customer chooses the Animemon, staff confirms it's available.\n"
        "- Custom Order: the customer says exactly what they want and staff quotes a price.\n"
        "- Pay To Win accounts also exist, staff gives the details.\n"
        "- Each account is sold to one buyer only and removed from stock once delivered.\n"
        f"- {stock}\n"
        f"- Animemon most accounts come with:\n{chars}\n"
        "- If you don't know a detail about the game or an account, say staff can confirm it instead of guessing.\n"
        "- Answer every question the customer asks, always give a reply, keep it short and correct."
    )
    return base + extra


_orig_talk_reply = m.talk_reply
_FALLBACK_COOL = {}


async def talk_reply(message, in_ticket, addressed):
    try:
        done = await _orig_talk_reply(message, in_ticket, addressed)
    except Exception as e:
        print("Talk error:", e)
        done = False
    if done or not addressed:
        return done
    try:
        member = message.author
        if not isinstance(member, discord.Member):
            return False
        text = (message.content or "").strip()
        text = re.sub(r"<@[!&]?\d+>", "", text).strip()
        if text.startswith(("/", "!")) or len(text) > 500:
            return False
        now = time.monotonic()
        key = (message.channel.id, member.id)
        if now - m.TALK_USER_COOLDOWN.get(key, -999) < 3 or now - _FALLBACK_COOL.get(key, -999) < 5:
            return False
        _FALLBACK_COOL[key] = now
        reply = m.pick(m.ADDRESSED_FALLBACK, message.channel.id)
        await message.reply(reply[:1900], mention_author=False, allowed_mentions=discord.AllowedMentions.none())
        return True
    except Exception as e:
        print("Talk fallback error:", e)
        return False


m.ADDRESSED_FALLBACK[:] = [
    "I'm here! I can help with prices, what's on the accounts, how buying works, delivery and giveaways. What do you need?",
    "Tell me a bit more and I'll help. I know the shop stuff best (prices, what's included, how to buy), or I can grab staff.",
    "Not 100% sure what you mean, but I can help with prices, ordering and delivery. Want me to get a staff member?",
    "Say that another way for me? I can answer questions about the accounts, prices and how to order, or call staff in.",
]
m.FALLBACK_REPLIES[:] = [
    "Good question. Staff will answer that as soon as they're on, so hang tight.",
    "That one's for staff, they'll reply here soon. Ask me about prices, what's included or how to buy in the meantime.",
    "I don't want to guess on that, staff will get back to you here.",
    "Staff will jump in and answer that for you. Anything else I can help with while you wait?",
    "Let me get a staff member for that one, they'll reply in this ticket.",
]

m.quick_reply = quick_reply
m.talk_answer = talk_answer
m.talk_system_prompt = talk_system_prompt
m.talk_reply = talk_reply

# =====================================================================
#  /output  (random account names + passwords)
# =====================================================================
OUTPUT_CHANNEL = "📤┃output"
NAMES_FILE = os.path.join(m.BASE_DIR, "generated_names.json")
_used = set(str(x).lower() for x in m.load_json(NAMES_FILE, []))

ING = ["Paying", "Buying", "Grinding", "Farming", "Maxing", "Hunting", "Summoning", "Rolling", "Chasing",
       "Stacking", "Unlocking", "Collecting", "Slaying", "Rushing", "Spending", "Flexing", "Climbing",
       "Dominating", "Sweating", "Gambling"]
GOAL = ["ToWin", "ToRule", "ToSlay", "ToFlex", "ToCarry", "ToMax", "ForGems", "ForFun", "ToWinBig"]
TAIL = ["Again", "Daily", "Forever", "Always", "Today", "Tonight", "Online", "Hard", "Anyway", "Twice", "Nonstop"]
ADJ = ["Cursed", "Divine", "Shadow", "Royal", "Silent", "Savage", "Golden", "Mystic", "Epic", "Elite", "Hollow",
       "Crimson", "Lunar", "Frozen", "Wicked", "Sacred", "Rogue", "Ancient", "Cosmic", "Infinite"]
NOUN = ["King", "Slayer", "Hunter", "Sorcerer", "Hero", "Reaper", "Wolf", "Dragon", "Ghost", "Titan", "Samurai",
        "Monarch", "Phantom", "Warden", "Knight", "Ronin", "Oni", "Shinobi", "Sage", "Legend"]
NOUN2 = ["Gamer", "Main", "Player", "Boss", "Master", "Lord", "Ace", "Rider", "Prime", "Vet"]


def _taken_names() -> set:
    taken = set(_used)
    for rel in m.STOCK_FILES.values():
        try:
            for line in m.read_stock(os.path.join(m.BASE_DIR, rel)):
                taken.add(line.split(":", 1)[0].lower())
        except Exception:
            pass
    for g in list(m.GIVEAWAYS.values()):
        if g.get("username"):
            taken.add(str(g["username"]).lower())
    for j in list(PENDING.values()):
        taken.add(str(j.get("username", "")).lower())
    return taken


def _make_username(taken: set) -> str:
    for _ in range(400):
        style = _rng.randint(1, 4)
        force = style == 3
        if style == 1:
            base = _rng.choice(ING) + _rng.choice(GOAL) + _rng.choice(TAIL)
        elif style == 2:
            base = _rng.choice(ADJ) + _rng.choice(NOUN) + _rng.choice(NOUN2)
        elif style == 3:
            base = _rng.choice(ADJ) + _rng.choice(NOUN)
        else:
            base = _rng.choice(ING) + _rng.choice(NOUN) + _rng.choice(TAIL)
        name = base
        if force or name.lower() in taken or _rng.random() < 0.6:
            name = base + str(_rng.randint(10, 9999))
        if 8 <= len(name) <= 20 and name.lower() not in taken and re.fullmatch(r"[A-Za-z0-9]+", name):
            return name
    while True:  # last resort, always unique
        name = _rng.choice(ADJ) + _rng.choice(NOUN) + str(_rng.randint(100000, 999999))
        if len(name) <= 20 and name.lower() not in taken:
            return name


def _make_password(kind: str) -> str:
    word = "MaxedOutAccount" if kind == "Maxed" else "PayToWinAccount"
    return f"{word}{_rng.randint(1000, 9999)}"


def generate_accounts(amount: int, kind: str) -> list:
    taken = _taken_names()
    out = []
    for i in range(amount):
        k = kind if kind in ("Maxed", "Specific") else ("Maxed" if i % 2 == 0 else "Specific")
        name = _make_username(taken)
        taken.add(name.lower())
        _used.add(name.lower())
        out.append((name, _make_password(k)))
    m.save_json(NAMES_FILE, sorted(_used))
    return out


async def ensure_output_channel(guild: discord.Guild) -> discord.TextChannel:
    channel = m.find_channel(guild, "output")
    if channel:
        return channel
    staff = discord.utils.get(guild.roles, name=m.STAFF_ROLE)
    overwrites = {
        guild.default_role: PO(view_channel=False),
        guild.me: PO(view_channel=True, send_messages=True, embed_links=True, attach_files=True,
                     read_message_history=True),
    }
    if staff:
        overwrites[staff] = PO(view_channel=True, send_messages=False, read_message_history=True)
    category = next((c for c in guild.categories if c.name.upper().endswith("STAFF")), None)
    return await guild.create_text_channel(
        OUTPUT_CHANNEL, category=category, overwrites=overwrites,
        topic="Random account names and passwords from /output. Staff only.",
    )


m.LOG_CHANNELS = tuple(m.LOG_CHANNELS) + ("output",)


def _chunks(lines: list, limit: int = 1800) -> list:
    out, cur = [], ""
    for line in lines:
        if len(cur) + len(line) + 1 > limit and cur:
            out.append(cur)
            cur = ""
        cur += line + "\n"
    if cur:
        out.append(cur)
    return out


@m.bot.tree.command(name="output", description="Get random account names and passwords to create (staff only)")
@app_commands.describe(
    amount="How many accounts",
    format="A txt file or a normal message",
    send_to="Where to send it",
    kind="Which password style (Maxed, Specific or Mixed)",
)
@app_commands.choices(
    format=[
        app_commands.Choice(name="📄 A txt file", value="file"),
        app_commands.Choice(name="💬 A message", value="message"),
    ],
    send_to=[
        app_commands.Choice(name="🔐 The staff output channel", value="channel"),
        app_commands.Choice(name="👀 Here (only you see it)", value="here"),
        app_commands.Choice(name="📩 My DMs", value="dm"),
    ],
    kind=[
        app_commands.Choice(name="Maxed", value="Maxed"),
        app_commands.Choice(name="Specific", value="Specific"),
        app_commands.Choice(name="Mixed", value="Mixed"),
    ],
)
@m.staff_only()
async def output_cmd(
    interaction: discord.Interaction,
    amount: app_commands.Range[int, 1, 200],
    format: app_commands.Choice[str],
    send_to: app_commands.Choice[str],
    kind: Optional[app_commands.Choice[str]] = None,
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    kind_v = kind.value if kind else "Maxed"
    accounts = generate_accounts(amount, kind_v)
    lines = [f"{u}:{p}" for u, p in accounts]
    as_file = format.value == "file"
    stamp = time.strftime("%Y%m%d-%H%M%S")
    fname = f"accounts_{kind_v.lower()}_{amount}_{stamp}.txt"

    embed = m.styled(
        f"{m.et('wocksgem')} Account output",
        f"**{amount}** random account{'s' if amount != 1 else ''} to create.\n{m.DIVIDER}",
        color=discord.Color.green(), banner=False, thumb="wocksgem",
    )
    embed.add_field(name="Style", value=kind_v, inline=True)
    embed.add_field(name="Format", value="Txt file" if as_file else "Message", inline=True)
    embed.add_field(name="By", value=interaction.user.mention, inline=True)
    embed.add_field(
        name=f"{m.et('wockswarn')} Heads up",
        value="Each line is `username:password`. Make the accounts in the game first, then add them with /addstock. "
              "Names are checked against your stock, giveaways and every earlier output, so they never repeat here.",
        inline=False,
    )

    async def deliver(target_send):
        """target_send(**kw) sends one message. Returns after everything is sent."""
        if as_file:
            data = ("\n".join(lines) + "\n").encode("utf-8")
            await target_send(embed=embed, file=discord.File(io.BytesIO(data), filename=fname))
        else:
            parts = _chunks(lines)
            await target_send(embed=embed)
            for part in parts:
                await target_send(content=f"```\n{part}```")

    dest = send_to.value
    note = ""
    try:
        if dest == "channel":
            ch = await ensure_output_channel(guild)

            async def send_ch(**kw):
                await ch.send(allowed_mentions=discord.AllowedMentions.none(), **kw)

            await deliver(send_ch)
            note = f"✅ Sent **{amount}** to {ch.mention}."
        elif dest == "dm":
            try:
                async def send_dm(**kw):
                    await interaction.user.send(**kw)

                await deliver(send_dm)
                note = f"✅ Sent **{amount}** to your DMs."
            except discord.Forbidden:
                dest = "here"
                note = "⚠️ Your DMs are closed, so here they are instead."
        if dest == "here":
            async def send_here(**kw):
                await interaction.followup.send(ephemeral=True, **kw)

            await deliver(send_here)
            note = note or f"✅ Here are your **{amount}** accounts."
    except discord.HTTPException as e:
        return await interaction.followup.send(f"I couldn't send that: {e}", ephemeral=True)
    if note:
        await interaction.followup.send(note, ephemeral=True)


# =====================================================================
#  /pick  (random free account for a random member)
# =====================================================================
PICK_FILE = os.path.join(m.BASE_DIR, "pick_pending.json")
PENDING = m.load_json(PICK_FILE, {})
_PICK_TASKS = set()
_state = {"resumed": False}

WIN_LINES = [
    "{u} you were randomly picked for a free account 🎉 it's in your DMs right now, so keep them open or go check them for the info. And never share the account info with anyone, keep it private.",
    "{u} congrats, the random pick landed on you! You get a free account, it's sitting in your DMs. Make sure your DMs stay open and check them for the info, and don't share it with anybody, keep it private.",
    "yo {u}, you got randomly picked for a free account 🙌 go check your DMs for the info (keep them open). Don't ever share the account info, keep it to yourself.",
    "{u} lucky you, you were picked at random for a free account 🍀 the account is in your DMs. Keep your DMs open or check them for the details, and keep the info private, never share it.",
    "Nice one {u}, you were randomly picked for a free account. It's in your DMs, so check them for the info and keep them open. Remember to never share the account info with anyone, always keep it private.",
    "{u} the random pick chose you, so you're getting a free account 🎁 it's in your DMs, keep them open or check them for the information. Don't share it with anyone, keep it private.",
]


def _save_pending():
    m.save_json(PICK_FILE, PENDING)


def _countdown_embed(job: dict, state: str = "waiting", winner=None) -> discord.Embed:
    end = int(job["end_ts"])
    if state == "waiting":
        embed = m.styled(
            f"{m.et('wocksgiveaway')} Random pick incoming",
            f"A random member is about to get a **free account**.\n\n{m.DIVIDER}",
            thumb="wocksgiveaway",
        )
        embed.add_field(name="⏰ Picking", value=f"<t:{end}:R>\n<t:{end}:f>", inline=True)
        embed.add_field(name=f"{m.et('wocksticket')} Who can win", value="Everyone in the server except staff and bots.", inline=True)
        embed.add_field(name="👤 Host", value=f"<@{job['host_id']}>", inline=True)
        embed.add_field(
            name=f"{m.et('wockswarn')} Heads up",
            value="Keep your DMs open so the account can reach you.",
            inline=False,
        )
        return embed
    if state == "done" and winner is not None:
        embed = m.styled(
            f"{m.et('wocksgiveaway')} Random pick finished",
            f"The account is on its way to the winner's DMs.\n\n{m.DIVIDER}",
            color=discord.Color.dark_grey(), banner=False,
        )
        embed.add_field(name=f"{m.et('wocksstar')} Winner", value=winner.mention, inline=True)
        embed.add_field(name="👤 Host", value=f"<@{job['host_id']}>", inline=True)
        return embed
    return m.styled(
        f"{m.et('wocksgiveaway')} Random pick finished",
        "Nobody could be picked this time. Staff will sort it out.",
        color=discord.Color.dark_grey(), banner=False,
    )


async def do_pick(job: dict, pool_size: Optional[list] = None):
    """Picks a random non-staff, non-bot member, DMs them the account and announces it.
    Returns (winner or None, how many people were eligible)."""
    guild = m.bot.get_guild(job["guild_id"])
    if guild is None:
        return None, 0
    channel = guild.get_channel(job["channel_id"])
    try:
        if not guild.chunked:
            await guild.chunk()
    except Exception:
        pass
    pool = [x for x in guild.members if not x.bot and not m.is_exempt(x)]
    total = len(pool)
    _rng.shuffle(pool)
    winner = None
    for cand in pool[:60]:
        try:
            await m.send_account_dm(cand, job["username"], job["password"], "free account")
            winner = cand
            break
        except discord.HTTPException:
            continue  # DMs closed, next person

    msg = None
    if job.get("message_id") and channel is not None:
        try:
            msg = await channel.fetch_message(int(job["message_id"]))
        except discord.HTTPException:
            msg = None
    if msg is not None:
        try:
            await msg.edit(embed=_countdown_embed(job, "done", winner))
        except discord.HTTPException:
            pass

    if winner is None:
        return None, total

    try:
        entry = m.record_order(guild, winner, "Free account", 1, job["host_id"], "Random pick")
        await m.log_order(guild, entry)
    except Exception as e:
        print("Pick order log error:", e)

    if channel is not None:
        embed = m.styled(
            f"{m.et('wocksgiveaway')} Random pick",
            f"> A free account just got picked.\n\n{m.DIVIDER}",
            color=discord.Color.green(), thumb="wocksgem",
        )
        embed.add_field(name=f"{m.et('wocksstar')} Winner", value=winner.mention, inline=True)
        embed.add_field(name=f"{m.et('wocksticket')} Picked from", value=f"{total} members", inline=True)
        embed.add_field(name="👤 Host", value=f"<@{job['host_id']}>", inline=True)
        embed.add_field(
            name=f"{m.et('wocksdm')} Where is it?",
            value="In the winner's DMs. Keep them open, and never share the account info.",
            inline=False,
        )
        line = _rng.choice(WIN_LINES).replace("{u}", winner.mention)
        try:
            await channel.send(
                **m.banner_kwargs(
                    content=line, embed=embed,
                    allowed_mentions=discord.AllowedMentions(users=[winner]),
                )
            )
        except discord.HTTPException as e:
            print("Pick announce failed:", e)
    return winner, total


async def _notify_host(job: dict, text: str):
    try:
        user = m.bot.get_user(job["host_id"]) or await m.bot.fetch_user(job["host_id"])
        await user.send(text)
    except discord.HTTPException:
        pass


async def _finish_timed(key: str):
    job = PENDING.get(key)
    if not job:
        return
    try:
        winner, total = await do_pick(job)
    except Exception as e:
        print("Pick error:", e)
        winner, total = None, 0
    PENDING.pop(key, None)
    _save_pending()
    if winner is None:
        await _notify_host(
            job,
            "🎲 The random pick finished but I couldn't find anyone who can get the account "
            "(everyone eligible has DMs closed, or nobody is eligible). The account wasn't sent to anybody.\n"
            f"Username: `{job['username']}`\nPassword: `{job['password']}`",
        )


async def _run_timer(key: str):
    try:
        await m.bot.wait_until_ready()
        job = PENDING.get(key)
        if not job:
            return
        delay = job["end_ts"] - time.time()
        if delay > 0:
            await asyncio.sleep(delay)
        await _finish_timed(key)
    except Exception as e:
        print("Pick timer error:", e)


def _schedule(key: str):
    task = asyncio.create_task(_run_timer(key))
    _PICK_TASKS.add(task)
    task.add_done_callback(_PICK_TASKS.discard)


async def _resume_picks():
    if _state["resumed"]:
        return
    _state["resumed"] = True
    for key in list(PENDING.keys()):
        _schedule(key)


m.bot.add_listener(_resume_picks, "on_ready")


@m.bot.tree.command(name="pick", description="Randomly pick a member (no staff, no bots) for a free account")
@app_commands.describe(
    username="The account's username",
    password="The account's password",
    duration="Optional: wait first, like 30s, 10m, 2h or 1d (leave empty to pick right now)",
)
@m.staff_only()
async def pick_cmd(
    interaction: discord.Interaction,
    username: app_commands.Range[str, 1, 100],
    password: app_commands.Range[str, 1, 100],
    duration: Optional[str] = None,
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    seconds = 0
    if duration:
        seconds = m.parse_duration(duration)
        if seconds is None or seconds < 5 or seconds > 7 * 86400:
            return await interaction.followup.send(
                "Use a time like `30s`, `10m`, `2h` or `1d` (5 seconds to 7 days), or leave it empty to pick now.",
                ephemeral=True,
            )

    job = {
        "guild_id": guild.id,
        "channel_id": interaction.channel.id,
        "host_id": interaction.user.id,
        "username": username.strip(),
        "password": password.strip(),
        "end_ts": int(time.time()) + seconds,
        "message_id": None,
    }

    if seconds == 0:
        winner, total = await do_pick(job)
        if winner is None:
            return await interaction.followup.send(
                "I couldn't find anyone I can send it to. Everyone eligible has their DMs closed, or there's nobody "
                "eligible (staff and bots can't be picked). Nothing was sent.",
                ephemeral=True,
            )
        return await interaction.followup.send(
            f"✅ Picked {winner.mention} out of **{total}** members. The account is in their DMs.", ephemeral=True
        )

    try:
        message = await interaction.channel.send(**m.banner_kwargs(embed=_countdown_embed(job)))
    except discord.HTTPException:
        return await interaction.followup.send(
            "I couldn't post in this channel. Check my permissions here.", ephemeral=True
        )
    job["message_id"] = message.id
    key = f"{guild.id}-{uuid.uuid4().hex[:10]}"
    PENDING[key] = job
    _save_pending()
    _schedule(key)
    await interaction.followup.send(
        f"✅ Random pick starts <t:{job['end_ts']}:R>. I'll DM the account to whoever gets picked.", ephemeral=True
    )


print("extras loaded: smarter talk, /output, /pick")
