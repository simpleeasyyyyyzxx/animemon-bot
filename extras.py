"""
extras.py - wocks shop add-on (loaded by bot.py right before bot.run).
Smart offline talk, order tracker, payment proofs, auto-delivery, tiers, referrals,
invite tracker, leaderboard, live stock panel, scheduled restocks, unpaid-ticket strikes,
replacements, dashboard, /output and /pick.
"""
import __main__ as _m

# use everything bot.py already defined (functions, constants, the bot itself)
globals().update({k: v for k, v in vars(_m).items() if not k.startswith("__")})

import difflib
import ast
import hmac
import operator as _op
import secrets
import uuid
from aiohttp import web

_rng = random.SystemRandom()
PO = discord.PermissionOverwrite

# ---- the originals I wrap (captured before I redefine them) ----
_orig_quick_reply = quick_reply
_orig_talk_answer = talk_answer
_orig_talk_system_prompt = talk_system_prompt
_orig_talk_reply = talk_reply
_orig_create_ticket = create_ticket
_orig_record_order = record_order
_orig_setup_hook = Bot.setup_hook

# ---- all the new data lives in one file ----
X_FILE = os.path.join(BASE_DIR, "shop_data.json")
X = load_json(X_FILE, {})
if not isinstance(X, dict):
    X = {}
for _k, _v in {
    "tickets": {}, "proofs": {}, "repl_req": {}, "replacements": [], "strikes": {},
    "ref_codes": {}, "user_codes": {}, "referrals": {}, "rewards": {}, "joins": {},
    "schedules": {}, "stockpanel": {}, "leaderboard": {}, "vouches": {}, "settings": {},
    "picks": {}, "tiers": {},
}.items():
    X.setdefault(_k, _v)


def save_x():
    save_json(X_FILE, X)


PAID_KINDS = ("Maxed", "Specific", "Custom")
KIND_PRODUCT = {"Maxed": "Maxed Account", "Specific": "Specific Animemon Account", "Custom": "Custom Order"}
PRODUCT_KIND = {v: k for k, v in KIND_PRODUCT.items()}

# new staff-only logs, and the leaderboard, get picked up by /updateroles
LOG_CHANNELS = tuple(LOG_CHANNELS) + ("output", "replacements", "invite-logs")
READ_ONLY_CHANNELS = tuple(READ_ONLY_CHANNELS) + ("leaderboard",)


# ---------- small helpers ----------
def is_staff_member(member) -> bool:
    return isinstance(member, discord.Member) and not member.bot and is_exempt(member)


async def get_member_safe(guild: discord.Guild, uid: int) -> Optional[discord.Member]:
    member = guild.get_member(uid)
    if member is not None:
        return member
    try:
        return await guild.fetch_member(uid)
    except discord.HTTPException:
        return None


def paid_orders(guild_id: int, uid: Optional[int] = None) -> list:
    return [
        o for o in ORDERS
        if o["guild_id"] == guild_id and o["kind"] in PAID_KINDS and (uid is None or o["buyer_id"] == uid)
    ]


def accounts_bought(guild_id: int, uid: int) -> int:
    return sum(o["amount"] for o in paid_orders(guild_id, uid))


def price_value(kind: str) -> Optional[float]:
    price = PRODUCTS.get(KIND_PRODUCT.get(kind, ""), ("",))[0]
    found = re.search(r"\d+(?:\.\d+)?", price)
    return float(found.group(0)) if found else None


def staff_ping(guild: discord.Guild) -> str:
    staff = discord.utils.get(guild.roles, name=STAFF_ROLE)
    return staff.mention if staff else ""


async def ensure_staff_channel(guild: discord.Guild, name: str, topic: str, writable: bool = False):
    channel = find_channel(guild, name.split("┃")[-1])
    if channel:
        return channel
    staff = discord.utils.get(guild.roles, name=STAFF_ROLE)
    overwrites = {
        guild.default_role: PO(view_channel=False),
        guild.me: PO(view_channel=True, send_messages=True, embed_links=True, attach_files=True,
                     read_message_history=True),
    }
    if staff:
        overwrites[staff] = PO(view_channel=True, send_messages=writable, read_message_history=True)
    category = next((c for c in guild.categories if c.name.upper().endswith("STAFF")), None)
    return await guild.create_text_channel(name, category=category, overwrites=overwrites, topic=topic)


async def staff_say(guild: discord.Guild, text: str = None, embed: discord.Embed = None):
    channel = find_channel(guild, "staff-chat")
    if channel is None:
        return
    try:
        await channel.send(text, embed=embed, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass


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
    """A topic: regex, a few ways to say it, and whether it must look like a question."""
    KB.append((re.compile(pattern, re.I), list(answers), q))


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

K(r"\bhow\s+many\b.*\b(sold|sales|orders|customers|buyers|accounts\s+(have|did)\s+you)\b", "{__orders__}")
K(r"\bhow\s+many\b.*\b(members|people|users)\b|\bmember\s*count\b", "{__members__}")
K(r"\bhow\s+many\b.*\b(maxed|specific|accounts?|stock)\b.*\b(left|stock|have|available)\b"
  r"|\b(in\s+stock|stock|available|availability|any\s+left|got\s+any|have\s+any)\b",
  "{__stock__}", q=True)

K(r"\b(order\s+status|where\s*(is|'?s)\s+my\s+(order|account)|status\s+of\s+my|track(ing)?\s+(my\s+)?order)\b",
  "Check the **order tracker** at the top of this ticket. It shows Awaiting payment, Paid, Delivering and Delivered. Once your payment's confirmed the account goes to your DMs.",
  "Your order tracker in this ticket updates by itself as staff move your order along. When it says Delivered, check your DMs.")

K(r"\b(proof|screenshot|receipt)\b",
  "Press **📸 I've paid** on the order tracker, then send your payment screenshot in this ticket. Staff will confirm it and your account gets sent to your DMs.",
  "After you pay, tap **📸 I've paid** on the tracker and upload a screenshot right here. Staff confirms it and delivery starts.")

K(r"\b(replace|replacement|swap)\b|\b(account|login|it)\b.*\b(not\s+working|doesn'?t\s+work|does\s+not\s+work|won'?t\s+(work|log)|invalid|wrong\s+password|banned|locked)\b",
  "Sorry about that! Press **⚠️ Account not working** on the order tracker in this ticket, tell us what happens and staff will check it and replace it if it needs it.",
  "That's no good, sorry! Tap **⚠️ Account not working** on the tracker and say what you see when you log in. Staff will look into it and sort a replacement if it's needed.")

K(r"\b(tier|tiers|vip|loyalty|perks?|buyer\s+roles?|bronze|silver|gold|diamond)\b", "{__tiers__}")
K(r"\b(refer|referral|referrals|refer\s+a\s+friend|promo\s*code|referral\s*code)\b",
  "Use `/referral` to get your personal code. When a friend uses `/redeem` with it and buys their first account, you earn a reward. Open a ticket to claim it.",
  "Got a friend who wants an account? Run `/referral` for your code, they use `/redeem`, and when they buy you earn a reward.")
K(r"\b(leaderboard|top\s+buyers|top\s+inviters)\b",
  "Run `/leaderboard` to see the top buyers and top inviters. It also gets posted every week.")
K(r"\bhow\s+many\s+invites\b|\binvite\s+(stats|count|tracker)\b",
  "Run `/invites` to see how many people you've invited.")

K(r"\b(i|ive|i've)\s*(just\s*)?(paid|sent|payed|sent\s+it)\b|\bpayment\s+(sent|done|made|complete)\b|\bi\s+paid\b",
  "Got it, thanks! Press **📸 I've paid** on the order tracker and send your screenshot here so staff can confirm it. As soon as it's confirmed the account goes to your DMs.",
  "Nice! Tap **📸 I've paid** on the tracker, upload your screenshot in this ticket and staff will confirm. Keep your DMs open.")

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

K(r"\bwho('?s|\s+is)\b.*\b(owner|boss|in\s+charge|runs?\s+this|admin)\b", "{__owner__}")

K(r"\b(giveaway|giveaways|free\s+accounts?|free\s+stuff|win\s+an?\s+account)\b",
  "Giveaways run in {giveaways}. Tap **Enter** on one to join, and grab the **Giveaway Pings** role in {roles} so you don't miss any. The owner also gives accounts away himself, ask staff here to find out more.",
  "Free accounts drop in {giveaways}, so keep an eye there and pick up **Giveaway Pings** in {roles}. Got one from the owner? Choose **Free Account** in the menu above or tell staff.")

K(r"\b(help|assist|support)\b.*\b(me|please|pls|plz)\b|^(help|help\s+me|i\s+need\s+help|can\s+you\s+help(\s+me)?)\W*$",
  "Of course! Tell me what's going on. I can help with prices, what's on the accounts, how buying works and delivery, or I can grab staff.",
  "I'm here. What do you need? Prices, what the accounts come with, how to buy or something with your order, just say it.")

K(r"\bgood\s+(morning|afternoon|evening|night)\b|\bgn\b|\bgm\b",
  "Good one to you too! What can I help you with?",
  "Hey, hope your day's going well. What do you need?")
K(r"\b(how\s+old|your\s+age)\b", "Age doesn't really apply to a bot, but I've been on shift the whole time 😄")
K(r"\bwhere\s+(are\s+you|do\s+you)\s+(from|live)\b", "I live inside this Discord server. Best location there is.")
K(r"\b(do\s+you|you)\s+(sleep|eat)\b", "Nope, I'm always on. That's the perk of being a bot.")
K(r"\b(favou?rite|fav)\s+anime\b|\bbest\s+anime\b",
  "Hard to pick, but with Sukuna, Gojo and Garou on the accounts I clearly have taste 😄 What's yours?")
K(r"\b(wyd|what\s+are\s+you\s+doing)\b", "Just hanging out in tickets waiting to help. What do you need?")
K(r"\b(i'?m|im|i\s+am)\s+bored\b|\bentertain\s+me\b",
  "Ask me for a joke, a coin flip or a dice roll, or tell me what you're after and I'll help with that.")
K(r"\b(flip\s+a\s+coin|coin\s+flip|heads\s+or\s+tails)\b", "{__coin__}")
K(r"\broll\s+(a\s+)?(dice|die|d\d+)\b", "{__dice__}")
K(r"\bwhat('?s|\s+is)\s+the\s+(time|date)\b|\bwhat\s+time\s+is\s+it\b|\bwhat\s+day\s+is\s+it\b", "{__time__}")


def talk_ctx(guild) -> dict:
    def ch(suffix, fallback):
        c = find_channel(guild, suffix) if guild else None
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
        "{maxed_price}": PRODUCTS.get("Maxed Account", ("$10",))[0],
        "{specific_price}": PRODUCTS.get("Specific Animemon Account", ("$15",))[0],
        "{lines}": showcase_lines(),
        "{row}": showcase_row(),
    }


def talk_fill(text: str, ctx: dict) -> str:
    for k, v in ctx.items():
        text = text.replace(k, v)
    return text


_OPS = {
    ast.Add: _op.add, ast.Sub: _op.sub, ast.Mult: _op.mul,
    ast.Div: _op.truediv, ast.Mod: _op.mod, ast.Pow: _op.pow,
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
    found = _MATH.match(low.strip())
    if not found:
        return None
    expr = found.group(1).strip().replace("×", "*").replace("÷", "/").replace("^", "**")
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


def talk_dynamic(tag: str, guild) -> str:
    ctx = talk_ctx(guild)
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
    if tag == "__tiers__":
        return tiers_text()
    if tag == "__orders__":
        if guild:
            mine = guild_orders(guild.id)
            if mine:
                accts = sum(o["amount"] for o in mine)
                return f"We've sent out **{len(mine)}** orders so far, **{accts}** accounts in total. See what buyers said in {ctx['{vouches}']}."
        return f"Check {ctx['{vouches}']} to see what buyers say. Staff can answer anything else here."
    if tag == "__stock__":
        try:
            c = stock_counts()
        except Exception:
            c = {}
        mx, sp = c.get("Maxed", 0), c.get("Specific", 0)
        if mx or sp:
            parts = []
            if mx:
                parts.append(f"**{mx}** Maxed")
            if sp:
                parts.append(f"**{sp}** Specific")
            return "Right now we have " + " and ".join(parts) + f" in stock. Want one? Tell us here, or order in {ctx['{purchase}']}."
        return (
            f"Stock is empty at the moment, but restocks get posted in {ctx['{restocks}']}. "
            f"Grab **Restock Pings** in {ctx['{roles}']} and you'll know the second it happens. You can also ask staff about a custom order."
        )
    return ""


def kb_answer(text: str, guild, channel_id: int = 0) -> Optional[str]:
    low = text.lower().strip()
    if not low or len(low) > 500:
        return None
    ma = math_answer(low)
    if ma:
        return ma
    ctx = talk_ctx(guild)
    question = is_question(low)
    hits = [k for k, (_, _, _, pat) in CHARS.items() if re.search(pat, low)]
    if hits:
        out = []
        for k in hits[:3]:
            key, name, desc, _ = CHARS[k]
            out.append(f"{et(key)} **{name}** is {desc}. It's one of the Animemon most accounts come with.")
        out.append(_rng.choice([
            "Ask staff here if you want to confirm it's on the account you're getting.",
            "Want to be sure it's on yours? Tell staff here and they'll check.",
        ]))
        return "\n".join(out)
    for pattern, answers, needs_q in KB:
        if needs_q and not question:
            continue
        if pattern.search(low):
            choice = pick(answers, channel_id)
            if choice.startswith("{__") and choice.endswith("__}"):
                return talk_dynamic(choice[1:-1], guild)
            return talk_fill(choice, ctx)
    return None


def quick_reply(text: str, channel_id: int = 0):
    try:
        r = _orig_quick_reply(text, channel_id)
        if r:
            return r
    except Exception as e:
        print("quick_reply error:", e)
    try:
        chan = bot.get_channel(channel_id)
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


def talk_system_prompt(guild):
    base = _orig_talk_system_prompt(guild)
    try:
        c = stock_counts()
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
        "- Tickets have an order tracker. After paying, the customer presses 'I've paid' and uploads a screenshot, "
        "staff confirms, and the account is sent to their DMs. If an account doesn't work they press 'Account not working'.\n"
        "- Buyer tiers (Bronze, Silver, Gold, Diamond) come from how many accounts someone bought. "
        "/referral gives a code, a friend uses /redeem, and the referrer earns a reward after the friend's first purchase.\n"
        f"- {stock}\n"
        f"- Animemon most accounts come with:\n{chars}\n"
        "- If you don't know a detail about the game or an account, say staff can confirm it instead of guessing.\n"
        "- Answer every question the customer asks, always give a reply, keep it short and correct."
    )
    return base + extra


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
        text = re.sub(r"<@[!&]?\d+>", "", (message.content or "")).strip()
        if text.startswith(("/", "!")) or len(text) > 500:
            return False
        now = time.monotonic()
        key = (message.channel.id, member.id)
        if now - TALK_USER_COOLDOWN.get(key, -999) < 3 or now - _FALLBACK_COOL.get(key, -999) < 5:
            return False
        _FALLBACK_COOL[key] = now
        reply = pick(ADDRESSED_FALLBACK, message.channel.id)
        await message.reply(reply[:1900], mention_author=False, allowed_mentions=discord.AllowedMentions.none())
        return True
    except Exception as e:
        print("Talk fallback error:", e)
        return False


ADDRESSED_FALLBACK[:] = [
    "I'm here! I can help with prices, what's on the accounts, how buying works, delivery and giveaways. What do you need?",
    "Tell me a bit more and I'll help. I know the shop stuff best (prices, what's included, how to buy), or I can grab staff.",
    "Not 100% sure what you mean, but I can help with prices, ordering and delivery. Want me to get a staff member?",
    "Say that another way for me? I can answer questions about the accounts, prices and how to order, or call staff in.",
]
FALLBACK_REPLIES[:] = [
    "Good question. Staff will answer that as soon as they're on, so hang tight.",
    "That one's for staff, they'll reply here soon. Ask me about prices, what's included or how to buy in the meantime.",
    "I don't want to guess on that, staff will get back to you here.",
    "Staff will jump in and answer that for you. Anything else I can help with while you wait?",
    "Let me get a staff member for that one, they'll reply in this ticket.",
]


# =====================================================================
#  OFFLINE BRAIN (no API key needed): typo fixing, slang, multi-question
#  answers, follow-up memory, word math, percents and unit conversions
# =====================================================================
SLANG = {
    "wher": "where", "ordr": "order", "ordrs": "orders", "stok": "stock", "wat": "what", "wht": "what",
    "hw": "how", "mch": "much", "pric": "price", "acount": "account", "accout": "account",
    "u": "you", "ur": "your", "r": "are", "pls": "please", "plz": "please", "thx": "thanks", "tysm": "thanks",
    "wanna": "want to", "gonna": "going to", "idk": "i do not know", "abt": "about", "bc": "because",
    "cuz": "because", "rn": "right now", "acc": "account", "accs": "accounts", "acct": "account",
    "accts": "accounts", "maxd": "maxed", "whats": "what is", "hows": "how is", "wheres": "where is",
    "im": "i am", "ive": "i have", "dont": "do not", "doesnt": "does not", "cant": "can not",
    "wont": "will not", "isnt": "is not", "thru": "through", "tho": "though", "gimme": "give me",
}
VOCAB = [
    "maxed", "specific", "custom", "animemon", "account", "accounts", "password", "username", "payment",
    "paypal", "delivery", "delivered", "giveaway", "giveaways", "restock", "restocks", "refund", "replace",
    "replacement", "stock", "price", "prices", "pricing", "ticket", "tickets", "vouch", "vouches", "legit",
    "sukuna", "mahoraga", "gojo", "garou", "discount", "available", "purchase", "invite", "referral",
    "leaderboard", "screenshot", "working", "staff", "support", "verify", "crypto", "bitcoin", "cashapp",
    "venmo", "scam", "trusted", "warranty", "shinjuku", "heian", "difference", "between", "order", "orders",
    "where", "tracker", "delivery", "payment", "stock", "access", "receive", "received", "problem", "login",
]
VOCAB_SET = set(VOCAB)
COMMON = set(
    "about above after again being below could every first found great house large later never other "
    "place point right small sound still their there these thing think three under until where which "
    "while whole world would write years always another because before between both bought change check "
    "cheap could doing during enough every happy hello might money month other people please really since "
    "start thanks their those today together whats which would trust stuck state phone shows seems times "
    "using wrong watch black white green brown plays level levels items games gamer money coins gems".split()
)
_PRODUCT_RE = re.compile(r"\b(maxed|specific|custom)\b", re.I)
CTX_MEM = {}  # channel id -> (product, time)


def normalize_text(text: str) -> str:
    t = (text or "").lower()
    words, out = t.split(), []
    for w in words:
        core = w.strip(".,!?;:")
        if not core:
            out.append(w)
            continue
        rep = SLANG.get(core)
        if rep:
            out.append(w.replace(core, rep))
            continue
        if len(core) >= 5 and core.isalpha() and core not in VOCAB_SET and core not in COMMON:
            near = difflib.get_close_matches(core, VOCAB, n=1, cutoff=0.85)
            if near:
                out.append(w.replace(core, near[0]))
                continue
        out.append(w)
    return " ".join(out)


_WORD_MATH = [
    (r"\bplus\b", "+"), (r"\bminus\b", "-"), (r"\b(times|multiplied by)\b", "*"),
    (r"\b(divided by|over)\b", "/"), (r"\bto the power of\b", "**"), (r"\bmodulo\b", "%"),
]
_UNITS = {
    ("km", "mi"): lambda v: v * 0.621371, ("mi", "km"): lambda v: v * 1.609344,
    ("kg", "lb"): lambda v: v * 2.204623, ("lb", "kg"): lambda v: v / 2.204623,
    ("c", "f"): lambda v: v * 9 / 5 + 32, ("f", "c"): lambda v: (v - 32) * 5 / 9,
    ("cm", "in"): lambda v: v / 2.54, ("in", "cm"): lambda v: v * 2.54,
    ("m", "ft"): lambda v: v * 3.28084, ("ft", "m"): lambda v: v / 3.28084,
}
_UNIT_ALIAS = {
    "km": "km", "kilometer": "km", "kilometers": "km", "mi": "mi", "mile": "mi", "miles": "mi",
    "kg": "kg", "kilogram": "kg", "kilograms": "kg", "lb": "lb", "lbs": "lb", "pound": "lb", "pounds": "lb",
    "c": "c", "celsius": "c", "f": "f", "fahrenheit": "f", "cm": "cm", "in": "in", "inch": "in", "inches": "in",
    "m": "m", "meter": "m", "meters": "m", "ft": "ft", "foot": "ft", "feet": "ft",
}


def extra_math(low: str) -> Optional[str]:
    t = low.strip().rstrip("?!. ")
    pct = re.search(r"(\d+(?:\.\d+)?)\s*%\s*of\s*(\d+(?:\.\d+)?)", t)
    if pct and len(t) < 60:
        val = float(pct.group(1)) * float(pct.group(2)) / 100
        val = int(val) if float(val).is_integer() else round(val, 4)
        return f"**{pct.group(1)}%** of **{pct.group(2)}** is **{val}**."
    conv = re.search(r"(-?\d+(?:\.\d+)?)\s*(?:degrees?\s*)?([a-z]+)\s*(?:to|in|into)\s*([a-z]+)", t)
    if conv and len(t) < 70:
        a, b = _UNIT_ALIAS.get(conv.group(2)), _UNIT_ALIAS.get(conv.group(3))
        fn = _UNITS.get((a, b)) if a and b else None
        if fn:
            res = round(fn(float(conv.group(1))), 2)
            return f"**{conv.group(1)} {a}** is about **{res} {b}**."
    swapped = t
    for pat, rep in _WORD_MATH:
        swapped = re.sub(pat, rep, swapped)
    if swapped != t:
        return math_answer(swapped)
    return None


def split_questions(text: str) -> list:
    parts = re.split(
        r"[?;\n]+|\band\s+(?=(?:how|what|where|when|can|do|does|is|are|will|which|who)\b)|\balso\b", text, flags=re.I
    )
    parts = [p.strip(" ,.!") for p in parts if p and len(p.strip(" ,.!")) >= 4]
    return parts[:3]


def follow_up(low: str, guild, channel_id: int) -> Optional[str]:
    mem = CTX_MEM.get(channel_id)
    if not mem or time.time() - mem[1] > 900:
        return None
    prod = mem[0]
    kind = PRODUCT_KIND.get(prod)
    if re.search(r"\b(how much|price|cost|costs|how many dollars)\b", low):
        return price_reply(prod.lower(), channel_id)
    if re.search(r"\b(stock|available|any left|have any|in stock)\b", low) and kind in ("Maxed", "Specific"):
        n = stock_counts().get(kind, 0)
        ctx = talk_ctx(guild)
        if n:
            return f"We have **{n}** {kind} in stock right now. Want one? Tell us here, or order in {ctx['{purchase}']}."
        return f"The {prod} is out of stock right now. Restocks get posted in {ctx['{restocks}']}."
    if re.search(r"\b(i will take|i'll take|ill take|i want it|i want one|take it|buy it|get it|let'?s do it)\b", low):
        price = PRODUCTS.get(prod, ("", ""))[0]
        extra = f" ({price})" if any(c.isdigit() for c in price) else ""
        return f"Sweet, the **{prod}**{extra} it is. Staff will tell you how to pay right here in this ticket."
    if re.search(r"\b(worth|good|legit|safe)\b", low):
        return f"Check {talk_ctx(guild)['{vouches}']} to see what other buyers said, and ask staff anything before you decide."
    return None


_KB_CORE = kb_answer


def kb_answer(text: str, guild, channel_id: int = 0) -> Optional[str]:
    raw = (text or "").strip()
    if not raw or len(raw) > 500:
        return None
    norm = normalize_text(raw)
    whole = math_answer(norm) or extra_math(norm)
    if whole:
        return whole
    answers = []
    for part in (split_questions(norm) or [norm]):
        try:
            found = _PRODUCT_RE.search(part)
            if found:
                CTX_MEM[channel_id] = (PRODUCT_KIND_WORD[found.group(1).lower()], time.time())
            ans = _KB_CORE(part, guild, channel_id) or follow_up(part, guild, channel_id)
        except Exception as e:
            print("brain error:", e)
            ans = None
        if ans and ans not in answers:
            answers.append(ans)
    return "\n\n".join(answers)[:1900] if answers else None


PRODUCT_KIND_WORD = {"maxed": "Maxed Account", "specific": "Specific Animemon Account", "custom": "Custom Order"}


# =====================================================================
#  /output  (random account names + passwords)
# =====================================================================
OUTPUT_CHANNEL = "📤┃output"
NAMES_FILE = os.path.join(BASE_DIR, "generated_names.json")
_used = set(str(x).lower() for x in load_json(NAMES_FILE, []))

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


def taken_names() -> set:
    taken = set(_used)
    for rel in STOCK_FILES.values():
        try:
            for line in read_stock(os.path.join(BASE_DIR, rel)):
                taken.add(line.split(":", 1)[0].lower())
        except Exception:
            pass
    for g in list(GIVEAWAYS.values()):
        if g.get("username"):
            taken.add(str(g["username"]).lower())
    for j in list(X["picks"].values()):
        taken.add(str(j.get("username", "")).lower())
    return taken


def make_username(taken: set) -> str:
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
    while True:
        name = _rng.choice(ADJ) + _rng.choice(NOUN) + str(_rng.randint(100000, 999999))
        if len(name) <= 20 and name.lower() not in taken:
            return name


def make_password(kind: str) -> str:
    word = "MaxedOutAccount" if kind == "Maxed" else "PayToWinAccount"
    return f"{word}{_rng.randint(1000, 9999)}"


def generate_accounts(amount: int, kind: str) -> list:
    taken = taken_names()
    out = []
    for i in range(amount):
        k = kind if kind in ("Maxed", "Specific") else ("Maxed" if i % 2 == 0 else "Specific")
        name = make_username(taken)
        taken.add(name.lower())
        _used.add(name.lower())
        out.append((name, make_password(k)))
    save_json(NAMES_FILE, sorted(_used))
    return out


def text_chunks(lines: list, limit: int = 1800) -> list:
    out, cur = [], ""
    for line in lines:
        if len(cur) + len(line) + 1 > limit and cur:
            out.append(cur)
            cur = ""
        cur += line + "\n"
    if cur:
        out.append(cur)
    return out


@bot.tree.command(name="output", description="Get random account names and passwords to create (staff only)")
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
@staff_only()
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
    fname = f"accounts_{kind_v.lower()}_{amount}_{time.strftime('%Y%m%d-%H%M%S')}.txt"

    embed = styled(
        f"{et('wocksgem')} Account output",
        f"**{amount}** random account{'s' if amount != 1 else ''} to create.\n{DIVIDER}",
        color=discord.Color.green(), banner=False, thumb="wocksgem",
    )
    embed.add_field(name="Style", value=kind_v, inline=True)
    embed.add_field(name="Format", value="Txt file" if as_file else "Message", inline=True)
    embed.add_field(name="By", value=interaction.user.mention, inline=True)
    embed.add_field(
        name=f"{et('wockswarn')} Heads up",
        value="Each line is `username:password`. Make the accounts in the game first, then add them with /addstock. "
              "Names are checked against your stock, giveaways and every earlier output, so they never repeat here.",
        inline=False,
    )

    async def deliver(send_fn):
        if as_file:
            data = ("\n".join(lines) + "\n").encode("utf-8")
            await send_fn(embed=embed, file=discord.File(io.BytesIO(data), filename=fname))
        else:
            await send_fn(embed=embed)
            for part in text_chunks(lines):
                await send_fn(content=f"```\n{part}```")

    dest, note = send_to.value, ""
    try:
        if dest == "channel":
            ch = await ensure_staff_channel(
                guild, OUTPUT_CHANNEL, "Random account names and passwords from /output. Staff only."
            )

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
PENDING = X["picks"]
_PICK_TASKS = set()
WIN_LINES = [
    "{u} you were randomly picked for a free account 🎉 it's in your DMs right now, so keep them open or go check them for the info. And never share the account info with anyone, keep it private.",
    "{u} congrats, the random pick landed on you! You get a free account, it's sitting in your DMs. Make sure your DMs stay open and check them for the info, and don't share it with anybody, keep it private.",
    "yo {u}, you got randomly picked for a free account 🙌 go check your DMs for the info (keep them open). Don't ever share the account info, keep it to yourself.",
    "{u} lucky you, you were picked at random for a free account 🍀 the account is in your DMs. Keep your DMs open or check them for the details, and keep the info private, never share it.",
    "Nice one {u}, you were randomly picked for a free account. It's in your DMs, so check them for the info and keep them open. Remember to never share the account info with anyone, always keep it private.",
    "{u} the random pick chose you, so you're getting a free account 🎁 it's in your DMs, keep them open or check them for the information. Don't share it with anyone, keep it private.",
]


def countdown_embed(job: dict, state: str = "waiting", winner=None) -> discord.Embed:
    end = int(job["end_ts"])
    if state == "waiting":
        embed = styled(
            f"{et('wocksgiveaway')} Random pick incoming",
            f"A random member is about to get a **free account**.\n\n{DIVIDER}",
            thumb="wocksgiveaway",
        )
        embed.add_field(name="⏰ Picking", value=f"<t:{end}:R>\n<t:{end}:f>", inline=True)
        embed.add_field(name=f"{et('wocksticket')} Who can win", value="Everyone in the server except staff and bots.", inline=True)
        embed.add_field(name="👤 Host", value=f"<@{job['host_id']}>", inline=True)
        embed.add_field(name=f"{et('wockswarn')} Heads up", value="Keep your DMs open so the account can reach you.", inline=False)
        return embed
    if state == "done" and winner is not None:
        embed = styled(
            f"{et('wocksgiveaway')} Random pick finished",
            f"The account is on its way to the winner's DMs.\n\n{DIVIDER}",
            color=discord.Color.dark_grey(), banner=False,
        )
        embed.add_field(name=f"{et('wocksstar')} Winner", value=winner.mention, inline=True)
        embed.add_field(name="👤 Host", value=f"<@{job['host_id']}>", inline=True)
        return embed
    return styled(
        f"{et('wocksgiveaway')} Random pick finished",
        "Nobody could be picked this time. Staff will sort it out.",
        color=discord.Color.dark_grey(), banner=False,
    )


async def do_pick(job: dict):
    """Picks a random non-staff, non-bot member, DMs the account, announces it. Returns (winner or None, eligible count)."""
    guild = bot.get_guild(job["guild_id"])
    if guild is None:
        return None, 0
    channel = guild.get_channel(job["channel_id"])
    try:
        if not guild.chunked:
            await guild.chunk()
    except Exception:
        pass
    pool = [x for x in guild.members if not x.bot and not is_exempt(x)]
    total = len(pool)
    _rng.shuffle(pool)
    winner = None
    for cand in pool[:60]:
        try:
            await send_account_dm(cand, job["username"], job["password"], "free account")
            winner = cand
            break
        except discord.HTTPException:
            continue
    msg = None
    if job.get("message_id") and channel is not None:
        try:
            msg = await channel.fetch_message(int(job["message_id"]))
        except discord.HTTPException:
            msg = None
    if msg is not None:
        try:
            await msg.edit(embed=countdown_embed(job, "done", winner))
        except discord.HTTPException:
            pass
    if winner is None:
        return None, total
    try:
        entry = record_order(guild, winner, "Free account", 1, job["host_id"], "Random pick")
        await log_order(guild, entry)
    except Exception as e:
        print("Pick order log error:", e)
    if channel is not None:
        embed = styled(
            f"{et('wocksgiveaway')} Random pick",
            f"> A free account just got picked.\n\n{DIVIDER}",
            color=discord.Color.green(), thumb="wocksgem",
        )
        embed.add_field(name=f"{et('wocksstar')} Winner", value=winner.mention, inline=True)
        embed.add_field(name=f"{et('wocksticket')} Picked from", value=f"{total} members", inline=True)
        embed.add_field(name="👤 Host", value=f"<@{job['host_id']}>", inline=True)
        embed.add_field(
            name=f"{et('wocksdm')} Where is it?",
            value="In the winner's DMs. Keep them open, and never share the account info.",
            inline=False,
        )
        line = _rng.choice(WIN_LINES).replace("{u}", winner.mention)
        try:
            await channel.send(**banner_kwargs(
                content=line, embed=embed, allowed_mentions=discord.AllowedMentions(users=[winner]),
            ))
        except discord.HTTPException as e:
            print("Pick announce failed:", e)
    return winner, total


async def notify_user(uid: int, text: str):
    try:
        user = bot.get_user(uid) or await bot.fetch_user(uid)
        await user.send(text)
    except discord.HTTPException:
        pass


async def finish_timed_pick(key: str):
    job = PENDING.get(key)
    if not job:
        return
    try:
        winner, _ = await do_pick(job)
    except Exception as e:
        print("Pick error:", e)
        winner = None
    PENDING.pop(key, None)
    save_x()
    if winner is None:
        await notify_user(
            job["host_id"],
            "🎲 The random pick finished but I couldn't find anyone who can get the account "
            "(everyone eligible has DMs closed, or nobody is eligible). The account wasn't sent to anybody.\n"
            f"Username: `{job['username']}`\nPassword: `{job['password']}`",
        )


async def run_timed_pick(key: str):
    try:
        await bot.wait_until_ready()
        job = PENDING.get(key)
        if not job:
            return
        delay = job["end_ts"] - time.time()
        if delay > 0:
            await asyncio.sleep(delay)
        await finish_timed_pick(key)
    except Exception as e:
        print("Pick timer error:", e)


def schedule_pick(key: str):
    task = asyncio.create_task(run_timed_pick(key))
    _PICK_TASKS.add(task)
    task.add_done_callback(_PICK_TASKS.discard)


@bot.tree.command(name="pick", description="Randomly pick a member (no staff, no bots) for a free account")
@app_commands.describe(
    username="The account's username",
    password="The account's password",
    duration="Optional: wait first, like 30s, 10m, 2h or 1d (leave empty to pick right now)",
)
@staff_only()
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
        seconds = parse_duration(duration)
        if seconds is None or seconds < 5 or seconds > 7 * 86400:
            return await interaction.followup.send(
                "Use a time like `30s`, `10m`, `2h` or `1d` (5 seconds to 7 days), or leave it empty to pick now.",
                ephemeral=True,
            )
    job = {
        "guild_id": guild.id, "channel_id": interaction.channel.id, "host_id": interaction.user.id,
        "username": username.strip(), "password": password.strip(),
        "end_ts": int(time.time()) + seconds, "message_id": None,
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
        message = await interaction.channel.send(**banner_kwargs(embed=countdown_embed(job)))
    except discord.HTTPException:
        return await interaction.followup.send("I couldn't post in this channel. Check my permissions here.", ephemeral=True)
    job["message_id"] = message.id
    key = f"{guild.id}-{uuid.uuid4().hex[:10]}"
    PENDING[key] = job
    save_x()
    schedule_pick(key)
    await interaction.followup.send(
        f"✅ Random pick starts <t:{job['end_ts']}:R>. I'll DM the account to whoever gets picked.", ephemeral=True
    )


# =====================================================================
#  TICKETS: order tracker, payment proof, auto-delivery, replacements,
#  unpaid-ticket strikes
# =====================================================================
STATUS_STEPS = [("awaiting", "Order placed"), ("paid", "Payment confirmed"), ("delivering", "Delivering"), ("delivered", "Delivered")]
STATUS_LABEL = {
    "awaiting": "Awaiting payment", "paid": "Paid", "delivering": "Delivering",
    "delivered": "Delivered", "hold": "On hold",
}
STATUS_COLOR = {
    "awaiting": BRAND, "paid": discord.Color.gold(), "delivering": discord.Color.orange(),
    "delivered": discord.Color.green(), "hold": discord.Color.dark_grey(),
}
PROOF_WAIT = {}  # ticket channel id -> (user id, expires)
STRIKE_LIMIT = 3
STRIKE_WINDOW_DAYS = 30
STRIKE_MIN_AGE = 900  # a ticket has to be open 15 min before an unpaid close counts
REPLACE_WINDOW_DAYS = 7


def auto_delivery_on(guild_id: int) -> bool:
    return X["settings"].get(str(guild_id), {}).get("auto_delivery", True)


def progress_text(status: str) -> str:
    if status == "hold":
        return "⏸️ This order is **on hold**. Staff will update it soon."
    idx = {"awaiting": 0, "paid": 1, "delivering": 2, "delivered": 3}.get(status, 0)
    lines = []
    for i, (_, label) in enumerate(STATUS_STEPS):
        if i < idx or (i == idx and status == "delivered"):
            mark = et("wockscheck")
        elif i == idx:
            mark = "🔹"
        else:
            mark = "▫️"
        lines.append(f"{mark} {label}")
    return "\n".join(lines)


def ticket_panel_embed(guild: discord.Guild, tk: dict) -> discord.Embed:
    status = tk.get("status", "awaiting")
    embed = styled(
        f"{et('wocksticket')} Order tracker",
        f"> Follow your order here. It updates by itself.\n\n{DIVIDER}\n{progress_text(status)}\n{DIVIDER}",
        color=STATUS_COLOR.get(status, BRAND), banner=False, thumb="wocksbag",
    )
    embed.add_field(name=f"{et('wocksbag')} Order", value=tk.get("product", "General support"), inline=True)
    embed.add_field(name="👤 Buyer", value=f"<@{tk['owner']}>", inline=True)
    embed.add_field(name="📌 Status", value=STATUS_LABEL.get(status, status), inline=True)
    badge = tier_badge(guild.id, tk["owner"])
    if badge:
        embed.add_field(name=f"{et('wocksstar')} Tier", value=badge, inline=True)
    if tk.get("updated"):
        embed.add_field(name="🕒 Updated", value=f"<t:{int(tk['updated'])}:R>", inline=True)
    embed.add_field(
        name=f"{et('wocksinfo')} Buttons",
        value="📸 **I've paid**: send your payment screenshot\n⚠️ **Account not working**: ask for a replacement",
        inline=False,
    )
    return embed


async def refresh_panel(channel: discord.TextChannel):
    tk = X["tickets"].get(str(channel.id))
    if not tk:
        return
    embed = ticket_panel_embed(channel.guild, tk)
    try:
        msg = await channel.fetch_message(int(tk["panel_id"]))
        await msg.edit(embed=embed, view=TicketPanelView())
    except (discord.NotFound, KeyError, TypeError, ValueError):
        try:
            msg = await channel.send(embed=embed, view=TicketPanelView())
            tk["panel_id"] = msg.id
            save_x()
        except discord.HTTPException:
            pass
    except discord.HTTPException:
        pass


async def set_status(channel: discord.TextChannel, status: str, notify: bool = True):
    tk = X["tickets"].get(str(channel.id))
    if not tk:
        return
    tk["status"] = status
    tk["updated"] = int(time.time())
    if status in ("paid", "delivering", "delivered"):
        tk["paid"] = True
    save_x()
    await refresh_panel(channel)
    if notify:
        try:
            await channel.send(
                f"{et('wocksticket')} <@{tk['owner']}> your order is now **{STATUS_LABEL.get(status, status)}**.",
                allowed_mentions=discord.AllowedMentions(users=True),
            )
        except discord.HTTPException:
            pass


async def post_panel(channel: discord.TextChannel, owner_id: int, product: str):
    kind = PRODUCT_KIND.get(product)
    tk = {
        "owner": owner_id, "product": product, "kind": kind, "status": "awaiting",
        "created": int(time.time()), "updated": int(time.time()), "guild_id": channel.guild.id,
        "paid": False, "panel_id": None,
    }
    X["tickets"][str(channel.id)] = tk
    msg = await channel.send(embed=ticket_panel_embed(channel.guild, tk), view=TicketPanelView())
    tk["panel_id"] = msg.id
    save_x()
    return tk


async def create_ticket(interaction: discord.Interaction, product: str):
    await _orig_create_ticket(interaction, product)
    try:
        guild, user = interaction.guild, interaction.user
        channel = next((c for c in guild.text_channels if c.topic == f"ticket:{user.id}"), None)
        if channel is None or str(channel.id) in X["tickets"]:
            return
        await post_panel(channel, user.id, product)
        n = len(user_strikes(guild.id, user.id))
        if n >= 2 and product != "General support":
            await staff_say(guild, f"⚠️ {user.mention} opened {channel.mention} and has **{n}** unpaid tickets in the last {STRIKE_WINDOW_DAYS} days.")
        badge = tier_name_for(guild.id, user.id)
        if badge in ("Gold Buyer", "Diamond Buyer"):
            await staff_say(guild, f"⭐ Priority: {user.mention} is a **{badge}** and opened {channel.mention}.")
    except Exception as e:
        print("Ticket panel error:", e)


# ---------- delivery (used by auto-delivery and replacements) ----------
async def deliver_order(guild, member, kind: str, amount: int, by, note: str = ""):
    """Takes accounts from stock and DMs them. Returns (ok, text, entry)."""
    if kind not in STOCK_FILES:
        return False, "That order type has no stock. Use /send for Custom orders.", None
    path = os.path.join(BASE_DIR, STOCK_FILES[kind])
    async with STOCK_LOCK:
        stock = read_stock(path)
        eligible = [l for l in stock if stock_type(l) == kind]
        if len(eligible) < amount:
            return False, f"Not enough stock. Only {len(eligible)} {kind} left.", None
        chosen = eligible[:amount]
        remaining = list(stock)
        for l in chosen:
            remaining.remove(l)
        picked = [tuple(l.split(":", 1)) for l in chosen]
        blocks = [f"{et('wocksorb')} **Account {i}**\nUsername: `{u}`\nPassword: `{p}`" for i, (u, p) in enumerate(picked, 1)]
        embed = styled(
            f"{et('wocksbag')} Your order: {len(picked)}x {kind}",
            "\n\n".join(blocks) + f"\n\n{DIVIDER}\n{showcase_row()}",
            color=discord.Color.green(), thumb="wocksbag",
        )
        try:
            await member.send(
                f"Hey {member.display_name}, thanks for buying from {guild.name}. Here's your order:",
                **banner_kwargs(embed=embed),
            )
        except discord.Forbidden:
            return False, f"I couldn't DM {member.mention}. Their DMs are closed, so nothing was sent and the stock wasn't touched.", None
        except discord.HTTPException as e:
            return False, f"I couldn't DM {member.mention} ({e}). Nothing was sent and the stock wasn't touched.", None
        write_stock(path, remaining)
    try:
        await member.send(
            "Don't share these with anyone. If something doesn't work or you have a question, message me or open "
            "a ticket in the server and I'll help. Enjoy."
        )
    except discord.HTTPException:
        pass
    entry = record_order(guild, member, kind, len(picked), by.id, note)
    await log_order(guild, entry)
    role = discord.utils.get(guild.roles, name=CUSTOMER_ROLE)
    if role and role not in member.roles:
        try:
            await member.add_roles(role, reason="Paid order")
        except discord.HTTPException:
            pass
    schedule_vouch(guild.id, member.id)
    await check_low_stock(guild, kind)
    left = len([l for l in remaining if stock_type(l) == kind])
    return True, f"Sent {len(picked)}x {kind} to {member.mention}. {left} {kind} left in stock.", entry


def staff_clicked(interaction: discord.Interaction) -> bool:
    return is_staff_member(interaction.user)


# ---------- the tracker panel ----------
class TicketPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def _tk(self, interaction):
        tk = X["tickets"].get(str(interaction.channel.id))
        if not tk:
            await interaction.response.send_message(
                "I don't have tracker data for this ticket. Staff can run /panel to fix that.", ephemeral=True
            )
        return tk

    async def _staff_status(self, interaction, status):
        if not staff_clicked(interaction):
            return await interaction.response.send_message("Only staff can change this.", ephemeral=True)
        tk = await self._tk(interaction)
        if not tk:
            return
        tk["status"] = status
        tk["updated"] = int(time.time())
        if status in ("paid", "delivering", "delivered"):
            tk["paid"] = True
        save_x()
        await interaction.response.edit_message(embed=ticket_panel_embed(interaction.guild, tk), view=TicketPanelView())
        try:
            await interaction.channel.send(
                f"{et('wocksticket')} <@{tk['owner']}> your order is now **{STATUS_LABEL.get(status, status)}**.",
                allowed_mentions=discord.AllowedMentions(users=True),
            )
        except discord.HTTPException:
            pass

    @discord.ui.button(label="I've paid", emoji="📸", style=discord.ButtonStyle.green, custom_id="tp_paid", row=0)
    async def paid_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        tk = await self._tk(interaction)
        if not tk:
            return
        if interaction.user.id != tk["owner"]:
            return await interaction.response.send_message("Only the buyer can press this one.", ephemeral=True)
        if tk.get("status") in ("delivered",):
            return await interaction.response.send_message("This order is already delivered.", ephemeral=True)
        PROOF_WAIT[interaction.channel.id] = (interaction.user.id, time.time() + 900)
        await interaction.response.send_message(
            "📸 Send a screenshot of your payment **in this ticket** now (within 15 minutes). I'll pass it to staff.",
            ephemeral=True,
        )

    @discord.ui.button(label="Account not working", emoji="⚠️", style=discord.ButtonStyle.red, custom_id="tp_replace", row=0)
    async def replace_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        tk = await self._tk(interaction)
        if not tk:
            return
        if interaction.user.id != tk["owner"] and not staff_clicked(interaction):
            return await interaction.response.send_message("Only the buyer can press this one.", ephemeral=True)
        await interaction.response.send_modal(ReplaceModal(tk["owner"]))

    @discord.ui.button(label="Mark paid", emoji="💳", style=discord.ButtonStyle.blurple, custom_id="tp_s_paid", row=1)
    async def s_paid(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._staff_status(interaction, "paid")

    @discord.ui.button(label="Delivering", emoji="📦", style=discord.ButtonStyle.blurple, custom_id="tp_s_deliver", row=1)
    async def s_deliver(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._staff_status(interaction, "delivering")

    @discord.ui.button(label="Delivered", emoji="✅", style=discord.ButtonStyle.blurple, custom_id="tp_s_done", row=1)
    async def s_done(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._staff_status(interaction, "delivered")

    @discord.ui.button(label="Hold", emoji="⏸️", style=discord.ButtonStyle.grey, custom_id="tp_s_hold", row=1)
    async def s_hold(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._staff_status(interaction, "hold")


# ---------- payment proof ----------
def pick_kind(text: str) -> Optional[str]:
    t = (text or "").strip().lower()
    for kind in PAID_KINDS:
        if t and kind.lower().startswith(t[:3]):
            return kind
    return None


class ProofView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Confirm", emoji="✅", style=discord.ButtonStyle.green, custom_id="pf_ok")
    async def ok_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not staff_clicked(interaction):
            return await interaction.response.send_message("Only staff can confirm payments.", ephemeral=True)
        proof = X["proofs"].get(str(interaction.message.id))
        if not proof or proof["status"] != "pending":
            return await interaction.response.send_message("This one was already handled.", ephemeral=True)
        tk = X["tickets"].get(str(interaction.channel.id)) or {}
        await interaction.response.send_modal(ConfirmModal(str(interaction.message.id), tk.get("kind")))

    @discord.ui.button(label="Deny", emoji="✖️", style=discord.ButtonStyle.red, custom_id="pf_no")
    async def no_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not staff_clicked(interaction):
            return await interaction.response.send_message("Only staff can deny payments.", ephemeral=True)
        proof = X["proofs"].get(str(interaction.message.id))
        if not proof or proof["status"] != "pending":
            return await interaction.response.send_message("This one was already handled.", ephemeral=True)
        await interaction.response.send_modal(DenyModal(str(interaction.message.id)))


class ConfirmModal(discord.ui.Modal):
    def __init__(self, proof_id: str, default_kind: Optional[str]):
        super().__init__(title="Confirm payment")
        self.proof_id = proof_id
        self.kind_in = discord.ui.TextInput(label="Type: Maxed, Specific or Custom", default=default_kind or "", max_length=10)
        self.amount_in = discord.ui.TextInput(label="How many accounts", default="1", max_length=2)
        self.deliver_in = discord.ui.TextInput(label="Send it now? (yes or no)", default="yes", max_length=3)
        for item in (self.kind_in, self.amount_in, self.deliver_in):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        proof = X["proofs"].get(self.proof_id)
        if not proof or proof["status"] != "pending":
            return await interaction.response.send_message("This one was already handled.", ephemeral=True)
        kind = pick_kind(self.kind_in.value)
        if kind is None:
            return await interaction.response.send_message("Type has to be Maxed, Specific or Custom. Press Confirm again.", ephemeral=True)
        try:
            amount = int(self.amount_in.value.strip())
            if not 1 <= amount <= 50:
                raise ValueError
        except ValueError:
            return await interaction.response.send_message("The amount has to be a number from 1 to 50. Press Confirm again.", ephemeral=True)
        deliver = self.deliver_in.value.strip().lower().startswith("y")
        await interaction.response.defer(ephemeral=True)

        proof["status"] = "confirmed"
        save_x()
        guild, channel = interaction.guild, interaction.channel
        try:
            msg = await channel.fetch_message(int(self.proof_id))
            embed = msg.embeds[0] if msg.embeds else discord.Embed()
            embed.color = discord.Color.green()
            embed.title = f"{et('wockscheck')} Payment confirmed"
            embed.set_footer(text=f"Confirmed by {interaction.user}")
            await msg.edit(embed=embed, view=None)
        except discord.HTTPException:
            pass
        tk = X["tickets"].get(str(channel.id))
        if tk:
            tk["kind"], tk["amount"] = kind, amount
        await set_status(channel, "paid")
        member = await get_member_safe(guild, proof["user"])

        if not deliver or kind == "Custom" or not auto_delivery_on(guild.id):
            why = "Custom orders are delivered by hand with /send." if kind == "Custom" else "Auto-delivery wasn't used."
            return await interaction.followup.send(f"✅ Payment confirmed. {why}", ephemeral=True)
        if member is None:
            return await interaction.followup.send("✅ Confirmed, but I can't find that buyer in the server anymore.", ephemeral=True)
        await set_status(channel, "delivering", notify=False)
        ok, text, _ = await deliver_order(guild, member, kind, amount, interaction.user, "Auto-delivery from ticket")
        if ok:
            await set_status(channel, "delivered", notify=False)
            try:
                await channel.send(
                    f"{et('wockscheck')} {member.mention} your payment's confirmed and your account is in your DMs. "
                    "Keep it private and never share the info. Need anything else? Just say so here.",
                    allowed_mentions=discord.AllowedMentions(users=True),
                )
            except discord.HTTPException:
                pass
            return await interaction.followup.send(f"✅ {text}", ephemeral=True)
        await set_status(channel, "paid", notify=False)
        await interaction.followup.send(f"⚠️ Payment confirmed but delivery failed: {text}", ephemeral=True)


class DenyModal(discord.ui.Modal):
    def __init__(self, proof_id: str):
        super().__init__(title="Deny payment proof")
        self.proof_id = proof_id
        self.reason = discord.ui.TextInput(label="Why?", default="I can't see the payment in the screenshot", max_length=200)
        self.add_item(self.reason)

    async def on_submit(self, interaction: discord.Interaction):
        proof = X["proofs"].get(self.proof_id)
        if not proof or proof["status"] != "pending":
            return await interaction.response.send_message("This one was already handled.", ephemeral=True)
        proof["status"] = "denied"
        save_x()
        await interaction.response.defer(ephemeral=True)
        try:
            msg = await interaction.channel.fetch_message(int(self.proof_id))
            embed = msg.embeds[0] if msg.embeds else discord.Embed()
            embed.color = discord.Color.red()
            embed.title = f"{et('wockswarn')} Payment proof denied"
            embed.set_footer(text=f"Denied by {interaction.user}: {self.reason.value}"[:200])
            await msg.edit(embed=embed, view=None)
        except discord.HTTPException:
            pass
        try:
            await interaction.channel.send(
                f"<@{proof['user']}> staff couldn't confirm that payment: **{self.reason.value}**. "
                "Press **📸 I've paid** and send a clearer screenshot, or tell staff what happened.",
                allowed_mentions=discord.AllowedMentions(users=True),
            )
        except discord.HTTPException:
            pass
        await interaction.followup.send("Denied. The buyer was told.", ephemeral=True)


async def handle_proof(message: discord.Message, tk: dict) -> bool:
    imgs = [
        a for a in message.attachments
        if (a.content_type or "").startswith("image/") or a.filename.lower().endswith(IMAGE_EXT)
    ]
    if not imgs:
        return False
    channel, guild = message.channel, message.guild
    PROOF_WAIT.pop(channel.id, None)
    embed = styled(
        f"{et('wockscard')} Payment proof",
        f"<@{tk['owner']}> says they paid.\n\n{DIVIDER}",
        color=discord.Color.gold(), banner=False, thumb="wockscard",
    )
    embed.add_field(name=f"{et('wocksbag')} Order", value=tk.get("product", "General support"), inline=True)
    embed.add_field(name="👤 Buyer", value=f"<@{tk['owner']}>", inline=True)
    embed.add_field(name="🕒 Sent", value=f"<t:{int(time.time())}:R>", inline=True)
    embed.set_image(url=imgs[0].url)
    ping = staff_ping(guild)
    try:
        msg = await channel.send(
            content=ping or None, embed=embed, view=ProofView(),
            allowed_mentions=discord.AllowedMentions(roles=True),
        )
    except discord.HTTPException:
        return False
    X["proofs"][str(msg.id)] = {
        "channel": channel.id, "user": tk["owner"], "message": message.id, "status": "pending", "ts": int(time.time()),
    }
    save_x()
    try:
        await message.add_reaction("📨")
    except discord.HTTPException:
        pass
    return True


# ---------- replacements ----------
class ReplaceModal(discord.ui.Modal):
    def __init__(self, owner_id: int):
        super().__init__(title="Account not working")
        self.owner_id = owner_id
        self.username_in = discord.ui.TextInput(label="Username of the account (optional)", required=False, max_length=100)
        self.problem_in = discord.ui.TextInput(
            label="What happens when you log in?", style=discord.TextStyle.paragraph, max_length=800
        )
        self.add_item(self.username_in)
        self.add_item(self.problem_in)

    async def on_submit(self, interaction: discord.Interaction):
        channel, guild = interaction.channel, interaction.guild
        for rid, req in X["repl_req"].items():
            if req["channel"] == channel.id and req["status"] == "pending":
                return await interaction.response.send_message("You already have a request waiting. Staff will get to it.", ephemeral=True)
        orders = [o for o in paid_orders(guild.id, self.owner_id) if o["kind"] in STOCK_FILES]
        order = orders[-1] if orders else None
        embed = styled(
            f"{et('wockswarn')} Replacement request",
            f"<@{self.owner_id}> says their account isn't working.\n\n{DIVIDER}",
            color=discord.Color.orange(), banner=False, thumb="wockswarn",
        )
        embed.add_field(name="What happens", value=(self.problem_in.value or "-")[:1000], inline=False)
        if self.username_in.value.strip():
            embed.add_field(name="Username", value=f"`{self.username_in.value.strip()}`", inline=True)
        if order:
            age = int((time.time() - order["ts"]) // 86400)
            embed.add_field(name="Last order", value=f"`#{order['id']:04d}` {order['amount']}x {order['kind']} • <t:{order['ts']}:R>", inline=True)
            done = [r for r in X["replacements"] if r.get("order_id") == order["id"] and r.get("status") == "approved"]
            if done:
                embed.add_field(name="⚠️ Already replaced", value=f"This order was replaced {len(done)} time(s) before.", inline=False)
            if age > REPLACE_WINDOW_DAYS:
                embed.add_field(name="⚠️ Old order", value=f"The order is {age} days old (window is {REPLACE_WINDOW_DAYS}).", inline=False)
        else:
            embed.add_field(name="⚠️ No order found", value="I can't find a Maxed or Specific order for this buyer.", inline=False)
        ping = staff_ping(guild)
        try:
            msg = await channel.send(
                content=ping or None, embed=embed, view=ReplaceView(),
                allowed_mentions=discord.AllowedMentions(roles=True),
            )
        except discord.HTTPException:
            return await interaction.response.send_message("I couldn't post the request, tell staff in the ticket.", ephemeral=True)
        X["repl_req"][str(msg.id)] = {
            "channel": channel.id, "user": self.owner_id, "order_id": order["id"] if order else None,
            "kind": order["kind"] if order else None, "reason": self.problem_in.value[:500],
            "status": "pending", "ts": int(time.time()),
        }
        save_x()
        await interaction.response.send_message("Got it. Staff will check your account and replace it if it needs it.", ephemeral=True)


async def log_replacement(guild: discord.Guild, rec: dict):
    try:
        ch = await ensure_staff_channel(guild, "🔁┃replacements", "Every replacement request and what happened. Staff only.")
    except discord.HTTPException:
        return
    color = discord.Color.green() if rec["status"] == "approved" else discord.Color.red()
    embed = discord.Embed(title=f"🔁 Replacement #{rec['id']:04d} {rec['status']}", color=color, timestamp=discord.utils.utcnow())
    embed.add_field(name="Buyer", value=f"<@{rec['user']}>", inline=True)
    embed.add_field(name="By", value=f"<@{rec['by']}>", inline=True)
    if rec.get("order_id"):
        embed.add_field(name="Order", value=f"`#{rec['order_id']:04d}`", inline=True)
    embed.add_field(name="Reason", value=(rec.get("reason") or "-")[:900], inline=False)
    try:
        await ch.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass


class ReplaceView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Approve replacement", emoji="✅", style=discord.ButtonStyle.green, custom_id="rp_ok")
    async def ok_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not staff_clicked(interaction):
            return await interaction.response.send_message("Only staff can approve this.", ephemeral=True)
        req = X["repl_req"].get(str(interaction.message.id))
        if not req or req["status"] != "pending":
            return await interaction.response.send_message("This one was already handled.", ephemeral=True)
        if req["kind"] not in STOCK_FILES:
            return await interaction.response.send_message("I don't know what type to send. Use /send to deliver it by hand.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        member = await get_member_safe(guild, req["user"])
        if member is None:
            return await interaction.followup.send("I can't find the buyer in the server anymore.", ephemeral=True)
        note = f"Replacement for #{req['order_id']:04d}"
        ok, text, entry = await deliver_order(guild, member, req["kind"], 1, interaction.user, note)
        if not ok:
            return await interaction.followup.send(f"⚠️ {text}", ephemeral=True)
        req["status"] = "approved"
        rec = {
            "id": max([r["id"] for r in X["replacements"]], default=0) + 1, "order_id": req["order_id"],
            "user": req["user"], "by": interaction.user.id, "ts": int(time.time()), "status": "approved",
            "reason": req["reason"], "new_order": entry["id"] if entry else None,
        }
        X["replacements"].append(rec)
        save_x()
        try:
            embed = interaction.message.embeds[0]
            embed.color = discord.Color.green()
            embed.title = f"{et('wockscheck')} Replacement approved"
            embed.set_footer(text=f"Approved by {interaction.user}")
            await interaction.message.edit(embed=embed, view=None)
        except (discord.HTTPException, IndexError):
            pass
        try:
            await interaction.channel.send(
                f"{member.mention} staff approved your replacement. The new account is in your DMs. Keep it private.",
                allowed_mentions=discord.AllowedMentions(users=True),
            )
        except discord.HTTPException:
            pass
        await log_replacement(guild, rec)
        await interaction.followup.send(f"✅ {text}", ephemeral=True)

    @discord.ui.button(label="Deny", emoji="✖️", style=discord.ButtonStyle.red, custom_id="rp_no")
    async def no_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not staff_clicked(interaction):
            return await interaction.response.send_message("Only staff can deny this.", ephemeral=True)
        req = X["repl_req"].get(str(interaction.message.id))
        if not req or req["status"] != "pending":
            return await interaction.response.send_message("This one was already handled.", ephemeral=True)
        await interaction.response.send_modal(ReplaceDenyModal(str(interaction.message.id)))


class ReplaceDenyModal(discord.ui.Modal):
    def __init__(self, req_id: str):
        super().__init__(title="Deny replacement")
        self.req_id = req_id
        self.reason = discord.ui.TextInput(label="Why?", default="The account works, try logging in again", max_length=200)
        self.add_item(self.reason)

    async def on_submit(self, interaction: discord.Interaction):
        req = X["repl_req"].get(self.req_id)
        if not req or req["status"] != "pending":
            return await interaction.response.send_message("This one was already handled.", ephemeral=True)
        req["status"] = "denied"
        rec = {
            "id": max([r["id"] for r in X["replacements"]], default=0) + 1, "order_id": req["order_id"],
            "user": req["user"], "by": interaction.user.id, "ts": int(time.time()), "status": "denied",
            "reason": f"{req['reason']} | Denied: {self.reason.value}"[:500], "new_order": None,
        }
        X["replacements"].append(rec)
        save_x()
        await interaction.response.defer(ephemeral=True)
        try:
            msg = await interaction.channel.fetch_message(int(self.req_id))
            embed = msg.embeds[0] if msg.embeds else discord.Embed()
            embed.color = discord.Color.red()
            embed.title = f"{et('wockswarn')} Replacement denied"
            embed.set_footer(text=f"Denied by {interaction.user}: {self.reason.value}"[:200])
            await msg.edit(embed=embed, view=None)
        except discord.HTTPException:
            pass
        try:
            await interaction.channel.send(
                f"<@{req['user']}> staff looked at your account: **{self.reason.value}**. Tell us here if it's still not working.",
                allowed_mentions=discord.AllowedMentions(users=True),
            )
        except discord.HTTPException:
            pass
        await log_replacement(interaction.guild, rec)
        await interaction.followup.send("Denied. The buyer was told.", ephemeral=True)


# ---------- unpaid-ticket strikes (cross-ticket blacklist) ----------
def user_strikes(guild_id: int, uid: int) -> list:
    cutoff = time.time() - STRIKE_WINDOW_DAYS * 86400
    return [t for t in X["strikes"].get(str(guild_id), {}).get(str(uid), []) if t >= cutoff]


async def add_strike(guild: discord.Guild, uid: int):
    lst = X["strikes"].setdefault(str(guild.id), {}).setdefault(str(uid), [])
    lst.append(int(time.time()))
    save_x()
    n = len(user_strikes(guild.id, uid))
    await staff_say(guild, f"⚠️ <@{uid}> closed a ticket without paying. That's **{n}/{STRIKE_LIMIT}** unpaid tickets in {STRIKE_WINDOW_DAYS} days.")
    bans = TICKET_BANS.setdefault(str(guild.id), {})
    if n >= STRIKE_LIMIT and str(uid) not in bans:
        bans[str(uid)] = f"Auto: {n} unpaid tickets in {STRIKE_WINDOW_DAYS} days"
        save_json(BLACKLIST_FILE, TICKET_BANS)
        await staff_say(guild, f"🚫 <@{uid}> was blocked from opening tickets (**{n}** unpaid tickets). Use /clearstrikes to undo it.")


async def x_on_channel_delete(channel):
    if not isinstance(channel, discord.TextChannel):
        return
    tk = X["tickets"].pop(str(channel.id), None)
    if not tk:
        return
    save_x()
    for key in [k for k, v in X["proofs"].items() if v.get("channel") == channel.id]:
        X["proofs"].pop(key, None)
    for key in [k for k, v in X["repl_req"].items() if v.get("channel") == channel.id and v.get("status") != "pending"]:
        X["repl_req"].pop(key, None)
    PROOF_WAIT.pop(channel.id, None)
    save_x()
    try:
        age = time.time() - tk.get("created", time.time())
        if tk.get("kind") in PAID_KINDS and not tk.get("paid") and age >= STRIKE_MIN_AGE:
            guild = channel.guild
            member = guild.get_member(tk["owner"])
            if member is None or not is_staff_member(member):
                await add_strike(guild, tk["owner"])
    except Exception as e:
        print("Strike error:", e)


# =====================================================================
#  CUSTOMER TIERS
# =====================================================================
TIERS = [
    ("Bronze Buyer", 1, discord.Color.from_rgb(205, 127, 50), "🥉", "A badge for your first purchase."),
    ("Silver Buyer", 5, discord.Color.from_rgb(192, 192, 200), "🥈", "Early restock DMs before the public post."),
    ("Gold Buyer", 10, discord.Color.from_rgb(255, 200, 40), "🥇", "Early restock DMs and priority support."),
    ("Diamond Buyer", 25, discord.Color.from_rgb(120, 220, 255), "💎", "Everything above with the top priority."),
]


def tier_index(n: int) -> int:
    idx = -1
    for i, t in enumerate(TIERS):
        if n >= t[1]:
            idx = i
    return idx


def tier_name_for(guild_id: int, uid: int) -> Optional[str]:
    i = tier_index(accounts_bought(guild_id, uid))
    return TIERS[i][0] if i >= 0 else None


def tier_badge(guild_id: int, uid: int) -> Optional[str]:
    i = tier_index(accounts_bought(guild_id, uid))
    return f"{TIERS[i][3]} {TIERS[i][0]}" if i >= 0 else None


def tiers_text() -> str:
    lines = [f"{t[3]} **{t[0]}** ({t[1]}+ accounts): {t[4]}" for t in TIERS]
    return "Buyer tiers go up with how many accounts you've bought:\n" + "\n".join(lines) + "\nRun `/tier` to see where you are."


async def update_tier(guild: discord.Guild, member: discord.Member):
    """Gives the right tier role and takes the others off. DMs the member when they level up."""
    if member.bot or not guild.me.guild_permissions.manage_roles:
        return
    n = accounts_bought(guild.id, member.id)
    idx = tier_index(n)
    names = [t[0] for t in TIERS]
    current = [i for i, t in enumerate(TIERS) if discord.utils.get(member.roles, name=t[0])]
    prev = max(current) if current else -1
    if idx < 0:
        return
    role = discord.utils.get(guild.roles, name=TIERS[idx][0])
    if role is None:
        try:
            role = await guild.create_role(
                name=TIERS[idx][0], colour=TIERS[idx][2], permissions=discord.Permissions.none(),
                hoist=False, mentionable=False, reason="Customer tier",
            )
        except discord.HTTPException:
            return
    if role >= guild.me.top_role:
        return
    try:
        stale = [r for r in member.roles if r.name in names and r != role]
        if stale:
            await member.remove_roles(*stale, reason="Customer tier changed")
        if role not in member.roles:
            await member.add_roles(role, reason="Customer tier")
    except discord.HTTPException:
        return
    if idx > prev:
        try:
            await member.send(
                f"{TIERS[idx][3]} Nice, {member.display_name}! You just reached **{TIERS[idx][0]}** in {guild.name}. "
                f"{TIERS[idx][4]} Thanks for buying from us, it means a lot."
            )
        except discord.HTTPException:
            pass


@bot.tree.command(name="tier", description="See your buyer tier and what's next")
async def tier_cmd(interaction: discord.Interaction, member: Optional[discord.Member] = None):
    target = member if (member and is_staff_member(interaction.user)) else interaction.user
    n = accounts_bought(interaction.guild.id, target.id)
    idx = tier_index(n)
    nxt = TIERS[idx + 1] if idx + 1 < len(TIERS) else None
    embed = styled(
        f"{et('wocksstar')} Buyer tier",
        f"{target.mention} has bought **{n}** account{'s' if n != 1 else ''}.\n\n{DIVIDER}",
        color=TIERS[idx][2] if idx >= 0 else BRAND, banner=False, thumb="wocksstar",
    )
    embed.add_field(name="Current tier", value=f"{TIERS[idx][3]} {TIERS[idx][0]}" if idx >= 0 else "None yet", inline=True)
    if nxt:
        have = n
        filled = int(10 * min(have, nxt[1]) / nxt[1])
        embed.add_field(
            name=f"Next: {nxt[3]} {nxt[0]}",
            value=f"{'▰' * filled}{'▱' * (10 - filled)} {have}/{nxt[1]}\n{nxt[4]}",
            inline=True,
        )
    else:
        embed.add_field(name="Next", value="You're at the top tier 💎", inline=True)
    embed.add_field(name=f"{et('wocksinfo')} All tiers", value="\n".join(f"{t[3]} **{t[0]}**: {t[1]}+ accounts" for t in TIERS), inline=False)
    await interaction.response.send_message(embed=embed, ephemeral=True)


# =====================================================================
#  REFERRALS
# =====================================================================
CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def get_code(guild_id: int, uid: int) -> str:
    key = f"{guild_id}:{uid}"
    code = X["user_codes"].get(key)
    if code:
        return code
    while True:
        code = "WOCKS-" + "".join(_rng.choice(CODE_CHARS) for _ in range(5))
        if code not in X["ref_codes"]:
            break
    X["ref_codes"][code] = key
    X["user_codes"][key] = code
    save_x()
    return code


def referral_stats(guild_id: int, uid: int) -> tuple:
    mine = [v for k, v in X["referrals"].items() if k.startswith(f"{guild_id}:") and v.get("by") == uid]
    bought = len([v for v in mine if v.get("rewarded")])
    r = X["rewards"].get(f"{guild_id}:{uid}", {"earned": 0, "claimed": 0})
    return len(mine), bought, r["earned"], r["claimed"]


@bot.tree.command(name="referral", description="Get your referral code and see your rewards")
async def referral_cmd(interaction: discord.Interaction):
    guild, user = interaction.guild, interaction.user
    code = get_code(guild.id, user.id)
    invited, bought, earned, claimed = referral_stats(guild.id, user.id)
    embed = styled(
        f"{et('wocksgem')} Your referral code",
        f"Share this with a friend. When they use it and buy their first account, **you earn a reward**.\n\n{DIVIDER}\n"
        f"```{code}```{DIVIDER}",
        color=discord.Color.green(), banner=False, thumb="wocksgem",
    )
    embed.add_field(name="Friends referred", value=str(invited), inline=True)
    embed.add_field(name="Bought something", value=str(bought), inline=True)
    embed.add_field(name="Rewards ready", value=str(earned - claimed), inline=True)
    embed.add_field(
        name=f"{et('wocksinfo')} How it works",
        value="1. Your friend runs `/redeem` and types your code\n2. They buy their first account\n"
              "3. You earn a reward, open a ticket to claim it",
        inline=False,
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="redeem", description="Use a friend's referral code")
@app_commands.describe(code="The code your friend gave you, like WOCKS-AB12C")
async def redeem_cmd(interaction: discord.Interaction, code: str):
    guild, user = interaction.guild, interaction.user
    target = X["ref_codes"].get(code.strip().upper())
    if not target:
        return await interaction.response.send_message("I don't know that code. Check it and try again.", ephemeral=True)
    gid, ruid = target.split(":")
    if int(gid) != guild.id:
        return await interaction.response.send_message("That code is from another server.", ephemeral=True)
    ruid = int(ruid)
    if ruid == user.id:
        return await interaction.response.send_message("You can't use your own code 😄", ephemeral=True)
    key = f"{guild.id}:{user.id}"
    if key in X["referrals"]:
        return await interaction.response.send_message("You already have a referrer.", ephemeral=True)
    if paid_orders(guild.id, user.id):
        return await interaction.response.send_message("Codes are for new buyers, and you've already bought something.", ephemeral=True)
    if guild.get_member(ruid) is None:
        return await interaction.response.send_message("The person who owns that code isn't in the server anymore.", ephemeral=True)
    X["referrals"][key] = {"by": ruid, "source": "code", "ts": int(time.time()), "rewarded": False}
    save_x()
    await interaction.response.send_message(
        f"✅ Code accepted. When you buy your first account, <@{ruid}> earns a reward. Thanks for joining us!",
        ephemeral=True,
    )


@bot.tree.command(name="claimreward", description="Mark one of a member's referral rewards as claimed (staff)")
@staff_only()
async def claimreward_cmd(interaction: discord.Interaction, member: discord.Member):
    key = f"{interaction.guild.id}:{member.id}"
    r = X["rewards"].get(key, {"earned": 0, "claimed": 0})
    if r["earned"] - r["claimed"] <= 0:
        return await interaction.response.send_message(f"{member.mention} has no rewards waiting.", ephemeral=True)
    r["claimed"] += 1
    X["rewards"][key] = r
    save_x()
    await interaction.response.send_message(
        f"✅ Claimed one reward for {member.mention}. They have **{r['earned'] - r['claimed']}** left.", ephemeral=True
    )
    await staff_say(interaction.guild, f"🎁 {interaction.user.mention} claimed a referral reward for {member.mention}.")


async def referral_reward(guild: discord.Guild, buyer_id: int, entry: dict):
    ref = X["referrals"].get(f"{guild.id}:{buyer_id}")
    if not ref or ref.get("rewarded"):
        return
    first = paid_orders(guild.id, buyer_id)
    if not first or first[0]["id"] != entry["id"]:
        return
    ref["rewarded"] = True
    r = X["rewards"].setdefault(f"{guild.id}:{ref['by']}", {"earned": 0, "claimed": 0})
    r["earned"] += 1
    save_x()
    referrer = await get_member_safe(guild, ref["by"])
    if referrer:
        try:
            await referrer.send(
                f"🎁 Good news {referrer.display_name}! <@{buyer_id}> bought their first account in {guild.name} after "
                "you referred them. You earned a reward, open a ticket to claim it."
            )
        except discord.HTTPException:
            pass
    await staff_say(guild, f"🎁 <@{ref['by']}> earned a referral reward because <@{buyer_id}> made their first purchase.")


# =====================================================================
#  AFTER EVERY ORDER: tickets, tier, referral
# =====================================================================
async def after_order(guild, buyer, entry: dict):
    try:
        if entry["kind"] not in PAID_KINDS:
            return
        changed = False
        for cid, tk in list(X["tickets"].items()):
            if tk.get("guild_id") == guild.id and tk.get("owner") == buyer.id and tk.get("status") in ("awaiting", "paid", "delivering", "hold"):
                tk["status"], tk["paid"], tk["updated"] = "delivered", True, int(time.time())
                changed = True
                ch = guild.get_channel(int(cid))
                if ch is not None:
                    await refresh_panel(ch)
        if changed:
            save_x()
        member = buyer if isinstance(buyer, discord.Member) else await get_member_safe(guild, buyer.id)
        if member is not None:
            await update_tier(guild, member)
        await referral_reward(guild, buyer.id, entry)
    except Exception as e:
        print("after_order error:", e)


def record_order(guild, buyer, kind, amount, by_id, note=""):
    entry = _orig_record_order(guild, buyer, kind, amount, by_id, note)
    try:
        asyncio.get_running_loop().create_task(after_order(guild, buyer, entry))
    except RuntimeError:
        pass
    return entry


# =====================================================================
#  INVITE TRACKER
# =====================================================================
INVITE_CACHE = {}
_INVITE_WARNED = set()
_ALERT_COOL = {}


async def snapshot_invites(guild: discord.Guild) -> bool:
    try:
        invites = await guild.invites()
    except discord.HTTPException:
        if guild.id not in _INVITE_WARNED:
            _INVITE_WARNED.add(guild.id)
            await staff_say(guild, "⚠️ I can't read the server invites, so invite tracking is off. Give me **Manage Server** to turn it on.")
        return False
    INVITE_CACHE[guild.id] = {i.code: (i.uses or 0, i.inviter.id if i.inviter else None) for i in invites}
    return True


async def inv_log(guild: discord.Guild, embed: discord.Embed):
    try:
        ch = await ensure_staff_channel(guild, "📨┃invite-logs", "Who joined with whose invite. Staff only.")
        await ch.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass


def inviter_counts(guild: discord.Guild, uid: int) -> tuple:
    total = left = fake = 0
    for key, j in X["joins"].items():
        if key.startswith(f"{guild.id}:") and j.get("inviter") == uid:
            total += 1
            if j.get("left"):
                left += 1
            if j.get("fake"):
                fake += 1
    return total, total - left, left, fake


async def alert_once(guild, key: str, text: str, minutes: int = 360):
    now = time.time()
    if now - _ALERT_COOL.get(key, 0) < minutes * 60:
        return
    _ALERT_COOL[key] = now
    await staff_say(guild, text)


async def inv_on_join(member: discord.Member):
    if member.bot:
        return
    guild = member.guild
    inviter_id = code = None
    old = INVITE_CACHE.get(guild.id)
    try:
        new_list = await guild.invites()
    except discord.HTTPException:
        new_list = None
    if new_list is not None:
        newmap = {i.code: (i.uses or 0, i.inviter.id if i.inviter else None) for i in new_list}
        if old is not None:
            for c, (uses, inv) in newmap.items():
                if uses > old.get(c, (0, None))[0]:
                    inviter_id, code = inv, c
                    break
            if code is None:
                gone = [c for c in old if c not in newmap]
                if len(gone) == 1:
                    code, inviter_id = gone[0], old[gone[0]][1]
        INVITE_CACHE[guild.id] = newmap
    now = int(time.time())
    age = (discord.utils.utcnow() - member.created_at).days
    X["joins"][f"{guild.id}:{member.id}"] = {
        "inviter": inviter_id, "code": code, "ts": now, "age": age, "fake": age < 7, "left": False,
    }
    if inviter_id and inviter_id != member.id and f"{guild.id}:{member.id}" not in X["referrals"]:
        X["referrals"][f"{guild.id}:{member.id}"] = {"by": inviter_id, "source": "invite", "ts": now, "rewarded": False}
    save_x()
    total, here, left, fake = inviter_counts(guild, inviter_id) if inviter_id else (0, 0, 0, 0)
    embed = discord.Embed(title="📨 Member joined", color=discord.Color.blurple(), timestamp=discord.utils.utcnow())
    embed.add_field(name="Member", value=f"{member.mention}\n`{member}` | `{member.id}`", inline=True)
    embed.add_field(name="Account age", value=f"{age} days", inline=True)
    embed.add_field(
        name="Invited by",
        value=f"<@{inviter_id}> (`{code}`)\n{total} invites, {here} still here" if inviter_id else "Unknown (vanity link or I can't tell)",
        inline=False,
    )
    await inv_log(guild, embed)
    if inviter_id:
        recent = [
            j for k, j in X["joins"].items()
            if k.startswith(f"{guild.id}:") and j.get("inviter") == inviter_id and now - j["ts"] <= 600
        ]
        if len(recent) >= 5:
            await alert_once(guild, f"burst{guild.id}{inviter_id}", f"🚨 <@{inviter_id}>'s invite brought **{len(recent)}** people in 10 minutes. That could be invite farming.", 30)


async def inv_on_remove(member: discord.Member):
    guild = member.guild
    key = f"{guild.id}:{member.id}"
    j = X["joins"].get(key)
    if not j:
        return
    j["left"] = True
    if time.time() - j["ts"] < 600:
        j["fake"] = True
    save_x()
    inv = j.get("inviter")
    if inv and j.get("fake"):
        fakes = [
            v for k, v in X["joins"].items()
            if k.startswith(f"{guild.id}:") and v.get("inviter") == inv and v.get("fake") and time.time() - v["ts"] <= 86400
        ]
        if len(fakes) >= 3:
            await alert_once(guild, f"fake{guild.id}{inv}", f"🚨 <@{inv}> has **{len(fakes)}** invites in the last day that were brand new accounts or left within minutes. Possible invite farming.")


async def inv_on_invite_create(invite):
    if invite.guild is not None:
        await snapshot_invites(invite.guild)


async def inv_on_invite_delete(invite):
    # keep the cache so a max-use invite that just vanished can still be matched on the next join
    return


@bot.tree.command(name="invites", description="See invite stats")
async def invites_cmd(interaction: discord.Interaction, member: Optional[discord.Member] = None):
    target = member if (member and is_staff_member(interaction.user)) else interaction.user
    total, here, left, fake = inviter_counts(interaction.guild, target.id)
    embed = styled(
        f"{et('wocksticket')} Invite stats",
        f"Invites by {target.mention}\n\n{DIVIDER}", banner=False, thumb="wocksticket",
    )
    embed.add_field(name="Total", value=str(total), inline=True)
    embed.add_field(name="Still here", value=str(here), inline=True)
    embed.add_field(name="Left", value=str(left), inline=True)
    if is_staff_member(interaction.user):
        embed.add_field(name="⚠️ Suspicious", value=f"{fake} (new accounts or left within 10 min)", inline=False)
    j = X["joins"].get(f"{interaction.guild.id}:{target.id}")
    if j and j.get("inviter"):
        embed.add_field(name="Joined using", value=f"<@{j['inviter']}>'s invite", inline=False)
    await interaction.response.send_message(embed=embed, ephemeral=True)


# =====================================================================
#  LEADERBOARD
# =====================================================================
MEDALS = ["🥇", "🥈", "🥉"]


def build_leaderboard(guild: discord.Guild, weekly: bool = False) -> discord.Embed:
    since = time.time() - 7 * 86400 if weekly else 0
    buyers, inviters = {}, {}
    for o in paid_orders(guild.id):
        if o["ts"] >= since:
            buyers[o["buyer_id"]] = buyers.get(o["buyer_id"], 0) + o["amount"]
    for key, j in X["joins"].items():
        if key.startswith(f"{guild.id}:") and j.get("inviter") and not j.get("fake") and not j.get("left") and j["ts"] >= since:
            inviters[j["inviter"]] = inviters.get(j["inviter"], 0) + 1

    def rows(data, unit):
        top = sorted(data.items(), key=lambda kv: kv[1], reverse=True)[:10]
        if not top:
            return "Nobody yet."
        return "\n".join(f"{MEDALS[i] if i < 3 else f'`{i + 1}.`'} <@{uid}> • **{n}** {unit}" for i, (uid, n) in enumerate(top))

    embed = styled(
        f"{et('wocksstar')} {'Weekly ' if weekly else ''}Leaderboard",
        f"> {'The last 7 days.' if weekly else 'All time.'}\n\n{DIVIDER}",
        color=discord.Color.gold(), banner=False, thumb="wocksstar",
    )
    embed.add_field(name=f"{et('wocksbag')} Top buyers", value=rows(buyers, "accounts"), inline=False)
    embed.add_field(name=f"{et('wocksticket')} Top inviters", value=rows(inviters, "invites"), inline=False)
    return embed


@bot.tree.command(name="leaderboard", description="Top buyers and top inviters")
async def leaderboard_cmd(interaction: discord.Interaction, weekly: bool = False):
    await interaction.response.send_message(embed=build_leaderboard(interaction.guild, weekly), ephemeral=False,
                                            allowed_mentions=discord.AllowedMentions.none())


async def ensure_leaderboard_channel(guild: discord.Guild):
    ch = find_channel(guild, "leaderboard")
    if ch:
        return ch
    staff = discord.utils.get(guild.roles, name=STAFF_ROLE)
    overwrites = {
        guild.default_role: PO(view_channel=True, send_messages=False, add_reactions=False, read_message_history=True),
        guild.me: PO(view_channel=True, send_messages=True, embed_links=True, read_message_history=True),
    }
    if staff:
        overwrites[staff] = PO(send_messages=True)
    category = next((c for c in guild.categories if c.name.upper().endswith("STORE")), None)
    return await guild.create_text_channel(
        "🏆┃leaderboard", category=category, overwrites=overwrites, topic="Top buyers and inviters, posted every week."
    )


# =====================================================================
#  LIVE STOCK PANEL
# =====================================================================
def stock_bar(n: int) -> str:
    filled = min(n, 10)
    return "▰" * filled + "▱" * (10 - filled)


def stock_embed(guild: discord.Guild) -> discord.Embed:
    counts = stock_counts()
    embed = styled(
        f"{et('wocksrestock')} Live stock",
        f"> This updates by itself the moment stock changes.\n\n{DIVIDER}",
        color=discord.Color.green(), banner=False, thumb="wocksrestock",
    )
    for kind, label, key in (("Maxed", "Maxed Account", "wocksgem"), ("Specific", "Specific Animemon Account", "wockstarget")):
        n = counts.get(kind, 0)
        status = "🔴 Sold out" if n == 0 else ("🟡 Low stock" if n <= LOW_STOCK else "🟢 In stock")
        price = PRODUCTS.get(label, ("?",))[0]
        embed.add_field(name=f"{et(key)} {label}", value=f"{status}\n`{stock_bar(n)}` **{n}**\n┗ {price}", inline=True)
    embed.add_field(name=f"{et('wockspalette')} Custom Order", value="🟢 Always open\n┗ Ask staff", inline=True)
    embed.add_field(name=f"{et('wocksorb')} Popular Animemon", value=showcase_row(), inline=False)
    embed.add_field(name="🕒 Last change", value=f"<t:{int(time.time())}:R>", inline=False)
    return embed


def stock_view(guild: discord.Guild) -> Optional[discord.ui.View]:
    purchase = find_channel(guild, "purchase")
    if purchase is None:
        return None
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label="Order now", emoji="🛍️", url=purchase.jump_url))
    return view


@bot.tree.command(name="stockpanel", description="Post a live stock message that updates by itself (staff)")
@staff_only()
async def stockpanel_cmd(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    old = X["stockpanel"].get(str(guild.id))
    if old:
        try:
            ch = guild.get_channel(old["channel"])
            if ch:
                await (await ch.fetch_message(old["message"])).delete()
        except discord.HTTPException:
            pass
    kw = {"embed": stock_embed(guild)}
    view = stock_view(guild)
    if view:
        kw["view"] = view
    try:
        msg = await interaction.channel.send(**kw)
    except discord.HTTPException:
        return await interaction.followup.send("I couldn't post in this channel. Check my permissions.", ephemeral=True)
    c = stock_counts()
    X["stockpanel"][str(guild.id)] = {"channel": interaction.channel.id, "message": msg.id, "sig": f"{c.get('Maxed', 0)}-{c.get('Specific', 0)}"}
    save_x()
    await interaction.followup.send("✅ Live stock panel posted. It updates by itself.", ephemeral=True)


async def stock_panel_tick():
    c = stock_counts()
    sig = f"{c.get('Maxed', 0)}-{c.get('Specific', 0)}"
    for gid, info in list(X["stockpanel"].items()):
        if info.get("sig") == sig:
            continue
        guild = bot.get_guild(int(gid))
        ch = guild.get_channel(info["channel"]) if guild else None
        if ch is None:
            continue
        try:
            msg = await ch.fetch_message(info["message"])
            kw = {"embed": stock_embed(guild)}
            view = stock_view(guild)
            if view:
                kw["view"] = view
            await msg.edit(**kw)
            info["sig"] = sig
            save_x()
        except discord.NotFound:
            X["stockpanel"].pop(gid, None)
            save_x()
        except discord.HTTPException:
            pass


# =====================================================================
#  SCHEDULED RESTOCK ANNOUNCEMENTS (with early access for Silver+)
# =====================================================================
_SCHED_TASKS = set()


def restock_embed(guild, product: str, amount: int, animemon: Optional[str], note: Optional[str]) -> discord.Embed:
    purchase = find_channel(guild, "purchase")
    where = purchase.mention if purchase else "the purchase channel"
    embed = styled(
        f"{et('wocksrestock')} Restock",
        f"**New stock just dropped.** Open an order in {where} to grab one.\n\n{DIVIDER}",
        color=discord.Color.green(), thumb="wocksrestock",
    )
    embed.add_field(name=f"{et(PANEL_PRODUCT_EMOJI.get(product, 'wocksorb'))} Product", value=product, inline=True)
    embed.add_field(name=f"{et('wockscoin')} Price", value=PRODUCTS[product][0], inline=True)
    embed.add_field(name=f"{et('wocksbag')} Amount", value=str(amount), inline=True)
    if animemon:
        embed.add_field(name=f"{et('wockstarget')} Animemon", value=animemon, inline=False)
    if note:
        embed.add_field(name=f"{et('wocksinfo')} Note", value=note, inline=False)
    return embed


async def send_early_access(job: dict):
    guild = bot.get_guild(job["guild_id"])
    if guild is None:
        return
    members = {}
    for t in TIERS[1:]:
        role = discord.utils.get(guild.roles, name=t[0])
        if role:
            for m_ in role.members:
                if not m_.bot:
                    members[m_.id] = m_
    embed = restock_embed(guild, job["product"], job["amount"], job.get("animemon"), job.get("note"))
    embed.title = f"{et('wocksrestock')} Early access restock"
    sent = 0
    for m_ in members.values():
        try:
            await m_.send(
                f"{TIERS[1][3]} Hey {m_.display_name}, as a buyer you get first dibs. Here's what just came in at {guild.name}:",
                **banner_kwargs(embed=embed),
            )
            sent += 1
        except discord.HTTPException:
            pass
        await asyncio.sleep(0.6)
    await staff_say(guild, f"📨 Early access restock DM sent to **{sent}** buyers.")


async def post_scheduled(job: dict):
    guild = bot.get_guild(job["guild_id"])
    channel = find_channel(guild, "restocks") if guild else None
    if channel is None:
        return
    ping = job.get("ping", False)
    try:
        await channel.send(**banner_kwargs(
            content="@everyone" if ping else None,
            embed=restock_embed(guild, job["product"], job["amount"], job.get("animemon"), job.get("note")),
            allowed_mentions=discord.AllowedMentions(everyone=ping),
        ))
    except discord.HTTPException as e:
        print("Scheduled restock failed:", e)


async def run_schedule(sid: str):
    try:
        await bot.wait_until_ready()
        job = X["schedules"].get(sid)
        if not job:
            return
        if job.get("early_ts") and not job.get("early_done"):
            d = job["early_ts"] - time.time()
            if d > 0:
                await asyncio.sleep(d)
            job = X["schedules"].get(sid)
            if not job:
                return
            await send_early_access(job)
            job["early_done"] = True
            save_x()
        d = job["public_ts"] - time.time()
        if d > 0:
            await asyncio.sleep(d)
        job = X["schedules"].get(sid)
        if not job:
            return
        await post_scheduled(job)
        X["schedules"].pop(sid, None)
        save_x()
    except Exception as e:
        print("Schedule error:", e)


def start_schedule(sid: str):
    task = asyncio.create_task(run_schedule(sid))
    _SCHED_TASKS.add(task)
    task.add_done_callback(_SCHED_TASKS.discard)


@bot.tree.command(name="restock-schedule", description="Schedule a restock announcement (staff)")
@app_commands.describe(
    product="Product type", amount="How many will be in stock", when="Wait this long first, like 30m, 2h or 1d",
    animemon="Specific Animemon (optional)", note="Extra note (optional)",
    early_minutes="Silver+ buyers get a DM at the start time, and everyone else this many minutes later",
    ping_everyone="Ping @everyone on the public post",
)
@app_commands.choices(product=[app_commands.Choice(name=n, value=n) for n in PRODUCTS])
@staff_only()
async def restock_schedule_cmd(
    interaction: discord.Interaction,
    product: app_commands.Choice[str],
    amount: app_commands.Range[int, 1, 10000],
    when: str,
    animemon: Optional[str] = None,
    note: Optional[str] = None,
    early_minutes: app_commands.Range[int, 0, 720] = 0,
    ping_everyone: bool = False,
):
    seconds = parse_duration(when)
    if seconds is None or seconds < 10 or seconds > 30 * 86400:
        return await interaction.response.send_message("Use a time like `30m`, `2h` or `1d` (10 seconds to 30 days).", ephemeral=True)
    if find_channel(interaction.guild, "restocks") is None:
        return await interaction.response.send_message("I can't find the restock channel. Run /setup-server first.", ephemeral=True)
    start = int(time.time()) + seconds
    sid = uuid.uuid4().hex[:6]
    X["schedules"][sid] = {
        "guild_id": interaction.guild.id, "product": product.value, "amount": amount, "animemon": animemon,
        "note": note, "ping": ping_everyone, "early_ts": start if early_minutes else 0,
        "early_done": False, "public_ts": start + early_minutes * 60, "by": interaction.user.id,
    }
    save_x()
    start_schedule(sid)
    extra = f"\nSilver+ buyers get a DM <t:{start}:R>, everyone else <t:{start + early_minutes * 60}:R>." if early_minutes else f"\nIt posts <t:{start}:R>."
    await interaction.response.send_message(f"✅ Restock scheduled (id `{sid}`).{extra}", ephemeral=True)


@bot.tree.command(name="restock-list", description="See scheduled restocks (staff)")
@staff_only()
async def restock_list_cmd(interaction: discord.Interaction):
    jobs = [(k, v) for k, v in X["schedules"].items() if v["guild_id"] == interaction.guild.id]
    if not jobs:
        return await interaction.response.send_message("No restocks scheduled.", ephemeral=True)
    lines = [f"`{k}` • {v['amount']}x {v['product']} • posts <t:{int(v['public_ts'])}:R>" for k, v in jobs]
    await interaction.response.send_message("\n".join(lines)[:1900], ephemeral=True)


@bot.tree.command(name="restock-cancel", description="Cancel a scheduled restock (staff)")
@app_commands.describe(id="The id from /restock-list")
@staff_only()
async def restock_cancel_cmd(interaction: discord.Interaction, id: str):
    job = X["schedules"].get(id.strip())
    if not job or job["guild_id"] != interaction.guild.id:
        return await interaction.response.send_message("I couldn't find that id.", ephemeral=True)
    X["schedules"].pop(id.strip(), None)
    save_x()
    await interaction.response.send_message("✅ Cancelled.", ephemeral=True)


# =====================================================================
#  STAFF TOOLS
# =====================================================================
def sales_numbers(guild: discord.Guild) -> dict:
    now, out = time.time(), {}
    for label, days in (("Last 24 hours", 1), ("Last 7 days", 7), ("Last 30 days", 30), ("All time", None)):
        rows = [o for o in paid_orders(guild.id) if days is None or now - o["ts"] <= days * 86400]
        rev = sum((price_value(o["kind"]) or 0) * o["amount"] for o in rows if o["kind"] in ("Maxed", "Specific"))
        custom = sum(o["amount"] for o in rows if o["kind"] == "Custom")
        out[label] = (len(rows), sum(o["amount"] for o in rows), rev, custom)
    return out


@bot.tree.command(name="sales", description="Revenue and sales numbers (staff)")
@staff_only()
async def sales_cmd(interaction: discord.Interaction):
    nums = sales_numbers(interaction.guild)
    embed = styled(f"{et('wockscoin')} Sales", f"> Revenue counts Maxed and Specific at their listed prices.\n\n{DIVIDER}", banner=False, thumb="wockscoin")
    for label, (orders, accts, rev, custom) in nums.items():
        extra = f"\n+ {custom} custom (priced by hand)" if custom else ""
        embed.add_field(name=label, value=f"**${rev:,.2f}**\n{orders} orders • {accts} accounts{extra}", inline=True)
    paid = paid_orders(interaction.guild.id)
    embed.add_field(name="Buyers", value=str(len({o['buyer_id'] for o in paid})), inline=True)
    repeat = len([u for u in {o['buyer_id'] for o in paid} if len(paid_orders(interaction.guild.id, u)) > 1])
    embed.add_field(name="Repeat buyers", value=str(repeat), inline=True)
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="lookup", description="Everything about a member in one place (staff)")
@staff_only()
async def lookup_cmd(interaction: discord.Interaction, user: discord.User):
    guild = interaction.guild
    member = guild.get_member(user.id)
    embed = styled(f"{et('wocksinfo')} {user}", f"{user.mention} • `{user.id}`\n\n{DIVIDER}", banner=False)
    embed.set_thumbnail(url=user.display_avatar.url)
    embed.add_field(name="Account made", value=f"<t:{int(user.created_at.timestamp())}:R>", inline=True)
    if member and member.joined_at:
        embed.add_field(name="Joined", value=f"<t:{int(member.joined_at.timestamp())}:R>", inline=True)
    else:
        embed.add_field(name="In server", value="No", inline=True)
    mine = paid_orders(guild.id, user.id)
    embed.add_field(name="Orders", value=f"{len(mine)} orders • {sum(o['amount'] for o in mine)} accounts", inline=True)
    embed.add_field(name="Tier", value=tier_badge(guild.id, user.id) or "None", inline=True)
    items = user_warnings(guild.id, user.id)
    embed.add_field(name="Warnings", value=f"{len(active_warnings(items))} active / {len(items)} total", inline=True)
    embed.add_field(name="Unpaid tickets", value=f"{len(user_strikes(guild.id, user.id))}/{STRIKE_LIMIT}", inline=True)
    banned = TICKET_BANS.get(str(guild.id), {}).get(str(user.id))
    embed.add_field(name="Ticket ban", value=banned or "No", inline=True)
    ref = X["referrals"].get(f"{guild.id}:{user.id}")
    if ref:
        embed.add_field(name="Referred by", value=f"<@{ref['by']}> ({ref['source']})", inline=True)
    j = X["joins"].get(f"{guild.id}:{user.id}")
    if j and j.get("inviter"):
        embed.add_field(name="Invited by", value=f"<@{j['inviter']}>", inline=True)
    invited, bought, earned, claimed = referral_stats(guild.id, user.id)
    if invited or earned:
        embed.add_field(name="Referrals", value=f"{invited} referred • {bought} bought • {earned - claimed} reward(s) ready", inline=True)
    if mine:
        embed.add_field(name="Latest orders", value="\n".join(order_line(o) for o in mine[-5:][::-1]), inline=False)
    await interaction.response.send_message(embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(name="panel", description="Add the order tracker to this ticket (staff)")
@app_commands.describe(member="Who the ticket belongs to (only needed if I can't tell)", product="What they're buying")
@app_commands.choices(product=[app_commands.Choice(name=n, value=n) for n in list(PRODUCTS) + ["General support"]])
@staff_only()
async def panel_cmd(
    interaction: discord.Interaction,
    member: Optional[discord.Member] = None,
    product: Optional[app_commands.Choice[str]] = None,
):
    channel = interaction.channel
    if not isinstance(channel, discord.TextChannel):
        return await interaction.response.send_message("Use this inside a ticket channel.", ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    tk = X["tickets"].get(str(channel.id))
    if tk:
        await refresh_panel(channel)
        return await interaction.followup.send("✅ Tracker refreshed.", ephemeral=True)
    owner = member.id if member else ticket_owner_id(channel)
    if owner is None:
        return await interaction.followup.send("I can't tell who owns this ticket. Run it again and pick the member.", ephemeral=True)
    await post_panel(channel, owner, product.value if product else "General support")
    await interaction.followup.send("✅ Tracker added.", ephemeral=True)


@bot.tree.command(name="autodelivery", description="Turn automatic delivery on payment confirm on or off")
@app_commands.describe(enabled="True sends the account as soon as staff confirm a payment")
@app_commands.checks.has_permissions(administrator=True)
async def autodelivery_cmd(interaction: discord.Interaction, enabled: bool = True):
    X["settings"].setdefault(str(interaction.guild.id), {})["auto_delivery"] = enabled
    save_x()
    await interaction.response.send_message(
        "✅ Auto-delivery is **on**. Confirming a payment sends the account." if enabled
        else "✅ Auto-delivery is **off**. Confirming a payment only marks it paid.",
        ephemeral=True,
    )


@bot.tree.command(name="strikes", description="See someone's unpaid-ticket strikes (staff)")
@staff_only()
async def strikes_cmd(interaction: discord.Interaction, user: discord.User):
    n = user_strikes(interaction.guild.id, user.id)
    banned = TICKET_BANS.get(str(interaction.guild.id), {}).get(str(user.id))
    text = f"{user.mention} has **{len(n)}/{STRIKE_LIMIT}** unpaid tickets in the last {STRIKE_WINDOW_DAYS} days."
    if n:
        text += "\n" + "\n".join(f"• <t:{t}:R>" for t in n[-10:])
    if banned:
        text += f"\n🚫 Ticket ban: {banned}"
    await interaction.response.send_message(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(name="clearstrikes", description="Clear someone's unpaid-ticket strikes and an auto ticket ban (staff)")
@staff_only()
async def clearstrikes_cmd(interaction: discord.Interaction, user: discord.User):
    X["strikes"].get(str(interaction.guild.id), {}).pop(str(user.id), None)
    bans = TICKET_BANS.get(str(interaction.guild.id), {})
    if str(user.id) in bans and str(bans[str(user.id)]).startswith("Auto:"):
        bans.pop(str(user.id), None)
        save_json(BLACKLIST_FILE, TICKET_BANS)
    save_x()
    await interaction.response.send_message(f"✅ Cleared the strikes for {user}.", ephemeral=True)


@bot.tree.command(name="replacements", description="Replacement history (staff)")
@staff_only()
async def replacements_cmd(interaction: discord.Interaction, user: Optional[discord.User] = None):
    rows = [r for r in X["replacements"] if user is None or r["user"] == user.id]
    if not rows:
        return await interaction.response.send_message("No replacements recorded.", ephemeral=True)
    lines = [
        f"`#{r['id']:04d}` <@{r['user']}> • {r['status']} • <t:{r['ts']}:d> • by <@{r['by']}>" for r in rows[-15:][::-1]
    ]
    await interaction.response.send_message(
        f"**{len(rows)}** total\n" + "\n".join(lines), ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
    )


@bot.tree.command(name="commands", description="See what I can do")
async def commands_cmd(interaction: discord.Interaction):
    embed = styled(f"{et('wocksorb')} Commands", f"> Everything I can do.\n\n{DIVIDER}", banner=False, thumb="wocksorb")
    embed.add_field(
        name=f"{et('wocksbag')} Everyone",
        value="`/tier` your buyer tier\n`/referral` your referral code\n`/redeem` use a friend's code\n"
              "`/invites` your invite stats\n`/leaderboard` top buyers and inviters\n`/commands` this list",
        inline=False,
    )
    if is_staff_member(interaction.user):
        embed.add_field(
            name=f"{et('wocksgem')} Orders and stock",
            value="`/stockpanel` live stock message\n`/restock-schedule` `/restock-list` `/restock-cancel`\n"
                  "`/output` random accounts to create\n`/pick` random free account\n`/sales` revenue\n`/lookup` member profile\n"
                  "`/panel` add the order tracker to a ticket\n`/autodelivery` auto-send on confirm",
            inline=False,
        )
        embed.add_field(
            name=f"{et('wockswarn')} Safety",
            value="`/strikes` `/clearstrikes` unpaid tickets\n`/replacements` replacement history\n`/claimreward` referral rewards",
            inline=False,
        )
    await interaction.response.send_message(embed=embed, ephemeral=True)


# =====================================================================
#  MESSAGE WATCHERS
# =====================================================================
async def x_on_message(message: discord.Message):
    if message.author.bot or message.guild is None:
        return
    try:
        wait = PROOF_WAIT.get(message.channel.id)
        if wait and wait[0] == message.author.id:
            if wait[1] < time.time():
                PROOF_WAIT.pop(message.channel.id, None)
            elif message.attachments:
                tk = X["tickets"].get(str(message.channel.id))
                if tk and await handle_proof(message, tk):
                    return
        vouches = find_channel(message.guild, "vouches")
        if vouches and message.channel.id == vouches.id and isinstance(message.author, discord.Member):
            key = f"{message.guild.id}:{message.author.id}"
            if key not in X["vouches"] and not is_exempt(message.author) and guild_orders(message.guild.id) and \
                    any(o["buyer_id"] == message.author.id for o in guild_orders(message.guild.id)):
                X["vouches"][key] = int(time.time())
                VOUCH_PENDING[:] = [
                    v for v in VOUCH_PENDING if not (v["guild_id"] == message.guild.id and v["user_id"] == message.author.id)
                ]
                save_json(VOUCH_FILE, VOUCH_PENDING)
                save_x()
                try:
                    await message.add_reaction("⭐")
                except discord.HTTPException:
                    pass
    except Exception as e:
        print("x_on_message error:", e)


_resumed = {"done": False}


async def x_on_ready():
    if _resumed["done"]:
        return
    _resumed["done"] = True
    for key in list(PENDING):
        schedule_pick(key)
    for sid in list(X["schedules"]):
        start_schedule(sid)
    for guild in bot.guilds:
        await snapshot_invites(guild)


async def x_on_guild_join(guild: discord.Guild):
    await snapshot_invites(guild)


# =====================================================================
#  BACKGROUND LOOPS
# =====================================================================
async def _x_ready():
    await bot.wait_until_ready()


@tasks.loop(seconds=30)
async def stock_panel_loop():
    try:
        await stock_panel_tick()
    except Exception as e:
        print("Stock panel error:", e)


@tasks.loop(minutes=5)
async def ticket_watch_loop():
    now = time.time()
    for cid, tk in list(X["tickets"].items()):
        try:
            guild = bot.get_guild(tk.get("guild_id", 0))
            ch = guild.get_channel(int(cid)) if guild else None
            if ch is None or tk.get("status") != "awaiting":
                continue
            age = now - tk.get("created", now)
            if not tk.get("sla_alerted") and age >= 900 and str(cid) not in TICKET_CLAIMS and tk.get("kind") in PAID_KINDS:
                tk["sla_alerted"] = True
                save_x()
                spoke = False
                try:
                    async for msg in ch.history(limit=15):
                        if isinstance(msg.author, discord.Member) and is_staff_member(msg.author):
                            spoke = True
                            break
                except discord.HTTPException:
                    pass
                if not spoke:
                    await staff_say(guild, f"⏰ {ch.mention} has been waiting **{int(age // 60)} min** and nobody has claimed it.")
            if not tk.get("pay_reminded") and age >= 6 * 3600 and tk.get("kind") in PAID_KINDS:
                tk["pay_reminded"] = True
                save_x()
                await ch.send(
                    f"<@{tk['owner']}> still want that **{tk.get('product', 'order')}**? Press **📸 I've paid** when you've paid, "
                    "or tell us here if you have any questions. No rush.",
                    allowed_mentions=discord.AllowedMentions(users=True),
                )
        except Exception as e:
            print("Ticket watch error:", e)


@tasks.loop(minutes=30)
async def weekly_board_loop():
    now = discord.utils.utcnow()
    if now.weekday() != 0 or now.hour < 12:
        return
    iso = now.isocalendar()
    week = f"{iso[0]}-{iso[1]}"
    for guild in bot.guilds:
        try:
            if X["leaderboard"].get(str(guild.id)) == week or not paid_orders(guild.id):
                continue
            ch = await ensure_leaderboard_channel(guild)
            await ch.send(embed=build_leaderboard(guild, weekly=True), allowed_mentions=discord.AllowedMentions.none())
            X["leaderboard"][str(guild.id)] = week
            save_x()
        except Exception as e:
            print("Weekly board error:", e)


@tasks.loop(time=dtime(hour=3, minute=5, tzinfo=timezone.utc))
async def extra_backup_loop():
    paths = [X_FILE, GIVEAWAY_FILE, FREE_REQUEST_FILE, CLAIM_FILE, VOUCH_FILE, NAMES_FILE]
    done = set()
    for guild in bot.guilds:
        if guild.owner_id in done:
            continue
        done.add(guild.owner_id)
        files = [discord.File(p, filename=os.path.basename(p)) for p in paths if os.path.exists(p)]
        if not files:
            continue
        try:
            owner = guild.owner or await guild.fetch_member(guild.owner_id)
            await owner.send("📦 Daily backup (shop data)", files=files)
        except discord.HTTPException as e:
            print("Extra backup failed:", e)


for _lp in (stock_panel_loop, ticket_watch_loop, weekly_board_loop, extra_backup_loop):
    _lp.before_loop(_x_ready)


# =====================================================================
#  DASHBOARD (turns on only if DASHBOARD_TOKEN is set)
# =====================================================================
DASH_TOKEN = os.getenv("DASHBOARD_TOKEN", "")


def dash_ok(request) -> bool:
    key = request.query.get("key") or request.cookies.get("wk", "")
    return bool(DASH_TOKEN) and hmac.compare_digest(key.encode("utf-8"), DASH_TOKEN.encode("utf-8"))


def dash_data() -> list:
    out = []
    for guild in bot.guilds:
        nums = sales_numbers(guild)
        buyers = {}
        for o in paid_orders(guild.id):
            buyers[o["buyer_id"]] = buyers.get(o["buyer_id"], 0) + o["amount"]
        top = sorted(buyers.items(), key=lambda kv: kv[1], reverse=True)[:5]
        names = {o["buyer_id"]: o["buyer_name"] for o in guild_orders(guild.id)}
        out.append({
            "name": guild.name,
            "members": guild.member_count,
            "stock": stock_counts(),
            "open_tickets": len([1 for t in X["tickets"].values() if t.get("guild_id") == guild.id]),
            "sales": {k: {"orders": v[0], "accounts": v[1], "revenue": v[2], "custom": v[3]} for k, v in nums.items()},
            "top_buyers": [{"name": names.get(uid, str(uid)), "accounts": n} for uid, n in top],
            "latest_orders": [
                {"id": o["id"], "buyer": o["buyer_name"], "kind": o["kind"], "amount": o["amount"], "ts": o["ts"]}
                for o in guild_orders(guild.id)[-25:][::-1]
            ],
            "replacements": len(X["replacements"]),
            "scheduled_restocks": len([1 for v in X["schedules"].values() if v["guild_id"] == guild.id]),
        })
    return out


async def dash_api(request):
    if not dash_ok(request):
        return web.json_response({"error": "unauthorized"}, status=401)
    return web.json_response(dash_data())


async def dash_page(request):
    if not dash_ok(request):
        return web.Response(status=401, text="Unauthorized")
    esc = htmllib.escape
    parts = [
        "<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<meta http-equiv='refresh' content='60'><title>wocks shop</title><style>"
        "body{background:#0b0b10;color:#e8e8f0;font-family:system-ui,Arial,sans-serif;margin:0;padding:16px}"
        "h1{color:#ac7cff;margin:0 0 12px}h2{color:#ac7cff;font-size:16px;margin:18px 0 8px}"
        ".g{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}"
        ".c{background:#16161f;border:1px solid #26263a;border-radius:12px;padding:12px}"
        ".c b{font-size:22px;display:block}.s{color:#9a9ab0;font-size:12px}"
        "table{width:100%;border-collapse:collapse;font-size:13px}td,th{padding:6px;border-bottom:1px solid #26263a;text-align:left}"
        "</style></head><body><h1>wocks shop dashboard</h1>"
    ]
    for g in dash_data():
        parts.append(f"<h2>{esc(g['name'])}</h2><div class='g'>")
        parts.append(f"<div class='c'><span class='s'>Members</span><b>{g['members']}</b></div>")
        parts.append(f"<div class='c'><span class='s'>Open tickets</span><b>{g['open_tickets']}</b></div>")
        for kind, n in g["stock"].items():
            parts.append(f"<div class='c'><span class='s'>{esc(kind)} in stock</span><b>{n}</b></div>")
        parts.append(f"<div class='c'><span class='s'>Replacements</span><b>{g['replacements']}</b></div>")
        parts.append(f"<div class='c'><span class='s'>Scheduled restocks</span><b>{g['scheduled_restocks']}</b></div></div>")
        parts.append("<h2>Sales</h2><div class='g'>")
        for label, v in g["sales"].items():
            parts.append(
                f"<div class='c'><span class='s'>{esc(label)}</span><b>${v['revenue']:,.2f}</b>"
                f"<span class='s'>{v['orders']} orders, {v['accounts']} accounts</span></div>"
            )
        parts.append("</div><h2>Top buyers</h2><table>")
        for t in g["top_buyers"]:
            parts.append(f"<tr><td>{esc(t['name'])}</td><td>{t['accounts']} accounts</td></tr>")
        parts.append("</table><h2>Latest orders</h2><table><tr><th>#</th><th>Buyer</th><th>What</th><th>When (UTC)</th></tr>")
        for o in g["latest_orders"]:
            when = time.strftime("%b %d %H:%M", time.gmtime(o["ts"]))
            parts.append(f"<tr><td>{o['id']:04d}</td><td>{esc(o['buyer'])}</td><td>{o['amount']}x {esc(o['kind'])}</td><td>{when}</td></tr>")
        parts.append("</table>")
    parts.append("</body></html>")
    resp = web.Response(text="".join(parts), content_type="text/html")
    resp.set_cookie("wk", DASH_TOKEN, httponly=True, samesite="Strict", max_age=86400)
    return resp


async def start_dashboard():
    if not DASH_TOKEN:
        print("Dashboard is off. Add a DASHBOARD_TOKEN variable on your host to turn it on.")
        return
    try:
        app = web.Application()
        app.router.add_get("/", dash_page)
        app.router.add_get("/api", dash_api)
        runner = web.AppRunner(app)
        await runner.setup()
        port = int(os.getenv("PORT") or os.getenv("SERVER_PORT") or 8080)
        await web.TCPSite(runner, "0.0.0.0", port).start()
        print(f"Dashboard running on port {port}")
    except Exception as e:
        print("Dashboard failed to start:", e)


# =====================================================================
#  WIRING
# =====================================================================
async def new_setup_hook(self):
    await _orig_setup_hook(self)
    for view in (TicketPanelView(), ProofView(), ReplaceView()):
        try:
            self.add_view(view)
        except Exception as e:
            print("Couldn't register view:", e)
    for lp in (stock_panel_loop, ticket_watch_loop, weekly_board_loop, extra_backup_loop):
        if not lp.is_running():
            lp.start()
    asyncio.create_task(start_dashboard())


Bot.setup_hook = new_setup_hook

bot.add_listener(x_on_ready, "on_ready")
bot.add_listener(x_on_message, "on_message")
bot.add_listener(x_on_channel_delete, "on_guild_channel_delete")
bot.add_listener(x_on_guild_join, "on_guild_join")
bot.add_listener(inv_on_join, "on_member_join")
bot.add_listener(inv_on_remove, "on_member_remove")
bot.add_listener(inv_on_invite_create, "on_invite_create")
bot.add_listener(inv_on_invite_delete, "on_invite_delete")

# hand the wrapped functions back to bot.py so its own code calls the new versions
for _name in ("quick_reply", "talk_answer", "talk_system_prompt", "talk_reply", "create_ticket", "record_order"):
    setattr(_m, _name, globals()[_name])
_m.LOG_CHANNELS = LOG_CHANNELS
_m.READ_ONLY_CHANNELS = READ_ONLY_CHANNELS

print("extras loaded: smart offline talk, tracker, proofs, auto-delivery, tiers, referrals, invites, leaderboard, stock panel, schedules, strikes, replacements, dashboard, /output, /pick")
