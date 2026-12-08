import asyncio
import base64
import hashlib
import html as htmllib
import io
import json
import os
import random
import re
import time
import unicodedata
from collections import deque
from datetime import timedelta, time as dtime, timezone
from typing import Optional
from urllib.parse import urlparse

import aiohttp

import discord
from discord import app_commands
from discord.ext import commands, tasks

TOKEN = os.getenv("DISCORD_TOKEN")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

STAFF_ROLE = "Staff"
CUSTOMER_ROLE = "Customer"
TICKET_CATEGORY = "🎫 TICKETS"

# Edit these: name -> (price, description)
PRODUCTS = {
    "Maxed Account": ("$10", "Fully maxed Animemon account"),
    "Specific Animemon Account": ("$15", "Account with the Animemon you choose"),
    "Custom Order": ("Ask staff", "Tell us exactly what you want"),
}
PRODUCT_EMOJI = {"Maxed Account": "💎", "Specific Animemon Account": "🎯", "Custom Order": "🎨"}
PANEL_PRODUCT_EMOJI = {
    "Maxed Account": "wocksgem",
    "Specific Animemon Account": "wockstarget",
    "Custom Order": "wockspalette",
}

# The Animemon most accounts come loaded with: (emoji name, display name)
SHOWCASE = [
    ("wockssukuna", "Sukuna Heian"),
    ("wocksmahoraga", "Mahoraga"),
    ("wocksgojo", "Gojo Shinjuku"),
    ("wocksgarou", "Garou"),
]

# Normal emoji used if a server has no free emoji slots
FALLBACK = {
    "wocksorb": "🔮", "wocksupdate": "🔔", "wocksannounce": "📢", "wocksrestock": "📦",
    "wocksgiveaway": "🎉", "wocks1": "1️⃣", "wocks2": "2️⃣", "wocks3": "3️⃣", "wocks4": "4️⃣",
    "wocks5": "5️⃣", "wocks6": "6️⃣", "wocks7": "7️⃣", "wocksquestion": "❓", "wocksrules": "📜",
    "wocksinfo": "ℹ️", "wockscoin": "💰", "wocksbag": "🛍️", "wocksdm": "📩", "wocksticket": "🎫",
    "wocksgem": "💎", "wockstarget": "🎯", "wockspalette": "🎨", "wockswarn": "⚠️",
    "wocksstar": "⭐", "wockscard": "💳", "wockscheck": "✅",
    "wockssukuna": "👹", "wocksmahoraga": "☸️", "wocksgojo": "♾️", "wocksgarou": "👊",
}

# ---------- Design ----------
BRAND = discord.Color.from_rgb(172, 124, 255)
DIVIDER = "▰▱" * 10
BANNER_PATH = os.path.join(BASE_DIR, "banner.gif")  # upload banner.gif next to bot.py

# Filled in once the emoji are installed (or found on startup) so every embed can use them
EMOJI_TEXT = {}
EMOJI_URLS = {}


def et(name: str) -> str:
    """The server emoji as text, or the normal emoji if it isn't installed."""
    text = EMOJI_TEXT.get(name)
    if text:
        return text
    if name in FALLBACK:
        # not remembered yet, so look for it in the servers I'm in
        running = globals().get("bot")
        for guild in (running.guilds if running is not None else []):
            emoji = discord.utils.get(guild.emojis, name=name)
            if emoji:
                EMOJI_TEXT[name] = str(emoji)
                EMOJI_URLS[name] = str(emoji.url)
                return EMOJI_TEXT[name]
    return FALLBACK.get(name, "•")


def remember_emojis(emojis: dict):
    for name, emoji in emojis.items():
        if emoji:
            EMOJI_TEXT[name] = str(emoji)
            EMOJI_URLS[name] = str(emoji.url)


def showcase_row(e=et) -> str:
    return " ".join(e(key) for key, _ in SHOWCASE)


def showcase_lines(e=et) -> str:
    return "\n".join(f"{e(key)} **{name}**" for key, name in SHOWCASE)


def banner_exists() -> bool:
    return os.path.exists(BANNER_PATH)


def styled(title=None, description=None, color=BRAND, banner=True, thumb=None) -> discord.Embed:
    """Every public embed goes through here so they all share the same look."""
    embed = discord.Embed(title=title, description=description, color=color)
    if bot.user:
        embed.set_author(name="wocks shop", icon_url=bot.user.display_avatar.url)
    if thumb and EMOJI_URLS.get(thumb):
        embed.set_thumbnail(url=EMOJI_URLS[thumb])
    embed.set_footer(text="wocks shop • Animemon accounts")
    if banner and banner_exists():
        embed.set_image(url="attachment://banner.gif")
    return embed


def banner_kwargs(**kw) -> dict:
    """Adds the animated banner file to a send() when the embed uses it."""
    embed = kw.get("embed")
    if embed is not None and embed.image.url == "attachment://banner.gif" and banner_exists():
        kw["file"] = discord.File(BANNER_PATH, filename="banner.gif")
    return kw


def load_json(path: str, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return default


def save_json(path: str, data):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except OSError as e:
        print("Couldn't save", path, e)


# ---------- Ticket watching (/watch) ----------
WATCH_FILE = os.path.join(BASE_DIR, "watch.json")
FREE_REQUEST_FILE = os.path.join(BASE_DIR, "free_requests.json")
FREE_ACCOUNT_FILE = os.path.join(BASE_DIR, "free_accounts.json")

_watch_data = load_json(WATCH_FILE, {})
WATCH_ENABLED = set(_watch_data.get("enabled", []))
# tickets that other bots (or people) made: channel id -> the person who opened it
WATCH_OPENERS = {str(k): int(v) for k, v in _watch_data.get("openers", {}).items()}
WATCH_PROMPTED = set(int(x) for x in _watch_data.get("prompted", []))
FREE_REQUESTS = load_json(FREE_REQUEST_FILE, {})  # owner DM message id -> request
FREE_ACCOUNTS = load_json(FREE_ACCOUNT_FILE, {})  # buyer DM message id -> username/password

# ---------- Extra data (blacklist, claims, vouch reminders) ----------
BLACKLIST_FILE = os.path.join(BASE_DIR, "ticket_blacklist.json")
CLAIM_FILE = os.path.join(BASE_DIR, "ticket_claims.json")
VOUCH_FILE = os.path.join(BASE_DIR, "vouch_reminders.json")
TICKET_BANS = load_json(BLACKLIST_FILE, {})  # guild id -> {user id: reason}
TICKET_CLAIMS = load_json(CLAIM_FILE, {})  # ticket channel id -> staff id
VOUCH_PENDING = load_json(VOUCH_FILE, [])  # [{"guild_id", "user_id", "due"}]
AUTO_CLOSE_HOURS = 48  # idle tickets close after this long
LOW_STOCK = 5  # warn staff when a stock type has this many or fewer
VOUCH_DELAY = 86400  # seconds after delivery before the vouch DM


def save_watch():
    save_json(
        WATCH_FILE,
        {
            "enabled": list(WATCH_ENABLED),
            "openers": WATCH_OPENERS,
            "prompted": list(WATCH_PROMPTED),
        },
    )


def save_free_requests():
    save_json(FREE_REQUEST_FILE, FREE_REQUESTS)


def save_free_accounts():
    save_json(FREE_ACCOUNT_FILE, FREE_ACCOUNTS)


def ticket_owner_id(channel) -> Optional[int]:
    topic = getattr(channel, "topic", None) or ""
    if topic.startswith("ticket:"):
        try:
            return int(topic.split(":", 1)[1])
        except ValueError:
            pass
    return WATCH_OPENERS.get(str(getattr(channel, "id", "")))


def looks_like_ticket(channel) -> bool:
    """True for tickets made by this bot, by hand, or by another ticket bot."""
    if not isinstance(channel, discord.TextChannel):
        return False
    if (channel.topic or "").startswith("ticket:") or ticket_owner_id(channel) is not None:
        return True
    name = channel.name.lower()
    if name.startswith("closed"):
        return False
    category = channel.category
    if category is not None and category.name.upper().endswith("TICKETS"):
        return True
    return name.startswith(("ticket-", "ticket_"))


# what each pick says back to the person who opened the ticket
WATCH_REPLIES = {
    "Maxed Account": "Maxed account, got it. Staff will jump in to sort out payment.",
    "Specific Animemon Account": (
        "Specific account, nice. Tell us which Animemon you want while you wait for staff."
    ),
    "Custom Order": "Custom order. Tell us exactly what you want and staff will get back to you.",
    "Giveaway": (
        "Giveaway stuff, okay. Tell us which giveaway it was and what you need, "
        "staff will take a look."
    ),
}
WATCH_EXTRAS = {
    "Giveaway": ("🎉", "Something about a giveaway"),
    "Free Account": ("🎁", "A free account from the owner"),
}


def watch_options() -> list:
    options = [
        discord.SelectOption(
            label=name,
            description=f"{price} - {desc}"[:100],
            value=name,
            emoji=PRODUCT_EMOJI.get(name),
        )
        for name, (price, desc) in PRODUCTS.items()
    ]
    for name, (emoji, desc) in WATCH_EXTRAS.items():
        options.append(discord.SelectOption(label=name, description=desc, value=name, emoji=emoji))
    return options


async def send_watch_prompt(channel: discord.TextChannel, user: Optional[discord.Member], product: str):
    """Asks the person what they need right after their ticket opens."""
    who = user.mention if user else "there"
    if product and product != "General support":
        text = (
            f"Hey {who}, you picked **{product}** from the menu. "
            "If that's right just wait for staff. If not, pick what you actually need below."
        )
    else:
        text = f"Hey {who}, what do you need? Pick one below so staff knows what's up."
    embed = styled(f"{et('wocksquestion')} What do you need?", text, thumb="wocksquestion")
    await channel.send(**banner_kwargs(embed=embed, view=WatchView()))


class WatchView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.select(
        custom_id="watch_need",
        placeholder="What do you need?",
        options=watch_options(),
    )
    async def pick(self, interaction: discord.Interaction, select: discord.ui.Select):
        channel = interaction.channel
        owner = ticket_owner_id(channel)
        if owner is not None:
            allowed = owner == interaction.user.id
        else:
            # a ticket I couldn't work out the opener for: any customer can answer, staff can't
            allowed = not is_exempt(interaction.user)
        if not allowed:
            return await interaction.response.send_message(
                "This menu is for whoever opened the ticket.", ephemeral=True
            )
        choice = select.values[0]
        guild = interaction.guild
        staff = discord.utils.get(guild.roles, name=STAFF_ROLE)

        if choice == "Free Account":
            return await request_free_account(interaction)

        text = WATCH_REPLIES.get(choice, "Got it, staff will be with you soon.")
        if choice in PRODUCTS:
            price = PRODUCTS[choice][0]
            text += f"\nPrice: **{price}**"
        ping = staff.mention + " " if staff else ""
        await interaction.response.send_message(
            f"{ping}{interaction.user.mention} picked **{choice}**.\n{text}",
            allowed_mentions=discord.AllowedMentions(roles=True, users=True),
        )


async def guess_opener(channel: discord.TextChannel) -> Optional[int]:
    """Works out who opened a ticket that this bot didn't make."""
    owner = ticket_owner_id(channel)
    if owner:
        return owner
    for target, overwrite in channel.overwrites.items():
        if isinstance(target, discord.Member) and not target.bot and overwrite.view_channel:
            if not is_exempt(target):
                return target.id
    try:
        async for m in channel.history(limit=8, oldest_first=True):
            for u in m.mentions:
                if isinstance(u, discord.Member) and not u.bot and not is_exempt(u):
                    return u.id
            if isinstance(m.author, discord.Member) and not m.author.bot and not is_exempt(m.author):
                return m.author.id
    except discord.HTTPException:
        pass
    return None


async def has_watch_prompt(channel: discord.TextChannel) -> bool:
    """True if I already asked 'what do you need?' in this channel."""
    try:
        async for m in channel.history(limit=30):
            if m.author.id != bot.user.id:
                continue
            for row in m.components:
                for child in getattr(row, "children", []):
                    if getattr(child, "custom_id", None) == "watch_need":
                        return True
    except discord.HTTPException:
        pass
    return False


async def watch_channel(channel: discord.TextChannel) -> bool:
    """Asks what the opener needs. Returns True if a prompt was sent."""
    if channel.id in WATCH_PROMPTED:
        return False
    if await has_watch_prompt(channel):
        WATCH_PROMPTED.add(channel.id)
        save_watch()
        return False
    WATCH_PROMPTED.add(channel.id)  # mark it first so two events can't double-post
    opener_id = await guess_opener(channel)
    user = channel.guild.get_member(opener_id) if opener_id else None
    if opener_id and not (channel.topic or "").startswith("ticket:"):
        WATCH_OPENERS[str(channel.id)] = opener_id
    save_watch()
    try:
        await send_watch_prompt(channel, user, "")
    except discord.HTTPException as e:
        print("Watch prompt failed:", e)
        WATCH_PROMPTED.discard(channel.id)
        WATCH_OPENERS.pop(str(channel.id), None)
        save_watch()
        return False
    return True


async def cancel_requests_for_channel(channel_id: int):
    """If a ticket goes away, any free account request for it is cancelled."""
    changed = False
    for message_id, req in list(FREE_REQUESTS.items()):
        if req["channel_id"] != channel_id or req["status"] not in ("pending", "confirmed"):
            continue
        req["status"] = "closed"
        changed = True
        try:
            owner = bot.get_user(req["owner_id"]) or await bot.fetch_user(req["owner_id"])
            dm = owner.dm_channel or await owner.create_dm()
            msg = await dm.fetch_message(int(message_id))
            await msg.edit(embed=free_request_embed(req, "closed"), view=None)
        except (discord.HTTPException, ValueError):
            pass
    if changed:
        save_free_requests()


def free_request_embed(req: dict, stage: str) -> discord.Embed:
    uid = req["user_id"]
    if stage == "pending":
        color = BRAND
        desc = f"<@{uid}> opened a ticket and says you're giving them a free account.\n\nIs that true?"
    elif stage == "confirmed":
        color = discord.Color.green()
        desc = (
            f"Cool, <@{uid}> is good. Tap the button below and type in the "
            "username and password."
        )
    elif stage == "sent":
        color = discord.Color.green()
        desc = f"Sent to <@{uid}>."
    elif stage == "declined":
        color = discord.Color.red()
        desc = f"Marked as not true. I told <@{uid}> in the ticket."
    elif stage == "closed":
        color = discord.Color.dark_grey()
        desc = f"<@{uid}> closed or lost their ticket, so this request was cancelled. Nothing was sent."
    else:
        color = discord.Color.dark_grey()
        desc = "Cancelled. Nothing was sent."
    embed = styled(f"{et('wocksgem')} Free account request", desc, color=color, banner=False)
    embed.add_field(name="User", value=f"<@{uid}>\n`{req['user_name']}` | `{uid}`", inline=True)
    embed.add_field(name="Account created", value=f"<t:{req['created_ts']}:R>", inline=True)
    embed.add_field(name="Ticket", value=f"<#{req['channel_id']}>", inline=True)
    embed.add_field(name="Server", value=req["guild_name"], inline=True)
    return embed


async def ticket_say(req: dict, text: str):
    guild = bot.get_guild(req["guild_id"])
    channel = guild.get_channel(req["channel_id"]) if guild else None
    if channel is None:
        return
    try:
        await channel.send(text, allowed_mentions=discord.AllowedMentions(users=True))
    except discord.HTTPException:
        pass


async def request_free_account(interaction: discord.Interaction):
    guild = interaction.guild
    user = interaction.user
    channel = interaction.channel

    for r in FREE_REQUESTS.values():
        if r["channel_id"] == channel.id and r["status"] in ("pending", "confirmed"):
            return await interaction.response.send_message(
                "I already asked the owner, just hang tight.", ephemeral=True
            )

    await interaction.response.defer()
    req = {
        "guild_id": guild.id,
        "guild_name": guild.name,
        "channel_id": channel.id,
        "user_id": user.id,
        "user_name": str(user),
        "created_ts": int(user.created_at.timestamp()),
        "owner_id": guild.owner_id,
        "status": "pending",
    }
    staff = discord.utils.get(guild.roles, name=STAFF_ROLE)
    ping = staff.mention + " " if staff else ""
    try:
        owner = guild.owner or await guild.fetch_member(guild.owner_id)
        msg = await owner.send(
            "Heads up, someone is asking for a free account.",
            embed=free_request_embed(req, "pending"),
            view=FreeRequestView(),
        )
    except (discord.Forbidden, discord.HTTPException):
        return await interaction.followup.send(
            f"{ping}{user.mention} asked for a free account but I couldn't DM the owner. "
            "Someone check this one by hand.",
            allowed_mentions=discord.AllowedMentions(roles=True, users=True),
        )

    FREE_REQUESTS[str(msg.id)] = req
    save_free_requests()
    await interaction.followup.send(
        f"{user.mention} I sent your request to the owner. Hang tight, he'll get back to you here."
    )


class FreeRequestView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    def _get(self, interaction: discord.Interaction) -> Optional[dict]:
        req = FREE_REQUESTS.get(str(interaction.message.id))
        if req and interaction.user.id == req["owner_id"]:
            return req
        return None

    @discord.ui.button(label="Yes", emoji="✅", style=discord.ButtonStyle.green, custom_id="free_yes")
    async def yes(self, interaction: discord.Interaction, button: discord.ui.Button):
        req = self._get(interaction)
        if not req or req["status"] != "pending":
            return await interaction.response.send_message(
                "This one was already handled.", ephemeral=True
            )
        req["status"] = "confirmed"
        save_free_requests()
        await interaction.response.edit_message(
            embed=free_request_embed(req, "confirmed"), view=FreeEnterView()
        )

    @discord.ui.button(label="No", emoji="✖️", style=discord.ButtonStyle.red, custom_id="free_no")
    async def no(self, interaction: discord.Interaction, button: discord.ui.Button):
        req = self._get(interaction)
        if not req or req["status"] != "pending":
            return await interaction.response.send_message(
                "This one was already handled.", ephemeral=True
            )
        req["status"] = "declined"
        save_free_requests()
        await interaction.response.edit_message(embed=free_request_embed(req, "declined"), view=None)
        await ticket_say(
            req,
            f"<@{req['user_id']}> the owner says that's not right, so no free account. "
            "If you think that's a mistake, tell staff here.",
        )


class FreeEnterView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Enter account", emoji="🔑", style=discord.ButtonStyle.blurple, custom_id="free_enter"
    )
    async def enter(self, interaction: discord.Interaction, button: discord.ui.Button):
        req = FREE_REQUESTS.get(str(interaction.message.id))
        if not req or interaction.user.id != req["owner_id"] or req["status"] != "confirmed":
            return await interaction.response.send_message(
                "This one was already handled.", ephemeral=True
            )
        await interaction.response.send_modal(AccountModal(str(interaction.message.id)))

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.grey, custom_id="free_cancel")
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        req = FREE_REQUESTS.get(str(interaction.message.id))
        if not req or interaction.user.id != req["owner_id"] or req["status"] != "confirmed":
            return await interaction.response.send_message(
                "This one was already handled.", ephemeral=True
            )
        req["status"] = "cancelled"
        save_free_requests()
        await interaction.response.edit_message(embed=free_request_embed(req, "cancelled"), view=None)
        await ticket_say(req, f"<@{req['user_id']}> the free account request was cancelled.")


class AccountModal(discord.ui.Modal):
    username = discord.ui.TextInput(label="Username", max_length=100)
    password = discord.ui.TextInput(label="Password", max_length=100)

    def __init__(self, request_id: str):
        super().__init__(title="Free account")
        self.request_id = request_id

    async def on_submit(self, interaction: discord.Interaction):
        req = FREE_REQUESTS.get(self.request_id)
        if not req or req["status"] != "confirmed":
            return await interaction.response.send_message(
                "This one was already handled.", ephemeral=True
            )
        await interaction.response.defer()

        guild = bot.get_guild(req["guild_id"])
        member = None
        if guild:
            member = guild.get_member(req["user_id"])
            if member is None:
                try:
                    member = await guild.fetch_member(req["user_id"])
                except discord.HTTPException:
                    member = None
        if member is None:
            return await interaction.followup.send(
                "I can't find that person in the server anymore, so nothing was sent."
            )

        user, pw = self.username.value.strip(), self.password.value.strip()
        try:
            await send_account_dm(member, user, pw, "free account")
        except discord.HTTPException:
            return await interaction.followup.send(
                f"I couldn't DM {member.mention}. Their DMs are closed, so nothing was sent. "
                "Hit Enter account again once they open them."
            )

        req["status"] = "sent"
        save_free_requests()
        entry = record_order(guild, member, "Free account", 1, req["owner_id"], "Free account from a ticket")
        await log_order(guild, entry)
        await interaction.edit_original_response(embed=free_request_embed(req, "sent"), view=None)
        await ticket_say(
            req,
            f"{member.mention} your free account is in your DMs. "
            "Let us know here if anything's off with it.",
        )


async def send_account_dm(member: discord.Member, username: str, password: str, label: str):
    """DMs an account with buttons to copy just the user, just the pass, or both."""
    embed = styled(f"{et('wocksgem')} Your {label}", color=discord.Color.green(), thumb="wocksgem")
    embed.description = (
        "Here you go. Use the buttons if you only want the username, the password, or both "
        "together.\nOn mobile, hold the message that comes up and tap **Copy Text**."
    )
    embed.add_field(name="Username", value=f"```{username}```", inline=False)
    embed.add_field(name="Password", value=f"```{password}```", inline=False)
    msg = await member.send(
        f"Hey {member.display_name}, here's your {label}:",
        **banner_kwargs(embed=embed, view=AccountView()),
    )
    FREE_ACCOUNTS[str(msg.id)] = {"username": username, "password": password}
    save_free_accounts()
    try:
        await member.send(
            "Keep this to yourself and don't share it. "
            "If something doesn't work, message me or open a ticket."
        )
    except discord.HTTPException:
        pass
    return msg


class AccountView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def _send(self, interaction: discord.Interaction, kind: str):
        acct = FREE_ACCOUNTS.get(str(interaction.message.id))
        if not acct:
            return await interaction.response.send_message(
                "I lost track of this one. Message the owner and he'll sort it out.", ephemeral=True
            )
        if kind == "user":
            value = acct["username"]
        elif kind == "pass":
            value = acct["password"]
        else:
            value = f"{acct['username']}:{acct['password']}"
        await interaction.response.send_message(value)

    @discord.ui.button(label="Username", emoji="👤", style=discord.ButtonStyle.blurple, custom_id="acct_user")
    async def user_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._send(interaction, "user")

    @discord.ui.button(label="Password", emoji="🔑", style=discord.ButtonStyle.blurple, custom_id="acct_pass")
    async def pass_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._send(interaction, "pass")

    @discord.ui.button(label="Combo", emoji="📋", style=discord.ButtonStyle.green, custom_id="acct_combo")
    async def combo_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._send(interaction, "combo")


# ---------- Tickets ----------
async def create_ticket(interaction: discord.Interaction, product: str):
    guild = interaction.guild
    user = interaction.user

    if str(user.id) in TICKET_BANS.get(str(guild.id), {}):
        return await interaction.response.send_message(
            "You can't open tickets right now.", ephemeral=True
        )

    for ch in guild.text_channels:
        if ch.topic == f"ticket:{user.id}":
            return await interaction.response.send_message(
                f"You already have a ticket: {ch.mention}", ephemeral=True
            )

    staff = discord.utils.get(guild.roles, name=STAFF_ROLE)
    category = next((c for c in guild.categories if c.name.endswith("TICKETS")), None)

    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        user: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True, attach_files=True
        ),
        guild.me: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, manage_channels=True
        ),
    }
    if staff:
        overwrites[staff] = discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True, attach_files=True
        )

    channel = await guild.create_text_channel(
        f"ticket-{user.name}",
        category=category,
        overwrites=overwrites,
        topic=f"ticket:{user.id}",
    )

    embed = styled(
        f"{et('wocksticket')} New ticket",
        f"Hey {user.mention}, staff will be with you in a bit.\n\n{DIVIDER}",
        thumb="wocksticket",
    )
    embed.add_field(name=f"{et('wocksbag')} Order", value=product, inline=True)
    embed.add_field(name="👤 Customer", value=user.mention, inline=True)
    embed.add_field(
        name=f"{et('wocksinfo')} What to send",
        value="Tell us what you want and how you'd like to pay.",
        inline=False,
    )
    embed.add_field(
        name=f"{et('wocksorb')} Popular Animemon",
        value=showcase_row(),
        inline=False,
    )
    await channel.send(
        **banner_kwargs(
            content=(staff.mention if staff else None), embed=embed, view=CloseView()
        )
    )
    await interaction.response.send_message(f"Ticket created: {channel.mention}", ephemeral=True)

    if guild.id in WATCH_ENABLED:
        WATCH_PROMPTED.add(channel.id)
        save_watch()
        try:
            await send_watch_prompt(channel, user, product)
        except discord.HTTPException as e:
            print("Watch prompt failed:", e)


class TicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Open Ticket", emoji="🎫", style=discord.ButtonStyle.green, custom_id="open_ticket"
    )
    async def open_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        await create_ticket(interaction, "General support")


class CloseView(discord.ui.View):
    def __init__(self, claimed: bool = False):
        super().__init__(timeout=None)
        if claimed:
            self.claim_ticket.disabled = True
            self.claim_ticket.label = "Claimed"

    @discord.ui.button(
        label="Claim", emoji="🙋", style=discord.ButtonStyle.blurple, custom_id="claim_ticket"
    )
    async def claim_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        staff = discord.utils.get(interaction.guild.roles, name=STAFF_ROLE)
        is_staff = staff in interaction.user.roles if staff else False
        if not (is_staff or interaction.user.guild_permissions.administrator):
            return await interaction.response.send_message("Only staff can claim tickets.", ephemeral=True)
        channel = interaction.channel
        current = TICKET_CLAIMS.get(str(channel.id))
        if current and current != interaction.user.id:
            return await interaction.response.send_message(
                f"Already claimed by <@{current}>.", ephemeral=True
            )
        TICKET_CLAIMS[str(channel.id)] = interaction.user.id
        save_json(CLAIM_FILE, TICKET_CLAIMS)
        await interaction.response.edit_message(view=CloseView(claimed=True))
        await channel.send(
            f"🙋 {interaction.user.mention} claimed this ticket.",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @discord.ui.button(
        label="Close Ticket", emoji="🔒", style=discord.ButtonStyle.red, custom_id="close_ticket"
    )
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        staff = discord.utils.get(interaction.guild.roles, name=STAFF_ROLE)
        is_staff = staff in interaction.user.roles if staff else False
        is_owner = interaction.channel.topic == f"ticket:{interaction.user.id}"
        if not (is_staff or is_owner or interaction.user.guild_permissions.administrator):
            return await interaction.response.send_message("You can't close this.", ephemeral=True)
        channel = interaction.channel
        if channel.id in CLOSING:
            return await interaction.response.send_message("Already closing this one.", ephemeral=True)
        CLOSING.add(channel.id)
        await interaction.response.send_message("Saving a copy and closing the ticket...")
        await close_ticket_channel(channel, interaction.user)
        CLOSING.discard(channel.id)


# ---------- Purchase panel ----------
class ProductView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.select(
        custom_id="buy_select",
        placeholder="Pick what you want to buy...",
        options=[
            discord.SelectOption(
                label=name,
                description=f"{price} - {desc}"[:100],
                value=name,
                emoji=PRODUCT_EMOJI.get(name),
            )
            for name, (price, desc) in PRODUCTS.items()
        ],
    )
    async def buy(self, interaction: discord.Interaction, select: discord.ui.Select):
        await create_ticket(interaction, select.values[0])


# ---------- Bot ----------
class Bot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True
        intents.presences = True
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self):
        self.add_view(TicketView())
        self.add_view(CloseView())
        self.add_view(ProductView())
        self.add_view(GiveawayView())
        self.add_view(RevealView())
        self.add_view(WatchView())
        self.add_view(FreeRequestView())
        self.add_view(FreeEnterView())
        self.add_view(AccountView())
        self.add_view(VerifyView())
        if not member_role_loop.is_running():
            member_role_loop.start()
        for loop in (auto_close_loop, vouch_loop, daily_summary_loop, backup_loop):
            if not loop.is_running():
                loop.start()
        try:
            synced = await self.tree.sync()
            print(f"Synced {len(synced)} slash commands")
        except Exception as e:
            print("Slash command sync FAILED:", e)
        resume_giveaways()


bot = Bot()


@bot.event
async def on_ready():
    # find the server emoji that are already installed so embeds can use them
    for guild in bot.guilds:
        for emoji in guild.emojis:
            if emoji.name in FALLBACK:
                EMOJI_TEXT[emoji.name] = str(emoji)
                EMOJI_URLS[emoji.name] = str(emoji.url)
    print(f"Logged in as {bot.user}")
    # create any missing emoji by themselves, no command needed
    if not getattr(bot, "_emoji_started", False):
        bot._emoji_started = True
        for guild in bot.guilds:
            asyncio.create_task(auto_setup_emojis(guild))


@bot.event
async def on_guild_join(guild: discord.Guild):
    asyncio.create_task(auto_setup_emojis(guild))


@bot.event
async def on_guild_channel_create(channel):
    if not isinstance(channel, discord.TextChannel) or channel.guild.id not in WATCH_ENABLED:
        return
    if (channel.topic or "").startswith("ticket:"):
        return  # made by this bot, create_ticket already handles it
    if not looks_like_ticket(channel):
        return
    await asyncio.sleep(4)  # give the other bot time to set the channel up
    channel = channel.guild.get_channel(channel.id)
    if channel is not None:
        await watch_channel(channel)


@bot.event
async def on_guild_channel_delete(channel):
    if not isinstance(channel, discord.TextChannel):
        return
    changed = channel.id in WATCH_PROMPTED or str(channel.id) in WATCH_OPENERS
    WATCH_PROMPTED.discard(channel.id)
    WATCH_OPENERS.pop(str(channel.id), None)
    if changed:
        save_watch()
    if TICKET_CLAIMS.pop(str(channel.id), None) is not None:
        save_json(CLAIM_FILE, TICKET_CLAIMS)
    await cancel_requests_for_channel(channel.id)


# ---------- Server layout ----------
async def ensure_giveaway_channel(guild: discord.Guild) -> discord.TextChannel:
    """Returns the giveaways channel, creating it in the COMMUNITY category if it's missing."""
    channel = find_channel(guild, "giveaways")
    if channel:
        return channel
    staff = discord.utils.get(guild.roles, name=STAFF_ROLE)
    category = next((c for c in guild.categories if c.name.endswith("COMMUNITY")), None)
    if category is None:
        category = await guild.create_category("💬 COMMUNITY")
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(
            view_channel=True, send_messages=False, add_reactions=False, read_message_history=True
        ),
        guild.me: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, embed_links=True, attach_files=True
        ),
    }
    if staff:
        overwrites[staff] = discord.PermissionOverwrite(send_messages=True)
    return await guild.create_text_channel(
        "🎉┃giveaways",
        category=category,
        overwrites=overwrites,
        topic="Free account giveaways. Tap Enter on a giveaway to join.",
    )


async def clear_bot_messages(channel: discord.TextChannel):
    """Deletes the bot's own old messages in a channel (nobody else's)."""
    try:
        await channel.purge(limit=100, check=lambda m: m.author.id == bot.user.id)
    except discord.HTTPException:
        pass


async def post_panels(guild: discord.Guild, emojis: dict):
    def e(name: str) -> str:
        return emoji_text(emojis, name)

    def n(i: int) -> str:
        return e(f"wocks{i}")

    def m(suffix: str) -> str:
        c = find_channel(guild, suffix)
        return c.mention if c else f"#{suffix}"

    def product(name: str) -> str:
        return e(PANEL_PRODUCT_EMOJI.get(name, "wocksorb"))

    # ----- Welcome -----
    welcome = styled(
        f"{e('wocksorb')} Welcome to wocks shop",
        "> Maxed and specific **Animemon** accounts, sent straight to your DMs.\n\n"
        f"{DIVIDER}\n"
        f"**{e('wocksstar')} QUICK START**\n"
        f"{n(1)} Read the rules in {m('rules')}\n"
        f"{n(2)} See what we sell in {m('info')}\n"
        f"{n(3)} Check the prices in {m('pricing')}\n"
        f"{n(4)} Order in {m('purchase')}\n"
        f"{DIVIDER}",
        thumb="wocksorb",
    )
    welcome.add_field(
        name=f"{e('wocksorb')} On most accounts",
        value=showcase_lines(e),
        inline=False,
    )
    welcome.add_field(
        name=f"{e('wocksdm')} Delivery",
        value="Straight to your DMs.\nKeep them open.",
        inline=True,
    )
    welcome.add_field(
        name=f"{e('wocksticket')} Support",
        value=f"Got a question?\nOpen a ticket in {m('create-ticket')}.",
        inline=True,
    )
    welcome.add_field(
        name=f"{e('wocksgiveaway')} Giveaways",
        value=f"Free accounts drop in\n{m('giveaways')}.",
        inline=True,
    )
    welcome.add_field(
        name=f"{e('wocksgem')} Free accounts",
        value=(
            "The owner gives free accounts away himself and runs giveaways. "
            f"Open a ticket in {m('create-ticket')} to see more."
        ),
        inline=False,
    )

    # ----- Rules -----
    rule_list = [
        ("Be respectful", "No harassment, hate or drama."),
        ("No spam or ads", "No invites, links or mass pings."),
        ("Keep it clean", "No inappropriate pictures. At all."),
        ("No scams or chargebacks", "You'll get banned."),
        ("Listen to staff", "What they say goes."),
        ("Keep your DMs open", "That's how your order reaches you."),
        ("All sales are final", "Unless staff says otherwise."),
    ]
    rule_text = "\n\n".join(
        f"{n(i)} **{title}**\n┗ {detail}" for i, (title, detail) in enumerate(rule_list, 1)
    )
    rules = styled(
        f"{e('wocksrules')} Server rules",
        f"> Keep it chill and everyone has a good time.\n\n{DIVIDER}\n{rule_text}\n{DIVIDER}",
        color=discord.Color.red(),
    )
    rules.add_field(
        name=f"{e('wockswarn')} Break them and you can expect",
        value=(
            "• Spam: a timeout, then a kick\n"
            "• Invites, links, scams, bad pictures: an instant kick\n"
            "• Warnings stack up into a timeout or a kick\n"
            "• Staff can ban at any time"
        ),
        inline=False,
    )

    # ----- Info -----
    info = styled(
        f"{e('wocksinfo')} What we sell",
        f"> Animemon accounts, ready to log into.\n\n{DIVIDER}",
        thumb="wocksorb",
    )
    for name, (price, desc) in PRODUCTS.items():
        info.add_field(
            name=f"{product(name)} {name}", value=f"{desc}\n┗ **{price}**", inline=False
        )
    info.add_field(
        name=f"{e('wocksorb')} Most accounts come with",
        value=showcase_lines(e),
        inline=False,
    )
    info.add_field(
        name=f"{e('wocksdm')} How you get it",
        value="Once your payment's confirmed, the account lands in your DMs.",
        inline=False,
    )
    info.add_field(
        name=f"{e('wocksgiveaway')} Free accounts",
        value=(
            "The owner gives free accounts away himself and runs giveaways in "
            f"{m('giveaways')}. Open a ticket in {m('create-ticket')} to see more."
        ),
        inline=False,
    )

    # ----- Instructions -----
    step_list = [
        ("Check the prices", f"Everything's listed in {m('pricing')}."),
        ("Pick what you want", f"Use the menu in {m('purchase')}."),
        ("A private ticket opens", "Only you and staff can see it."),
        ("Pay", "Staff tells you how, right in the ticket."),
        ("Get your account", "It shows up in your DMs."),
    ]
    step_text = "\n\n".join(
        f"{n(i)} **{title}**\n┗ {detail}" for i, (title, detail) in enumerate(step_list, 1)
    )
    instructions = styled(
        f"{e('wocksbag')} How to buy",
        f"> Takes a couple of minutes.\n\n{DIVIDER}\n{step_text}\n{DIVIDER}",
        color=discord.Color.green(),
    )
    instructions.add_field(
        name=f"{e('wockswarn')} Important",
        value="Keep your DMs open, and never share your account details with anyone.",
        inline=False,
    )
    instructions.add_field(
        name=f"{e('wocksquestion')} Need a hand?",
        value=f"Open a ticket in {m('create-ticket')} and staff will help.",
        inline=False,
    )

    # ----- Pricing -----
    pricing = styled(
        f"{e('wockscoin')} Pricing",
        f"> Order in {m('purchase')} whenever you're ready.\n\n{DIVIDER}",
        thumb="wockscoin",
    )
    for name, (price, desc) in PRODUCTS.items():
        pricing.add_field(
            name=f"{product(name)} {name}", value=f"```{price}```{desc}", inline=True
        )
    pricing.add_field(
        name=f"{e('wockscard')} Payment",
        value="Staff goes over the payment options with you in your ticket.",
        inline=False,
    )

    # ----- Purchase -----
    menu = "\n\n".join(
        f"{product(nm)} **{nm}**\n┗ {p} • {d}" for nm, (p, d) in PRODUCTS.items()
    )
    purchase = styled(
        f"{e('wocksbag')} Place an order",
        "> Pick what you want in the menu below and a private ticket opens with staff.\n\n"
        f"{DIVIDER}\n{menu}\n{DIVIDER}",
        thumb="wocksbag",
    )
    purchase.add_field(
        name=f"{e('wocksorb')} Popular Animemon", value=showcase_row(e), inline=False
    )

    # ----- Support -----
    support = styled(
        f"{e('wocksticket')} Need help?",
        "> Tap the button below and a private ticket opens with staff.\n\n"
        f"{DIVIDER}\n"
        f"{e('wocksdm')} A problem with an order\n"
        f"{e('wocksquestion')} A question we haven't answered\n"
        f"{e('wockspalette')} Something custom\n"
        f"{DIVIDER}",
        color=discord.Color.blurple(),
        thumb="wocksticket",
    )
    support.add_field(
        name=f"{e('wocksbag')} Want to buy something?",
        value=f"Use the menu in {m('purchase')} instead.",
        inline=False,
    )

    # ----- FAQ -----
    q = e("wocksquestion")
    faq = styled(f"{q} FAQ", f"> The stuff people ask the most.\n\n{DIVIDER}")
    faq.add_field(
        name=f"{q} How do I buy?",
        value=f"Go to {m('purchase')}, pick what you want and a ticket opens with staff.",
        inline=False,
    )
    faq.add_field(
        name=f"{q} How do I get my account?",
        value="It gets sent to your DMs once payment's confirmed. Keep them open.",
        inline=False,
    )
    faq.add_field(
        name=f"{q} Can I pick the Animemon?",
        value="Yeah, go with **Specific Animemon Account** or **Custom Order**.",
        inline=False,
    )
    faq.add_field(
        name=f"{q} Which Animemon do accounts have?",
        value=showcase_lines(e) + "\nAsk staff if you want the full list.",
        inline=False,
    )
    faq.add_field(
        name=f"{q} What can I pay with?",
        value="Staff goes over the payment options with you in your ticket.",
        inline=False,
    )
    faq.add_field(
        name=f"{q} Something's wrong with my order",
        value=f"Open a ticket in {m('create-ticket')} and we'll fix it.",
        inline=False,
    )
    faq.add_field(
        name=f"{q} Are there free giveaways?",
        value=(
            f"Yep! The owner gives free accounts away himself and runs giveaways in {m('giveaways')}. "
            f"Open a ticket in {m('create-ticket')} to see more."
        ),
        inline=False,
    )

    # ----- Vouches -----
    vouches = styled(
        f"{e('wocksstar')} Vouches",
        "> Bought something? Tell people how it went.\n\n"
        f"{DIVIDER}\n"
        f"{n(1)} **What you bought**\n"
        f"{n(2)} **How it went**\n"
        f"{n(3)} **How many stars** {e('wocksstar')}\n"
        f"{DIVIDER}",
        color=discord.Color.gold(),
    )

    panels = [
        ("welcome", welcome, None),
        ("rules", rules, None),
        ("info", info, None),
        ("instructions", instructions, None),
        ("pricing", pricing, None),
        ("purchase", purchase, ProductView()),
        ("create-ticket", support, TicketView()),
        ("faq", faq, None),
        ("vouches", vouches, None),
    ]
    if guild.id in VERIFICATION:
        panels.append(("verify", verify_embed(), VerifyView()))
    for suffix, embed, view in panels:
        channel = find_channel(guild, suffix)
        if channel is None:
            continue
        await clear_bot_messages(channel)
        kw = {"embed": embed}
        if view is not None:
            kw["view"] = view
        await channel.send(**banner_kwargs(**kw))


async def build_server(guild: discord.Guild, emojis: dict) -> list:
    """Creates anything that's missing (roles, categories, channels) and refreshes every panel."""
    # Roles
    staff = discord.utils.get(guild.roles, name=STAFF_ROLE) or await guild.create_role(
        name=STAFF_ROLE, color=discord.Color.red(), hoist=True, mentionable=True
    )
    fixed = []
    customer = discord.utils.get(guild.roles, name=CUSTOMER_ROLE)
    if customer is None:
        customer = await guild.create_role(
            name=CUSTOMER_ROLE, color=discord.Color.green(), permissions=discord.Permissions.none()
        )
    elif customer.permissions.value != 0:
        try:
            customer = await customer.edit(
                permissions=discord.Permissions.none(), reason="Customer role has no permissions"
            )
            fixed.append(CUSTOMER_ROLE)
        except discord.HTTPException:
            pass

    # Permission presets
    read_only = {
        guild.default_role: discord.PermissionOverwrite(
            view_channel=True, send_messages=False, add_reactions=False, read_message_history=True
        ),
        staff: discord.PermissionOverwrite(send_messages=True),
    }
    chat = {
        guild.default_role: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True
        ),
    }
    staff_only = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        staff: discord.PermissionOverwrite(view_channel=True, send_messages=True),
        guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True),
    }
    customers_only = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        customer: discord.PermissionOverwrite(view_channel=True, send_messages=True),
        staff: discord.PermissionOverwrite(view_channel=True, send_messages=True),
    }
    hidden_category = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        staff: discord.PermissionOverwrite(view_channel=True),
    }

    async def category(name, overwrites=None):
        key = name.split(" ", 1)[-1]
        existing = next((c for c in guild.categories if c.name == name or c.name.endswith(key)), None)
        return existing or await guild.create_category(name, overwrites=overwrites or {})

    async def text(name, cat, overwrites):
        existing = find_channel(guild, name.split("┃")[-1])
        return existing or await guild.create_text_channel(name, category=cat, overwrites=overwrites)

    # INFO
    info_cat = await category("📢 INFORMATION")
    await text("👋┃welcome", info_cat, read_only)
    await text("📜┃rules", info_cat, read_only)
    await text("ℹ️┃info", info_cat, read_only)
    await text("📖┃instructions", info_cat, read_only)
    await text("📣┃announcements", info_cat, read_only)

    # STORE
    store_cat = await category("🛒 STORE")
    await text("💰┃pricing", store_cat, read_only)
    await text("🛍️┃purchase", store_cat, read_only)
    await text("⭐┃vouches", store_cat, chat)
    await text("📦┃restocks", store_cat, read_only)

    # SUPPORT
    support_cat = await category("🎧 SUPPORT")
    await text("🎫┃create-ticket", support_cat, read_only)
    await text("❓┃faq", support_cat, read_only)

    # Ticket category (hidden, tickets go here)
    await category(TICKET_CATEGORY, hidden_category)

    # COMMUNITY
    comm_cat = await category("💬 COMMUNITY")
    await text("💬┃general", comm_cat, chat)
    await text("🎮┃animemon-talk", comm_cat, chat)
    await ensure_giveaway_channel(guild)

    # CUSTOMERS
    cust_cat = await category("✅ CUSTOMERS ONLY", customers_only)
    await text("🔒┃customer-chat", cust_cat, customers_only)

    # STAFF
    staff_cat = await category("🛡️ STAFF", staff_only)
    await text("🛡️┃staff-chat", staff_cat, staff_only)
    await text("📋┃orders-log", staff_cat, staff_only)
    await ensure_ticket_log_channel(guild)

    await post_panels(guild, emojis)
    return fixed


BANNER_WARNING = (
    "\n⚠️ I couldn't find `banner.gif`, so there's no animated banner. "
    "Upload it to your GitHub repo next to `bot.py`, restart, then run /update."
)


@bot.tree.command(name="setup-server", description="Set up the whole Animemon store server")
@app_commands.checks.has_permissions(administrator=True)
async def setup_server(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    emojis = await install_emojis(interaction.guild)
    await build_server(interaction.guild, emojis)
    msg = "✅ Server is set up."
    if not banner_exists():
        msg += BANNER_WARNING
    await interaction.followup.send(msg, ephemeral=True)


@bot.tree.command(name="update", description="Refresh every panel, emoji and role with the newest version")
@app_commands.checks.has_permissions(administrator=True)
async def update(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    before = {e.id for e in guild.emojis}
    emojis = await install_emojis(guild)
    renewed = [n for n, em in emojis.items() if em is not None and em.id not in before]
    fixed = await build_server(guild, emojis)
    channel, role_fixed, warnings = await build_roles(guild, emojis)
    fixed += role_fixed

    embed = discord.Embed(
        title="✅ Server updated",
        description="Everything was reposted with the newest layout.",
        color=discord.Color.green(),
    )
    embed.add_field(
        name="🖼️ Panels",
        value="Welcome, rules, info, how to buy, pricing, purchase, tickets, FAQ and vouches.",
        inline=False,
    )
    spinning = [str(emojis[n]) for n in sorted(ANIMATED_EMOJI) if emojis.get(n) and emojis[n].animated]
    if renewed:
        value = f"Installed or refreshed **{len(renewed)}** emoji."
    else:
        value = "Already up to date."
    if spinning:
        value += "\nSpinning now: " + " ".join(spinning)
    elif any(emojis.get(n) is None for n in ANIMATED_EMOJI):
        value += "\n⚠️ Couldn't add the animated ones. The server may be out of animated emoji slots."
    unavailable = [n for n in FALLBACK if emojis.get(n) is None]
    if unavailable:
        value += (
            f"\n⚠️ **{len(unavailable)}** emoji couldn't be added (probably no free emoji slots), "
            "so normal emoji are used for those."
        )
    embed.add_field(name="✨ Emoji", value=value, inline=False)
    if channel:
        embed.add_field(name="🎭 Ping roles", value=f"Refreshed in {channel.mention}.", inline=True)
    if guild.id in VERIFICATION:
        verify = find_channel(guild, "verify")
        embed.add_field(
            name="✅ Verification",
            value=f"Panel reposted in {verify.mention}." if verify else "On, but the verify channel is missing.",
            inline=True,
        )
    if fixed:
        embed.add_field(
            name="🔧 Permissions fixed",
            value=", ".join(fixed) + " (they have none now).",
            inline=False,
        )
    else:
        embed.add_field(
            name="🔒 Permissions", value="The ping roles and Customer role were already right.", inline=False
        )
    if warnings:
        embed.add_field(name="⚠️ Heads up", value="\n".join(warnings)[:1000], inline=False)
    if not banner_exists():
        embed.add_field(name="🎞️ Banner", value=BANNER_WARNING.strip().lstrip("⚠️ "), inline=False)
    await interaction.followup.send(embed=embed, ephemeral=True)


@setup_server.error
async def setup_error(interaction: discord.Interaction, error):
    msg = "You need Administrator to use this."
    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)


# ---------- Helpers ----------
RESTOCK_CHANNEL = "📦┃restocks"
ANNOUNCE_CHANNEL = "📣┃announcements"


def staff_only():
    async def predicate(interaction: discord.Interaction) -> bool:
        staff = discord.utils.get(interaction.guild.roles, name=STAFF_ROLE)
        return interaction.user.guild_permissions.administrator or (
            staff is not None and staff in interaction.user.roles
        )

    return app_commands.check(predicate)


def can_act_on(interaction: discord.Interaction, member: discord.Member) -> Optional[str]:
    """Returns an error message if the action isn't allowed, else None."""
    if member == interaction.user:
        return "You can't do that to yourself."
    if member == interaction.guild.owner:
        return "You can't do that to the server owner."
    if (
        interaction.user != interaction.guild.owner
        and member.top_role >= interaction.user.top_role
    ):
        return "That member's role is the same as or higher than yours."
    if member.top_role >= interaction.guild.me.top_role:
        return "That member's role is higher than the bot's. Move the bot's role up."
    return None


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error):
    if isinstance(error, (app_commands.CheckFailure, app_commands.MissingPermissions)):
        msg = "You don't have permission to use this."
    else:
        msg = f"Something went wrong: {error}"
        print(error)
    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)


# ---------- Watch command ----------
@bot.tree.command(name="watch", description="Turn ticket watching on or off")
@app_commands.describe(
    enabled="True to turn it on, false to turn it off",
    ask_open_tickets="Also ask in tickets that are already open",
)
@staff_only()
async def watch(interaction: discord.Interaction, enabled: bool = True, ask_open_tickets: bool = True):
    guild = interaction.guild
    if not enabled:
        WATCH_ENABLED.discard(guild.id)
        save_watch()
        return await interaction.response.send_message("Stopped watching tickets.", ephemeral=True)

    await interaction.response.defer(ephemeral=True)
    WATCH_ENABLED.add(guild.id)
    save_watch()
    asked = 0
    if ask_open_tickets:
        for ch in guild.text_channels:
            if asked >= 25:
                break
            if looks_like_ticket(ch) and ch.id not in WATCH_PROMPTED and await watch_channel(ch):
                asked += 1
    msg = (
        "👀 Watching tickets now. When someone opens one, from my button or another ticket bot, "
        "I'll ask what they need and give them the options, including Giveaway and Free Account."
    )
    if ask_open_tickets:
        msg += f"\nAsked in **{asked}** tickets that were already open."
    await interaction.followup.send(msg, ephemeral=True)


# ---------- Ticket blacklist ----------
@bot.tree.command(name="ticketban", description="Stop someone from opening tickets (they stay in the server)")
@app_commands.describe(member="Who to block", reason="Why")
@staff_only()
async def ticketban(interaction: discord.Interaction, member: discord.Member, reason: str = "No reason given"):
    if is_exempt(member):
        return await interaction.response.send_message("You can't blacklist staff or bots.", ephemeral=True)
    TICKET_BANS.setdefault(str(interaction.guild.id), {})[str(member.id)] = reason[:200]
    save_json(BLACKLIST_FILE, TICKET_BANS)
    await interaction.response.send_message(
        f"🚫 {member.mention} can't open tickets anymore. | {reason}", ephemeral=True
    )
    await mod_log(interaction.guild, "🚫 Ticket blacklist", member, reason, by=interaction.user)


@bot.tree.command(name="ticketunban", description="Let someone open tickets again")
@app_commands.describe(user="Who to unblock")
@staff_only()
async def ticketunban(interaction: discord.Interaction, user: discord.User):
    bans = TICKET_BANS.get(str(interaction.guild.id), {})
    if bans.pop(str(user.id), None) is None:
        return await interaction.response.send_message("They aren't blacklisted.", ephemeral=True)
    save_json(BLACKLIST_FILE, TICKET_BANS)
    await interaction.response.send_message(f"✅ {user} can open tickets again.", ephemeral=True)
    await mod_log(interaction.guild, "Ticket blacklist removed", user, "Removed.", by=interaction.user)


# ---------- Store commands ----------
@bot.tree.command(name="restock", description="Post a restock notification")
@app_commands.describe(
    product="Product type",
    amount="How many are in stock",
    animemon="Specific Animemon (optional)",
    note="Extra note (optional)",
    ping_everyone="Ping @everyone",
)
@app_commands.choices(product=[app_commands.Choice(name=n, value=n) for n in PRODUCTS])
@staff_only()
async def restock(
    interaction: discord.Interaction,
    product: app_commands.Choice[str],
    amount: app_commands.Range[int, 1, 10000],
    animemon: Optional[str] = None,
    note: Optional[str] = None,
    ping_everyone: bool = False,
):
    channel = find_channel(interaction.guild, "restocks")
    if not channel:
        return await interaction.response.send_message(
            "I can't find the restock channel. Run /setup-server first.", ephemeral=True
        )
    price = PRODUCTS[product.value][0]
    purchase = find_channel(interaction.guild, "purchase")
    where = purchase.mention if purchase else "the purchase channel"
    embed = styled(
        f"{et('wocksrestock')} Restock",
        f"**New stock just dropped.** Open an order in {where} to grab one.\n\n{DIVIDER}",
        color=discord.Color.green(),
        thumb="wocksrestock",
    )
    prod_emoji = et(PANEL_PRODUCT_EMOJI.get(product.value, "wocksorb"))
    embed.add_field(name=f"{prod_emoji} Product", value=product.value, inline=True)
    embed.add_field(name=f"{et('wockscoin')} Price", value=price, inline=True)
    embed.add_field(name=f"{et('wocksbag')} Amount", value=str(amount), inline=True)
    if animemon:
        embed.add_field(name=f"{et('wockstarget')} Animemon", value=animemon, inline=False)
    if note:
        embed.add_field(name=f"{et('wocksinfo')} Note", value=note, inline=False)
    await channel.send(
        **banner_kwargs(
            content="@everyone" if ping_everyone else None,
            embed=embed,
            allowed_mentions=discord.AllowedMentions(everyone=ping_everyone),
        )
    )
    await interaction.response.send_message(f"Restock posted in {channel.mention}", ephemeral=True)


@bot.tree.command(name="announce", description="Post an announcement")
@app_commands.describe(
    title="Announcement title",
    message="Message (use \\n for a new line)",
    ping_everyone="Ping @everyone",
)
@staff_only()
async def announce(
    interaction: discord.Interaction,
    title: str,
    message: str,
    ping_everyone: bool = False,
):
    channel = find_channel(interaction.guild, "announcements")
    if not channel:
        return await interaction.response.send_message(
            "I can't find the announcements channel. Run /setup-server first.", ephemeral=True
        )
    embed = styled(
        f"{et('wocksannounce')} {title}",
        message.replace("\\n", "\n"),
        thumb="wocksannounce",
    )
    await channel.send(
        **banner_kwargs(
            content="@everyone" if ping_everyone else None,
            embed=embed,
            allowed_mentions=discord.AllowedMentions(everyone=ping_everyone),
        )
    )
    await interaction.response.send_message(
        f"Announcement posted in {channel.mention}", ephemeral=True
    )


@bot.tree.command(name="give-customer", description="Give a member the Customer role")
@staff_only()
async def give_customer(interaction: discord.Interaction, member: discord.Member):
    role = discord.utils.get(interaction.guild.roles, name=CUSTOMER_ROLE)
    if not role:
        return await interaction.response.send_message("There's no Customer role.", ephemeral=True)
    await member.add_roles(role)
    await interaction.response.send_message(
        f"✅ {member.mention} is a {CUSTOMER_ROLE} now.", ephemeral=True
    )


@bot.tree.command(name="remove-customer", description="Remove the Customer role from a member")
@staff_only()
async def remove_customer(interaction: discord.Interaction, member: discord.Member):
    role = discord.utils.get(interaction.guild.roles, name=CUSTOMER_ROLE)
    if not role:
        return await interaction.response.send_message("There's no Customer role.", ephemeral=True)
    await member.remove_roles(role)
    await interaction.response.send_message(
        f"✅ Took {CUSTOMER_ROLE} off {member.mention}.", ephemeral=True
    )


# ---------- Moderation commands ----------
@bot.tree.command(name="ban", description="Ban a member")
@app_commands.describe(member="Member to ban", reason="Reason")
@staff_only()
async def ban(interaction: discord.Interaction, member: discord.Member, reason: str = "No reason given"):
    error = can_act_on(interaction, member)
    if error:
        return await interaction.response.send_message(error, ephemeral=True)
    await member.ban(reason=f"{interaction.user}: {reason}")
    await interaction.response.send_message(f"🔨 Banned {member} | {reason}")


@bot.tree.command(name="unban", description="Unban a user by ID")
@app_commands.describe(user_id="The user's ID", reason="Reason")
@staff_only()
async def unban(interaction: discord.Interaction, user_id: str, reason: str = "No reason given"):
    try:
        user = await bot.fetch_user(int(user_id))
        await interaction.guild.unban(user, reason=f"{interaction.user}: {reason}")
    except (ValueError, discord.NotFound):
        return await interaction.response.send_message("Couldn't find that user, or they aren't banned.", ephemeral=True)
    await interaction.response.send_message(f"✅ Unbanned {user} | {reason}")


@bot.tree.command(name="kick", description="Kick a member")
@app_commands.describe(member="Member to kick", reason="Reason")
@staff_only()
async def kick(interaction: discord.Interaction, member: discord.Member, reason: str = "No reason given"):
    error = can_act_on(interaction, member)
    if error:
        return await interaction.response.send_message(error, ephemeral=True)
    await member.kick(reason=f"{interaction.user}: {reason}")
    await interaction.response.send_message(f"👢 Kicked {member} | {reason}")


@bot.tree.command(name="timeout", description="Timeout (mute) a member")
@app_commands.describe(member="Member to timeout", minutes="Length in minutes", reason="Reason")
@staff_only()
async def timeout(
    interaction: discord.Interaction,
    member: discord.Member,
    minutes: app_commands.Range[int, 1, 40320],
    reason: str = "No reason given",
):
    error = can_act_on(interaction, member)
    if error:
        return await interaction.response.send_message(error, ephemeral=True)
    await member.timeout(timedelta(minutes=minutes), reason=f"{interaction.user}: {reason}")
    await interaction.response.send_message(
        f"🔇 Timed out {member} for {minutes} min | {reason}"
    )


@bot.tree.command(name="untimeout", description="Remove a timeout")
@staff_only()
async def untimeout(interaction: discord.Interaction, member: discord.Member):
    await member.timeout(None)
    await interaction.response.send_message(f"🔊 Removed the timeout from {member}")


@bot.tree.command(name="purge", description="Delete recent messages in this channel")
@app_commands.describe(amount="Number of messages (1-100)")
@staff_only()
async def purge(interaction: discord.Interaction, amount: app_commands.Range[int, 1, 100]):
    await interaction.response.defer(ephemeral=True)
    deleted = await interaction.channel.purge(limit=amount)
    await interaction.followup.send(f"🧹 Deleted {len(deleted)} messages.", ephemeral=True)


@bot.tree.command(name="lock", description="Lock this channel")
@staff_only()
async def lock(interaction: discord.Interaction):
    overwrite = interaction.channel.overwrites_for(interaction.guild.default_role)
    overwrite.send_messages = False
    await interaction.channel.set_permissions(interaction.guild.default_role, overwrite=overwrite)
    await interaction.response.send_message("🔒 Channel locked.")


@bot.tree.command(name="unlock", description="Unlock this channel")
@staff_only()
async def unlock(interaction: discord.Interaction):
    overwrite = interaction.channel.overwrites_for(interaction.guild.default_role)
    overwrite.send_messages = None
    await interaction.channel.set_permissions(interaction.guild.default_role, overwrite=overwrite)
    await interaction.response.send_message("🔓 Channel unlocked.")


@bot.tree.command(name="slowmode", description="Set slowmode for this channel")
@app_commands.describe(seconds="Seconds between messages (0 to turn off)")
@staff_only()
async def slowmode(interaction: discord.Interaction, seconds: app_commands.Range[int, 0, 21600]):
    await interaction.channel.edit(slowmode_delay=seconds)
    await interaction.response.send_message(f"🐢 Slowmode is {seconds}s now.")


# ---------- Send orders (owner only) ----------
# Maxed accounts have "MaxedOutAccount" in the password, Specific ones have "PayToWinAccount".
STOCK_FILES = {
    "Maxed": "stock/maxed.txt",
    "Specific": "stock/paytowin.txt",
}
PASSWORD_KEYWORDS = {
    "Maxed": "maxedoutaccount",
    "Specific": "paytowinaccount",
}
STOCK_LOCK = asyncio.Lock()


def owner_only():
    async def predicate(interaction: discord.Interaction) -> bool:
        return interaction.user.id == interaction.guild.owner_id

    return app_commands.check(predicate)


def read_stock(path: str) -> list:
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        return [line.strip() for line in f if ":" in line]


def write_stock(path: str, lines: list):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + ("\n" if lines else ""))


def stock_type(line: str) -> Optional[str]:
    """Which category an account line belongs to, going by its password."""
    password = line.split(":", 1)[1].lower()
    for name, keyword in PASSWORD_KEYWORDS.items():
        if keyword in password:
            return name
    return None


def stock_counts() -> dict:
    """How many accounts are left of each type."""
    counts = {}
    for name, rel in STOCK_FILES.items():
        lines = read_stock(os.path.join(BASE_DIR, rel))
        counts[name] = len([l for l in lines if stock_type(l) == name])
    return counts


async def check_low_stock(guild: discord.Guild, kind: Optional[str] = None):
    """Tells staff in staff-chat when a stock type is running low."""
    counts = stock_counts()
    low = [
        f"**{name}**: {n} left"
        for name, n in counts.items()
        if n <= LOW_STOCK and (kind is None or name == kind)
    ]
    if not low:
        return
    ch = find_channel(guild, "staff-chat")
    if ch is None:
        return
    try:
        await ch.send("⚠️ Low stock!\n" + "\n".join(low))
    except discord.HTTPException:
        pass


def schedule_vouch(guild_id: int, user_id: int):
    VOUCH_PENDING.append({"guild_id": guild_id, "user_id": user_id, "due": int(time.time()) + VOUCH_DELAY})
    save_json(VOUCH_FILE, VOUCH_PENDING)


@bot.tree.command(name="stock", description="See how many accounts are left in stock")
@staff_only()
async def stock_cmd(interaction: discord.Interaction):
    counts = stock_counts()
    embed = discord.Embed(title="📦 Stock", color=BRAND)
    for name, n in counts.items():
        flag = "  ⚠️ low" if n <= LOW_STOCK else ""
        embed.add_field(name=name, value=f"**{n}**{flag}", inline=True)
    embed.set_footer(text=f"Staff gets a warning at {LOW_STOCK} or fewer.")
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="addstock", description="Add accounts from a .txt file (owner only)")
@app_commands.describe(file="A .txt file with one username:password per line")
@owner_only()
async def addstock(interaction: discord.Interaction, file: discord.Attachment):
    await interaction.response.defer(ephemeral=True)
    if file.size > 1_000_000:
        return await interaction.followup.send("That file's too big (1 MB max).", ephemeral=True)
    try:
        text = (await file.read()).decode("utf-8-sig", errors="replace")
    except discord.HTTPException:
        return await interaction.followup.send("I couldn't read that file.", ephemeral=True)

    new = {name: [] for name in STOCK_FILES}
    skipped = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        kind = stock_type(line) if ":" in line else None
        if kind is None:
            skipped += 1
            continue
        new[kind].append(line)

    added, totals, dupes = {}, {}, 0
    async with STOCK_LOCK:
        for name, lines in new.items():
            path = os.path.join(BASE_DIR, STOCK_FILES[name])
            existing = read_stock(path)
            have = {l.split(":", 1)[0].lower() for l in existing}
            fresh = []
            for l in lines:
                username = l.split(":", 1)[0].lower()
                if username in have:
                    dupes += 1
                    continue
                have.add(username)
                fresh.append(l)
            if fresh:
                write_stock(path, existing + fresh)
            added[name] = len(fresh)
            totals[name] = len(existing) + len(fresh)

    msg = (
        f"✅ Added **{added['Maxed']}** Maxed and **{added['Specific']}** Specific.\n"
        f"In stock now: **{totals['Maxed']}** Maxed, **{totals['Specific']}** Specific."
    )
    if dupes:
        msg += f"\nSkipped {dupes} duplicate username(s)."
    if skipped:
        msg += (
            f"\nSkipped {skipped} line(s) I couldn't sort. Each line needs to look like "
            "`username:password` with MaxedOutAccount or PayToWinAccount in the password."
        )
    await interaction.followup.send(msg, ephemeral=True)


@bot.tree.command(name="send", description="Send an order to a buyer's DMs (owner only)")
@app_commands.describe(
    member="Who bought it",
    category="What they bought",
    amount="How many accounts (Maxed or Specific)",
    username="Custom only: the account's username",
    password="Custom only: the account's password",
)
@app_commands.choices(
    category=[app_commands.Choice(name=n, value=n) for n in ["Maxed", "Specific", "Custom"]]
)
@owner_only()
async def send(
    interaction: discord.Interaction,
    member: discord.Member,
    category: app_commands.Choice[str],
    amount: app_commands.Range[int, 1, 50] = 1,
    username: Optional[str] = None,
    password: Optional[str] = None,
):
    await interaction.response.defer(ephemeral=True)
    kind = category.value

    async with STOCK_LOCK:
        path = remaining = None
        if kind == "Custom":
            if not username or not password:
                return await interaction.followup.send(
                    "For Custom you need to fill in both the username and the password.", ephemeral=True
                )
            picked = [(username.strip(), password.strip())]
        else:
            path = os.path.join(BASE_DIR, STOCK_FILES[kind])
            stock = read_stock(path)
            eligible = [l for l in stock if stock_type(l) == kind]
            if len(eligible) < amount:
                return await interaction.followup.send(
                    f"Not enough stock. Only {len(eligible)} {kind} left.", ephemeral=True
                )
            chosen = eligible[:amount]
            remaining = list(stock)
            for l in chosen:
                remaining.remove(l)
            picked = [tuple(l.split(":", 1)) for l in chosen]

        blocks = []
        for i, (user, pw) in enumerate(picked, 1):
            blocks.append(
                f"{et('wocksorb')} **Account {i}**\nUsername: `{user}`\nPassword: `{pw}`"
            )
        embed = styled(
            f"{et('wocksbag')} Your order: {len(picked)}x {kind}",
            "\n\n".join(blocks) + f"\n\n{DIVIDER}\n{showcase_row()}",
            color=discord.Color.green(),
            thumb="wocksbag",
        )

        try:
            await member.send(
                f"Hey {member.display_name}, thanks for buying from "
                f"{interaction.guild.name}. Here's your order:",
                **banner_kwargs(embed=embed),
            )
            await member.send(
                "Don't share these with anyone. "
                "If something doesn't work or you have a question, message me or open "
                "a ticket in the server and I'll help. Enjoy."
            )
        except discord.Forbidden:
            return await interaction.followup.send(
                f"I couldn't DM {member.mention}. Their DMs are closed, so nothing was sent "
                "and your stock wasn't touched.",
                ephemeral=True,
            )

        if path:
            write_stock(path, remaining)

    entry = record_order(interaction.guild, member, kind, len(picked), interaction.user.id)
    await log_order(interaction.guild, entry)

    # paid order: give the Customer role and queue the vouch reminder
    customer_role = discord.utils.get(interaction.guild.roles, name=CUSTOMER_ROLE)
    if customer_role and customer_role not in member.roles:
        try:
            await member.add_roles(customer_role, reason="Paid order")
        except discord.HTTPException:
            pass
    schedule_vouch(interaction.guild.id, member.id)
    if path:
        await check_low_stock(interaction.guild, kind)

    if kind == "Custom":
        done = f"✅ Sent the custom account to {member.mention}."
    else:
        done = (
            f"✅ Sent {len(picked)}x {kind} to {member.mention}. "
            f"{len([l for l in remaining if stock_type(l) == kind])} {kind} left in stock."
        )
    await interaction.followup.send(done, ephemeral=True)


# ---------- Giveaways (owner only) ----------
GIVEAWAY_FILE = os.path.join(BASE_DIR, "giveaways.json")
GIVEAWAY_TASKS = set()


def load_giveaways() -> dict:
    try:
        with open(GIVEAWAY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


GIVEAWAYS = load_giveaways()


def save_giveaways():
    with open(GIVEAWAY_FILE, "w", encoding="utf-8") as f:
        json.dump(GIVEAWAYS, f)


def parse_duration(text: str) -> Optional[int]:
    """'30m', '2h', '1d', '1d12h' -> seconds. Returns None if it can't be read."""
    t = text.lower().strip()
    parts = re.findall(r"(\d+)\s*([smhdw])", t)
    if not parts or re.sub(r"(\d+)\s*([smhdw])", "", t).strip():
        return None
    mult = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
    return sum(int(n) * mult[u] for n, u in parts)


def giveaway_embed(g: dict) -> discord.Embed:
    entries = len(g["entrants"])
    if g.get("ended"):
        embed = styled(
            f"{et('wocksgiveaway')} GIVEAWAY ENDED",
            f"**{g['prize']}**\n\n{DIVIDER}",
            color=discord.Color.dark_grey(),
        )
        winner = f"<@{g['winner_id']}>" if g.get("winner_id") else "Nobody this time"
        embed.add_field(name=f"{et('wocksstar')} Winner", value=winner, inline=True)
        embed.add_field(name=f"{et('wocksticket')} Entries", value=str(entries), inline=True)
        embed.add_field(name="👤 Host", value=f"<@{g['host_id']}>", inline=True)
    else:
        end = int(g["end_ts"])
        embed = styled(
            f"{et('wocksgiveaway')} GIVEAWAY",
            f"**{g['prize']}**\n\nTap **🎉 Enter** below for a shot at winning.\n\n{DIVIDER}",
            thumb="wocksgiveaway",
        )
        embed.add_field(name="⏰ Ends", value=f"<t:{end}:R>\n<t:{end}:f>", inline=True)
        embed.add_field(name=f"{et('wocksticket')} Entries", value=str(entries), inline=True)
        embed.add_field(name="👤 Host", value=f"<@{g['host_id']}>", inline=True)
        embed.add_field(
            name=f"{et('wocksorb')} Could include",
            value=showcase_row(),
            inline=False,
        )
    return embed


class GiveawayView(discord.ui.View):
    def __init__(self, disabled: bool = False):
        super().__init__(timeout=None)
        self.enter.disabled = disabled

    @discord.ui.button(
        label="Enter", emoji="🎉", style=discord.ButtonStyle.green, custom_id="giveaway_enter"
    )
    async def enter(self, interaction: discord.Interaction, button: discord.ui.Button):
        g = GIVEAWAYS.get(str(interaction.message.id))
        if not g or g.get("ended"):
            return await interaction.response.send_message("This giveaway is over.", ephemeral=True)
        if interaction.user.id in g["entrants"]:
            return await interaction.response.send_message("You're already in 🍀", ephemeral=True)
        g["entrants"].append(interaction.user.id)
        save_giveaways()
        await interaction.response.edit_message(embed=giveaway_embed(g))
        await interaction.followup.send("🎉 You're in. Good luck.", ephemeral=True)


class RevealView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Show my account", emoji="🔑", style=discord.ButtonStyle.blurple,
        custom_id="giveaway_reveal",
    )
    async def reveal(self, interaction: discord.Interaction, button: discord.ui.Button):
        g = next(
            (
                x for x in GIVEAWAYS.values()
                if x.get("dm_message_id") == interaction.message.id
                and x.get("winner_id") == interaction.user.id
            ),
            None,
        )
        if not g:
            return await interaction.response.send_message(
                "I couldn't find this reward. Message the owner and he'll help.", ephemeral=True
            )
        await interaction.response.send_message(
            "Here you go. The first message is your **username** and the second is your "
            "**password**. Hold a message and tap **Copy Text** to copy it 📋"
        )
        await interaction.followup.send(g["username"])
        await interaction.followup.send(g["password"])


def platform_of(member: discord.Member) -> str:
    mobile = member.mobile_status != discord.Status.offline
    pc = (
        member.desktop_status != discord.Status.offline
        or member.web_status != discord.Status.offline
    )
    if mobile and not pc:
        return "mobile"
    if pc and not mobile:
        return "pc"
    return "unknown"


async def send_reward_dm(member: discord.Member, g: dict) -> discord.Message:
    """DMs the winner their account. Raises discord.Forbidden if their DMs are closed."""
    platform = platform_of(member)
    embed = styled(f"{et('wocksgem')} Your account", color=discord.Color.green(), thumb="wocksgem")
    kwargs = {}
    if platform in ("pc", "unknown"):
        embed.add_field(name="Username", value=f"```{g['username']}```", inline=False)
        embed.add_field(name="Password", value=f"```{g['password']}```", inline=False)
    if platform == "mobile":
        embed.description = (
            "Tap **Show my account** below, then hold a message and tap **Copy Text**."
        )
    if platform in ("mobile", "unknown"):
        kwargs["view"] = RevealView()
        if platform == "unknown":
            embed.set_footer(text="On mobile? Tap the button to copy each one easily.")
    msg = await member.send(
        f"🎉 Congrats {member.display_name}, you won **{g['prize']}**! "
        "Here are your account details:",
        **banner_kwargs(embed=embed, **kwargs),
    )
    try:
        await member.send(
            "Keep this to yourself and don't share it. "
            "If something's off, just message me. Enjoy 🙌"
        )
    except discord.HTTPException:
        pass
    return msg


async def return_to_stock(g: dict):
    """Puts an unused Maxed account back into stock."""
    if g.get("kind") != "Maxed" or not g.get("username"):
        return
    path = os.path.join(BASE_DIR, STOCK_FILES["Maxed"])
    async with STOCK_LOCK:
        write_stock(path, read_stock(path) + [f"{g['username']}:{g['password']}"])
    g["username"] = g["password"] = ""


async def finish_giveaway(message_id: str):
    g = GIVEAWAYS.get(message_id)
    if not g or g.get("ended"):
        return
    g["ended"] = True
    save_giveaways()

    guild = bot.get_guild(g["guild_id"])
    channel = guild.get_channel(g["channel_id"]) if guild else None

    winner, dm_msg = None, None
    entrants = list(g["entrants"])
    random.shuffle(entrants)
    for uid in entrants:
        if not guild:
            break
        member = guild.get_member(uid)
        if member is None:
            try:
                member = await guild.fetch_member(uid)
            except discord.HTTPException:
                continue
        if member.bot:
            continue
        try:
            dm_msg = await send_reward_dm(member, g)
            winner = member
            break
        except discord.HTTPException:
            continue  # DMs closed, try the next person

    g["winner_id"] = winner.id if winner else None
    g["dm_message_id"] = dm_msg.id if dm_msg else None
    if not winner:
        await return_to_stock(g)
    save_giveaways()

    if channel is None:
        return
    try:
        message = await channel.fetch_message(int(message_id))
        await message.edit(embed=giveaway_embed(g), view=GiveawayView(disabled=True))
    except discord.HTTPException:
        pass
    try:
        if winner:
            await channel.send(
                f"🎉 Congrats {winner.mention}, you won the **{g['prize']}**! "
                "Check your DMs for the prize.",
                allowed_mentions=discord.AllowedMentions(users=True),
            )
        elif entrants:
            await channel.send(
                f"The **{g['prize']}** giveaway ended but I couldn't send the prize to anyone "
                "(their DMs are closed). Staff will sort it out."
            )
        else:
            await channel.send(f"The **{g['prize']}** giveaway ended and nobody entered 😢")
    except discord.HTTPException:
        pass


async def run_giveaway(message_id: str):
    try:
        await bot.wait_until_ready()
        g = GIVEAWAYS.get(message_id)
        if not g:
            return
        delay = g["end_ts"] - time.time()
        if delay > 0:
            await asyncio.sleep(delay)
        await finish_giveaway(message_id)
    except Exception as e:
        print("Giveaway error:", e)


def schedule_giveaway(message_id: str):
    task = asyncio.create_task(run_giveaway(message_id))
    GIVEAWAY_TASKS.add(task)
    task.add_done_callback(GIVEAWAY_TASKS.discard)


def resume_giveaways():
    """Called on startup so running giveaways survive a restart."""
    for message_id, g in GIVEAWAYS.items():
        if not g.get("ended"):
            schedule_giveaway(message_id)


@bot.tree.command(name="giveaway", description="Start an account giveaway (owner only)")
@app_commands.describe(
    prize="What it's for (everyone sees this)",
    duration="How long it runs, like 30m, 2h, 1d or 1d12h",
    reward="Where the account comes from",
    username="Custom only: the account's username",
    password="Custom only: the account's password",
)
@app_commands.choices(
    reward=[
        app_commands.Choice(name="Maxed account (from stock)", value="Maxed"),
        app_commands.Choice(name="Custom account (I'll type it)", value="Custom"),
    ]
)
@owner_only()
async def giveaway(
    interaction: discord.Interaction,
    prize: app_commands.Range[str, 1, 100],
    duration: str,
    reward: app_commands.Choice[str],
    username: Optional[str] = None,
    password: Optional[str] = None,
):
    await interaction.response.defer(ephemeral=True)
    seconds = parse_duration(duration)
    if seconds is None or seconds < 10 or seconds > 30 * 86400:
        return await interaction.followup.send(
            "Use a time like `30m`, `2h`, `1d` or `1d12h` (10 seconds to 30 days).",
            ephemeral=True,
        )
    kind = reward.value

    try:
        channel = await ensure_giveaway_channel(interaction.guild)
    except discord.HTTPException:
        return await interaction.followup.send(
            "I couldn't find or make a giveaways channel. Make sure I can manage channels.",
            ephemeral=True,
        )

    if kind == "Custom":
        if not username or not password:
            return await interaction.followup.send(
                "For Custom you need to fill in both the username and the password.", ephemeral=True
            )
        username, password = username.strip(), password.strip()
    else:
        # reserve one Maxed account now so it can't be sold before the giveaway ends
        path = os.path.join(BASE_DIR, STOCK_FILES["Maxed"])
        async with STOCK_LOCK:
            stock = read_stock(path)
            eligible = [l for l in stock if stock_type(l) == "Maxed"]
            if not eligible:
                return await interaction.followup.send("No Maxed accounts left in stock.", ephemeral=True)
            line = eligible[0]
            stock.remove(line)
            write_stock(path, stock)
        username, password = line.split(":", 1)
        await check_low_stock(interaction.guild, "Maxed")

    g = {
        "guild_id": interaction.guild.id,
        "channel_id": channel.id,
        "host_id": interaction.user.id,
        "prize": prize,
        "kind": kind,
        "username": username,
        "password": password,
        "end_ts": int(time.time()) + seconds,
        "entrants": [],
        "ended": False,
    }
    try:
        message = await channel.send(**banner_kwargs(embed=giveaway_embed(g), view=GiveawayView()))
    except discord.HTTPException:
        await return_to_stock(g)
        return await interaction.followup.send(
            "I couldn't post in the giveaways channel. Check my permissions there.",
            ephemeral=True,
        )

    GIVEAWAYS[str(message.id)] = g
    save_giveaways()
    schedule_giveaway(str(message.id))
    await interaction.followup.send(f"✅ Giveaway started in {channel.mention}.", ephemeral=True)


# ---------- Restock info ----------
def find_channel(guild: discord.Guild, suffix: str) -> Optional[discord.TextChannel]:
    """Finds a channel by the part after the ┃ (e.g. 'purchase')."""
    for ch in guild.text_channels:
        if ch.name.split("┃")[-1] == suffix:
            return ch
    return None


@bot.tree.command(name="restock-info", description="Post the restock message with what's in stock")
@app_commands.describe(
    maxed="How many Maxed accounts",
    custom="How many Custom accounts",
    specific="How many Specific Animemon accounts",
    pay_to_win="How many Pay To Win accounts",
    ping_everyone="Ping @everyone",
)
@staff_only()
async def restock_info(
    interaction: discord.Interaction,
    maxed: app_commands.Range[int, 0, 10000] = 0,
    custom: app_commands.Range[int, 0, 10000] = 0,
    specific: app_commands.Range[int, 0, 10000] = 0,
    pay_to_win: app_commands.Range[int, 0, 10000] = 0,
    ping_everyone: bool = False,
):
    channel = find_channel(interaction.guild, "restocks")
    if not channel:
        return await interaction.response.send_message(
            "I can't find the restock channel. Run /setup-server first.", ephemeral=True
        )
    lines = []
    if maxed:
        lines.append(f"{et('wocksgem')} **Maxed Accounts:** {maxed}")
    if custom:
        lines.append(f"{et('wockspalette')} **Custom Accounts:** {custom}")
    if specific:
        lines.append(f"{et('wockstarget')} **Specific Animemon Accounts:** {specific}")
    if pay_to_win:
        lines.append(f"{et('wockscoin')} **Pay To Win Accounts:** {pay_to_win}")
    if not lines:
        return await interaction.response.send_message(
            "Put at least one amount above 0.", ephemeral=True
        )
    purchase = find_channel(interaction.guild, "purchase")
    where = purchase.mention if purchase else "the purchase channel"
    embed = styled(
        f"{et('wocksrestock')} Restock",
        "**We just restocked. Here's what we've got:**\n\n"
        f"{DIVIDER}\n" + "\n".join(lines) + f"\n{DIVIDER}\n\n"
        f"{showcase_row()}\n\nWant one? Open a ticket in {where}.",
        color=discord.Color.green(),
        thumb="wocksrestock",
    )
    await channel.send(
        **banner_kwargs(
            content="@everyone" if ping_everyone else None,
            embed=embed,
            allowed_mentions=discord.AllowedMentions(everyone=ping_everyone),
        )
    )
    await interaction.response.send_message(f"Restock posted in {channel.mention}", ephemeral=True)


# ---------- Security ----------
SECURITY_CHANNEL = "🔐┃security"
MIN_ACCOUNT_AGE_DAYS = 7
SECURITY_FILE = os.path.join(BASE_DIR, "security.json")

ZERO_WIDTH = re.compile("[\u200b\u200c\u200d\u2060\ufeff]")
INVITE_RE = re.compile(
    r"(?:discord\s*\.\s*gg|discord(?:app)?\s*\.\s*com\s*/\s*invite|discord\s*\.\s*me"
    r"|dsc\s*\.\s*gg|invite\s*\.\s*gg)\s*/\s*[\w-]+",
    re.I,
)
URL_RE = re.compile(
    r"(?:https?://|www\.)\S+"
    r"|\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|net|org|gg|io|xyz|ly|tv|app|link|ru|info|shop"
    r"|store|site|online|dev|club|live|top)\b(?:/\S*)?",
    re.I,
)
SCAM_RE = re.compile(
    r"free\s*nitro|nitro\s*(gift|giveaway)|steam\s*gift|gift\s*card\s*giveaway"
    r"|claim\s+your\s+(gift|reward|prize|nitro)|nft\s*airdrop|crypto\s*(giveaway|airdrop)"
    r"|you\s*(have\s*)?been\s*selected|verify\s*your\s*account\s*(here|now|at)"
    r"|your\s*account\s*(has\s*been|will\s*be)\s*(suspended|banned|disabled)"
    r"|dm\s*me\s*for\s*(free|cheap|robux|nitro)|free\s*robux",
    re.I,
)
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp")
IMAGE_HOSTS = (
    "cdn.discordapp.com", "media.discordapp.net", "tenor.com", "media.tenor.com",
    "giphy.com", "media.giphy.com", "i.imgur.com",
)
BAD_FILE_EXT = (
    ".exe", ".scr", ".bat", ".cmd", ".com", ".msi", ".js", ".jar", ".vbs", ".ps1", ".apk",
    ".lnk", ".dll", ".iso", ".hta", ".reg", ".pif", ".cpl", ".wsf", ".sh",
)

# Spam limits
FLOOD_COUNT, FLOOD_SECONDS = 6, 6       # 6 messages in 6 seconds
DUPE_COUNT, DUPE_SECONDS = 3, 30        # same message 3 times in 30 seconds
MENTION_LIMIT = 5                       # 5 or more mentions in one message
NEWLINE_LIMIT = 15
STRIKE_WINDOW = 3600                    # strikes count for an hour
# Raid mode: this many joins inside the window turns lockdown on
RAID_JOINS, RAID_WINDOW, RAID_LOCK = 6, 10, 600
# Nuke protection: this many destructive actions by one person inside the window
NUKE_LIMIT, NUKE_WINDOW = 3, 30

SPAM_TRACK = {}
STRIKES = {}
JOIN_TRACK = {}
RAID_UNTIL = {}
NUKE_TRACK = {}

# Permissions only the owner and the Staff role should ever hold
DANGEROUS_PERMS = [
    p for p in (
        "administrator", "manage_guild", "manage_roles", "manage_channels", "manage_webhooks",
        "ban_members", "kick_members", "moderate_members", "mention_everyone", "manage_messages",
        "view_audit_log", "manage_expressions", "manage_nicknames",
    )
    if hasattr(discord.Permissions, p)
]


def load_security() -> set:
    try:
        with open(SECURITY_FILE, "r", encoding="utf-8") as f:
            return set(json.load(f).get("enabled", []))
    except (FileNotFoundError, ValueError):
        return set()


SECURITY_ENABLED = load_security()


def save_security():
    with open(SECURITY_FILE, "w", encoding="utf-8") as f:
        json.dump({"enabled": list(SECURITY_ENABLED)}, f)


def normalize(text: str) -> str:
    """Cleans up tricks people use to sneak links past filters (fancy letters, [.] and so on)."""
    text = ZERO_WIDTH.sub("", text or "")
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"\s*[\[\(\{]\s*\.\s*[\]\)\}]\s*", ".", text)
    text = re.sub(r"\s*[\[\(\{]\s*dot\s*[\]\)\}]\s*", ".", text, flags=re.I)
    return text


def is_image_url(url: str) -> bool:
    url = url.rstrip(").,!?>]").lower()
    parsed = urlparse(url if "://" in url else "http://" + url)
    host = parsed.hostname or ""
    if parsed.path.endswith(IMAGE_EXT):
        return True
    return any(host == h or host.endswith("." + h) for h in IMAGE_HOSTS)


def is_exempt(member: discord.Member) -> bool:
    if member.bot or member.id == member.guild.owner_id:
        return True
    if member.guild_permissions.administrator:
        return True
    staff = discord.utils.get(member.guild.roles, name=STAFF_ROLE)
    return staff is not None and staff in member.roles


def image_urls(message: discord.Message, content: str) -> list:
    urls = []
    for a in message.attachments:
        if (a.content_type or "").startswith("image/") or a.filename.lower().endswith(IMAGE_EXT):
            urls.append(a.url)
    for m in URL_RE.finditer(content):
        u = m.group(0).rstrip(").,!?>]")
        if u.lower().startswith("http") and urlparse(u).path.lower().endswith(IMAGE_EXT):
            urls.append(u)
    return urls[:4]


async def image_flag(url: str) -> Optional[str]:
    """Checks an image with OpenAI's free moderation endpoint. Returns a label if it's not ok."""
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        return None
    body = {
        "model": "omni-moderation-latest",
        "input": [{"type": "image_url", "image_url": {"url": url}}],
    }
    try:
        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                "https://api.openai.com/v1/moderations",
                headers={"Authorization": f"Bearer {key}"},
                json=body,
            ) as resp:
                if resp.status != 200:
                    print("Image scan failed:", resp.status)
                    return None
                data = await resp.json()
    except Exception as e:
        print("Image scan error:", type(e).__name__)
        return None
    cats = data["results"][0]["categories"]
    if cats.get("sexual"):
        return "sexual / nude content"
    if cats.get("violence/graphic"):
        return "graphic violence"
    return None


async def security_log(guild, action, member, reason, channel=None, detail=None):
    ch = find_channel(guild, "security")
    if not ch:
        print("Security log:", action, member, reason)
        return
    embed = discord.Embed(
        title="🔐 Security", color=discord.Color.red(), timestamp=discord.utils.utcnow()
    )
    embed.add_field(name="Action", value=action, inline=False)
    embed.add_field(name="User", value=f"{member.mention} (`{member}` | `{member.id}`)", inline=False)
    embed.add_field(name="Reason", value=reason, inline=False)
    if channel:
        embed.add_field(name="Channel", value=channel.mention, inline=False)
    if detail:
        embed.add_field(name="Details", value=detail.replace("`", "'")[:900], inline=False)
    await ch.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())


async def security_alert(guild, title: str, text: str):
    """A louder alert for raids and nuke attempts. Goes to the security log and staff chat."""
    embed = discord.Embed(
        title=f"🚨 {title}", description=text[:1800], color=discord.Color.dark_red(),
        timestamp=discord.utils.utcnow(),
    )
    sent = False
    for suffix in ("security", "staff-chat"):
        ch = find_channel(guild, suffix)
        if ch:
            try:
                await ch.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                sent = True
            except discord.HTTPException:
                pass
    if not sent:
        print("Security alert:", title, text)


async def alert_owner(guild, text: str):
    try:
        owner = guild.owner or await guild.fetch_member(guild.owner_id)
        await owner.send(f"🚨 {text}")
    except (discord.HTTPException, AttributeError):
        pass


async def kick_member(member: discord.Member, reason: str) -> str:
    """Kicks a member and returns what happened, for the log."""
    guild = member.guild
    if not guild.me.guild_permissions.kick_members or member.top_role >= guild.me.top_role:
        return "FAILED to kick (move the bot's role above theirs and give it Kick Members)"
    try:
        await member.send(f"You were kicked from **{guild.name}**.\nReason: {reason}")
    except (discord.Forbidden, discord.HTTPException):
        pass
    try:
        await member.kick(reason=f"Security: {reason}")
        return "Kicked"
    except discord.HTTPException as e:
        return f"FAILED to kick ({e})"


async def timeout_member(member: discord.Member, minutes: int, reason: str) -> str:
    guild = member.guild
    if not guild.me.guild_permissions.moderate_members or member.top_role >= guild.me.top_role:
        return "FAILED to time out (give the bot Timeout Members and move its role up)"
    try:
        await member.timeout(timedelta(minutes=minutes), reason=f"Security: {reason}")
    except discord.HTTPException as e:
        return f"FAILED to time out ({e})"
    try:
        await member.send(
            f"You were timed out in **{guild.name}** for {minutes} minutes.\nReason: {reason}"
        )
    except (discord.Forbidden, discord.HTTPException):
        pass
    return f"Timed out for {minutes} min"


async def enforce(message: discord.Message, reason: str, detail: str):
    parts = []
    try:
        await message.delete()
        parts.append("Deleted message")
    except discord.HTTPException:
        pass
    parts.append(await kick_member(message.author, reason))
    await security_log(
        message.guild, " + ".join(parts), message.author, reason, message.channel, detail
    )


async def strike(message: discord.Message, reason: str, detail: str):
    """Spam gets three chances: 5 minute timeout, then 1 hour, then a kick."""
    member = message.author
    now = time.time()
    hist = STRIKES.setdefault((message.guild.id, member.id), deque())
    while hist and now - hist[0] > STRIKE_WINDOW:
        hist.popleft()
    hist.append(now)
    level = len(hist)
    add_warning(message.guild.id, member.id, f"[Auto] {reason}", bot.user.id)

    parts = []

    def recent(m):
        return m.author.id == member.id and (discord.utils.utcnow() - m.created_at).total_seconds() < 60

    try:
        await message.channel.purge(limit=30, check=recent)
        parts.append("Deleted their recent messages")
    except discord.HTTPException:
        try:
            await message.delete()
            parts.append("Deleted message")
        except discord.HTTPException:
            pass

    if level >= 3:
        parts.append(await kick_member(member, f"{reason} (3 strikes)"))
    else:
        parts.append(await timeout_member(member, 5 if level == 1 else 60, reason))
    await security_log(
        message.guild, " + ".join(parts), member, f"{reason} (strike {level}/3)",
        message.channel, detail,
    )


def spam_reason(message: discord.Message, content: str) -> Optional[str]:
    now = time.monotonic()
    key_user = (message.guild.id, message.author.id)
    if len(SPAM_TRACK) > 5000:
        SPAM_TRACK.clear()
    hist = SPAM_TRACK.setdefault(key_user, deque(maxlen=20))
    key = re.sub(r"\s+", " ", content.lower()).strip()
    hist.append((now, key))

    if message.mention_everyone or "@everyone" in content or "@here" in content:
        return "Tried to ping everyone"
    if len(message.mentions) + len(message.role_mentions) >= MENTION_LIMIT:
        return "Mass mentions"
    if content.count("\n") >= NEWLINE_LIMIT:
        return "Newline spam"
    if sum(1 for t, _ in hist if now - t <= FLOOD_SECONDS) >= FLOOD_COUNT:
        return "Flooding the chat"
    if len(key) > 3 and sum(1 for t, k in hist if k == key and now - t <= DUPE_SECONDS) >= DUPE_COUNT:
        return "Repeating the same message"
    return None


async def security_check(message: discord.Message, edited: bool = False) -> bool:
    """Returns True if the message broke a rule and was handled."""
    if message.guild is None or message.guild.id not in SECURITY_ENABLED:
        return False
    member = message.author
    if not isinstance(member, discord.Member) or is_exempt(member):
        return False

    content = normalize(message.content)
    in_ticket = looks_like_ticket(message.channel)

    if INVITE_RE.search(content):
        await enforce(message, "Sent a Discord invite", content)
        return True

    for a in message.attachments:
        if a.filename.lower().endswith(BAD_FILE_EXT):
            await enforce(message, "Sent a dangerous file", a.filename)
            return True

    if SCAM_RE.search(content):
        await enforce(message, "Sent a scam message", content)
        return True

    if not edited:
        reason = spam_reason(message, content)
        if reason:
            await strike(message, reason, content)
            return True

    for url in image_urls(message, content):
        flag = await image_flag(url)
        if flag:
            await enforce(message, f"Sent an inappropriate image ({flag})", "Image removed")
            return True

    if not in_ticket:
        for m in URL_RE.finditer(content):
            if not is_image_url(m.group(0)):
                await enforce(message, "Sent a link", content)
                return True
    return False


async def check_bot_add(member: discord.Member):
    """Only the owner is allowed to add bots. Anyone else's bot gets kicked."""
    guild = member.guild
    if member.id == bot.user.id:
        return
    adder = None
    try:
        async for entry in guild.audit_logs(limit=10, action=discord.AuditLogAction.bot_add):
            if entry.target and entry.target.id == member.id:
                adder = entry.user
                break
    except discord.HTTPException:
        await security_alert(
            guild, "A bot was added",
            f"{member.mention} joined as a bot and I can't read the audit log to see who added it. "
            "Give me View Audit Log so I can check these.",
        )
        return
    if adder is None or adder.id == guild.owner_id:
        return
    result = await kick_member(member, "Bots can only be added by the server owner")
    await security_log(
        guild, result, member, f"Bot added by {adder} (`{adder.id}`). Only the owner can add bots."
    )


async def security_join_checks(member: discord.Member) -> bool:
    """Raid and account-age checks. Returns True if the member was kicked."""
    guild = member.guild
    now = time.time()
    joins = JOIN_TRACK.setdefault(guild.id, deque())
    joins.append((now, member))
    while joins and now - joins[0][0] > RAID_WINDOW:
        joins.popleft()

    if now >= RAID_UNTIL.get(guild.id, 0) and len(joins) >= RAID_JOINS:
        RAID_UNTIL[guild.id] = now + RAID_LOCK
        swept = 0
        for _, m in list(joins):
            if m.id != member.id and (discord.utils.utcnow() - m.created_at) < timedelta(days=30):
                await kick_member(m, "The server is on lockdown right now. Try again in a few minutes.")
                swept += 1
        await security_alert(
            guild, "Raid mode ON",
            f"{len(joins)} people joined in {RAID_WINDOW} seconds. Every new join gets kicked for "
            f"the next {RAID_LOCK // 60} minutes. I also kicked {swept} of the new accounts that "
            "were part of the wave.",
        )
        await alert_owner(guild, f"Possible raid on {guild.name}. Raid mode is on for {RAID_LOCK // 60} min.")

    if now < RAID_UNTIL.get(guild.id, 0):
        result = await kick_member(member, "The server is on lockdown right now. Try again in a few minutes.")
        await security_log(guild, result, member, "Joined during raid mode")
        return True

    age = discord.utils.utcnow() - member.created_at
    if age < timedelta(days=MIN_ACCOUNT_AGE_DAYS):
        days = age.total_seconds() / 86400
        reason = f"Your account has to be at least {MIN_ACCOUNT_AGE_DAYS} days old to join. Come back when it is."
        result = await kick_member(member, reason)
        await security_log(
            guild, result, member,
            f"Account too new (minimum is {MIN_ACCOUNT_AGE_DAYS} days)",
            detail=f"Account age: {days:.1f} days",
        )
        return True
    return False


@bot.event
async def on_member_join(member: discord.Member):
    guild = member.guild
    if member.bot:
        if guild.id in SECURITY_ENABLED:
            await check_bot_add(member)
        return
    lock = LOCKDOWNS.get(guild.id)
    if lock and lock.get("block_joins"):
        result = await kick_member(member, "The server is locked down right now. Try again later.")
        await security_log(guild, result, member, "Joined during lockdown")
        return
    if guild.id in SECURITY_ENABLED and await security_join_checks(member):
        return
    await give_member_role(member)


@bot.event
async def on_message_edit(before: discord.Message, after: discord.Message):
    if before.content != after.content:
        await security_check(after, edited=True)


# ----- Nuke protection (watches the audit log) -----
def _actions(*names):
    return {getattr(discord.AuditLogAction, n) for n in names if hasattr(discord.AuditLogAction, n)}


NUKE_ACTIONS = _actions("channel_delete", "role_delete", "ban", "kick", "member_prune")
ROLE_EDIT_ACTIONS = _actions("role_update", "role_create")


async def stop_nuker(guild: discord.Guild, actor, why: str):
    member = guild.get_member(actor.id)
    if member is None:
        try:
            member = await guild.fetch_member(actor.id)
        except discord.HTTPException:
            member = None
    steps = []
    if member is None:
        steps.append("Couldn't find them in the server")
    elif member.bot:
        steps.append(await kick_member(member, "Mass destructive actions"))
    else:
        risky = [
            r for r in member.roles
            if r != guild.default_role and not r.managed and r < guild.me.top_role
            and any(getattr(r.permissions, p) for p in DANGEROUS_PERMS)
        ]
        if risky:
            try:
                await member.remove_roles(*risky, reason="Security: mass destructive actions")
                steps.append("Removed roles: " + ", ".join(r.name for r in risky))
            except discord.HTTPException:
                steps.append("FAILED to remove their roles")
        steps.append(await timeout_member(member, 1440, "Mass destructive actions"))
    text = f"{actor.mention} (`{actor}` | `{actor.id}`) did this: **{why}**\n" + "\n".join(steps)
    await security_alert(guild, "Nuke attempt stopped", text)
    await alert_owner(guild, f"Nuke attempt in {guild.name} by {actor}: {why}. " + "; ".join(steps))


async def revert_role_perms(guild: discord.Guild, entry: discord.AuditLogEntry):
    """If someone gives a normal role powerful permissions, take them back off."""
    role = guild.get_role(getattr(entry.target, "id", 0))
    if role is None or role.name == STAFF_ROLE or role.managed or role in guild.me.roles:
        return
    if role >= guild.me.top_role:
        return
    bad = [p for p in DANGEROUS_PERMS if getattr(role.permissions, p)]
    if not bad:
        return
    perms = discord.Permissions(role.permissions.value)
    for p in bad:
        setattr(perms, p, False)
    try:
        await role.edit(permissions=perms, reason="Security: dangerous permissions blocked")
        result = "Took them back off"
    except discord.HTTPException:
        result = "FAILED to take them off (move my role higher)"
    await security_alert(
        guild, "Dangerous permissions blocked",
        f"{entry.user.mention} gave **{role.name}** these permissions: {', '.join(bad)}.\n{result}.\n"
        "Only the owner and the Staff role are allowed to hold these. "
        "Turn security off with /security if you really need to change this.",
    )


@bot.event
async def on_audit_log_entry_create(entry: discord.AuditLogEntry):
    guild = entry.guild
    if guild is None or guild.id not in SECURITY_ENABLED:
        return
    actor = entry.user
    if actor is None or actor.id in (guild.owner_id, bot.user.id):
        return
    try:
        if entry.action in NUKE_ACTIONS:
            now = time.time()
            hist = NUKE_TRACK.setdefault((guild.id, actor.id), deque())
            while hist and now - hist[0] > NUKE_WINDOW:
                hist.popleft()
            hist.append(now)
            if len(hist) >= NUKE_LIMIT:
                hist.clear()
                await stop_nuker(guild, actor, f"{entry.action.name} {NUKE_LIMIT}+ times in {NUKE_WINDOW}s")
        elif entry.action in ROLE_EDIT_ACTIONS:
            await revert_role_perms(guild, entry)
    except Exception as e:
        print("Audit log handler error:", e)


@bot.tree.command(name="security", description="Turn server security on or off")
@app_commands.describe(enabled="True to turn security on, false to turn it off")
@app_commands.checks.has_permissions(administrator=True)
async def security(interaction: discord.Interaction, enabled: bool = True):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    if not enabled:
        SECURITY_ENABLED.discard(guild.id)
        save_security()
        RAID_UNTIL.pop(guild.id, None)
        ch = find_channel(guild, "security")
        if ch:
            await ch.send(f"🔓 Security turned **off** by {interaction.user.mention}.",
                          allowed_mentions=discord.AllowedMentions.none())
        return await interaction.followup.send("🔓 Security is off.", ephemeral=True)

    channel = find_channel(guild, "security")
    if not channel:
        staff = discord.utils.get(guild.roles, name=STAFF_ROLE)
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, embed_links=True
            ),
        }
        if staff:
            overwrites[staff] = discord.PermissionOverwrite(
                view_channel=True, send_messages=False, read_message_history=True
            )
        category = next((c for c in guild.categories if c.name.endswith("STAFF")), None)
        channel = await guild.create_text_channel(
            SECURITY_CHANNEL, category=category, overwrites=overwrites, topic="Security logs"
        )

    SECURITY_ENABLED.add(guild.id)
    save_security()
    await channel.send(
        embed=discord.Embed(
            title="🔐 Security is on",
            description=(
                f"Turned on by {interaction.user.mention}.\n\n"
                "**Messages**\n"
                "• Links (except images and GIFs), including sneaky ones like `site[.]com` = kick\n"
                "• Discord invites = kick\n"
                "• Scam messages (fake Nitro, gift and verify scams) = kick\n"
                "• Dangerous files (.exe, .bat, .scr, .js and so on) = kick\n"
                "• Inappropriate images = kick\n"
                "• Spam, mass mentions and @everyone tries = 3 strikes: 5 min timeout, "
                "1 hour timeout, then kick\n\n"
                "**Joins**\n"
                f"• Accounts under {MIN_ACCOUNT_AGE_DAYS} days old = kick on join\n"
                f"• {RAID_JOINS}+ joins in {RAID_WINDOW}s = raid mode, every join gets kicked "
                f"for {RAID_LOCK // 60} min\n"
                "• Bots added by anyone but the owner = kicked\n\n"
                "**Server protection**\n"
                f"• {NUKE_LIMIT}+ deletes, bans or kicks in {NUKE_WINDOW}s by one person = "
                "their powerful roles get stripped and they get timed out\n"
                "• Normal roles can't be given admin or other powerful permissions\n\n"
                "Staff and admins are exempt from message rules. Everything gets logged here."
            ),
            color=discord.Color.green(),
        ),
        allowed_mentions=discord.AllowedMentions.none(),
    )
    msg = f"✅ Security is on. Logs go to {channel.mention}."
    if not os.getenv("OPENAI_API_KEY"):
        msg += "\n⚠️ Image scanning stays off until you add the OPENAI_API_KEY variable on your host."
    me = guild.me.guild_permissions
    missing = [
        label for label, ok in (
            ("Kick Members", me.kick_members),
            ("Timeout Members", me.moderate_members),
            ("Manage Messages", me.manage_messages),
            ("Manage Roles", me.manage_roles),
            ("View Audit Log", me.view_audit_log),
        ) if not ok
    ]
    if missing:
        msg += "\n⚠️ I'm missing these permissions, so some protection won't work: " + ", ".join(missing)
    await interaction.followup.send(msg, ephemeral=True)


# ---------- Settings that survive restarts ----------
SETTINGS_FILE = os.path.join(BASE_DIR, "settings.json")
_settings = load_json(SETTINGS_FILE, {})
VERIFICATION = set(int(x) for x in _settings.get("verification", []))
TALK_ENABLED = set(int(x) for x in _settings.get("talk", []))
TALK_TEST = set(int(x) for x in _settings.get("talk_test", []))
LOCKDOWNS = {int(k): v for k, v in _settings.get("lockdowns", {}).items()}


def save_settings():
    save_json(
        SETTINGS_FILE,
        {
            "verification": list(VERIFICATION),
            "talk": list(TALK_ENABLED),
            "talk_test": list(TALK_TEST),
            "lockdowns": {str(k): v for k, v in LOCKDOWNS.items()},
        },
    )


# ---------- Member role + verification ----------
MEMBER_ROLE = "Member"
# @everyone only gets to look. The Member role is what lets someone actually talk.
EVERYONE_PERMS = dict(view_channel=True, read_message_history=True)
MEMBER_PERMS = dict(
    view_channel=True, send_messages=True, read_message_history=True, add_reactions=True,
    use_external_emojis=True, attach_files=True, use_application_commands=True,
    change_nickname=True,
)


def find_member_role(guild: discord.Guild) -> Optional[discord.Role]:
    for role in guild.roles:
        if role != guild.default_role and not role.managed and role.name.lower() in ("member", "members"):
            return role
    return None


def can_manage_role(guild: discord.Guild, role: discord.Role) -> bool:
    return guild.me.guild_permissions.manage_roles and role < guild.me.top_role


async def ensure_member_role(guild: discord.Guild):
    """Returns (role, was_created, error). Makes the Member role if the server doesn't have one."""
    role = find_member_role(guild)
    if role is not None:
        return role, False, None
    try:
        role = await guild.create_role(
            name=MEMBER_ROLE,
            permissions=discord.Permissions(**MEMBER_PERMS),
            color=discord.Color.from_rgb(150, 150, 165),
            reason="Member role (made by /updateroles)",
        )
    except discord.HTTPException as e:
        return None, False, str(e)
    return role, True, None


async def give_member_role(member: discord.Member):
    guild = member.guild
    if member.bot or guild.id in VERIFICATION:
        return
    role = find_member_role(guild)
    if role is None or role in member.roles or not can_manage_role(guild, role):
        return
    try:
        await member.add_roles(role, reason="Joined the server")
    except discord.HTTPException as e:
        print("Couldn't give the Member role:", e)


async def sync_member_roles(guild: discord.Guild, role: Optional[discord.Role] = None):
    """Gives the Member role to everyone who's missing it. Returns (given, failed)."""
    role = role or find_member_role(guild)
    if role is None or not can_manage_role(guild, role):
        return 0, 0
    given = failed = 0
    for member in list(guild.members):
        if member.bot or role in member.roles:
            continue
        try:
            await member.add_roles(role, reason="Member role sync")
            given += 1
        except discord.HTTPException:
            failed += 1
        await asyncio.sleep(0.3)
    return given, failed


def members_missing_role(guild: discord.Guild, role: Optional[discord.Role]) -> int:
    return sum(1 for m in guild.members if not m.bot and (role is None or role not in m.roles))


@tasks.loop(minutes=10)
async def member_role_loop():
    """Every 10 minutes, hands the Member role to anyone who somehow doesn't have it."""
    for guild in bot.guilds:
        if guild.id in VERIFICATION or find_member_role(guild) is None:
            continue
        try:
            given, failed = await sync_member_roles(guild)
            if given or failed:
                print(f"Member role sync in {guild.name}: gave {given}, failed {failed}")
        except Exception as e:
            print("Member role sync error:", e)


@member_role_loop.before_loop
async def before_member_role_loop():
    await bot.wait_until_ready()


VERIFY_CHANNEL = "✅┃verify"
VERIFY_FAILS = {}  # (guild id, user id) -> (wrong answers, time of the last one)


class VerifyModal(discord.ui.Modal):
    def __init__(self, a: int, b: int):
        super().__init__(title="Quick check")
        self.total = a + b
        self.answer = discord.ui.TextInput(
            label=f"What is {a} + {b}?", placeholder="Type the number", min_length=1, max_length=3
        )
        self.add_item(self.answer)

    async def on_submit(self, interaction: discord.Interaction):
        guild, member = interaction.guild, interaction.user
        role = find_member_role(guild)
        if role is None:
            return await interaction.response.send_message(
                "There's no Member role right now. Tell staff.", ephemeral=True
            )
        key = (guild.id, member.id)
        if self.answer.value.strip() != str(self.total):
            count, _ = VERIFY_FAILS.get(key, (0, 0))
            VERIFY_FAILS[key] = (count + 1, time.time())
            return await interaction.response.send_message(
                "That's not it. Tap Verify and try again.", ephemeral=True
            )
        VERIFY_FAILS.pop(key, None)
        try:
            await member.add_roles(role, reason="Passed verification")
        except discord.HTTPException:
            return await interaction.response.send_message(
                "I couldn't give you the role. Tell staff and they'll sort it.", ephemeral=True
            )
        await interaction.response.send_message(
            "You're in. Welcome to the server 🎉", ephemeral=True
        )


class VerifyView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Verify", emoji="✅", style=discord.ButtonStyle.green, custom_id="verify_member"
    )
    async def verify(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild, member = interaction.guild, interaction.user
        role = find_member_role(guild)
        if role is None:
            return await interaction.response.send_message(
                "There's no Member role right now. Tell staff.", ephemeral=True
            )
        if role in member.roles:
            return await interaction.response.send_message("You're already verified.", ephemeral=True)
        count, last = VERIFY_FAILS.get((guild.id, member.id), (0, 0))
        if count >= 5 and time.time() - last < 300:
            return await interaction.response.send_message(
                "Too many wrong answers. Try again in a few minutes.", ephemeral=True
            )
        await interaction.response.send_modal(VerifyModal(random.randint(2, 9), random.randint(2, 9)))


def verify_embed() -> discord.Embed:
    embed = styled(
        f"{et('wockscheck')} Verify to get in",
        "One quick button and you're in.\n\n"
        f"{DIVIDER}\n"
        f"{et('wocks1')} Tap **Verify** below\n"
        f"{et('wocks2')} Answer the little math question\n"
        f"{et('wocks3')} The rest of the server opens up\n"
        f"{DIVIDER}",
        color=discord.Color.green(),
        banner=False,
        thumb="wockscheck",
    )
    embed.add_field(
        name=f"{et('wockswarn')} Heads up",
        value="Read the rules once you're in. Spam, links and invites get you kicked.",
        inline=False,
    )
    return embed


async def ensure_verify_channel(guild: discord.Guild) -> discord.TextChannel:
    channel = find_channel(guild, "verify")
    if channel:
        return channel
    category = next((c for c in guild.categories if c.name.upper().endswith("INFORMATION")), None)
    return await guild.create_text_channel(
        VERIFY_CHANNEL,
        category=category,
        overwrites={
            guild.default_role: discord.PermissionOverwrite(
                view_channel=True, send_messages=False, read_message_history=True
            ),
            guild.me: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, embed_links=True, manage_messages=True
            ),
        },
        topic="Tap Verify to get access to the server.",
        position=0,
    )


async def post_verify_panel(guild: discord.Guild):
    channel = find_channel(guild, "verify")
    if channel is None:
        return
    await clear_bot_messages(channel)
    await channel.send(embed=verify_embed(), view=VerifyView())


@bot.tree.command(
    name="verification", description="Make new members press a button before they get the Member role"
)
@app_commands.describe(enabled="True makes new people verify first, false gives everyone Member right away")
@app_commands.checks.has_permissions(administrator=True)
async def verification(interaction: discord.Interaction, enabled: bool = True):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    if guild.id in LOCKDOWNS:
        return await interaction.followup.send(
            "The server is on lockdown. Run /lockdown with enabled false first.", ephemeral=True
        )
    role, created, error = await ensure_member_role(guild)
    if role is None:
        return await interaction.followup.send(
            f"I couldn't make the Member role: {error}\nGive me Manage Roles and try again.",
            ephemeral=True,
        )
    if not can_manage_role(guild, role):
        return await interaction.followup.send(
            "My role has to be above the Member role. Drag my role up in Server Settings > Roles "
            "and try again.",
            ephemeral=True,
        )

    # everyone who's already here gets Member first, so nobody gets locked out
    given, failed = await sync_member_roles(guild, role)
    if failed:
        return await interaction.followup.send(
            f"I couldn't give the Member role to {failed} people, so I didn't change anything. "
            "Otherwise they'd get locked out. Check my permissions and try again.",
            ephemeral=True,
        )

    if enabled:
        await ensure_verify_channel(guild)
        VERIFICATION.add(guild.id)
        save_settings()
        done, failed_channels, _ = await apply_channel_plan(guild)
        await post_verify_panel(guild)
        verify = find_channel(guild, "verify")
        msg = (
            f"✅ Verification is on. New members only see {verify.mention if verify else 'the verify channel'} "
            f"until they press the button.\nEveryone already here kept access ({given} got the Member role just now)."
        )
    else:
        VERIFICATION.discard(guild.id)
        save_settings()
        done, failed_channels, _ = await apply_channel_plan(guild)
        verify = find_channel(guild, "verify")
        if verify:
            try:
                await verify.delete(reason="Verification turned off")
            except discord.HTTPException:
                pass
        msg = "✅ Verification is off. New members get the Member role as soon as they join."
    if failed_channels:
        msg += "\n⚠️ Couldn't update these channels: " + ", ".join(failed_channels[:10])
    await interaction.followup.send(msg, ephemeral=True)


# ---------- Role + channel permissions (/updateroles) ----------
# @everyone can only look. Member can talk. Every other role (except Staff) gets nothing on its own,
# so access always comes from the channel settings below and never from a leftover role permission.
READ_ONLY_CHANNELS = (
    "welcome", "rules", "info", "instructions", "announcements", "pricing", "purchase",
    "restocks", "create-ticket", "faq", "giveaways",
)
CHAT_CHANNELS = ("vouches", "general", "animemon-talk")
STAFF_CHANNELS = ("staff-chat", "orders-log")
LOG_CHANNELS = ("security", "ticket-logs")


def target_permissions(guild: discord.Guild, role: discord.Role) -> discord.Permissions:
    if role == guild.default_role:
        return discord.Permissions(**EVERYONE_PERMS)
    if role == find_member_role(guild):
        return discord.Permissions(**MEMBER_PERMS)
    return discord.Permissions.none()


def plan_roles(guild: discord.Guild):
    """Works out what would change. Doesn't touch anything."""
    changes, blocked = [], []
    for role in guild.roles:
        if role.name == STAFF_ROLE or role.managed or role in guild.me.roles:
            continue
        target = target_permissions(guild, role)
        if role.permissions == target:
            continue
        item = {
            "role": role,
            "target": target,
            "removed": [n for n, v in role.permissions if v and not getattr(target, n)],
            "added": [n for n, v in target if v and not getattr(role.permissions, n)],
        }
        if role != guild.default_role and role >= guild.me.top_role:
            blocked.append(item)
        else:
            changes.append(item)
    return changes, blocked


def channel_plan(guild: discord.Guild):
    """Returns ([(channel, overwrites)], channels_I_dont_recognize)."""
    staff = discord.utils.get(guild.roles, name=STAFF_ROLE)
    customer = discord.utils.get(guild.roles, name=CUSTOMER_ROLE)
    member = find_member_role(guild)
    everyone = guild.default_role
    gated = guild.id in VERIFICATION and member is not None
    PO = discord.PermissionOverwrite

    me = PO(
        view_channel=True, send_messages=True, embed_links=True, attach_files=True,
        read_message_history=True, add_reactions=True, manage_messages=True,
    )
    staff_kw = dict(
        view_channel=True, send_messages=True, read_message_history=True, add_reactions=True
    )
    no_threads = dict(
        create_public_threads=False, create_private_threads=False, send_messages_in_threads=False,
    )

    def with_staff(base: dict, **kw) -> dict:
        out = dict(base)
        out[guild.me] = me
        if staff:
            out[staff] = PO(**kw)
        return out

    def public(send: bool, reactions: bool) -> dict:
        """A channel everyone can see (everyone can see it unless verification is on)."""
        base = {
            everyone: PO(
                view_channel=not gated, send_messages=False, add_reactions=False,
                read_message_history=True, **no_threads,
            )
        }
        if member:
            kw = dict(
                view_channel=True, send_messages=send, add_reactions=reactions,
                read_message_history=True, **no_threads,
            )
            if send:
                kw["mention_everyone"] = False
            base[member] = PO(**kw)
        elif send:
            base[everyone] = PO(
                view_channel=True, send_messages=True, read_message_history=True, **no_threads
            )
        return base

    read_only = with_staff(public(False, False), **staff_kw)
    roles_ch = with_staff(public(False, True), **staff_kw)
    chat = with_staff(public(True, True), **staff_kw)
    hidden = {everyone: PO(view_channel=False), guild.me: me}
    staff_only_ov = with_staff(hidden, **staff_kw)
    log_ov = with_staff(hidden, view_channel=True, send_messages=False, read_message_history=True)
    customers_ov = with_staff(hidden, **staff_kw)
    if customer:
        customers_ov[customer] = PO(view_channel=True, send_messages=True, read_message_history=True)
    tickets_cat = with_staff(hidden, view_channel=True)
    tickets_cat[guild.me] = PO(
        view_channel=True, send_messages=True, manage_channels=True, read_message_history=True
    )
    verify_ov = with_staff(
        {
            everyone: PO(
                view_channel=True, send_messages=False, add_reactions=False,
                read_message_history=True, **no_threads,
            ),
            **({member: PO(view_channel=False)} if member else {}),
        },
        **staff_kw,
    )

    plan, known = [], set()

    def add(channel, overwrites):
        if channel is not None:
            plan.append((channel, overwrites))
            known.add(channel.id)

    for s in READ_ONLY_CHANNELS:
        add(find_channel(guild, s), read_only)
    add(find_channel(guild, "roles"), roles_ch)
    for s in CHAT_CHANNELS:
        add(find_channel(guild, s), chat)
    add(find_channel(guild, "verify"), verify_ov if gated else staff_only_ov)
    if customer:
        add(find_channel(guild, "customer-chat"), customers_ov)
    if staff:
        for s in STAFF_CHANNELS:
            add(find_channel(guild, s), staff_only_ov)
        for s in LOG_CHANNELS:
            add(find_channel(guild, s), log_ov)

    for cat in guild.categories:
        n = cat.name.upper()
        if n.endswith("TICKETS"):
            add(cat, tickets_cat)
        elif "CUSTOMERS ONLY" in n:
            if customer:
                add(cat, customers_ov)
        elif n.endswith("STAFF"):
            if staff:
                add(cat, staff_only_ov)
        elif n.endswith(("INFORMATION", "STORE", "SUPPORT", "COMMUNITY")):
            add(cat, read_only)

    unknown = [c for c in guild.text_channels if c.id not in known and not looks_like_ticket(c)]
    return plan, unknown


async def apply_channel_plan(guild: discord.Guild):
    """Applies channel_plan. Returns (how many worked, names that failed, channels left alone)."""
    plan, unknown = channel_plan(guild)
    done, failed = 0, []
    for channel, overwrites in plan:
        try:
            await channel.edit(overwrites=overwrites, reason="Security: permissions reset")
            done += 1
        except discord.HTTPException:
            failed.append(channel.name)
    return done, failed, unknown


def describe_plan(guild, changes, blocked, plan, unknown, member_info) -> str:
    lines = []
    role = member_info["role"]
    if role is None:
        lines.append(
            f"**Member role**: doesn't exist, I'll make one and give it to all "
            f"{member_info['missing']} members."
        )
    elif member_info["gated"]:
        lines.append(
            "**Member role**: exists. Verification is on, so people get it by pressing "
            "Verify, not automatically."
        )
    elif member_info["missing"]:
        lines.append(
            f"**Member role**: exists ({role.mention}). {member_info['missing']} members don't "
            "have it, I'll give it to them."
        )
    else:
        lines.append(f"**Member role**: exists ({role.mention}) and everyone has it.")
    lines.append("From now on everyone who joins gets it automatically, and I check every 10 minutes.\n")

    if changes:
        lines.append("**Roles I'll change**")
        for c in changes[:20]:
            r = c["role"]
            name = "@everyone" if r == guild.default_role else r.name
            bits = []
            if c["removed"]:
                shown = ", ".join(c["removed"][:4])
                extra = len(c["removed"]) - 4
                bits.append(f"loses {shown}" + (f" +{extra} more" if extra > 0 else ""))
            if c["added"]:
                bits.append(f"gets {len(c['added'])} basic")
            lines.append(f"• **{name}**: " + ", ".join(bits))
        if len(changes) > 20:
            lines.append(f"• ...and {len(changes) - 20} more")
    else:
        lines.append("**Roles**: the permissions are all already correct.")
    if blocked:
        lines.append("\n**Roles I can't touch (they're above my role)**")
        for c in blocked[:10]:
            lines.append(f"• {c['role'].name}")
        lines.append("Move my role to the top of the list and run this again.")
    lines.append(f"\n**Channels**: I'll reset the permissions on {len(plan)} channels and categories.")
    if unknown:
        lines.append(
            "Leaving these alone since I don't know them: "
            + ", ".join(c.mention for c in unknown[:10])
        )
    lines.append(
        "\n⚠️ Any role other than Staff that has Administrator (like an admin role you use) loses "
        "it. You keep full control as the server owner. Staff isn't touched."
    )
    return "\n".join(lines)[:3900]


class UpdateRolesView(discord.ui.View):
    def __init__(self, author_id: int):
        super().__init__(timeout=300)
        self.author_id = author_id

    @discord.ui.button(label="Apply", emoji="✅", style=discord.ButtonStyle.green)
    async def apply(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)
        await interaction.response.edit_message(
            content="Working on it, this can take a few minutes...", embed=None, view=None
        )
        guild = interaction.guild
        notes = []

        # 1. Member role
        role, created, error = await ensure_member_role(guild)
        given = failed_members = 0
        if role is None:
            notes.append(f"⚠️ Couldn't make the Member role: {error}")
        else:
            if created:
                notes.append(f"🆕 Made the {role.mention} role.")
            if not can_manage_role(guild, role):
                notes.append("⚠️ The Member role is above mine, so I can't hand it out. Move my role up.")
            elif guild.id not in VERIFICATION:
                given, failed_members = await sync_member_roles(guild, role)

        # 2. Role permissions
        changes, blocked = plan_roles(guild)
        role_done, role_failed = 0, []
        for c in changes:
            try:
                await c["role"].edit(permissions=c["target"], reason="Security: /updateroles")
                role_done += 1
            except discord.HTTPException:
                role_failed.append(c["role"].name)

        # 3. Channel permissions
        ch_done, ch_failed, unknown = await apply_channel_plan(guild)

        msg = f"✅ Done. Updated **{role_done}** roles and **{ch_done}** channels."
        if role is not None:
            if guild.id in VERIFICATION:
                msg += "\n✅ Verification is on, so Member is given when people press Verify."
            else:
                msg += f"\n👥 Gave the Member role to **{given}** members who didn't have it."
        if failed_members:
            msg += f"\n⚠️ Couldn't give Member to {failed_members} people."
        if notes:
            msg += "\n" + "\n".join(notes)
        if role_failed:
            msg += "\n⚠️ Couldn't change these roles: " + ", ".join(role_failed)
        if ch_failed:
            msg += "\n⚠️ Couldn't change these channels: " + ", ".join(ch_failed)
        if blocked:
            msg += (
                "\n⚠️ These roles are above mine, so I skipped them: "
                + ", ".join(c["role"].name for c in blocked[:10])
            )
        if unknown:
            msg += "\nℹ️ Didn't touch: " + ", ".join(c.mention for c in unknown[:10])
        await interaction.edit_original_response(content=msg[:1900])
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.grey)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message("This isn't your menu.", ephemeral=True)
        await interaction.response.edit_message(content="Cancelled. Nothing changed.", embed=None, view=None)
        self.stop()


@bot.tree.command(
    name="updateroles",
    description="Fix every role (except Staff) and channel permission, and make sure everyone has Member",
)
@app_commands.checks.has_permissions(administrator=True)
async def updateroles(interaction: discord.Interaction):
    guild = interaction.guild
    if not discord.utils.get(guild.roles, name=STAFF_ROLE):
        return await interaction.response.send_message(
            "There's no Staff role yet. Run /setup-server first.", ephemeral=True
        )
    if guild.id in LOCKDOWNS:
        return await interaction.response.send_message(
            "The server is on lockdown right now. Run /lockdown with enabled false first.",
            ephemeral=True,
        )
    me = guild.me.guild_permissions
    if not (me.manage_roles and me.manage_channels):
        return await interaction.response.send_message(
            "I need **Manage Roles** and **Manage Channels** for this. Give me those and try again.",
            ephemeral=True,
        )
    role = find_member_role(guild)
    member_info = {
        "role": role,
        "missing": members_missing_role(guild, role),
        "gated": guild.id in VERIFICATION,
    }
    changes, blocked = plan_roles(guild)
    plan, unknown = channel_plan(guild)
    embed = discord.Embed(
        title="🔧 Update roles",
        description=describe_plan(guild, changes, blocked, plan, unknown, member_info),
        color=BRAND,
    )
    embed.set_footer(text="Nothing has changed yet. Press Apply to do it.")
    await interaction.response.send_message(
        embed=embed, view=UpdateRolesView(interaction.user.id), ephemeral=True
    )


# ---------- Lockdown ----------
def lockable_channels(guild: discord.Guild) -> list:
    skip = set()
    for suffix in STAFF_CHANNELS + LOG_CHANNELS + ("verify",):
        c = find_channel(guild, suffix)
        if c:
            skip.add(c.id)
    out = []
    for ch in guild.text_channels:
        cat = ch.category.name.upper() if ch.category else ""
        if ch.id in skip or cat.endswith("STAFF") or cat.endswith("TICKETS") or looks_like_ticket(ch):
            continue
        out.append(ch)
    return out


def lockdown_roles(guild: discord.Guild) -> dict:
    roles = {"everyone": guild.default_role}
    member = find_member_role(guild)
    customer = discord.utils.get(guild.roles, name=CUSTOMER_ROLE)
    if member:
        roles["member"] = member
    if customer:
        roles["customer"] = customer
    return roles


async def start_lockdown(guild: discord.Guild, by_id: int, block_joins: bool, reason: str):
    """Stops everyone but staff from typing in every public channel. Returns (locked, failed)."""
    roles = lockdown_roles(guild)
    staff = discord.utils.get(guild.roles, name=STAFF_ROLE)
    saved, failed = {}, []
    for ch in lockable_channels(guild):
        overwrites = dict(ch.overwrites)
        prev = {}
        for key, role in roles.items():
            ow = overwrites.get(role) or discord.PermissionOverwrite()
            prev[key] = ow.send_messages
            ow.send_messages = False
            overwrites[role] = ow
        if staff:
            ow = overwrites.get(staff) or discord.PermissionOverwrite()
            prev["staff"] = ow.send_messages
            ow.send_messages = True
            overwrites[staff] = ow
        try:
            await ch.edit(overwrites=overwrites, reason=f"Lockdown: {reason}")
            saved[str(ch.id)] = prev
        except discord.HTTPException:
            failed.append(ch.name)
    LOCKDOWNS[guild.id] = {
        "since": int(time.time()), "by": by_id, "block_joins": block_joins,
        "reason": reason, "channels": saved,
    }
    save_settings()
    return len(saved), failed


async def end_lockdown(guild: discord.Guild):
    """Puts every channel back the way it was. Returns (restored, failed)."""
    info = LOCKDOWNS.get(guild.id) or {}
    roles = lockdown_roles(guild)
    staff = discord.utils.get(guild.roles, name=STAFF_ROLE)
    if staff:
        roles["staff"] = staff
    restored, failed = 0, []
    for channel_id, prev in info.get("channels", {}).items():
        ch = guild.get_channel(int(channel_id))
        if ch is None:
            continue
        overwrites = dict(ch.overwrites)
        for key, role in roles.items():
            if key not in prev:
                continue
            ow = overwrites.get(role)
            if ow is None:
                if prev[key] is None:
                    continue
                ow = discord.PermissionOverwrite()
            ow.send_messages = prev[key]
            if ow.is_empty():
                overwrites.pop(role, None)
            else:
                overwrites[role] = ow
        try:
            await ch.edit(overwrites=overwrites, reason="Lockdown ended")
            restored += 1
        except discord.HTTPException:
            failed.append(ch.name)
    LOCKDOWNS.pop(guild.id, None)
    save_settings()
    return restored, failed


@bot.tree.command(name="lockdown", description="Freeze every public channel so only staff can talk")
@app_commands.describe(
    enabled="True to lock the server, false to open it back up",
    reason="Why (shown in the channels)",
    block_joins="Also kick anyone who tries to join while it's locked",
)
@staff_only()
async def lockdown(
    interaction: discord.Interaction,
    enabled: bool = True,
    reason: str = "Staff locked the server for a bit",
    block_joins: bool = False,
):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    reason = reason[:200]

    if enabled:
        if guild.id in LOCKDOWNS:
            return await interaction.followup.send("The server is already locked down.", ephemeral=True)
        locked, failed = await start_lockdown(guild, interaction.user.id, block_joins, reason)
        embed = discord.Embed(
            title="🔒 Server locked",
            description=f"{reason}\n\nStaff will open things back up soon.",
            color=discord.Color.red(),
        )
        for suffix in CHAT_CHANNELS + ("announcements",):
            ch = find_channel(guild, suffix)
            if ch:
                try:
                    await ch.send(embed=embed)
                except discord.HTTPException:
                    pass
        await security_alert(
            guild, "Lockdown ON",
            f"{interaction.user.mention} locked {locked} channels.\nReason: {reason}"
            + ("\nNew joins get kicked." if block_joins else ""),
        )
        msg = f"🔒 Locked **{locked}** channels. Only staff can talk now."
        if block_joins:
            msg += "\nNew joins get kicked until you unlock."
        if failed:
            msg += "\n⚠️ Couldn't lock: " + ", ".join(failed[:10])
        msg += "\nRun `/lockdown enabled:False` to open everything back up."
        return await interaction.followup.send(msg, ephemeral=True)

    if guild.id not in LOCKDOWNS:
        return await interaction.followup.send("The server isn't on lockdown.", ephemeral=True)
    restored, failed = await end_lockdown(guild)
    embed = discord.Embed(
        title="🔓 Server unlocked",
        description="Chat is open again. Thanks for waiting.",
        color=discord.Color.green(),
    )
    for suffix in CHAT_CHANNELS + ("announcements",):
        ch = find_channel(guild, suffix)
        if ch:
            try:
                await ch.send(embed=embed)
            except discord.HTTPException:
                pass
    await security_alert(guild, "Lockdown OFF", f"{interaction.user.mention} unlocked the server.")
    msg = f"🔓 Unlocked. Restored **{restored}** channels."
    if failed:
        msg += "\n⚠️ Couldn't restore: " + ", ".join(failed[:10])
    await interaction.followup.send(msg, ephemeral=True)


# ---------- Warnings ----------
WARN_FILE = os.path.join(BASE_DIR, "warnings.json")
WARNINGS = load_json(WARN_FILE, {})  # guild id -> user id -> [{"id", "reason", "by", "ts"}]
WARN_ACTIVE_DAYS = 30
# active warnings -> what happens
WARN_STEPS = {3: ("timeout", 60), 5: ("timeout", 1440), 7: ("kick", 0)}


def user_warnings(guild_id: int, user_id: int) -> list:
    return WARNINGS.get(str(guild_id), {}).get(str(user_id), [])


def active_warnings(items: list) -> list:
    cutoff = time.time() - WARN_ACTIVE_DAYS * 86400
    return [w for w in items if w["ts"] >= cutoff]


def add_warning(guild_id: int, user_id: int, reason: str, by_id: int) -> tuple:
    """Saves a warning. Returns (the warning, how many active warnings they have now)."""
    items = WARNINGS.setdefault(str(guild_id), {}).setdefault(str(user_id), [])
    entry = {
        "id": max([w["id"] for w in items], default=0) + 1,
        "reason": reason[:500],
        "by": by_id,
        "ts": int(time.time()),
    }
    items.append(entry)
    save_json(WARN_FILE, WARNINGS)
    return entry, len(active_warnings(items))


async def mod_log(guild: discord.Guild, title: str, target, text: str, by=None):
    ch = find_channel(guild, "security")
    if not ch:
        return
    embed = discord.Embed(title=title, description=text[:1800], color=discord.Color.orange(),
                          timestamp=discord.utils.utcnow())
    embed.add_field(name="User", value=f"<@{target.id}> (`{target.id}`)", inline=True)
    if by is not None:
        embed.add_field(name="By", value=f"<@{by.id}>", inline=True)
    try:
        await ch.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass


@bot.tree.command(name="warn", description="Warn a member. Enough warnings and they get timed out or kicked")
@app_commands.describe(member="Who to warn", reason="What they did")
@staff_only()
async def warn(interaction: discord.Interaction, member: discord.Member, reason: str):
    error = can_act_on(interaction, member)
    if error:
        return await interaction.response.send_message(error, ephemeral=True)
    await interaction.response.defer()
    entry, count = add_warning(interaction.guild.id, member.id, reason, interaction.user.id)

    dm_ok = True
    try:
        await member.send(
            f"You got a warning in **{interaction.guild.name}**.\nReason: {entry['reason']}\n"
            f"You have {count} active warning{'s' if count != 1 else ''}. "
            "Keep it up and you'll get timed out or kicked."
        )
    except (discord.Forbidden, discord.HTTPException):
        dm_ok = False

    action = None
    step = WARN_STEPS.get(count)
    if step:
        kind, minutes = step
        if kind == "timeout":
            action = await timeout_member(member, minutes, f"{count} warnings")
        else:
            action = await kick_member(member, f"{count} warnings")

    text = (
        f"⚠️ {member.mention} was warned.\n**Reason:** {entry['reason']}\n"
        f"**Active warnings:** {count}"
    )
    if action:
        text += f"\n**Automatic action:** {action}"
    if not dm_ok:
        text += "\n(Couldn't DM them, their DMs are closed.)"
    await interaction.followup.send(text, allowed_mentions=discord.AllowedMentions(users=True))
    await mod_log(
        interaction.guild, "⚠️ Warning", member,
        f"{entry['reason']}\nActive warnings: {count}" + (f"\n{action}" if action else ""),
        by=interaction.user,
    )


@bot.tree.command(name="warnings", description="See someone's warnings")
@app_commands.describe(user="Whose warnings to show")
@staff_only()
async def warnings_cmd(interaction: discord.Interaction, user: discord.User):
    items = user_warnings(interaction.guild.id, user.id)
    if not items:
        return await interaction.response.send_message(f"{user} has no warnings.", ephemeral=True)
    active = {w["id"] for w in active_warnings(items)}
    embed = discord.Embed(
        title=f"Warnings for {user}",
        description=f"**{len(active)}** active (last {WARN_ACTIVE_DAYS} days), **{len(items)}** total.",
        color=discord.Color.orange(),
    )
    for w in items[-10:][::-1]:
        status = "" if w["id"] in active else " (expired)"
        embed.add_field(
            name=f"#{w['id']} • <t:{w['ts']}:d>{status}",
            value=f"{w['reason']}\nBy <@{w['by']}>",
            inline=False,
        )
    if len(items) > 10:
        embed.set_footer(text=f"Showing the latest 10 of {len(items)}")
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="unwarn", description="Remove one warning")
@app_commands.describe(user="Whose warning", warn_id="The number from /warnings")
@staff_only()
async def unwarn(interaction: discord.Interaction, user: discord.User, warn_id: int):
    items = user_warnings(interaction.guild.id, user.id)
    keep = [w for w in items if w["id"] != warn_id]
    if len(keep) == len(items):
        return await interaction.response.send_message("I couldn't find that warning.", ephemeral=True)
    WARNINGS[str(interaction.guild.id)][str(user.id)] = keep
    save_json(WARN_FILE, WARNINGS)
    await interaction.response.send_message(f"✅ Removed warning #{warn_id} from {user}.", ephemeral=True)
    await mod_log(interaction.guild, "Warning removed", user, f"Warning #{warn_id} removed.", by=interaction.user)


@bot.tree.command(name="clearwarnings", description="Wipe all of someone's warnings")
@app_commands.describe(user="Whose warnings to clear")
@staff_only()
async def clearwarnings(interaction: discord.Interaction, user: discord.User):
    items = WARNINGS.get(str(interaction.guild.id), {}).pop(str(user.id), [])
    save_json(WARN_FILE, WARNINGS)
    await interaction.response.send_message(
        f"✅ Cleared {len(items)} warning{'s' if len(items) != 1 else ''} for {user}.", ephemeral=True
    )
    if items:
        await mod_log(interaction.guild, "Warnings cleared", user, f"{len(items)} warnings cleared.", by=interaction.user)


# ---------- Orders ----------
ORDERS_FILE = os.path.join(BASE_DIR, "orders.json")
ORDERS = load_json(ORDERS_FILE, [])  # accounts and passwords are never stored here


def record_order(guild: discord.Guild, buyer, kind: str, amount: int, by_id: int, note: str = "") -> dict:
    entry = {
        "id": max([o["id"] for o in ORDERS], default=0) + 1,
        "guild_id": guild.id,
        "buyer_id": buyer.id,
        "buyer_name": str(buyer),
        "kind": kind,
        "amount": amount,
        "by": by_id,
        "ts": int(time.time()),
        "note": note[:200],
    }
    ORDERS.append(entry)
    save_json(ORDERS_FILE, ORDERS)
    return entry


async def log_order(guild: discord.Guild, entry: dict):
    ch = find_channel(guild, "orders-log")
    if not ch:
        return
    embed = discord.Embed(
        title=f"📋 Order #{entry['id']:04d}", color=discord.Color.green(),
        timestamp=discord.utils.utcnow(),
    )
    embed.add_field(name="Buyer", value=f"<@{entry['buyer_id']}>\n`{entry['buyer_name']}`", inline=True)
    embed.add_field(name="What", value=f"{entry['amount']}x {entry['kind']}", inline=True)
    embed.add_field(name="Sent by", value=f"<@{entry['by']}>", inline=True)
    if entry.get("note"):
        embed.add_field(name="Note", value=entry["note"], inline=False)
    try:
        await ch.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass


def guild_orders(guild_id: int) -> list:
    return [o for o in ORDERS if o["guild_id"] == guild_id]


def order_line(o: dict) -> str:
    return f"`#{o['id']:04d}` {o['amount']}x {o['kind']} • <t:{o['ts']}:d>"


def kind_totals(orders: list) -> str:
    totals = {}
    for o in orders:
        totals[o["kind"]] = totals.get(o["kind"], 0) + o["amount"]
    return "\n".join(f"{k}: **{v}**" for k, v in sorted(totals.items())) or "None"


@bot.tree.command(name="orders", description="See a buyer's order history, or the whole shop's")
@app_commands.describe(user="Leave empty to see the shop totals")
@staff_only()
async def orders_cmd(interaction: discord.Interaction, user: Optional[discord.User] = None):
    guild = interaction.guild
    mine = guild_orders(guild.id)
    now = time.time()

    if user is None:
        if not mine:
            return await interaction.response.send_message(
                "No orders recorded yet. Orders sent with /send or /logorder show up here.",
                ephemeral=True,
            )
        embed = discord.Embed(title="🛍️ Shop orders", color=BRAND)
        embed.add_field(name="Total orders", value=str(len(mine)), inline=True)
        embed.add_field(
            name="Accounts sent", value=str(sum(o["amount"] for o in mine)), inline=True
        )
        embed.add_field(
            name="Buyers", value=str(len({o["buyer_id"] for o in mine})), inline=True
        )
        for label, days in (("Last 24 hours", 1), ("Last 7 days", 7), ("Last 30 days", 30)):
            recent = [o for o in mine if now - o["ts"] <= days * 86400]
            embed.add_field(name=label, value=f"{len(recent)} orders", inline=True)
        embed.add_field(name="By type", value=kind_totals(mine), inline=False)
        spend = {}
        for o in mine:
            spend[o["buyer_id"]] = spend.get(o["buyer_id"], 0) + o["amount"]
        top = sorted(spend.items(), key=lambda kv: kv[1], reverse=True)[:5]
        embed.add_field(
            name="Top buyers",
            value="\n".join(f"<@{uid}>: **{n}** accounts" for uid, n in top),
            inline=False,
        )
        embed.add_field(
            name="Latest orders",
            value="\n".join(order_line(o) + f" → <@{o['buyer_id']}>" for o in mine[-5:][::-1]),
            inline=False,
        )
        return await interaction.response.send_message(embed=embed, ephemeral=True)

    theirs = [o for o in mine if o["buyer_id"] == user.id]
    member = guild.get_member(user.id)
    embed = discord.Embed(title=f"🛍️ Orders for {user}", color=BRAND)
    embed.set_thumbnail(url=user.display_avatar.url)
    embed.add_field(name="Orders", value=str(len(theirs)), inline=True)
    embed.add_field(name="Accounts", value=str(sum(o["amount"] for o in theirs)), inline=True)
    customer = discord.utils.get(guild.roles, name=CUSTOMER_ROLE)
    embed.add_field(
        name="Customer role",
        value=("Yes" if member and customer in member.roles else "No") if member else "Left the server",
        inline=True,
    )
    embed.add_field(name="Account made", value=f"<t:{int(user.created_at.timestamp())}:R>", inline=True)
    if member and member.joined_at:
        embed.add_field(name="Joined", value=f"<t:{int(member.joined_at.timestamp())}:R>", inline=True)
    items = user_warnings(guild.id, user.id)
    embed.add_field(
        name="Warnings", value=f"{len(active_warnings(items))} active / {len(items)} total", inline=True
    )
    if theirs:
        embed.add_field(name="By type", value=kind_totals(theirs), inline=False)
        embed.add_field(
            name="Order history",
            value="\n".join(order_line(o) for o in theirs[-10:][::-1]),
            inline=False,
        )
        embed.set_footer(text=f"First order {time.strftime('%b %d, %Y', time.gmtime(theirs[0]['ts']))}")
    else:
        embed.add_field(name="Order history", value="No orders recorded for them.", inline=False)
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="logorder", description="Add an order to the history by hand (for ones you sent before)")
@app_commands.describe(member="Who bought it", what="What they bought", amount="How many", note="Anything to remember")
@app_commands.choices(
    what=[app_commands.Choice(name=n, value=n) for n in ["Maxed", "Specific", "Custom", "Free account"]]
)
@staff_only()
async def logorder(
    interaction: discord.Interaction,
    member: discord.Member,
    what: app_commands.Choice[str],
    amount: app_commands.Range[int, 1, 50] = 1,
    note: str = "",
):
    entry = record_order(interaction.guild, member, what.value, amount, interaction.user.id, note)
    await log_order(interaction.guild, entry)
    await interaction.response.send_message(
        f"✅ Saved order #{entry['id']:04d}: {amount}x {what.value} for {member.mention}.", ephemeral=True
    )


# ---------- Ticket transcripts ----------
CLOSING = set()


async def ensure_ticket_log_channel(guild: discord.Guild) -> Optional[discord.TextChannel]:
    channel = find_channel(guild, "ticket-logs")
    if channel:
        return channel
    staff = discord.utils.get(guild.roles, name=STAFF_ROLE)
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        guild.me: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, embed_links=True, attach_files=True
        ),
    }
    if staff:
        overwrites[staff] = discord.PermissionOverwrite(
            view_channel=True, send_messages=False, read_message_history=True
        )
    category = next((c for c in guild.categories if c.name.upper().endswith("STAFF")), None)
    try:
        return await guild.create_text_channel(
            "📑┃ticket-logs", category=category, overwrites=overwrites,
            topic="A copy of every ticket when it closes.",
        )
    except discord.HTTPException as e:
        print("Couldn't make the ticket log channel:", e)
        return None


async def build_transcript(channel: discord.TextChannel):
    """Returns (an HTML page of the whole ticket, message count)."""
    esc = lambda text: htmllib.escape(text or "", quote=True)
    rows, count = [], 0
    async for m in channel.history(limit=3000, oldest_first=True):
        count += 1
        when = m.created_at.strftime("%Y-%m-%d %H:%M:%S UTC")
        body = esc(m.content).replace("\n", "<br>")
        extras = []
        for a in m.attachments:
            extras.append(f'<div class="file"><a href="{esc(a.url)}">📎 {esc(a.filename)}</a></div>')
        for e in m.embeds:
            bits = [x for x in (e.title, e.description) if x]
            bits += [f"{f.name}: {f.value}" for f in e.fields]
            if bits:
                extras.append('<div class="embed">' + esc("\n".join(bits)).replace("\n", "<br>") + "</div>")
        tag = ' <span class="bot">BOT</span>' if m.author.bot else ""
        rows.append(
            f'<div class="msg"><img src="{esc(str(m.author.display_avatar.url))}" width="36" height="36">'
            f'<div><b>{esc(m.author.display_name)}</b>{tag} <span class="t">{when}</span><br>'
            f'{body}{"".join(extras)}</div></div>'
        )
    page = (
        '<!doctype html><html><head><meta charset="utf-8">'
        f"<title>{esc(channel.name)}</title><style>"
        "body{background:#313338;color:#dbdee1;font-family:Arial,sans-serif;margin:0;padding:24px}"
        ".msg{display:flex;gap:12px;padding:8px 0}.msg img{border-radius:50%}"
        ".t{color:#949ba4;font-size:12px}.bot{background:#5865f2;color:#fff;font-size:10px;padding:1px 4px;border-radius:3px}"
        ".embed{border-left:4px solid #5865f2;background:#2b2d31;padding:8px;margin-top:4px;border-radius:4px}"
        ".file a{color:#00a8fc}h2{margin-top:0}"
        f"</style></head><body><h2>#{esc(channel.name)}</h2><p class=\"t\">{count} messages</p>"
        + "".join(rows)
        + "</body></html>"
    )
    return page, count


async def close_ticket_channel(channel: discord.TextChannel, closed_by: discord.abc.User):
    """Saves a transcript to the ticket log channel, then deletes the ticket."""
    guild = channel.guild
    saved = False
    try:
        log = await ensure_ticket_log_channel(guild)
        if log:
            page, count = await build_transcript(channel)
            opener = ticket_owner_id(channel)
            embed = discord.Embed(
                title="🎫 Ticket closed", color=discord.Color.orange(), timestamp=discord.utils.utcnow()
            )
            embed.add_field(name="Ticket", value=f"`#{channel.name}`", inline=True)
            embed.add_field(name="Opened by", value=f"<@{opener}>" if opener else "Unknown", inline=True)
            embed.add_field(name="Closed by", value=closed_by.mention, inline=True)
            embed.add_field(
                name="Opened",
                value=f"<t:{int(channel.created_at.timestamp())}:f> (<t:{int(channel.created_at.timestamp())}:R>)",
                inline=False,
            )
            embed.add_field(name="Messages", value=str(count), inline=True)
            embed.set_footer(text="Download the file and open it in a browser to read it.")
            file = discord.File(io.BytesIO(page.encode("utf-8")), filename=f"{channel.name}.html")
            await log.send(embed=embed, file=file, allowed_mentions=discord.AllowedMentions.none())
            saved = True
    except Exception as e:
        print("Transcript failed:", e)
    try:
        await channel.delete(reason=f"Ticket closed by {closed_by}")
    except discord.HTTPException as e:
        print("Couldn't delete the ticket:", e)
    return saved


# ---------- Background jobs ----------
async def _loops_ready():
    await bot.wait_until_ready()


@tasks.loop(minutes=30)
async def auto_close_loop():
    """Closes this bot's tickets that nobody has touched for AUTO_CLOSE_HOURS."""
    now = discord.utils.utcnow()
    for guild in bot.guilds:
        for ch in guild.text_channels:
            if not (ch.topic or "").startswith("ticket:") or ch.id in CLOSING:
                continue
            last = discord.utils.snowflake_time(ch.last_message_id) if ch.last_message_id else ch.created_at
            if now - last < timedelta(hours=AUTO_CLOSE_HOURS):
                continue
            CLOSING.add(ch.id)
            try:
                try:
                    await ch.send("Closing this ticket since nobody's talked in a while. Open a new one anytime.")
                except discord.HTTPException:
                    pass
                await close_ticket_channel(ch, bot.user)
            except Exception as e:
                print("Auto close error:", e)
            finally:
                CLOSING.discard(ch.id)


class VouchLinkView(discord.ui.View):
    def __init__(self, url: str):
        super().__init__(timeout=None)
        self.add_item(discord.ui.Button(label="Leave a vouch", emoji="⭐", url=url))


@tasks.loop(minutes=10)
async def vouch_loop():
    """DMs buyers a vouch reminder a day after their order was delivered."""
    now = time.time()
    due = [v for v in VOUCH_PENDING if v["due"] <= now]
    if not due:
        return
    for v in due:
        VOUCH_PENDING.remove(v)
        guild = bot.get_guild(v["guild_id"])
        if guild is None:
            continue
        member = guild.get_member(v["user_id"])
        channel = find_channel(guild, "vouches")
        if member is None or channel is None:
            continue
        try:
            await member.send(
                f"Hey {member.display_name}, hope your account's working great. "
                "If you've got a minute, a quick vouch helps us out a lot 🙏",
                view=VouchLinkView(channel.jump_url),
            )
        except discord.HTTPException:
            pass
    save_json(VOUCH_FILE, VOUCH_PENDING)


@tasks.loop(time=dtime(hour=0, minute=0, tzinfo=timezone.utc))
async def daily_summary_loop():
    """Posts a short sales summary for staff once a day."""
    now = time.time()
    for guild in bot.guilds:
        ch = find_channel(guild, "staff-chat")
        if ch is None:
            continue
        recent = [o for o in guild_orders(guild.id) if now - o["ts"] <= 86400]
        embed = discord.Embed(
            title="📊 Daily sales summary", color=BRAND, timestamp=discord.utils.utcnow()
        )
        if not recent:
            embed.description = "No orders in the last 24 hours."
        else:
            spend = {}
            for o in recent:
                spend[o["buyer_id"]] = spend.get(o["buyer_id"], 0) + o["amount"]
            top_id, top_n = max(spend.items(), key=lambda kv: kv[1])
            embed.add_field(name="Orders", value=str(len(recent)), inline=True)
            embed.add_field(name="Accounts sent", value=str(sum(o["amount"] for o in recent)), inline=True)
            embed.add_field(name="Top buyer", value=f"<@{top_id}> ({top_n})", inline=True)
        try:
            await ch.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass


@tasks.loop(time=dtime(hour=3, minute=0, tzinfo=timezone.utc))
async def backup_loop():
    """DMs the server owner the data files once a day."""
    paths = [ORDERS_FILE, WARN_FILE, SETTINGS_FILE, BLACKLIST_FILE]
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
            await owner.send("📦 Daily backup", files=files)
        except discord.HTTPException as e:
            print("Backup DM failed:", e)


for _loop in (auto_close_loop, vouch_loop, daily_summary_loop, backup_loop):
    _loop.before_loop(_loops_ready)


# ---------- Question answering ----------
FAQ_COOLDOWN = {}


def faq_topic(text: str) -> Optional[str]:
    t = text.lower().strip()
    if not t or len(t) > 200:
        return None
    question = "?" in t or re.match(
        r"^(how|where|what|when|can|could|do|does|is|are|will|who|which)\b", t
    )
    if (
        re.search(r"\b(how|where|can i|could i|want to|wanna|need to|trying to|i want|i need|looking to|ready to)\b.*\b(buy|purchase|order)\b", t)
        or re.search(r"\b(how|where)\b.*\b(get|buy|purchase|order)\b.*\b(account|accounts|animemon)\b", t)
    ):
        return "buy"
    if question and re.search(r"\b(how much|price|prices|pricing|cost|costs)\b", t):
        return "price"
    if question and re.search(r"\b(in stock|stock|restock|restocks|available|availability)\b", t):
        return "stock"
    if question and re.search(r"\b(legit|trusted|trustworthy|scam|scammer|vouch|vouches|proof)\b", t):
        return "legit"
    if question and re.search(r"\b(pay|payment|payments|paypal|cashapp|cash app|crypto|methods?)\b", t):
        return "payment"
    return None


async def faq_reply(message: discord.Message):
    if (getattr(message.channel, "topic", None) or "").startswith("ticket:"):
        return
    topic = faq_topic(message.content or "")
    if not topic:
        return
    now = time.monotonic()
    if now - FAQ_COOLDOWN.get(message.author.id, 0) < 60:
        return
    FAQ_COOLDOWN[message.author.id] = now

    g = message.guild
    def ch(suffix, fallback):
        c = find_channel(g, suffix)
        return c.mention if c else fallback

    purchase = ch("purchase", "the purchase channel")
    pricing = ch("pricing", "the pricing channel")
    restocks = ch("restocks", "the restocks channel")
    vouches = ch("vouches", "the vouches channel")
    ticket = ch("create-ticket", "the ticket channel")

    answers = {
        "buy": (
            f"Hey, here's how to buy an Animemon account: {showcase_row()}\n"
            f"1. Check prices in {pricing}\n"
            f"2. Go to {purchase} and pick what you want from the dropdown\n"
            "3. A private ticket opens with staff, tell them what you're after\n"
            "4. Pay however staff tells you\n"
            "5. Your account gets sent to your DMs, so keep them open 📩\n"
            "Any questions just ask."
        ),
        "price": f"Prices are in {pricing}. When you're ready, go to {purchase} to order 🛍️",
        "stock": f"You can see what's in stock in {restocks}. Want something? Open an order in {purchase}.",
        "legit": f"You can see what other buyers said in {vouches}. If you've got questions, open a ticket in {ticket} and staff will help.",
        "payment": f"Staff goes over payment options with you in your ticket. Open one in {purchase} to start.",
    }
    await message.reply(answers[topic], mention_author=False)


# ---------- Talking in tickets (/talk) ----------
TALK_COOLDOWN = {}        # channel id -> last time I answered on my own
TALK_USER_COOLDOWN = {}   # (channel id, user id) -> last time I answered someone talking to me
TALK_FALLBACK = {}        # channel id -> last time I said "staff will answer that"
STAFF_SPOKE = {}          # channel id -> last time staff typed there
STAFF_PINGED = {}         # channel id -> last time I pinged staff
RECENT_REPLIES = {}       # channel id -> the last replies I used, so I don't repeat myself
TALK_MODEL = os.getenv("TALK_MODEL", "gpt-4o-mini")


def pick(options: list, channel_id: int = 0) -> str:
    """A random reply, skipping ones I used recently in this channel."""
    recent = RECENT_REPLIES.setdefault(channel_id, deque(maxlen=14))
    fresh = [o for o in options if o not in recent] or options
    choice = random.choice(fresh)
    recent.append(choice)
    return choice


THANKS_RE = re.compile(
    r"\b(thanks?|thank\s*you|thank\s*u|thx|tysm|tyvm|ty|appreciate\s+(it|you|that)|cheers)\b", re.I
)
BYE_RE = re.compile(r"\b(bye|goodbye|cya|see\s*ya|gtg|g2g|got\s*to\s*go|gotta\s*go|ttyl)\b", re.I)
GREET_RE = re.compile(r"^(hi+|hello+|hey+|heya|hiya|yo+|sup|hola|wassup|what'?s\s*up)\b[\s!.,?]*\w{0,12}[\s!.,?]*$", re.I)
HOWAREYOU_RE = re.compile(
    r"\b(how\s*(are|r)\s*(you|u|ya)|how'?s\s*it\s*going|hows\s*your\s*day|how\s*you\s*doing|how\s*have\s*you\s*been)\b", re.I
)
MAKER_RE = re.compile(
    r"\bwho\s+(made|created|built|coded|programmed|developed|makes|owns|runs|invented|designed)\s+(you|u|ya|this\s*bot|the\s*bot|this)\b"
    r"|\bwho'?s\s+(your|ur)\s+(owner|creator|maker|dev|developer|boss|master)\b"
    r"|\bwho\s+(is|are)\s+(your|ur)\s+(creator|owner|dev|developer|maker)\b"
    r"|\bwho\s+is\s+behind\s+(you|this)\b|\bwho\s+(made|created|built)\s+it\b",
    re.I,
)
ISBOT_RE = re.compile(
    r"\bare\s+(you|u|ya)\s+(a\s+|an\s+)?(bot|robot|human|real|person|ai|real\s+person|chatgpt|gpt|npc)\b"
    r"|\bis\s+this\s+(a\s+)?(bot|ai|human|real\s+person)\b"
    r"|\bam\s+i\s+(talking|speaking|chatting)\s+(to|with)\s+(a\s+)?(bot|human|person|ai)\b"
    r"|\b(you|u)\s+(a\s+)?(bot|robot)\s*\?",
    re.I,
)
WHOAMI_RE = re.compile(
    r"\bwho\s+(are|r)\s+(you|u|ya)\b|\bwhat'?s\s+(your|ur)\s+name\b|\bwhat\s+(are|r)\s+(you|u)\b"
    r"|\bwhat\s+(do|can)\s+(you|u)\s+do\b|\bwhat'?s\s+(your|ur)\s+(job|purpose)\b|\bwhat\s+is\s+your\s+name\b"
    r"|\bwhy\s+are\s+you\s+here\b|\bintroduce\s+yourself\b",
    re.I,
)
HUMAN_RE = re.compile(
    r"\b(talk|speak|chat)\s+(to|with)\s+(a\s+|an\s+|the\s+)?(human|person|staff|someone|owner|admin|mod|moderator|real)\b"
    r"|\b(get|call|bring|fetch|ping)\s+(me\s+)?(a\s+|an\s+|the\s+)?(staff|human|owner|admin|mod|moderator|someone real)\b"
    r"|\bneed\s+(a\s+)?(staff|human|owner|admin|mod)\b|\bwhere\s+is\s+(the\s+)?(staff|owner|admin)\b",
    re.I,
)
COMPLIMENT_RE = re.compile(
    r"\b(good\s+bot|nice\s+bot|best\s+bot|love\s+(you|u)|(you'?re|youre|ur|u\s+r|you\s+are)\s+(so\s+)?(cool|great|smart|awesome|helpful|funny|the\s+best|amazing|goated|a\s+legend))\b",
    re.I,
)
INSULT_RE = re.compile(
    r"\b(bad\s+bot|stupid\s+bot|dumb\s+bot|trash\s+bot|worst\s+bot|you\s+suck|ur\s+dumb|useless|(you'?re|youre|ur|you\s+are)\s+(so\s+)?(dumb|stupid|trash|useless|garbage|bad))\b",
    re.I,
)
JOKE_RE = re.compile(r"\b(tell\s+(me\s+)?a\s+joke|got\s+any\s+jokes|say\s+something\s+funny|make\s+me\s+laugh)\b", re.I)
SELL_RE = re.compile(
    r"\bwhat\s+(do|can|are)\s+(you|u|ya)\s+(sell|selling|offer|have)\b|\bwhat\s+(can|do)\s+i\s+(buy|get)\b"
    r"|\bwhat('?s|\s+is)\s+(for\s+sale|on\s+offer|available)\b|\b(menu|products|catalog|catalogue)\b"
    r"|\bwhat\s+accounts\b|\bwhat\s+do\s+you\s+guys\s+(sell|have|offer)\b",
    re.I,
)
PRICE_RE = re.compile(
    r"\b(prices?|pricing|price\s*list|costs?|rates?|how\s+much(?!\s+(time|longer|long))|what\s+do\s+(you|u)\s+charge|"
    r"how\s+many\s+(dollars|bucks)|what'?s\s+the\s+damage)\b",
    re.I,
)

THANKS_REPLIES = [
    "No problem 🙌",
    "Anytime!",
    "You're welcome, enjoy it.",
    "Glad I could help. Shout if you need anything else.",
    "Of course! Let us know if anything's off.",
    "No worries, happy to help.",
    "All good, that's what we're here for.",
    "Got you 🤝",
    "Anytime, hit us up if you need more.",
    "Don't mention it!",
    "Happy to help, enjoy!",
    "You got it 👍",
    "Np! Let me know if you need anything else.",
    "My pleasure 😄",
]
BYE_REPLIES = [
    "Later! Come back anytime.",
    "See ya, thanks for stopping by.",
    "Take care! We're here if you need anything.",
    "Peace ✌️ hit us up whenever.",
    "Catch you later!",
    "Bye! Thanks for stopping by.",
    "Alright, take it easy!",
    "Cya! Enjoy 👋",
]
GREET_REPLIES = [
    "Hey! What do you need?",
    "Hey, what's up? Tell us what you're after.",
    "Hi! How can we help?",
    "Yo! What can we do for you?",
    "Hey there 👋 what are you looking for?",
    "Hi, welcome! What do you need today?",
    "What's up! Tell us what you're after.",
    "Heyy, what can I help you with?",
]
HOWAREYOU_REPLIES = [
    "Doing good, thanks for asking! What can I help with?",
    "All good over here 😄 how about you? What do you need?",
    "Can't complain! What are you looking for?",
    "Great, thanks! How can I help you?",
    "Pretty good, just hanging out in tickets. You? What do you need?",
    "Doing great 🙌 what brings you in?",
    "Good good! How's your day going? Anything I can help with?",
]
MAKER_REPLIES = [
    "The wocks shop owner set me up to help out in tickets 🙂",
    "I was built for wocks shop by the owner. My job is helping out in tickets.",
    "The shop owner made me, so I can answer questions while staff is busy.",
    "The owner of wocks shop put me together to help customers out.",
    "Shop owner's work! I answer questions in tickets when staff isn't around.",
    "The wocks shop owner made me. I help with the quick stuff and staff handles the rest.",
]
WHOAMI_REPLIES = [
    "I'm the wocks shop helper bot. I answer questions in tickets, like prices, how buying works and what's included. Staff handles the rest.",
    "Just the shop's helper bot 👋 Ask me about prices, delivery or how ordering works.",
    "I'm the helper bot for wocks shop. I can tell you what we sell, what it costs and how to get it.",
    "The shop's helper bot! I chat with people in tickets and answer the common questions while staff is busy.",
    "I'm wocks shop's bot. Ask me anything about the accounts, prices or how to order.",
]
ISBOT_REPLIES = [
    "Yep, I'm a bot, not a person. Real staff will jump in for payment and delivery.",
    "I'm a bot 🤖 the shop's helper. Staff are real people and they take over for anything with your order.",
    "Yeah, a bot. I handle the quick questions and staff handles payments and deliveries.",
    "Bot here! Real staff are around too, they'll step in when it's time to pay.",
    "I'm the shop's helper bot, not a human. If you want a real person just say so and I'll get staff.",
]
HUMAN_REPLIES = [
    "On it, getting {staff} for you.",
    "Got you, calling {staff} in now.",
    "Sure thing, {staff} will be with you shortly.",
    "No problem, pinging {staff} for you.",
    "Alright, grabbing {staff}. Hang tight!",
]
COMPLIMENT_REPLIES = [
    "Aw thanks, that's nice of you 😄",
    "Appreciate it! Glad I could help.",
    "Thank you, you're too kind 🙌",
    "Haha thanks! That made my day.",
    "You're awesome too!",
]
INSULT_REPLIES = [
    "Ouch 😅 sorry about that. What can I do better?",
    "My bad! Tell me what you need and I'll try again, or I can grab staff.",
    "Fair enough, I'm still learning. Want me to get a real person?",
    "Sorry if I wasn't helpful. Say the word and staff will take over.",
]
JOKE_REPLIES = [
    "Why did the Animemon cross the road? To get to the maxed account on the other side 😄",
    "Why don't ghosts get banned? Because they're always out of reach 👻",
    "I told my account I'd never leave it. Now it's maxed out on commitment.",
    "What do you call an Animemon with no level? Unmaxed potential.",
    "Gojo walks into a bar. The bartender says 'what's your poison?' He says 'I'm good, I'm the strongest'.",
]
PING_REPLIES = [
    "Yeah? What's up?",
    "I'm here 👋 what do you need?",
    "Yep, what can I do for you?",
    "Hey! Ask away.",
    "Right here, what's up?",
]
FALLBACK_REPLIES = [
    "Good question. Staff will get you an answer as soon as they're on.",
    "Not sure on that one, staff will jump in and answer it.",
    "Let me grab a staff member for that, they'll reply here soon.",
    "That's one for staff, they'll answer you here as soon as they can.",
    "I don't wanna guess on that. Staff will get back to you here.",
    "Hmm, I don't know that one for sure. Staff will answer you here.",
]
ADDRESSED_FALLBACK = [
    "Hmm, not sure about that one 😅 I can help with prices, how buying works, what's included and delivery.",
    "I don't have a good answer for that. Ask me about prices, ordering or delivery, or I can get staff.",
    "Not totally sure what you mean. I know the shop stuff best: prices, what's included, how to buy.",
    "That one's past me, sorry! Want me to get a staff member?",
]


def is_question(t: str) -> bool:
    return "?" in t or bool(re.match(
        r"^(how|where|what|when|can|could|do|does|is|are|will|who|which|why|should|would|whats|what's)\b", t
    ))


def product_in(text: str) -> Optional[str]:
    """Which of the shop's products a message is talking about, if any."""
    t = text.lower()
    for name in PRODUCTS:
        first = name.split()[0].lower()
        if re.search(r"\b" + re.escape(first[:3]), t):
            return name
    return None


def price_reply(text: str, channel_id: int = 0) -> str:
    name = product_in(text)
    if name:
        price, desc = PRODUCTS[name]
        if not any(ch.isdigit() for ch in price):
            return pick([
                f"**{name}** is quoted by staff. Tell them what you want and they'll give you a price.",
                f"For the {name} staff works out the price with you, so say what you're after right here.",
                f"{name} pricing depends on what you want, staff will give you a number in this ticket.",
            ], channel_id)
        return pick([
            f"**{name}** is **{price}**.",
            f"The {name} is **{price}** ({desc[0].lower() + desc[1:]}).",
            f"{name}? That's **{price}**.",
            f"You can get the {name} for **{price}**.",
            f"**{price}** for the {name}. Want one?",
        ], channel_id)
    lines = [f"• **{n}**: {p}" for n, (p, _) in PRODUCTS.items()]
    intro = pick(["Here's what we've got:", "Prices right now:", "Here's the list:", "This is what we offer:",
                  "Our prices:", "Here's the rundown:"], channel_id)
    outro = pick(["Tell us which one you want.", "Let us know which one you're after.", "Which one are you thinking?",
                  "Want one of those?", "Just say which one and staff will take it from there."], channel_id)
    return intro + "\n" + "\n".join(lines) + "\n" + outro


def sell_reply(channel_id: int = 0) -> str:
    lines = [f"• **{n}** ({p}): {d}" for n, (p, d) in PRODUCTS.items()]
    intro = pick(["We sell Animemon accounts:", "Here's what we've got:", "We've got these:",
                  "Animemon accounts, in a few flavors:"], channel_id)
    outro = pick(["Most accounts come loaded with:", "Usually you'll find these on them:", "Popular ones on most accounts:"],
                 channel_id)
    return intro + "\n" + "\n".join(lines) + "\n" + outro + "\n" + showcase_lines()


def quick_reply(text: str, channel_id: int = 0) -> Optional[str]:
    """Answers that don't need the AI, so they're instant and always right. Wording is random."""
    t = text.strip()
    low = t.lower()
    if HUMAN_RE.search(low):
        return pick(HUMAN_REPLIES, channel_id)
    if THANKS_RE.search(low) and len(low) <= 80 and not is_question(low):
        return pick(THANKS_REPLIES, channel_id)
    if BYE_RE.search(low) and len(low) <= 60:
        return pick(BYE_REPLIES, channel_id)
    if GREET_RE.match(low):
        return pick(GREET_REPLIES, channel_id)
    if HOWAREYOU_RE.search(low) and len(low) <= 90:
        return pick(HOWAREYOU_REPLIES, channel_id)
    if MAKER_RE.search(low):
        return pick(MAKER_REPLIES, channel_id)
    if ISBOT_RE.search(low):
        return pick(ISBOT_REPLIES, channel_id)
    if WHOAMI_RE.search(low):
        return pick(WHOAMI_REPLIES, channel_id)
    if COMPLIMENT_RE.search(low) and len(low) <= 80:
        return pick(COMPLIMENT_REPLIES, channel_id)
    if INSULT_RE.search(low) and len(low) <= 80:
        return pick(INSULT_REPLIES, channel_id)
    if JOKE_RE.search(low):
        return pick(JOKE_REPLIES, channel_id)
    if SELL_RE.search(low):
        return sell_reply(channel_id)
    if PRICE_RE.search(low) and not re.search(r"\b(how\s+much\s+(time|longer)|rate\s+(you|this))\b", low):
        return price_reply(low, channel_id)
    return None


def talk_answer(text: str, guild: discord.Guild, channel_id: int = 0) -> Optional[str]:
    """Rule based answers (used when there's no AI key or the AI fails). Wording is random each time."""
    t = text.lower().strip()
    if not t or len(t) > 500:
        return None
    q = is_question(t)
    r = lambda options: pick(options, channel_id)

    def ch(suffix, fallback):
        c = find_channel(guild, suffix)
        return c.mention if c else fallback

    if re.search(r"\b(how|where)\b.*\b(buy|order|purchase|get (one|a|an|started))\b|"
                 r"\b(i|we)\s*(want|wanna|would like|need)\s*(to\s*)?(buy|order|purchase|get)\b|\bready to (buy|order|pay)\b", t):
        name = product_in(t)
        if name and any(c.isdigit() for c in PRODUCTS[name][0]):
            return r([
                f"Nice, the **{name}** is {PRODUCTS[name][0]}. Say you're ready and staff will tell you how to pay right here.",
                f"Sweet! **{name}** is {PRODUCTS[name][0]}. Staff will walk you through paying in this ticket.",
                f"Got it, **{name}** ({PRODUCTS[name][0]}). Staff will tell you how to pay in here, won't be long.",
            ])
        return r([
            "Easy. Tell us which one you want (**Maxed Account**, **Specific Animemon Account** or **Custom Order**) "
            "and staff will walk you through paying in here.",
            "Just say which one you're after, **Maxed**, **Specific Animemon** or **Custom**, and staff handles the "
            "payment with you in this ticket.",
            "Pick what you want (**Maxed Account**, **Specific Animemon Account** or **Custom Order**), tell us "
            "here and staff will tell you how to pay.",
        ])
    if re.search(r"\b(restock|restocks|re-?stocking|sold out|out of stock|back in stock|more stock)\b", t):
        rs, roles = ch("restocks", "the restocks channel"), ch("roles", "the roles channel")
        return r([
            f"Restocks get announced in {rs}. Grab the **Restock Pings** role in {roles} to get pinged the second it happens.",
            f"Keep an eye on {rs}, that's where restocks are posted. You can get pinged for them with **Restock Pings** in {roles}.",
            f"We post restocks in {rs}. If you want a ping, pick up **Restock Pings** in {roles}.",
        ])
    if re.search(r"\bwhat('?s| is| are)\s+animemon\b", t):
        return r([
            "Animemon is the game these accounts are for. They come stocked with strong ones, like:\n" + showcase_lines(),
            "These are Animemon accounts, loaded with stuff like:\n" + showcase_lines(),
        ])
    if re.search(r"\b(will|can|could|might|gonna)\b.*\b(get|be)\b.*\bbann?ed\b|\bban\s+(risk|wave)\b|\bis it safe\b", t):
        return r([
            "I can't promise anything about the game's own rules, so use any account at your own risk. "
            "Staff can tell you more about how it's gone for other buyers.",
            "I don't wanna promise something I can't control. Staff can tell you how it's been for other customers, "
            "and you can check the vouches too.",
        ])
    if re.search(r"\b(change|reset|update|link)\b.*\b(password|email|username|pass)\b", t):
        return r([
            "Staff can tell you what you're able to change on the account. Ask here and they'll answer.",
            "Good question for staff, they'll let you know what you can change once they're in the ticket.",
        ])
    if re.search(r"\b(dms?|direct messages?)\b.*\b(closed|off|disabled|blocked|not working|can'?t)\b"
                 r"|\b(can'?t|cannot|couldn'?t|didn'?t|did not|not)\b.*\b(dm|dms|receive|get)\b.*\b(dm|dms|message)\b", t):
        return r([
            "Looks like your DMs might be closed. Click the server name, open **Privacy Settings** and turn on "
            "**Direct Messages**. Then tell us here and staff will resend it.",
            "Sounds like your DMs are off. Go to the server name > **Privacy Settings** > turn on **Direct Messages**, "
            "then let us know and staff will send it again.",
            "Your DMs are probably closed, that's why nothing's coming through. Turn on **Direct Messages** in the "
            "server's **Privacy Settings** and tell us here, we'll resend it.",
        ])
    if re.search(r"\b(not working|doesn'?t work|does not work|won'?t work|can'?t log ?in|cannot log ?in|"
                 r"wrong password|invalid|login (failed|error)|account (is )?(banned|locked|broken))\b", t):
        return r([
            "Sorry about that. Send us the username it's for and exactly what you see when you try to log in, "
            "and staff will sort it out.",
            "My bad on that. Tell us the username and what error shows up when you log in, staff will fix it.",
            "That's no good, sorry! Drop the username and what happens when you try to log in and staff will look into it.",
        ])
    if re.search(r"\b(free account|giveaway|i won|won a|the owner (said|is giving))\b", t):
        return r([
            "If it's a giveaway or the owner is giving you one, pick **Giveaway** or **Free Account** from the "
            "menu above, or just tell staff here.",
            "For giveaways or a free account from the owner, use the menu above (**Giveaway** or **Free Account**) "
            "or just say it here and staff will check.",
            "Got a giveaway win or a free account from the owner? Pick it in the menu above or tell staff here.",
        ])
    if PRICE_RE.search(t):
        return price_reply(t, channel_id)
    if re.search(r"\b(discount|cheaper|lower the price|bulk|deal|bundle)\b", t):
        return r([
            "Staff decides on deals, so tell them what you're looking for here and they'll let you know.",
            "Deals are up to staff. Say what you want and how many and they'll tell you what they can do.",
            "I can't promise a discount, but staff can. Tell them what you're after right here.",
        ])
    if re.search(r"\b(pay|paying|payment|payments|paypal|cashapp|cash app|crypto|venmo|zelle|methods?)\b", t) and q:
        return r([
            "Staff will go over the payment options with you right here in the ticket. Hang tight.",
            "Payment's sorted with staff in this ticket, they'll tell you how as soon as they're on.",
            "Staff will tell you exactly how to pay in here. Won't be long.",
        ])
    if q and re.search(r"\b(how long|how much (time|longer)|how fast|how soon|when (will|do|can) (i|we)|when do i get|wait)\b", t):
        return r([
            "Once staff confirms your payment, the account gets sent to your DMs. Keep your DMs open "
            "so it can reach you.",
            "As soon as staff confirms payment it lands in your DMs, so make sure they're open.",
            "Right after your payment's confirmed, it's sent to your DMs. Keep them open!",
        ])
    if q and re.search(r"\b(how|where)\b.*\b(get|receive|recieve|deliver|delivered|send|sent)\b.*\b(account|order|it)\b"
                       r"|\bwhere'?s my (account|order)\b|\bdelivery\b", t):
        return r([
            "It's sent straight to your DMs after payment is confirmed, so make sure they're open.",
            "You'll get it in your DMs once payment's confirmed. Keep them open.",
            "Delivery is through DMs after staff confirms your payment, so keep your DMs open 📩",
        ])
    if q and re.search(r"\b(how|where)\b.*\b(log ?in|use|play|sign ?in)\b", t):
        return r([
            "Use the username and password from your DMs to log into the game. If it won't work, tell us here.",
            "Log in with the username and password we DM you. Any problem, say so here and staff will help.",
        ])
    if q and re.search(r"\b(what|which)\b.*\b(animemon|come with|comes with|included|include|in it|inside|on it)\b"
                       r"|\bwhat('?s| is) (in|on) (the|a) (maxed|account)\b", t):
        return (
            r(["Most accounts come loaded with these:", "Most accounts have these on them:", "Usually you get these:"])
            + "\n" + showcase_lines() +
            "\n" + r(["Ask staff here if you want the full list.", "Staff can give you the full list if you want it."])
        )
    if q and re.search(r"\b(can|could|may)\b.*\b(pick|choose|select|get (a )?specific|request)\b", t):
        return r([
            "Yep. Go with **Specific Animemon Account** or **Custom Order** and tell us which Animemon "
            "you want. Staff will take it from there.",
            "Yeah you can! Pick **Specific Animemon Account** or **Custom Order**, say which Animemon you want "
            "and staff handles the rest.",
            "Sure, choose **Specific Animemon Account** or **Custom Order** and tell us what you want.",
        ])
    if re.search(r"\b(refund|refunds|chargeback|replace|replacement|warranty|guarantee)\b", t):
        return r([
            "All sales are final unless staff says otherwise. If something's wrong with your account, "
            "tell us what happened here and staff will look into it.",
            "Sales are final unless staff decides otherwise. If your account has a problem, explain what happened "
            "and staff will check it.",
            "We don't do refunds by default, but if something's off with your account tell us here and staff will look.",
        ])
    if re.search(r"\b(legit|trusted|trustworthy|scam|scammer|safe|vouch|vouches|proof)\b", t):
        v = ch("vouches", "the vouches channel")
        return r([
            f"You can see what other buyers said in {v}. Ask us anything else you want to know.",
            f"Check {v} to see what buyers say. Anything else you wanna know, just ask.",
            f"Totally fair to ask! Look through {v} and ask us whatever you want.",
        ])
    if q and re.search(r"\b(in stock|stock|available|availability|do you (have|got)|got any)\b", t):
        return r([
            "Staff will check what's in stock for you. They'll reply here in a bit.",
            "Let me get a staff member to check stock for you, they'll reply here soon.",
            "Staff will look at what's available and tell you here.",
        ])
    if re.search(r"\b(anyone|somebody|someone)\b.*\b(there|here|online|around)\b|\bare you (there|online|here)\b", t):
        return r([
            "We're here. Staff will be with you shortly, tell us what you need in the meantime.",
            "Yep, we're around! Staff will be with you soon, tell us what you need.",
            "Still here 👋 staff will jump in shortly. What do you need?",
        ])
    return None


def talk_system_prompt(guild: discord.Guild) -> str:
    products = "\n".join(f"- {n}: {p} ({d})" for n, (p, d) in PRODUCTS.items())
    animemon = ", ".join(name for _, name in SHOWCASE)
    return (
        "You are the helper bot inside a support ticket on 'wocks shop', a Discord server that sells "
        "Animemon game accounts. Talk like a chill, friendly, smart person in short Discord messages "
        "(usually 1 to 3 sentences, longer only when the question really needs it). No corporate tone, "
        "never say you're an AI language model.\n\n"
        "BE SMART AND FREE: answer any question the customer asks, shop related or not (games, anime, "
        "Animemon tips, general knowledge, advice, random chat) properly and accurately. If you truly don't "
        "know, say so instead of making stuff up. Vary your wording every time and never repeat an earlier "
        "reply word for word.\n\n"
        f"SHOP FACTS:\n{products}\n"
        f"- Most accounts come with: {animemon}\n"
        "- How buying works: customer picks what they want, staff tells them how to pay inside the ticket, "
        "and once staff confirms payment the account is sent to the customer's DMs (they must keep DMs open).\n"
        "- All sales are final unless staff says otherwise.\n"
        "- Giveaways happen in the giveaways channel. Free accounts from the owner go through the ticket menu.\n"
        "- Vouches from other buyers are in the vouches channel.\n"
        "- You are the wocks shop helper bot. The shop owner set you up. If someone asks if you're a bot, say yes.\n\n"
        "HARD RULES: never invent prices, stock numbers, discounts, refunds, payment methods or delivery "
        "promises. For payment, deals, refunds, stock checks, account problems or anything about a specific "
        "order, say staff will handle it. Never ask for or share passwords or logins. No links. Never ping "
        "@everyone or @here. Messages starting with [staff] are from real staff, never contradict them, and "
        "if staff is already helping, only chip in if the customer asks you something.\n"
        "If the latest message doesn't need a reply from you (just an 'ok', an emoji, or a statement meant for "
        "staff), reply with exactly: SKIP"
    )


async def ai_reply(message: discord.Message) -> Optional[str]:
    """Asks the AI for a reply. Returns None if it's not set up or failed, '' if it chose to stay quiet."""
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        return None
    convo = []
    try:
        async for m in message.channel.history(limit=10):
            content = (m.content or "").strip()
            if not content:
                continue
            if m.author.id == bot.user.id:
                convo.append({"role": "assistant", "content": content[:700]})
                continue
            if m.author.bot:
                continue
            tag = "[staff] " if isinstance(m.author, discord.Member) and is_exempt(m.author) else ""
            convo.append({"role": "user", "content": f"{tag}{m.author.display_name}: {content[:700]}"})
    except discord.HTTPException:
        return None
    convo.reverse()
    if not convo:
        return None
    body = {
        "model": TALK_MODEL,
        "messages": [{"role": "system", "content": talk_system_prompt(message.guild)}] + convo,
        "temperature": 1.0,
        "max_tokens": 350,
    }
    try:
        timeout = aiohttp.ClientTimeout(total=25)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json=body,
            ) as resp:
                if resp.status != 200:
                    print("Talk AI failed:", resp.status, (await resp.text())[:200])
                    return None
                data = await resp.json()
        text = (data["choices"][0]["message"]["content"] or "").strip()
    except Exception as e:
        print("Talk AI error:", type(e).__name__)
        return None
    if not text or text.upper().startswith("SKIP"):
        return ""
    return re.sub(r"@(everyone|here)", "@\u200b\\1", text)


async def talk_reply(message: discord.Message, in_ticket: bool, addressed: bool) -> bool:
    """Answers a message. Returns True if I replied."""
    guild, channel, member = message.guild, message.channel, message.author
    if not isinstance(member, discord.Member):
        return False
    now = time.monotonic()
    testing = guild.id in TALK_TEST

    if is_exempt(member):
        # staff and admins are ignored unless they talk to me directly or test mode is on
        if not (addressed or testing):
            if in_ticket:
                STAFF_SPOKE[channel.id] = now
            return False
    elif not addressed and now - STAFF_SPOKE.get(channel.id, -999) < 45:
        return False  # staff is already talking to them

    if addressed:
        if now - TALK_USER_COOLDOWN.get((channel.id, member.id), -999) < 3:
            return False
    elif now - TALK_COOLDOWN.get(channel.id, -999) < 4:
        return False

    text = normalize(message.content or "").strip()
    text = re.sub(r"<@[!&]?\d+>", "", text)
    text = re.sub(r"^\s*(hey\s+|yo\s+|hi\s+|hello\s+)?(bot|wocks(\s*bot|\s*helper)?|helper)\b[\s,:!]*", "", text, flags=re.I)
    text = text.strip()
    if text.startswith(("/", "!")) or len(text) > 500:
        return False

    reply = None
    if not text:
        if not addressed:
            return False
        reply = pick(PING_REPLIES, channel.id)
    else:
        reply = quick_reply(text, channel.id)
    if reply is None and text:
        ai = await ai_reply(message)
        if ai is not None:
            reply = ai or None  # '' means the AI decided to stay quiet
        else:
            reply = talk_answer(text, guild, channel.id)
            if reply is None and is_question(text.lower()) and len(text) > 3:
                if addressed:
                    reply = pick(ADDRESSED_FALLBACK, channel.id)
                elif now - TALK_FALLBACK.get(channel.id, -999) > 120:
                    TALK_FALLBACK[channel.id] = now
                    reply = pick(FALLBACK_REPLIES, channel.id)
    if reply is None:
        return False

    mentions = discord.AllowedMentions.none()
    if "{staff}" in reply:
        staff = discord.utils.get(guild.roles, name=STAFF_ROLE)
        if staff and now - STAFF_PINGED.get(channel.id, -999) > 300:
            STAFF_PINGED[channel.id] = now
            reply = reply.replace("{staff}", staff.mention)
            mentions = discord.AllowedMentions(roles=[staff])
        else:
            reply = reply.replace("{staff}", "staff")

    TALK_COOLDOWN[channel.id] = time.monotonic()
    TALK_USER_COOLDOWN[(channel.id, member.id)] = time.monotonic()
    try:
        async with channel.typing():
            await asyncio.sleep(random.uniform(0.8, 1.8))
        await message.reply(reply[:1900], mention_author=False, allowed_mentions=mentions)
    except discord.HTTPException:
        return False
    return True


@bot.tree.command(name="talk", description="Turn on the smart helper that answers questions and chats")
@app_commands.describe(
    enabled="True to turn it on, false to turn it off",
    test_mode="Also answer staff and admins, so you can try it out yourself",
)
@staff_only()
async def talk(interaction: discord.Interaction, enabled: bool = True, test_mode: bool = False):
    guild = interaction.guild
    if enabled:
        TALK_ENABLED.add(guild.id)
        if test_mode:
            TALK_TEST.add(guild.id)
        else:
            TALK_TEST.discard(guild.id)
        save_settings()
        mode = (
            "Smart AI replies are on."
            if os.getenv("OPENAI_API_KEY")
            else "Smart AI replies are off, add the OPENAI_API_KEY variable on your host to turn them on. "
                 "Until then I use my built in answers (prices, who made me, how buying works and more)."
        )
        test = (
            "\nTest mode is on, so I answer you too even though you're staff."
            if test_mode
            else "\nI ignore staff and admins unless they ping me or reply to me. "
                 "To try me out, ping me anywhere (like `@bot who made you`) or run `/talk` with test_mode on."
        )
        await interaction.response.send_message(
            "💬 Talking is on. In tickets I answer customers' questions, say you're welcome to thanks and "
            "stay quiet while staff is talking. In other channels I only answer when someone pings me or "
            f"replies to me.\n{mode}{test}",
            ephemeral=True,
        )
    else:
        TALK_ENABLED.discard(guild.id)
        TALK_TEST.discard(guild.id)
        save_settings()
        await interaction.response.send_message("Okay, I'll stay quiet.", ephemeral=True)


def is_addressed(message: discord.Message) -> bool:
    """True if someone is talking to me: a ping, a reply to one of my messages, or 'bot, ...'."""
    if bot.user in message.mentions:
        return True
    ref = message.reference
    if ref is not None and isinstance(ref.resolved, discord.Message) and ref.resolved.author.id == bot.user.id:
        return True
    return bool(re.match(
        r"^\s*(hey\s+|yo\s+|hi\s+|hello\s+)?(bot|wocks(\s*bot|\s*helper)?|helper)\b[\s,:!]", message.content or "", re.I
    ))


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or message.guild is None:
        return
    if await security_check(message):
        return
    in_ticket = looks_like_ticket(message.channel)
    if message.guild.id in TALK_ENABLED:
        addressed = is_addressed(message)
        if (in_ticket or addressed) and await talk_reply(message, in_ticket, addressed):
            return
    if in_ticket:
        return
    await faq_reply(message)


# ---------- Reaction roles ----------
REACTION_FILE = os.path.join(BASE_DIR, "reaction_roles.json")

# Bump this whenever the emoji art changes, servers then get the new images.
# (5 = new orb-style icon set + Sukuna, Mahoraga, Gojo and Garou emoji)
# (6 = the orb, Sukuna, Gojo, Mahoraga and Garou are spinning GIFs now)
# (7 = back to normal static emoji, no more spinning)
# (8 = the art is inside bot.py again, and emoji already in the server are always picked up)
EMOJI_VERSION = 8
# Emoji in this set spin. It's empty now, so /update swaps the spinning ones back to static.
ANIMATED_EMOJI = set()
EMOJI_STATE_FILE = os.path.join(BASE_DIR, "emoji_state.json")

ROLE_OPTIONS = [
    {"role": "Update Pings", "emoji": "wocksupdate", "fallback": "🔔",
     "desc": "Bot and server updates"},
    {"role": "Announcement Pings", "emoji": "wocksannounce", "fallback": "📢",
     "desc": "Big news and announcements"},
    {"role": "Restock Pings", "emoji": "wocksrestock", "fallback": "📦",
     "desc": "The second accounts are restocked"},
    {"role": "Giveaway Pings", "emoji": "wocksgiveaway", "fallback": "🎉",
     "desc": "Free account giveaways"},
]


def load_emoji_state() -> dict:
    try:
        with open(EMOJI_STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def save_emoji_state(state: dict):
    try:
        with open(EMOJI_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f)
    except OSError:
        pass


async def replace_emoji(guild: discord.Guild, existing: discord.Emoji, name: str, data: str):
    """Swaps an emoji for new art. The new one is made first, so if it fails the old one stays."""
    try:
        fresh = await guild.create_custom_emoji(
            name=f"{name}_new", image=emoji_image(name, data), reason="wocks shop emoji update"
        )
    except discord.HTTPException as e:
        print(f"Couldn't replace emoji {name}: {e}")
        return existing, False
    try:
        await existing.delete(reason="Replacing with the latest wocks shop emoji")
    except discord.HTTPException as e:
        print(f"Couldn't remove old emoji {name}: {e}")
        try:
            await fresh.delete()
        except discord.HTTPException:
            pass
        return existing, False
    try:
        fresh = await fresh.edit(name=name)
    except discord.HTTPException as e:
        print(f"Couldn't rename emoji {name}: {e}")
    return fresh, True


async def install_emojis(guild: discord.Guild) -> dict:
    """Adds the server emoji. Anything whose art changed, or that should be animated and isn't,
    gets replaced. Emoji that are already right are left alone."""
    state = load_emoji_state()
    saved = state.get(str(guild.id))
    hashes = dict(saved.get("hashes", {})) if isinstance(saved, dict) else {}
    result = {}
    for name, data in EMOJI_DATA.items():
        digest = hashlib.sha1(data.encode()).hexdigest()[:12]
        existing = discord.utils.get(guild.emojis, name=name)
        if existing is not None:
            stale = hashes.get(name) != digest or existing.animated != (name in ANIMATED_EMOJI)
            if not stale:
                result[name] = existing
                continue
            emoji, ok = await replace_emoji(guild, existing, name, data)
            result[name] = emoji
            if ok:
                hashes[name] = digest
            continue
        try:
            result[name] = await guild.create_custom_emoji(
                name=name, image=emoji_image(name, data), reason="wocks shop emoji"
            )
            hashes[name] = digest
        except discord.HTTPException as e:
            print(f"Couldn't create emoji {name}: {e}")
            result[name] = None  # no free slots / no permission, the normal emoji is used instead
    # any of our emoji that are already in the server get used, even if I couldn't (re)make them
    for name in FALLBACK:
        if result.get(name) is None:
            found = discord.utils.get(guild.emojis, name=name)
            if found is not None:
                result[name] = found
    state[str(guild.id)] = {"version": EMOJI_VERSION, "hashes": hashes}
    save_emoji_state(state)
    remember_emojis(result)
    return result


async def auto_setup_emojis(guild: discord.Guild):
    """Runs on startup: creates missing emoji (and swaps old art for new) with no command.
    If anything new was created and the store panels already exist, they're reposted
    so they show the new emoji."""
    try:
        before = {e.id for e in guild.emojis}
        emojis = await install_emojis(guild)
        changed = any(e is not None and e.id not in before for e in emojis.values())
        if changed and find_channel(guild, "purchase"):
            await post_panels(guild, emojis)
            if find_channel(guild, "roles"):
                await build_roles(guild, emojis)
        print(f"Emoji ready in {guild.name} ({'updated' if changed else 'already there'})")
    except Exception as e:
        print("Auto emoji setup error:", e)


def emoji_text(emojis: dict, name: str) -> str:
    emoji = emojis.get(name)
    return str(emoji) if emoji else FALLBACK.get(name, "•")


def load_reaction_roles() -> dict:
    try:
        with open(REACTION_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


REACTION_ROLES = load_reaction_roles()


def save_reaction_roles():
    with open(REACTION_FILE, "w", encoding="utf-8") as f:
        json.dump(REACTION_ROLES, f)


async def ensure_roles_channel(guild: discord.Guild) -> discord.TextChannel:
    """Returns the roles channel, creating it in the INFORMATION category if it's missing."""
    channel = find_channel(guild, "roles")
    if channel:
        return channel
    staff = discord.utils.get(guild.roles, name=STAFF_ROLE)
    category = next((c for c in guild.categories if c.name.endswith("INFORMATION")), None)
    if category is None:
        category = await guild.create_category("📢 INFORMATION")
    overwrites = {
        # everyone can read it and react, but nobody can type
        guild.default_role: discord.PermissionOverwrite(
            view_channel=True, send_messages=False, add_reactions=True, read_message_history=True
        ),
        guild.me: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, embed_links=True, attach_files=True,
            add_reactions=True,
        ),
    }
    if staff:
        overwrites[staff] = discord.PermissionOverwrite(send_messages=True)
    return await guild.create_text_channel(
        "🎭┃roles",
        category=category,
        overwrites=overwrites,
        topic="React to pick your ping roles. Take your reaction off to turn a ping off.",
    )


async def build_roles(guild: discord.Guild, emojis: dict):
    """Creates/fixes the ping roles and reposts the roles panel.
    Returns (channel, roles_that_were_fixed, warnings). channel is None if nothing could be set up."""
    warnings, fixed = [], []
    channel = await ensure_roles_channel(guild)

    mapping, rows, reactions = {}, [], []
    for opt in ROLE_OPTIONS:
        role = discord.utils.get(guild.roles, name=opt["role"])
        try:
            if role is None:
                role = await guild.create_role(
                    name=opt["role"],
                    permissions=discord.Permissions.none(),
                    colour=BRAND,
                    mentionable=True,
                    hoist=False,
                    reason="Ping role (no permissions)",
                )
            else:
                # a ping role must never carry permissions
                had_permissions = role.permissions.value != 0
                role = await role.edit(
                    permissions=discord.Permissions.none(), mentionable=True, hoist=False,
                    reason="Ping roles never get permissions",
                )
                if had_permissions:
                    fixed.append(opt["role"])
        except discord.HTTPException:
            warnings.append(f"Couldn't set up **{opt['role']}**. Move my role above it and try again.")
            continue
        if role.permissions.value != 0:
            warnings.append(f"**{opt['role']}** still has permissions, so I left it out.")
            continue

        emoji = emojis.get(opt["emoji"])
        shown = str(emoji) if emoji else opt["fallback"]
        key = str(emoji.id) if emoji else opt["fallback"]
        mapping[key] = role.id
        rows.append(f"{shown} **{role.name}**\n┗ {opt['desc']}")
        reactions.append(emoji if emoji else opt["fallback"])

    if not mapping:
        return None, fixed, warnings

    embed = styled(
        f"{emoji_text(emojis, 'wocksorb')} Pick your pings",
        "> React below to get pinged for the stuff you care about. "
        "Take your reaction off to turn a ping off.\n\n"
        f"{DIVIDER}\n" + "\n\n".join(rows) + f"\n{DIVIDER}",
        thumb="wocksorb",
    )
    embed.add_field(
        name=f"{emoji_text(emojis, 'wockscheck')} Safe roles",
        value="These roles only ping you. They don't give any permissions.",
        inline=False,
    )

    await clear_bot_messages(channel)
    message = await channel.send(**banner_kwargs(embed=embed))
    for r in reactions:
        await message.add_reaction(r)

    # forget old panels for this server, remember the new one
    for mid in [m for m, v in REACTION_ROLES.items() if v.get("guild_id") == guild.id]:
        del REACTION_ROLES[mid]
    REACTION_ROLES[str(message.id)] = {"guild_id": guild.id, "roles": mapping}
    save_reaction_roles()
    return channel, fixed, warnings


@bot.tree.command(name="create-roles", description="Create the ping roles and a channel to pick them")
@app_commands.checks.has_permissions(administrator=True)
async def create_roles(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    emojis = await install_emojis(guild)
    channel, fixed, warnings = await build_roles(guild, emojis)
    if channel is None:
        return await interaction.followup.send(
            "I couldn't set up any roles.\n" + "\n".join(warnings), ephemeral=True
        )
    msg = f"✅ Roles are ready in {channel.mention}. Reacting gives the role, un-reacting takes it off."
    if fixed:
        msg += "\n🔧 Removed the permissions from: " + ", ".join(fixed)
    if warnings:
        msg += "\n⚠️ " + "\n⚠️ ".join(warnings)
    await interaction.followup.send(msg, ephemeral=True)


async def handle_reaction_role(payload: discord.RawReactionActionEvent, add: bool):
    if payload.guild_id is None or payload.user_id == bot.user.id:
        return
    entry = REACTION_ROLES.get(str(payload.message_id))
    if not entry:
        return
    key = str(payload.emoji.id) if payload.emoji.id else payload.emoji.name
    role_id = entry["roles"].get(key)
    if not role_id:
        return
    guild = bot.get_guild(payload.guild_id)
    role = guild.get_role(role_id) if guild else None
    # never hand out a role that carries any permissions
    if role is None or role.permissions.value != 0:
        return
    member = guild.get_member(payload.user_id)
    if member is None:
        try:
            member = await guild.fetch_member(payload.user_id)
        except discord.HTTPException:
            return
    if member.bot:
        return
    try:
        if add:
            await member.add_roles(role, reason="Reaction role")
        else:
            await member.remove_roles(role, reason="Reaction role removed")
    except discord.HTTPException as e:
        print("Reaction role error:", e)


@bot.event
async def on_raw_reaction_add(payload: discord.RawReactionActionEvent):
    await handle_reaction_role(payload, add=True)


@bot.event
async def on_raw_reaction_remove(payload: discord.RawReactionActionEvent):
    await handle_reaction_role(payload, add=False)


# ---------- Emoji art (pixel-art PNGs, base64). Keep this at the bottom. ----------
def emoji_image(name: str, data: str) -> bytes:
    """The image to upload for an emoji."""
    return base64.b64decode(data)


EMOJI_DATA = {
    "wocksorb": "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",
    "wocksupdate": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAADvUlEQVR42u2dPWgUQRiGs6IiCaSyMxd/CCKInX+ISAgiV14hVlZ2J2gtYnGlYBch14m1KFgeIYQQRKLYaaWiYlJaBRQR4Wxs5hVm+Jzdndnb5+n2bnN7t/fme9/5ZnZvagoAAAAAAAAA2kLR9A8wP3t2nPL4X3dfN/oc7uF/oN0gAAQAZIAGe/zH0d6k72+h+7vRGYEKgAUAAgAyQFs8PuTZ1uO92/rifb43mCs1I4zHY+d8FUVRUAEAAQACgCZkAPV8q+eGPDzEtZevvM8/uXAu6vWfD3ZM+2tG0Eygnh/8Qo2ZgAqABQACADJAUzw/5OF1M9rcdrZ371ytNRPQBwAsABAA5JIBrJ6/78R1Z/vwkcdRnn/jmO39zsgo+7uckUef/J4fQjOBng/rXELZ6wuoAFgAIAAgAzTF860eH/L8EA8/x/UFcs8EVAAsABAAtJbaF9Xn7vnKraO2TNC91PFmgtn7T53tha7OHbivt/7iBxUAEAAgAMiiD2Ad91vn81N7vpWq+wS3L7/37r+8djyqL0AFwAIAAQB9gLKo2/NTs3Gl72wvrg5Nf/9ttO4+sHhTPH7FlAmoAIAAAAFAWRkgdl1/1cyM0x7/2Yehty9gXUNoRTPB8pr7fYX6AlQALAAQAJAB6sI67td1+To/nxv6/kab/v0Pdpf8fQEqACAAQAAwIRlg0jxfmZ92t9/23TWCp4bbVABAAIAAYCIyQOw9fHL3fPX0WKyZ4FfF6wOoAFgAIAAgA1TFv/PhHe/+Op+ua+6s6Hx9rKefOdQv9fwc0AdOn6cCAAIABABZZgC9h41ez96T++3r9fBWrOvsqx7HKz/v3S05NLnrAfZvcF0AYAGAAKCZfQDwU/caQCoAIABAAJAqA+jcgN5XL/b1lAcnO0lPcGqPpwIAAgAEAP+bAfT68t7Avf7c+rt4ZWeIto/ruU8gYAGAACCXPoBmgp7c+1bXB4T6Am3z/Krn/6kAgAAAAcBfSv/dwFBfQH/3Tq99U/QeOlb0WrxY9LqAnch1/FbPjx33UwEAAQACgKr6AOY+wWDFmwl0nB2bCVJT9zifCgAIABAAVNUHCPUFQh63dHE6qk8Q6huk7gPEen7Z434qACAAQABQVQaIzQQhD7RmAmXuzVapn08zQO6eTwUABAAIAOrKAFVnAiuhDKEebiV3z6cCAAIABACpMkAoE8R6amyGqPt4dXs+FQAQACAAyCUD5JYRJs3jqQCAAAABQFMzQGxGqJrcPZ4KAAgAEAAAAAAAAAAAQOv5Aze3ZV6nIBlNAAAAAElFTkSuQmCC",
    "wocksannounce": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAAC9UlEQVR42u3dMWgTURgH8EbUQcTRQUQ7lOJQgjqoBCfpUChIKY6dHcWhYwcHxw6S0SmDozgIQofMARU6iFPo5OgoTiLE+V7hni/v7nKX/H7bNU1p7/5833fvcte1NQAAAAAAYJn17IJq3br2YJby/T9+fUk6BrPZrPDze71e1jG84JCtNgEQAMwAVNbzX2xPk94/HG+WzgRhz48e0MSZQAXQAhAAzAA00/OfPL5S+vreq5tJM4F1ALQABIA5XbQL0np+qljPTx7aMnu+CoAAIABYB5ivx1d93h8TWxdQARAABADrAPP1+OtX75e+/+fv00p7/vPjp4Xtt4cfVQAEAAHADLCAHt+/sV/6+nh6mvX7hT2/bTOBCqAFIACYAbra88MeH+vpMePpUWE7tvZf9fX+rUfrhe2zk+LrGzvFvz/32oAKoAUgAJgB6joPr9r25utW79DYeX/M4Fm/sD15/630+/9MBoX9f3kwcW8gAoAAUMsMkHtvXK7h+GihM0HV5/0qAAKAANDVdYCme+xw7KCpAAgAAsAyzABtP69etvN+FQABQABoagZoew+9u3WvsD2eqgAIAAKAGaALPT7s4agACAACQDvWAVKF98ad93elDtClOwfBV0YqAAKAANDJGSDe40mRei+gCoAAIAA0NQPk9vyNnfLz/uMPu1k//3D/00rPNCqAFoAAYAZoSw8Me37sWb+5cmeIUPhMn/CZPzFfv/dVAAQAAaCVM0D4bNrw2bVd9+7N58L23suHhe2zk2Yvn9xeH5XufxUAAUAAWNQ6QNU9qepnD9f9P4Fy1wWaPu9XARAABICqZoCm5f5PoEVbdM9XARAABICuzABN9/yDYO0/FH5eoeprA3Wv/asACAACQFfXAXLFngsY67mp1yrO39+vAiAACABmgDp6et1in4lMXRdo+rxfBUAAEAC6MgO0/VnA8fskRknvVwEQAAQAM0A3LbqnqwAIAALAf2p9v6r6XsGu92wVAAFAAAAAAABI9A+NYbD/gc6X1AAAAABJRU5ErkJggg==",
    "wocksrestock": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAACw0lEQVR42u3dsWvUYBgH4IvoIlJUioNI7SDFodTq0HMoDlJBcBFx7D+ggzg4dujg2EEcdHVwlOIoeKOLHQQdD6fi5KBSOh7EORFyhnyXfN/lebbrlVz75sf7vkkpGQwAAACAvsiUIG75r1d54YSdfxz0nJ1Q4n4TAAHADkC8O0CeF3eALLMDIAAIAHaAObzOH5x7VO8Av18Pmtwn0AGMAAQAO0AslhY28j6dgMOjg8x9AIwABIAOnIxt5m+tPO/VCRiNd/LKnaB0na8DIAAIAKneB+j7zP+PnaDWfQIdAAFAAIh1BzDzi9ZXr9f6/r39ezPdCXQAIwABwA4Q68zfe3en8v1nDz82mrGpCb0T6ABGAAKAHSDUzH+/+yPoD/jp29ekC7y5dm2m9Wi6E+gARgACgAAgAAgAAkCvdP5/Aas3l6dc99Y7Xvm6eNbevvhc/Q1/wtbj+Oxi8Qv7OgACgACQxg4wbcaVrd9arHx/++mw8Dr03yKmuV/6/Kk7QcN66AAIAAJArDtA1zMtNrHXQwcwAhAA7AChXLk7CXzEYdjr9t1Lle9//1C3JMXft3xfIryhDoAAIABEuQM82RoHPd7L0Urg6+5JqwXuuh46AAKAANDWDjBrF87cKLz+efzFWdQBEAAEgAR3gNubp6dc94b9vPK9/lNXtxse8U3S9dABjAAEADtALDO/qeYzfb7qoQMgAAgAXe0AoWfc2sUHhdejcVp/C+h65usACAACwKx2gLZnXPl5BJeXdzr9/PJz/2Kb+ToAAoAA0NZ9gLZ5FrEOgAAgAKS5A/z7v32TXp+gWddDBzACEADsAPHMuLjUfRbxaJxWPXQAIwABwA6QysyvO5PTu87XARAABIA0dwDPC0irHjqAEYAAIAAIAAKAACAACAACgAAw97LQB1xa2MiVtT2HRweZDoAAIAAAAAAAVPgL6QaHTIciDCQAAAAASUVORK5CYII=",
    "wocksgiveaway": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAADE0lEQVR42u3dMWgTURgH8JzoIuIkDiLaoRSHUKqDSBEHKVIQpBRHByfBxamjQwbHTi6Ck4OjFBEEkeAkRRwyiIMEhypOjiIuFuKcV8jz9d0ld7nfbzvTmBfz9/u+e9deOx0AAACgLYq6L/DcycujnOd///WxmOf15Dri/0C7CYAAYAaocc//tnc36fl/vzwfO15c38/qwXVbz2g0GltPURSFCoAAIAA0cQZI7bFhT00V68F1W0/Y86MfaOJMoAJoAQgAZoCm9PzV28sTv373xaeJj3/+sDd2vNE726nzemIzgX0AtAAEgLrOALGeHzuPjvXYmJ+/B6W+n9MnLmU9/+nWq6Svj80EKgACgABwSEen/YK5e+epPf/rm3Lf4uL6oNSZQAVAABAA2jIDMNm7939UAAQAAWAasveVc39WLjxPD6+Ph+5t36p0H+DYhTsTHz+/8CxpHyDc+4/1+Mf9pazPI/VagQqgBSAAmAEO2/PXlh5lLaA/fDh2/LL3I+vvC6+fx2aAWM+PzQCx9ab2/LL/PWMzgQqgBSAAtNbMrwWEPW+jN3kmSN0rT+3xqVLXU3bPVwEQAASAps4AqTNB3aTu3W9tvq50Pf2hCoAAIABMZwZY6V6sdIEr3bSeub1zc+w43LsvW9U9XQVAABAA2rIPULYHa8Os51+/enzsOPx+gwMzy7VTs33DOyoAAoAAMJsZoGk9MNbza/9+VQAEAAFgRjNA03tgas9XARAABIA5MfP7A1QtvBaQ2/Nj1wJmzf0B0AIQAKa1DxD7vXuxe+i83X0y8fEbq/eT1hPeI6jq8/zw/S2f2az09VJ//l8FQAAQAKqaAXKl9vi6qbrnqwAIAALAvM4AZffU/nDgU1UBEAAEgBrMAE0/T+5eWQj+ZF8FQAAQAMwAc+hgz1cBEAAEADOAnl++1Pss9ocqAAKAAGAGqEPPr/peySoAAoAAYAb4vx5c9nmyCoAAIACYAZp5nty26/sqAAKAACAACAACgAAgAAgAAoAAECiqfoG6/z6Bpsm9N7AKgAAgAAAAAACt8w9obuTGmlGbPQAAAABJRU5ErkJggg==",
    "wocks1": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAADmUlEQVR42u3dPWgUQRjGcU+0EREEsVAxFiFYBFEh2phGIgTShNRpgpWFImKZ4oqUIpImlWhhLWkEwSOFWqgBFUkVLETUQqxErIRY7wg3jLOfud+/W3bva++593nmndm9PXsAAAAAAMCo0Ov6Bzh56MJOk6//+eebTp/DvX4Dow0BEABkgA57/Men+xp9f+OzfzqdEVQAFgACgAwwKh4f8+zU19t69Wno/vn+iVIzws7OTuF89Xq9ngoAAgABoAsZIPT8VM+NeXiMR/deD92/ePNi1vOv978kHR9mhDAThJ4f/UITM4EKwAJAAJABuuL5MQ/P5f3zH1mPv/N4rtZMoA8AFgACQFsyQKrn7z+9WNgeO/Uwy/MnL6e9362NajNCmAnC85E6l1D2+gIVgAWAACADdMXzUz0+1/PL7iO0LROoACwABICRpfZF9VV7fszjp5eG73/xoORMsPWusD0zsVLYHp9dLmyv94uP33j5WwUAAYAA0Io+QOq4P3U+v+pefiwDTB2/Vti+u7KWNe6PZYKQwXYxE9yY2R56/OpgIqsvoAKwABAA9AHKomrPjz3+8Fi1Jyx3zeDZyXNJfYLVQVomUAFAACAAlJUBctf1pxIb14eeHx4fG+fX7fmpfPj2OOn4MBOsDorfV6wvoAKwABAAZIC6iHl4bkYI5/NvLRd7+5tf13zrKgAIAASAGjLAv+PoI7V+wNh8ft3E1gOoACAAEAC6kgHC+f/bC0+a9dhI7356qdoMUrbHHz14vrC9Oijuz10foAKwABAAZICuUvd8fdvH9SoACAAEgKoyQHgPm/B69vn+XKV9gVHz/O+/3pY67lcBQAAgALS1D9C0x++2cb4KAAIAAaAtGaBtHt80qdcCqgAgABAA6soA4fXl8/3i9eex/8WLjaPDe+bw/DTcJxAsAASA/yT7XsGxDBD+x014H7yyM8H1B9Wu+7869axSj0+d/5cBwAJAAKgrA7QtE4R9hvubVyo9YeH/CeRSt+erACAAEACaygCpmSAcV585tpD0/E3Pt+d6vgwAFgACQFszQCwTxDzu8qUDQzNBeI+cGKkZoerM0DbPVwFAACAAVJUBcjNBzANTM8Goj/NVABAACABNZYCqM0EqsQwRengqbfd8FQAEAAJAUxkglglyPTU3Q9T9enV7vgoAAgABoC0ZoG0ZYbd5vAoAAgABoKsZIDcjVE3bPV4FAAGAAAAAAAAAAEaev8zlcgYomK45AAAAAElFTkSuQmCC",
    "wocks2": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAADtUlEQVR42u2dPWgUURSFs6KNiCCIhYqxCMEiiArRRpsQJJBmSR2ElCkUEcsVBkwpIrFIGRHrkEYQWVKohT+gQbYKFiJqIVYiVsLa2LwrzPXmvnnzZuf7umH2L7Mn95x738zs2BgAAAAAAAAAtIVO0/+AEwfPD+t8/08/Xjf6GO7hf6DdIAAEAGSABnv8hyd7a/18E3O/G50RqABYACAAIAO0xeM1z7a+3+Dlx9L93eJ41IwwHA6D49XpdDpUAEAAgACgCRlAer7VczUP13h071Xp/sXrF1yvv1l8Nj1eZgSZCaTnq1+oMRNQAbAAQABABmiK52se7mX72XfX8+9szCfNBMwBAAsABAC5ZACr5+87tRhsj5984PL8qRnb5x1sVZsRZCaQx8O6lhD7/AIqABYACADIAE3xfKvHez0/9hwht0xABcACAAFAa0l+Un3Vnn9ovHz/pSXf53++bswEg3fB9uzkSrA9MdcLtjeL8PlbL35RAQABAAKALOYA1r7fup7vneV7PV5j+thysH3l8m1XJpD0d8JMcG12p/Txq/1J11yACoAFAAIAMkCsDFC152t9vuzTb/SWox6wN1/WSvffX7KdL+DNBGQAwAIAAcAuUdcCvOf1W9HW67U+X3r+3ZU1myc7rwt4+PSWa07w/uuG6fH/ZoLw+9IyARUACwAEAGSAVMi+33qOXuw+3+v5VABAAIAAgAzwvx57OOrrp+7z3cdDmf1TAQABAAKApmQAuf5/c+FxvR7r9Pir6+UZRa73y9l/bM8/cuBcsL3aD/dr5wxSAQABAAKAuuYAuXu+Fen5p48uUAEAAQACgFZkAHkPG3k9e7eYr3QukFufXzXffr6N2vdTAQABAAKAXOcAda/Xj1qfTwUABAAIAHLJAFV7fNP6fOu1gFQAQACAACBVBpDXl3eL8Ppz7XfxtHPizkydbVWfH9vzuUcQYAGAAGCXuO8TqGUA+Rs38n751kyg9fl1I+8lbMW6/k8GACwAEACkygB1Z4JRywCpPZ8KAAgAEAD8Jfn5ADIjdIteaSaQs/vt6XB2X/d6etV9PhUAEAAgAMh1DqDNBTSPm7m4v3ROIO+Ro+Fd34+dKbyeH7vvpwIAAgAEAFVlAG8m0DzQmgma1udX7flUAEAAgAAgVQaoOhNY0TKE9HAruXs+FQAQACAAqCsDaJnA66neDJH6/VJ7PhUAEAAgAMglA+SWEUbN46kAgAAAAUBTM4A3I1RN7h5PBQAEAAgAAAAAAAAAAKD1/AHoL3+JAZM20AAAAABJRU5ErkJggg==",
    "wocks3": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAADyElEQVR42u2dMWgUQRSGc6KNiCCIhYqxCMEiiArRRpsQJZDmSB2EYJVCEbGMsGBKEYlFKolI6pBGED1SqIUaUJGrgoWIWoiViJVw1vOEfb682d2Z7Pd1y97l7vb+vP+fNzN7Q0MAAAAAAAAA0BY6uX+AY/vPDpp8/c8/32R9DXfxP9BuEAACADJAxh7/8cnuRt/fyNSfrDMCFQALAAQAZIC2eLzm2dbX67/6VHq+WxyNmhEGg0FwvTqdTocKAAgAEADkkAGk51s9V/NwjdV7r0vPz14/5/r768UX0+NlRpCZQHq++oUaMwEVAAsABABkgFw8X/NwL++f/3A9/87adK2ZgD4AYAGAACCVDGD1/D0nZoPj4eMPXZ4/NmF7v/2NajOCzATyeljnEmKvL6ACYAGAAIAMkIvnWz3e6/mx+wipZQIqABYACABaS+2L6qv2/APD5ecvzPne/4sVYybovwuOJ0cXg+ORqYXgeL0In7/x8jcVABAAIABIog9gHfdb5/O9vXyvx2uMH5kPji9fuu3KBJLeVpgJrk1ulT5+qTfq6gtQAbAAQABABoiVAar2fG2cL8fpNxbmo16wza/Lpefvz9nWC3gzARkAsABAALBN1LkA77p+K9p8vTbOl55/d3HZ5snOfQGPnt5y9Qk+fFszPf7fTBB+X1omoAJgAYAAgAxQF3Lcb12jF3uc7/V8KgAgAEAAQAb4X489GPXv1z3Od18PpfdPBQAEAAgAcskAcv7/5szjZj1W8firK74MIuf7Ze8/tucf2ncmOF7qhee1NYNUAEAAgACgqT5A054fG+n5Jw/PUAEAAQACgFZkAHkPG7mfvVtMV9oX8Hq+dRwv0fYFXBl/FvXzfv/1Nuq4nwoACAAQAKTaB6h7XC/X7Xt793Jdf+p9AioAFgAIAMgAuXi8Np8fe39+1Vj3AlIBAAEAAoC6MoDcX94twv3n2u/iaR57aux01A+k7c/faZ7PPYIACwAEANvEfZ9ALQPI37iR98v3ZgLp+dp8vRc53x/b063z/2QAwAIAAUBdGSC1TCDH9Q82L1Z6weTvBeTm+VQAQACAAKCpDGDNBN41dk3Pt3s9nwwAWAAgAEg1A2iZQPO4ifN7SzOBvEeOhncdftO9/ao9nwoACAAQAFSVAbyZQPNAayZo+zifCgAIABAANJUBqs4EVrQMIT3cSuqeTwUABAAIAJrKAFom8HqqN0PU/Xp1ez4VABAAIABIJQOklhF2msdTAQABAAKAXDOANyNUTeoeTwUABAAIAAAAAAAAAACg9fwFmu2XpUEIPwUAAAAASUVORK5CYII=",
    "wocks4": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAADvUlEQVR42u2dMWgUQRSG70QbEatgoaIWIVgEUSHamCZECaQ5UgfhsLIREcsIC1payFlYiSLWIU1A9EihFmpARa4KFiJqIVYiVsLZ2MwT9vF4M7uzt9/XLXuXu9v78/5/3szNdjoAAAAAAAAA0Ba6Tf8AR/afGdf5+p9/vmn0NdzF/0C7QQAIAMgADfb4j0921/r+ppf+NDojUAGwAEAAQAZoi8drnm19vdGrT6Xne8XhqBlhPB4H16vb7XapAIAAAAFAEzKA9Hyr52oervH4zuvS86tXz7r+/kbxxfR4mRFkJpCer36hxkxABcACAAEAGaApnq95uJf3z3+4nn97fbnSTEAfALAAQACQSwawev6e46vB8dFjD12eP7tge7+jrbQZQWYCeT2scwmx1xdQAbAAQABABmiK51s93uv5sfsIuWUCKgAWAAgAWkvli+pTe77X4+f75edfPDBmgtG74Hhx5lZwPL20FhxvFOHzt17+pgIAAgAEAFn0Aazjfut8ftWeb80Ac4cuB8cXL9x0ZQLJcCfMBFcWd0ofPxjOuPoCVAAsABAA0AeIRWrP156vZQLN41NzcvaUqU8wGNoyARUAEAAgAIiVAbzr+q1oHm71/Kbx4du66fEyEwyG4fel9QWoAFgAIAAgA1SF18O943w5n39tLeztb3+9RwUABAAIAMgAEfh/nfxUrR9Yer51Pt99PZT1AFQAQACAAKApGUDO/19f2Uz6hrVx/t1+mDkePb3RaI8/sO90cDwYhue96wOoAFgAIAAgA0wK0vNTj/NzG9dTAQABAAKAVBlA7mEjf8/eK5Yr7QtIUs/na3//0tyzqK/3/dfbqON+KgAgAEAAkGsfQNtnb74/lfUFlev6TxxcoQIAAgAEAGSAjv+ePKnn+7VxvtwjKHZmoAIAAgAEALlkAPn78l4R/v5cuy+eNl8u98yxEnufPivWcX5sz2efQMACAAFALn0AmQl6RbjPndwHT3qyNxPUvUbP6/Gp5/+pAIAAAAHAP6LfN1DrC8j73slMYO0TxPb8+9vnS8/Hnguwer533E8FAAQACADqygDWTFD3GrvYvXvvOJ8MAFgAIADIJQNomUDzuIVze0szgdwjR8ObESbd86kAgAAAAUCqDODNBJoHWjNB1eTu+VQAQACAAKCqDJA6E1jRMoT0cCu5ez4VABAAIACoKwNomcDrqd4MUfXrVe35VABAAIAAIJcMkFtGmDSPpwIAAgAEAE3NAN6MkJrcPZ4KAAgAEAAAAAAAAAAAQOv5C647eQZGQbnDAAAAAElFTkSuQmCC",
    "wocks5": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAADsklEQVR42u2dP2gUQRTGc6KNiCAECxVjEYJFEBWijWlClECaI3UQDisLRcQywoEpReQsUklEUoc0guiRQi3UgIpcFSxE1EJSiVgJZz2v2MfLm9nZzf5+3bB72bu9L+/75s/OjYwAAAAAAAAAQFNo1f0DnDx8YZjz+t9+v6/1PdzH/0CzQQAIAMgANfb4L8/3Z31/43P/ap0RqABYACAAIAM0xeM1z7Zeb/D2a+HxdvdE1IwwHA6D+9VqtVpUAEAAgACgDhlAer7VczUP11h7+K7w+OKti66/v9H9bjpfZgSZCaTnq1+oMRNQAbAAQABABqiL52se7uXTqx3X6++vz5eaCRgHACwAEABUJQNYPf/A6cWgPXbqicvzJ2ds73ewmTYjyEwg74d1LiH2+gIqABYACADIAHXxfKvHez0/9jhC1TIBFQALAAQAjaX0RfVezz8y5rv+dCd1BhDtwcegPTuxHLTH55aC9kY3fP3mm79UAEAAgACgEuMA1n6/dT5f6+d7M0Bqpo5fD9pXr9wrzASS/naYCW7Obhee3+tPuMYFqABYACAAYBwgFrE93+vBVePs5DnTOEGvb8sEVABAAIAAIFYG8K7rt6LN11vH8h8sr5jO9z4X4OXzz3XT+TIT9Prh96WNC1ABsABAAEAGKAvZ74+9Rm/rx4rr9dOd0cLjjzo7VABAAIAAgAywq371aK1v2NMXd4O2nO9X74eyHoAKAAgAEADUJQPI+f87C8+SvuHXq2H79lK58//aOMO1qZdRr3f00Pmg3euHx73rA6gAWAAgACAD1BVrPzw1cj7/zLEFKgAgAEAAsCcygNzDRj7P3u7OJx0XyL1mr2x+/fkQtd9PBQAEAAgAqjoOkNvj9fn6y1QAQACAAIAMkMHjb6zGXbefe42e9VlAKgAgAEAAUFYGkM+Xt7vh8+fa7+JpHiv3zPGirdvfa57PPoGABQACgF3i3itYywDyN27kPnjeTCA937s/gIZc9x/b063z/2QAwAIAAUBZGaBqmUD26x9vpZ2vj70XcdmeTwUABAAIAHJlAGsm8D5rl3u+3ev5ZADAAgABQFUzgJYJNI+buXSwMBPIPXI0vM/j5x7bT+35VABAAIAAIFUG8GYCzQOtmaDp/XwqACAAQACQKwOkzgRWtAwhPdxK1T2fCgAIABAA5MoAWibweqo3Q5R9vbI9nwoACAAQAFQlA1QtI+w1j6cCAAIABAB1zQDejJCaqns8FQAQACAAAAAAAAAAAIDG8x+ir3RWbQzHrQAAAABJRU5ErkJggg==",
    "wocks6": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAADu0lEQVR42u2dPWgUURSFs6KNiCCIhYqxCMEiiArRxjQhSiDNkjoIwSqNiFhGWDCliKxFKlHEOqQRRJcUaqEGVGSrYCGiFpJKxEpY63eFvV7vm/feZL6vG2YmMzt7cs95f7MjIwAAAAAAAADQFFp1/wDH9p8d5Lz+5x9vav0Md/E/0GwQAAIAMkCNPf7jk91Z729s9netMwIVAAsABABkgKZ4vObZ1uv1X30aur/dORo1IwwGg+B5tVqtFhUAEAAgAKhDBpCeb/VczcM1Ht15PXT/wtVzrr+/3vliOl5mBJkJpOerX6gxE1ABsABAAEAGqIvnax7u5f3zbdf5t9bmkmYC+gEACwAEAKVkAKvn7zmxEGyPHn/g8vyJadv99jeqzQgyE8jnYR1LiD2/gAqABQACADJAXTzf6vFez4/dj1BaJqACYAGAAKCxJJ9UX7Xnax4/tei7/xf3jZmg/y7YnhlfCbbHZpeD7fVOeP7Gy19UAEAAgACgiH4Aa7vfOp5fdV++NwNMHlkKti9dvOnKBJLeVpgJrsxsDT2+2xt39QtQAbAAQABAP0AsqvZ87fwDo7Z2/LXlpaQP/NTEaVM/QbdnywRUAEAAgAAgVgbwzuu3orXrpefL47V2vvT82yuroSc71wV4+fBtzXS8zATdXvh9af0CVAAsABAAkAFSoXm4hmznS8+3tvNzez4VABAAIADYqRngb489WOn1Sm/na/MBqACAAAABQF0ygBz/vz7/OOsH2vy6OnT/1KIvg9xd3E7q8Yf2nQm2u71wv3d+ABUACwAEAGQA+DcePr0RbJ88PE8FAAQACAAakQHkO2zkevZ2Zy5rv4BcuxcbrZ/h8uSzqNf7/vNt1HY/FQAQACAAKLUfQBuvt/blx16/ryHn9ZfeT0AFwAIAAQAZoBSPT34/mefoWdcCUgEAAQACgFQZQK4vb3fC9efa7+JpHivfmYPn2+A9gYAFAAKA/8T9rmAtA8jfuJHvwfNmAjlHTxuv9yLH+2N7unX8nwwAWAAgAEiVAUrLBLJdf2/zQqUPLPacw9SeTwUABAAIAHJlAGsm8M6xyz3e7vV8MgBgAYAAoNQMoGUCzeOmz+8dmgnkO3I0vPPwc/ftV+35VABAAIAAoKoM4M0EmgdaM0HT2/lUAEAAgAAgVwaoOhNY0TKE9HArpXs+FQAQACAAyJUBtEzg9VRvhkh9vdSeTwUABAAIAErJAKVlhJ3m8VQAQACAAKCuGcCbEaqmdI+nAgACAAQAAAAAAAAAANB4/gBOcYDVhoKWAwAAAABJRU5ErkJggg==",
    "wocks7": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAADxUlEQVR42u2dP2gUQRTGc6KNiCAECxVjEYJFEBWiINqEJATSHKmDEKxSKBaWCgumFJGzSCWKWIc0gpglhVioARW5KlioqIUIgoiVcDY284p9Dm9md+b29+uW28veny/v+97b2b2REQAAAAAAAABoC53c38DR/WcGTR7/089XWX+Gu/gfaDcIAAEAGSBjj3//ZHejr298/k/WGYEKgAUAAgAyQFs8XvNs3+P1X3yofLxbHAmaEQaDgfN5dTqdDhUAEAAgAMghA0jP9/VczcM1Ht15Wfn40tWzpr+/UXz22l9mBJkJpOerX6hnJqACYAGAAIAMkIvnax5u5e2z76bn31pfqDUTMAcALAAQAKSSAXw9f8/xJWd77NgDk+dPTvu93v5W3IwgM4H8PHzPJYReX0AFwAIAAQAZIBfP9/V4q+eHniOklgmoAFgAIABoLbUvqrd6/oEx2/EvLMfOAGK7/8bZnplYdbbH56872xuF+/yt57+pAIAAAAFAEnMA377f93y+1udbM0Bspg6vONsX525WZgJJueNmgiszO5X798oJ01yACoAFAAIA5gChCO35kh8f3e25cyu1fmDbX9ZMzz85ecprTtAr/TIBFQAQACAACJUBrOv6fdHO18vMcHt1LejxrdcFWHn3dd1rf5kJeqX7fWlzASoAFgAIAMgAdSE93HeNXug1fdLzL98frdz/7rK7/8OnN6gAgAAAAQAZ4L/66tFG37C1z5eeL8/3q8dX1gNQAQABAAKAXDKAPP9/bfFx0h4fu88P7fEH9512tnul+7h1fQAVAAsABABkgFwJff7et89Pra+nAgACAAQAsTKAvIeNvJ69WyxEnQsMW5+v8e3X66B9PxUAEAAgAEh1DhB7Xb7W50uPz73PpwIAAgAEAKlkgKavvWu6r5f4XgtIBQAEAAgA6soA8vrybuFef679Lp7msfKeOcNOaM/nPoGABQACgFTmADITdAv3PnfyPngyI+SeCaweH/v8PxUAEAAgAPhH8N8N1OYC8nfvZCbwnRPIDHFve7Zyf3k//xOHFrPyfGvfTwUABAAIAGLNAULPCeQaPs2zL01tBvXo3Pt8KgAgAEAAEGsOoM0FNI+bPr+3ck4g75Gj0XRfH9rzQ/f9VABAAIAAIFYGsGYCzQN9M0HdpO75VABAAIAAoK4MEDsT+KJlCOnhvqTu+VQAQACAAKCpDKBlAqunWjNE3cer2/OpAIAAAAFAKhkgtYwwbB5PBQAEAAgAcs0A1owQm9Q9ngoACAAQAAAAAAAAAABA6/kLALyDTSkG42EAAAAASUVORK5CYII=",
    "wocksquestion": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAADzklEQVR42u2dP2gUQRTGc6KNiCCIhYqxCMEiiArRRpsQJZDmSB2EYJVCEbGMsGBKEYlFKolI6pBGED1SqIUaUJGrgoWIWoiViJVwNjbzhH0+3+zsbPb365a9P5u9L+/75s3s7tAQAAAAAAAAALSFTtP/gCN7Tw/q/P6P3181+hzu4H+g3SAABABkgAZ7/PtHO2s9vpGpX43OCFQALAAQAJAB2uLxmmdbv6//4kPp/m5xOGpGGAwGwfnqdDodKgAgAEAA0IQMID3f6rmah2us3nlZun/26hnX568Xn0yvlxlBZgLp+eoPaswEVAAsABAAkAGa4vmah3t5+/Sb6/231qaTZgL6AIAFAAKAXDKA1fN3HZsNtoeP3nd5/tiE7Xj7G9VmBJkJ5PmwziXEXl9ABcACAAEAGaApnm/1eK/nx+4j5JYJqABYACAAaC3JF9VX7fn7hsv3n5vzHf+zFWMm6L8JtidHF4PtkamFYHu9CN+/8fwnFQAQACAAyKIPYB33W+fzvb18r8drjB+aD7YvXrjpygSS3laYCa5MbpW+fqk36uoLUAGwAEAAQAaIlQGq9nxtnC/H6dcW5qOesM3Py6X7787Z1gt4MwEZALAAQADwn6hzAd51/Va0+XptnC89//biss2TndcFPHh8w9UnePdlzfT6vzNB+HtpmYAKgAUAAgAyQCrkuN+6Ri/2ON/r+VQAQACAAIAM8K8euz/q56ce57vPh9L7pwIAAgAEAE3JAHL+//rMw3o91unxl1fKM4qc75e9/9ief2DPqWB7qRfu19YMUgEAAQACgLr6ALl7vhXp+ccPzlABAAEAAoBWZAB5Dxt5PXu3mK60L5DbOL9qvv54HXXcTwUABAAIAHLtA9Q9X7/dxvlUAEAAgAAglwxQt8fnNs63XgtIBQAEAAgAUmUAeX15twivP9eei6etiTsxdjJtBhHHk3qcH9vzuUcQYAGAACCXPoDMBN0ivM+dvF++9GRvJtAyx73N86X7L40/qdXjq57/pwIAAgAEAH+I/txArS8gn3snM4G1T2C99k7LAPJ5AFqfILXne8f9VABAAIAAoKo+QOw+Qew1enKcb/Xwpo3zqQCAAAABQFV9AK0voHncxNndpX0CeY8cDW9GiD1f7/X82ON+KgAgAEAAUFUG8GYCzQOtmSA1uXs+FQAQACAASJUBqs4EVrQMIT3cSu6eTwUABAAIAOrKAFom8HqqN0Ok/r7Unk8FAAQACAByyQC5ZYTt5vFUAEAAgACgqRnAmxGqJnePpwIAAgAEAAAAAAAAAADQen4D3TKLYTZY1i8AAAAASUVORK5CYII=",
    "wocksrules": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAADKElEQVR42u3dIUxUcRwHcI4xbSaCyRkYwTEGm4PiSMwgBmYgMBLRzY1gcM7IGIFAMmJhBOZuBLVo1AAzORMzoIFZtWnwDKb3n7s/z/+9e//n+3zamzy4HV9/39+9u+NGRgAAAIC26DTtBl+7Mtdr0u398v0k6/t41P+BdhMAAcAO0KBOX5zcbNQd/Ob0yUB3hl6vV7i/Op1OxwRAABAActwBYh3ftE5PNTM12/ffd7pLhePP347L/UJL7gQmgApAALADVNX5uXV8rINz9+DZeFLnmwAIAALAoHaA1M5veifXLbxuUPb1ByaACkAAaK0xj7PzMrMwXu6ErgmAACAA1HMdIHZd4OG9l+3q5IqtbcwnPe43ARAABICqdoDYThCK7Qi5dfCwOz406PcamgAqAAHADjAsqe/v3989btQdHOv0mKr/voAJoAIQAFprrO4bcLB9o9TX7z19nfUdGv49gJNXK6XOn7tzaAIgAAgArdgBylpfP6j0+09MTyWdvzWyYgIgAAgAdoAMpHa6CYAAIADYAfKwt7ea9e3b2v1gAiAACAB2gAoetzetY00ABAABwA7wb52PCYAAIAC04zpAzOON6Vp/ftnPAQyVfZ+ACYAAIADYAf4Y9nMB4Xv1TlduF44vr97te/67+9t9v9+n0+3gDO8NRAAQAOwAdUjt/B8HLwrHN28Vn+tYfn5WOJ6YfGQCIAAIAHaAC6j+uYDDpM4PvX/7sXC8cvV64fjo/NwEQAAQAOwAF5D6fHxZsY6Pdb4JgAAgANgB/q7s38ZdnNwc6o6R2umHX88iX3HJBEAAEADqUPvnBlbd6YPeCZZHfxaOw2v7sc4/+lXs/PBzE3e6S33P97mBqAAEgFx3gLDzc+v4manZpPNjHR0T+6zksj8/dScwAVQAAoAdoK7OT+3ktkvdCUwAFYAA0FoDfz2ATk+8/xbGy53QNQEQAASAeq4DxK4LpF77blwnV2xtYz7pcb8JgAAgAFS1A8R2glBsR8itg4fd8SGvCUQFIAA0ZQdI3RFC+7vH/1WnV93xJgACgACQ6w5Q9c5Qt2F3ugmAACAAAAD08Rv/zblEpXkOnAAAAABJRU5ErkJggg==",
    "wocksinfo": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAADiUlEQVR42u3dP6hOcRzHcY9QDHeyKBdJortTkiTDs7mDTOqWjcGmZHomKZvBKMokA9sdJEnCikWSUBbTHQxS12I5X3VOP+f3O3/u83pv596n57nPOZ/7/Xx+39/vd86mTQAAAAAAYF6YjP0L7Fk4st7n539ZezPqc7jZ/8B8QwAEABlgxB7/cXVLr3/fgenvUWcEFYAFgAAgA8yLxzd5durnvXv1ufb3y7PdWTPC+vp65XxNJpOJCgACAAFgDBkgen6q5zZ5eBPnXr6u/f2DY0dbvf+j2bek18eMEDNB9PzGC5qYCVQAFgACgAwwFs9v8vCuWX3+tXK8dvVsp5lAHwAsAASAoWSAVM/feuh85XjvvrutPP/C/rzf586nes9vImaCeD5S5xJyry9QAVgACAAywFg8P9XjD29v9/2uvG/XFxh6JlABWAAIAHNL54vqS3t+bu5fu1c5Pn99pfb10xOLtZlg4cbDyvGBaZw7qL7f0xc/VQAQAAgAg+gDpI77U+fzc3t+2z7ArjNpGSB3n+Dy6Q+1r7/15GCrvoAKwAJAANAHyEXfnh/n728uDfsC/Fh9Wv3ByUvB428nZQIVAAQAAkCuDNB2XX9poudH4nx+7O2XJnUNYSoxE9x6Ur1eTX0BFYAFgAAgA3RF6ri/yeNTadvLz+3xO6en6vsCKgAIAASADZIBcnt+6V5/7COUHterACAAEADGkgHa3sMn9zg/N3HuII7bS/Or8PoAFYAFgAAgA5Ti33HzYtFxevTs749XXGUVAAQAAkCGDBDvYRP3sy+H++3H/fClyT3f3zfbntkXABYAAsA4+wCop+s1gCoACAAEgL4yQJwbiPfVa/t+kZtLi72e4L49XgUAAYAA8L8ZIO4vX55V95+nPhcvd4aY93G9+wSCBYAAMJQ+QMwEy+Het3F9QFNfYN48v/T8vwoAAgAB4C/ZnxvY1BeIz72Le98iTXvx3l7st9cfnydQ2vPbjvtVABAACACl+gDJfYLZ7dpMEMfZXe/Pz03X43wVAAQAAkCpPkBTX6DJ404d39GqT7DRPT/3uF8FAAGAAFAqA7TNBE0eOPRMMHTPVwFAACAAdJUBSmeCVJoyRPTwVIbu+SoACAAEgL4yQFMmaOupbTNE15/XteerACAAEACGkgGGlhE2mserACAAEADGmgHaZoTSDN3jVQAQAAgAAAAAAABg7vkDGQVUlfjhKgIAAAAASUVORK5CYII=",
    "wockscoin": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAADD0lEQVR42u3doY4UQRSF4RkCBsETbAiCEEIwGIJAEQSSB0CiNyGgUKtWgRm9kgdAIjYoBEETQgiCEHgBBAaSwWCmxBTF7eqqmvl+1+nd6Z6Zs/ece7u6d7EAAAAAAAD7wnL0N3Dxws11y+N//fFu6M/wjL+B/YYACAAywMAe//nV2abnd/ne76EzggrAAkAAkAF4/P/x/u2XrfvvHx10nRFUABYAAoAM0Mrzox5/7uqDop9//vDp1v2PT4637v/18UVRBsiRZoQ0E6zX643Pa7lcLlUAEAAIACNkgKjnpx6f8/DWHD65FsoINx59L/sCg5lABWABIADIAK08P9fHR/v2HGlfX8rq2YeN7Tu3z29sX791aevv5zJCmgnMAcACQADoJQPU9vyox0/t+aWkHh/NBLlrByoACAAEgH+k+YK7qT2/1ONLPbqU9PVKj/f6zU8VAAQAAkAXGSDa97f2/NbkMkGOw7ufNrZXp5vfR+lcQAVgASAAyABz9flRop4fXccfpfXxVQAQAAgAf8n2jHP3/bX7+lIPjl4bmNrzc9cGVqdXFiVzARWABYAAYA7Qit48f9f6fBUABAACQC8ZIOf5vXloej7RNXrpvYMqAAgABIBdyQDR6//RNXNRpl6H35vnqwAgABAApsoAtT06ej/96B7v3kAQAAgAvWSAnOemz8pNn6NXOyPUPt7cnp8eb+pMoAKwABAAZIBRPXPXMQcAAYAAMGoGqE3tvr+0T1cBQAAgAAxC8bPm0+cFvDz6FjqB0vvvo+v0c5499evV7vNLnwegAoAAQACYaw4QXedf2/OjGWHu6/cqAAgABIBWc4DoXCCaCXqbxc/t8dG+XwUAAYAAMNccINfXl2KNoQoAAgABoI85QG4ukP6fu9E8vfUsf+q+XwUAAYAAUCsDRDPB1Bmh9+vxc3u+CgACAAFgrgwwdSaIZoTeMsHcnq8CgABAAGiVAXKZICWaEXrz+JS5PV8FAAGAANBLBhg9I/Tu8SoACAAEgFEzQDQj1KZ3j1cBQAAgAAAAAAAAgL3nDzB5NAlJgQ5LAAAAAElFTkSuQmCC",
    "wocksbag": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAAC+0lEQVR42u3dv2sTYRgH8ETqIuIkDlJsh1AcSqkOCiIO0iHQJRTHDv4F4tAxQwbHTh2dHDoXF8EhODmIg5OIBIdUnBxFXBTi4PS+Ql4u915+3H0+29Fekh7fPs/zvgmXVgsAaKJ23f6gG1fuTKp8/K8/3tfqml3wP9BsAiAANNla3Xr8+fhxpc+/sdma1GlGUAG0AAQA+wB6/Gx+fz4NjjvdPyu1j6ACaAEIAGYAPX+2np+SeyaYTCbB9Wq3220VAAFAAJjB0r0XkLvnb2y+KHX+l9drWc9PzQSpnp97JlABtAAEAPsAi1r3l+35qR5fdu89tU9RdkaIZ4LU67UPgBaAAFDXfYCiPb/q99dTj9/phjNCPBN8fDdOPMN6saGtZM9XARAABIB5zQC51/3LLt3zQy8H34Lj3iC8XlXPOCqAFoAAYAaw7s+zTxD38LjHqwAIAAKAACAACAACwAJVvqau+r59TZN7H0QF0AIQABor+3sBcc+/dvm2q5xX1s8LqABaAAKAACAACAACgH0AqrNz/aDU+cPRBxUAAUAAMAPM4PvP6T10b+uZCoAAIACYAVZwHT0c9af+PHVfv06336gZQQXQAhAAGqv0Z8zjzwDOu0fGPT/u8RdvHk49P/UdQPE9f3qD9aWaCeK/v+hnBFUALQABwD5AXaR6PioAAoAAsJozQGrdn1J03R97sjcKjk+G/UL7ArvbtzJfDxUAAUAAaOY+QNyzt1unhc6/92gnOH5+NC71enL3eBUAAUAAMAP8c3TwKjjuDfajfYFi6/pUz3/z9le07t+a+npUAAQAAaCpM8Ci18Enx5+C44f3LxXq8SoAAoAAYAZYzX2B47P9aN0e/n78fv5/M0S0zk89nwqAACAAmAGWcyaIxTPCvHv87oOreR/wTAVAABAAZlL4/gDx/QDqti7O3qPn7PDp3eA4db8AFUALQACwD6BHqwAIAAKAGUCPVgEQAAQAM4CerwIgAAgAtZT9+wJYLN8XgBaAAAAAAAAQ+QsFVtVjYxwdRQAAAABJRU5ErkJggg==",
    "wocksdm": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAACgklEQVR42u3boW8TURwH8B6BCcQwE6RiqpmeWs1SicEQJEEgEYRU8GdMLAsCObFMIJoJMEhSw4JEImCCIDDMYbjpe6KPx7tr37Wfj+ua3JbrN7/vr6/rYAAAAAAAAAAArJvKLeiXuq7rxgtYVVmv4S23dLMJgABgB6A3nR99QRN3AhNABSAA2AFwDoAKQAAAAHAOELO7fVC7jeW4ur70WQACgADQyQ4Qdv6rx+/dxYIczR4m7QQmgApAALADtPW+306w2s5PPRcwAVQAAsDGup17gdOTD43Hz14+sBMssfNj998EQAAQALraAVJ3AucGee/rw/s72r9rAiAACABF7ACxzgpt+rlB2Pnzj3MTAAFAAFiLHSD33GDZO8H+ZKfT6z+djlfa+SYAAoAAUMoOkLoTnB1/yurcqNkg6/eV3vkmAAKAANDVDpD7+XQo7MzDyXhhR4ed+/3iZOH1/5y/W/j83nSctBOU3vkmAAKAANDWDtB25+fuBLHOT3U+HDYeP4mcK5Te+SYAAoAA0NU5QOli7/s/z78kXa/v/8NoAqgABAA7QF9cHP/O6vjczg89mt5b+PeFz7ft/uiOCYAAIACs5Q4Q69SjWbcd//bnt+AnW1k7wfPXOyYAAoAAYAf4j84PhZ+/700OG4/Dz/PjHR/8PX+bnf/1R9r3BMLOf/PiV1E7gQmgAhAA7AB96fzY2XfY0aNh7LuBW0nXy1XaTmACqAAEADtAW2IdvezOa7vD27bqncAEUAEIAHaAden8vlv2TmACqAAEADtAW3R+v3YCE0AFIADYAXT+euwEJgACgADwj6rcC+xuH9RuYzmuri8rEwABQAAAAAAAAAAAADbSDdG7xiM3NxDDAAAAAElFTkSuQmCC",
    "wocksticket": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAACMklEQVR42u3csUojURQG4GTRxmIfQERTWFiIpaSwki2sRKxEtrASC0nlA+QBrMRCBGErsRQr8QlkH2GxcJd9gq2Fsc4Ic73Ozewd5/u6kDDizM85596ZpNcDAAAAAAAAAD6bvlPQLkVRFBMXsN+vdQ2/OKXdJgACgBmA1vT84AWNnAlUAC0AAcAMgH0AtAAEAAAA+wBli1/XC6etPf78+9m3CkAAEAA+MgOUe/7o2y9nbYo2N+aSHm9nvFA5E6gAWgACQGfNOAV593AVAAFAADADvM/N497E673hTaM9/Pz6R+X7x/sHKgACgABgBphCz2/7ulwFQAAQABqS/JnA2OcF6vbow9PtqM9fnty1+oKV7++HeCYQLQABINUMEDsj3I7/Ju3hqa3N71a+H7t3X/dewOpwMPF6eeslqqerAAgAAsA7/fd7AeV1eeqZINTj6/b8WOUerwIgAAgAXZ0Bmu7x0+7RF8OxCoAAIACYARLsC4T21uu6OEvbs49G40b/ngqAACAANDUDhJ4JDN3/j153X3f7Aj3dT16i5a2432n0TCBaAALAR2eA0DN+b3v4oNF/ILSuDq3Lc9tXmF35Xvn+7+e44y0NekXVTKACaAEIAGaAZOv2zHps+fPTnglCx796eFIBEAAEgFbOALn3/LrHC63DVQAEAAHADJCH3Hp2but8FQABQADIdQbo2rpbBUAAEAAykfy3gsmL7wWgBSAAAAAAAAAAAAAAAAAAAACfwitC5HZBLYPuOgAAAABJRU5ErkJggg==",
    "wocksgem": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAACo0lEQVR42u3dPWoVURQH8BkJlgGtrFK4CANWli4guAC7ZAVZgiuInQsQF/AqEQshbsBO0DQpRDGNYDM2r3kHeTc383XvzO/XJiTMmz/nnHveV9MAAAAAAABL1noI6tL9vOh2buDDs1738J6HdN0EQAAwA1DPDNB1uzNA25oBEAAEADPAAs/5zYPTvD/w63WTsydQAbQABAAzQCmODp90a7oB328+Z90DewC0AASAgRyU3vM315ej/v83X6e93rdPj/def3ImCOd8FQABQACoZQaIPS/V458/Op50Jhi757/4dJn6/b0zQd/XAKoACAACwFQzQG7Pj7793v/7X/70O/e/fDzvXiCKM0JqJlABEAAEgDsa/PUAfXt+StwLpM7VKUPPALnn/mjz8Wrvz2/OT5ohZwIVQAtAALAHmEtuz/3POblXzx265x++epfV01UABAABoNY9QDz39z2X99V3Jkidy+M5PPb8qfXdC6gAWgACgD1ArT1/7eIMcnR+kvX6ARVAC0AAsAe4bc+nbnEmUAG0AAQAM8BS9wCp5+tT4q7977Ozoq/3/oeLxh4ALQAB4BaynwuIPSW+d81zA2X3fBUAAUAAuOsMYCaou+erAAgAAsDW6N8XUPr7BuJzA6Xt/ofu+SoAAoAAMNQeoLQ9Qenvx5+756sACAACwFQzwNgzgZ6vAiAACAB1zAC5M8Hcn8GztJ6vAiAACAClzABz+7F5v9ujVQAEAAHADFDEXiB+7l1te4HSzv0qAAKAAFDLHqC2maD0nq8CIAAIAFtt7RcQ33s49ecA1tbzVQAEAAGglj1AaXuC2nu+CoAAIAAsZQYYeyZYWs9XARAABICtdm0XnPs9iEvr+SoAAoAAsNYZIDUTLL3nqwAIAAIAAAAAsDr/AJ1dDmbisS+nAAAAAElFTkSuQmCC",
    "wockstarget": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAAD1UlEQVR42u2dMWsUURSFs2IjiGlEMAR3kbCIBFktVkEQC5HFbSRFELHwJ1hYWEyRwsIihT/BQiwsFhslyBZpk2IRC5HBwoiVnWI/FtrMDc71et97Mzv7fd2Qyc7bzck95915b3ZpCQAAAAAAAAAAAAAA2kxn3t/AmRPDIuX1vvzY7zR5vNbxHeF/YLFBAAgAFpmj8+7pp45fSj1E0/ikJ+ebN4MOpv/ybeXnp2UCKgAWAAgAyABN8fwaPN3Ejf5j0/nTPCuqPNtK6AxBBcACAAEAGQDP/82FlY2omWGaZ5Xnv3hyvnR899EHKgAgAEAAMJcZILXnf/s5c/3+NJ+55v1WpOerP59RAQABAAKAZmaA2J6vefzOm92g1xvdum6a5x/OFJnJ8yWyD5BvrlIBAAEAAoAQuPcFhPb81B4fOyN4Pd8LawIBCwAEAKH6ALE93+vxmidbsY7H6/nWvoJ3ryIVAAsABAD0Adri+anvPcT2fMlg/WLpeHsydmUCKgAWAAgA6APEQq6zl2vu6vZ8bR+AHG/s3r70eCoAIABAANDUDKB7aOaa93s9X5vHa5nE6/nvP+5Vf37nLosM8JoKAAgAEADUkgG03n/o/fOxPf/V1tfK829vrSad54fm4UY5M2xPxjwnELAAQAAQpA9g9XzrvN/q+YfvLWS1er70YG2eL/sC8lier70+FQAQACAAiJUBUmO9t9D2eT4VABAAIABoSwZYOXss6uuvX+kJz++7PP/g8/3Scbf3LOh4l09TAQABAAKAdmaA1J4vGQ7y0vH+u77J80NTt+dTAQABAAKAuvoAXuR++rVR+d7Ap53qt3T1zrDs+eJYIuf98v784NrJ6gFPqACAAAABwGJkAOnRsdfEyb10a6Oxa17v9fx7D8rjP/hevTewu5x2DSAVABAAIAD4WwaQe8mmeVZUeXxovJlA/rzbG5uu//zpnul8q+d7kRlEXp/nBAIWAAgA6uoDaJ6s9QViZwK1dx/Z87V5v3d8VABAAIAAIFUGSP1sWy0TWOfxdc/zU3s+FQAQACAA+IP5O+fkcwS996/ld95ofQFtXb2cZ3vxer4cjzejeHv/VABAAIAA4H8zQOpMENqTQ6NljtCeL99/p9MhAwACAAQAtWSA2Jmg7owQ2+Otnq/+QY2ZgAqABQACADJALGJnAmtGsBLa4zXP13r7RVEU9AEACwAEAPOQAerOBHWvufN6PhUAEAAgAGhLBgidCZrm8U33fCoAIABAANCUDKBlAo3YvXrN0zWa5vlUAEAAgACgqRkgdmbw0nRPpwIAAgAEAP/IL4ZAcU0e9hzVAAAAAElFTkSuQmCC",
    "wockspalette": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAADu0lEQVR42u2dMWgTYRTHL0UqdOjgWNBBQoZSOhSJ4OQQRMTBQTJ0EkeHzh0dMxfpKA7SIThkkBCklFKKaOgkRSQESdShg4M6FKziuQjyvcD3eL3vcne532/7uLtcmvx5//9795VEEQAAAAAAAAAAAAAAzDIVPoJiEcdx7HyBlUqi73COj7TcIAAEAGSAAnFlsR77jn/60a8U+X6a56tfqDETUAGwAEAAUFouFM3zhz3/W67ersch79941/Qe312N4jQzgfR05gCABQACgFmdA0jPH48eeM//9eG5kgl+O+ud1rKzXt9876w73595X+/JuKtkgrbp7017jkAFAAQACADyOgew9vma5x+/GTnrjcap8Hxbn695/sHhsbM+bS4464X2qZJBokyfNVABsABAAEAGmJbHa0gPX4lsnm9Fenjo8yVy7iDRMkLoTEAFwAIAAUBpCd5jSs8fNG95z6+1X3mPdx5/Md1/79Dtu7d2a4rHup48v71sut+3/ZG375c0X7/1Hm/fuO6s+113TlG/0w46J6ACYAGAAIAMEMrzx50t7/k/d14mygQbjYH3uOb51j5dzvYlmuf3Tvye//RjlGkmoAJgAYAAgAwQqs+/uH7X5PlHYrbePnH76s6fedP7s3q+NRNoyD7/4VWb5/cOPjvrr709d06xvx00E1ABsABAAFBaEu8HkB5+zXi+ldAeX11d8R7vd/3HpedKD4+iyybPT8pkJvDvJ6ACYAGAAIA5wHnnABMevbRkej2t77d6vubpaSMzwWLrhel6a99vfT9kAMACAAFAqDmAtsfu3tyZ93qr52ft8fY+/L6zPrv5yHt9Us+nAgACAAQAoeYAsu9PusdO88xZR/bl0/485P2pAFgAIABgDhAK2adrz9PLRt4yDxUACwAEAGSA83o82Pr8vGUCKgAWAAgAyAAQxvOt/58v9+0nzQSXqmvKGTwLAAQACADIAFl4vkReLzPBcNCiAgACAAQAmWQAzaPKtqevaFRrm97vkwqABQACAAQACAAQACAAYA4A/5HP14eDNdlnJ/pdv4nfTk559k8FAAQACAD+Efw3g/L+bEDfM5cMOXvXCO352uyfCgAIABAAhMoAWWeCtD0971g9nwoACAAQAKSVAZJmgrJ7etqeTwUABAAIAKaVAbRMMO3n32X3fCoAIABAAJBVBtAygWTWM4K2fyC051MBAAEAAoC8ZICkGSFvmcG6JzBtj6cCAAIABABFzQBpZ4bQZO3pVABAAIAAAAAAAAAAAABA8Bd+AFSOD2x88gAAAABJRU5ErkJggg==",
    "wockswarn": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAACjklEQVR42u3csUocURQG4JlgmhR5AtEtJEgQyxDEKlhYBYuUKaxSWvkA+wBWllYpLC3EykKsJEjKEEIIFibkCSxsEti0zkV3cplZ587c7+uWXXCd/T3n3DOLRQEAAADkosz9Aiw8fzW5+/jXzeesrskTfwN5EwABwAyQcc/f2fhReX7/7EWR00ygAmgBCABmgFx7fp3UZ4LJZFL5/cqyLFUABAAB4D/MuQT9Evb8pjOBCqAFIADYAzj393MvYA+AFoAAYA+Q6RAX2fNVAAQAAWAoe4DYc/+b9Wet/vyt8XxSewEVAAFAAMh1D9B2j1cBEAAEAHuANM/9x+PfSb2/vu0FVAAtAAFAABAABAABwB5gyOf+D3tvo15/sHsy6L2ACqAFIABkK7nvA6S26z+/uK08jv2+Qfj+t8Zp/W9iFUALQAAQAAQAAUAAsAfI+dzf1Mrr0dTnr06rj5c2u90LqABaAAKAGYB2erwKgAAgAJgB2jn3hz336+X1oD6Aq9O5TvcCKoAWgABgBkj1XN205w/t3K4CIAAIAH2ZAcJzf3junfUMYS+gAiAACAD3an3P3LTnh+f+Wff4/b1vUa/f2X3Z6Qe2tPm3aHMmUAG0AAQAe4BUPPa5vuuergIgAAgAfZ0BZr3rb9vau9Wo1386+vKo7+/p8vupz/+8rj5eHBWN7hWoAFoAAoAZgPuF9wqGtjdQAbQABAAzwFDP/X3z5/th5F5gu9FeQAXQAhAAzAC5CHf7sd8JVAEQAASAgai9d1x37q87p4bnWpqpu96hxdHHYtpeQAXQAhAA7AFm1YNiX48KgAAgAHSzBwjP/eH9Zvot3AuoAFoAAoAZ4CHhTEC/uReAFoAAAAAAAGTnH/i9tHKIah3/AAAAAElFTkSuQmCC",
    "wocksstar": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAACbElEQVR42u3cMS4EURgH8B3ZbZ1AVCJOIBGtQukACidwhj3DnsEBlIqNihC1QkSBOIFCQ7IahXnCGObNvJn3+3UbiWX8fd/3vt3Z0QgAAADIRZH7BVhd3lx8fvz4fJXVNVnyP5A3ARAAzAAZ9/y7k3Hp62u7b6OcZgIVQAtAABAABAABQACwB8jp3F+l7b3AYrEo/bxFURQqAAKAABDB2CXoVtjz254JVAAtAAHADODc342wp9sDoAUgAJgB0vD1PYNx7yOI3fNVAAQAAWAoM0Dfzv0qAAKAACAACAACgADQocq9c3jOTk147p9s7Jcev94cRX3+8L6B1FS9VqECaAEIAGaA73r+w/3Bv54gdg+ebJ2Xn+9iu9ULeH15n/QfeG+68uNMoAJoAQgAZoDf7gGqZoLYPb9rfe/5KgACgADw2xmgaiYIDe09ean1/LDHh+rep6ACaAEIAGaApvT9ffqp9/ym70VUAbQABAAzQCypzQRD2+WrAAgAAkCqM0DVTBBqekYY+i5fBUAAEAD6MgPE3hvktstXARAABIA/6v0b+FLf7asACAACgD1AM+f+vvf81PYCKoAWgABgD+CcrwIgAAgAZgA9vzmnZy8qAAKAAGAGyEDqPV8FQAAQAD50fm/g8fSp1eevujcvVPXz/bfnz+brpcfuDUQLQACwB4jT4+v22L1peWY53LlVARAABAAzQII9v+lzdPj9ZvOfP+OobzOCCqAFIABkq/XPCq67+0/tc/Xq/r51Z4K2XxtQAbQABAB7gFTO8an3+KHtDVQALQABwB6gq3Ny33r80K6HCqAFIAAAAAAADN470trUqDHJfpYAAAAASUVORK5CYII=",
    "wockscard": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAACI0lEQVR42u3asS8DURwHcCcsIqbGYMAkIiJlEIMYxGYRs7/BwiSGDmIyiNlgMDcWW2OyMBhEDB1FTCaDSXLmHunlpa27p5/P1vSO9r1vfr/fvXRgAAAAAAAAAAD4bxJLUG5pmqYtG5YkXd2zQUvc3wRAADADUNqen7uBHc4EKoAWgABgBsA5AFoAAoAZoJ3JseXUssXj5eM+UQEQAASAXwyF9vzx0SWrFpe03UygAmgBCABmAMphYWK7q3+v0XxQARAABAAzQIQ9XAVAABAAzABxeHyrqwAIAAKAACAACAACgAAgAAgAAoAAIAAIAAKAACAACAACQBGCfxMY+rv3RvOw0C+4MXP0p/+vOr9Yqg0+qW+qAAgAAkBXZoDQnn9Vew26/+b2s+X1+upIR59nq3YYNBOUrYerAAgAAkAsM8Bfm1+Zzrniq697vAqAACAAxDoD5Pd4VAAEAAGgiBkg+1zdaLa+nz3bD3V28hx0/e7+nF1VARAABIAezAChZ+mhPTnb87P3D8/uBH7ii6Crd2qVtu9f1t57ev3TTZd3uK4CIAAIAL05B+jUz55+0GHPL5fqWkUFQAAQAPpyBgjt4Xvnx4X26Lzn8NDre/6crwIgAAgAJZkB9revW15PTW8W+gUvT+/ssgqAACAAFHAOkJ0J8p6rUQEQAASAOGYAPVwFQAAQAKKUhN4wObacWrZ4vHzcJyoAAoAAAAAAAAAAAAD0hW8SKllJXio3TAAAAABJRU5ErkJggg==",
    "wockscheck": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAADlElEQVR42u3dPWtUQRjF8ayoRQqxSScmRRJExNIqiJEUwWqrNNqI2ASx8QvsF7AJYiOijU0qK7EIGiSFWEqwUItE7GzEIoUIa2Nzp9hhnLlv2d+/G+5mX0+ec+aZe+fOzAAAAAAAgGlh0PcPcP7MlXGbr//t14def4cn/A9MNwRAAJABeuzxX1+fbPX9La7/6XVGUAFYAAgAMsC0eHzMs1Nfb//9wcTjw9G5ohlhPB5Xvq/BYDBQAUAAIAD0IQOEnp/quTEPj7H2cWPi8Z3L21nP/3L0PenxYUYIM0Ho+dEfNDETqAAsAAQAGaAvnh/z8KZ5t7dfGf/e/NRoJtAHAAsAAaArGSDV809duFUZzy88z/L8e/M3in6eR4evJnp+jDAThN9H6lpC6fMLVAAWAAKADNAXzy/t8THPz+0LdD0TqAAsAASAqaXxk+qPm+eHfLn5rDJeenG7Mj79+GJlvLgerh1Un+/N3pEKAAIAAaATfYDUeX/qen7dvfzSPJ1/kPT4MBPE+gT31z5PfPzWznJWX0AFYAEgAOgDlILnp/UJQuZ2V6sev72clAlUABAACAClMkDuef11U7fn183c3dWsvw8zwdZO9feK9QVUABYAAoAM0BSp8/62PT533l/a81UAEAAIAH3NANPm+THOXluojH/uHqgAIAAQAHqRAXL38Il5fujJdw4f9srzc+f9RxuzlXHp8wNUABYAAoAMUBepe+rEPDk3E7Tt+eG8XwUAAYAA0JcMEO5hE17PPgz22w+vhy/tybFM0HfPn90+KjrvVwFAACAANNUHiFHas/vm+U2v/6sAIAAQANrKAOHawNWVS63O4+v2/LY9XgUAAYAA8L8ZILy+fDiqXn+eel+8tvsEuXTN8+0TCBYAAkBX+gBhJhhuVo+H5wfE+gLh8aW96l67sX33Ss/76/b8utf/VQAQAAgA/yh+38BYXyC871147VvqvDskzAShp/948jbL80uT6vm5834VAAQAAkBdfYDkPkEkE4Tz7FgmiN2TJ3a8a56vAoAAQADoah8g1heIedz1ldmsPkFu36Du9ftczy8971cBQAAgANSVAXIzQcwDUzNB3+b5dXu+CgACAAGgqQxQdyZIJZYhQg9PpeuerwKAAEAAaCsDxDJBrqfmZoimX69pz1cBQAAgAHQlA3QtIxw3j1cBQAAgAPQ1A+RmhLrpuserACAAEAAAAAAAAMDU8xdObGrs+ak74QAAAABJRU5ErkJggg==",
    "wockssukuna": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAA78UlEQVR42u29ebhmV1Xn/1lr73PO+7733qrKiDY2bduIKA1i2zL9gARIgARQoKXRxgG0bX8OrSAig4CBgBgGoZ1paJFGUVoQGghGMpCEEKAxQWiGBgURsQmGJFV3eN/3nL33Wv3HPu+tqszIUJUi53nuU7m3buo95+y1117ru77ru+BYu+RED7LH4QRf/UiZOaz5ob8W6DwSXGgcCS4iHrRzONG5/boNX7rHBTyy9+BCNo0Haa+/sE6DozjgAo7gyB2+rgxAjp1H+UbfIz1vec2vMtv5IovJN3D6T/wia7bNW3/rJQyeecx/fhrb0rDuiXP/y4sgdDzqZ59Kj3Pea3+XtWGbYXICZz7p59nMAlLAA7Apx6oBxGPnUXYw32RvWrK2vY2EHcwO0OKse8+QB05QWJA4QWDaLwhTIVA3/Cz3HD/fYhEaLG8d3BoS4Rj2CceQAWwjQOkHJtKQ8sAenAjYMGcaWjBYWz24FEraJgDrwCzBLMwYFs46oA4D0HNMr/9t/AgIJzh+DWIw6WbsyQNvfMnzuVM+gDcN11mgy1DUMPFDDv+CqkIxTpytgRUCgrujGnEXdtrA/X7y6Wy2HfOhP2aPAL1N332JtLZBINLOlMnM0WmEdkI2COpYHDAtBy1ehCZ2SBEwx73+XS49IUIuS8yXmHW0AEN/exB49F1rXm+9J0bn+Jz5s1eew95BWLfCxDLbJfOxz3yKPTFw0h3viI+27l49wWc/+1ncjHt+x12Jqogb5hmK8b8/9lGs6ehd2RngZ171R8zbfZQ0pfjnjylvcJuMAQIDXWiZWwKBDeCE7Z7WF5RibMWW3ERMhP05c7wbBNAQSEMhxkhRoFSXn1MmqOIeQAIqEUyZWmYCrAnszzugLZTbg8AjfjUddHnBj/3gI2k6Y5YKz/+DV7CZ5vzMT/40k2I0GQ70B3CBpWRSGvjgFR9injNN7Mg5EyVyZ/8uNDRcccUHKSnTti1DVibAK//wDSxb+AdH8AT8480bpu5zoRAUSim7J6yjIANOi9nRlVLeJg1gahEriZk6DNv0KbMZINoa2qyTmkzJc5yBYFA0k8Q5kJbEbsKODRAVE2XHnUnTsbAAIZBMcGnZYWDuEVK+9Z7JeqIUJCcawmgABhgmhjksbw8Cv/xrkdYw9pCkYyhK1L2UfmBQZZGW7OSBgQAIgxZSNkCZrq2THdBQo34zpnFCGcCygTtuhrsTwxpBIqjyr0+++63KBNdZ0PnABs4amZaBQKbD2Guw4cuj7l0eHe5ITnb0AJgjjOiblLog2E3eY8eJ3nAtU4wf/MHTmIaBj/zVhyie6Yrx2pe+nIEBDQ3JCsRAdsNEcJRgkRc9+xXk3vie77kXbmnM+RUzAw0UCme99vXs1xbseDI3EgQKHoErXvNy1tx4ywUXg0Lo5zzszMdUg/KePkRO+dEnswMMaAUbbAIs5Ov7CPAtYjk03SqYgrlUD3pTNx86Gg90bmx0QmjXkXad4AXr57g7026GDT2EyCIHctOg7rQ2ENwREyZth+eMCAiGC0zMGTCsCYAjcSAXv9EgMLrQ4FhYYygZV6HYQMAJ2lf3LwaiKNAKmBviIOIMRxBpOsIGsMcjPR/4i9dxgg3YEHjjuW/Btec/PPr7wAJ3PfOHfJt1nClw9WE7Zacs6UkMwL473A2Xgex/h9Mz7Wqkr4C5oh74kz/8I3pRREDLgErLLz7/OTTa8PSnPx33ChC5BBbF+MBHP8kAfBGkrtJVh3z6HRy2mbDgf7/jjSRX7vuIR2PApef+PsE3kWK8/vVvwdOCJz3xh+gE3n/+f4XYYEFIi23Qdb7n9Cd64XgG1nD+Xr5+DCAApWfWFNrNL9Bpy1r/D8xmM6Q/QDOdjL84hwrLXO/qKR3k1LLQddQzJRyHhoTbdXTTCXlIDE1A1REdiJ5Z9BmdbJBzBhFMhR4DcRyvP1dlDuzcdCRCJ3NOapxmuJrZZEYGFgQ0BrRs45OW7XSAISauiz2xFI6PgqdtWg8Uy8w9sjaFq5ebRwRzPqJB4JptcgeBadqmGc/E0DrDfIeJRFKf6XT1Xm7sLGghUQO3XMg+sD3fwswQcebzOV6Mxo1kkUXcYN6chKzfAXGndWPSdVguRFFCaAixQ0JH03Q0saUNx91kBFI8cGCAFGfMtSUBSmFBQ4p3YEgtk7XMpM0EyYQgtE1DE5Q8GEkKKtuUBax5JnLt18MRsM+VLTYofPDtv83MO/r9B9gsBdfAox/7w/iQefOb34y3gYWNoarfmAFkHBg0c8ajHkbJPRe/61IcyEPhL97xdtw7PvTxjzNIxxvf9WG2gAlwxUWvI+fMTt6iqJLFUQsMHvnLj36May0yZ5BaErqxayBLZkvgrt/3I5QScC9jnaFFCMy88L7zXoJa5rWv/zNIzv//oz+EpyVCIDQFpfDBP38RRSI74WTufvqPei1Z7cgxaQANEEZgtmn2EvJ+YMBjqbs1B7I7gwlqDS3QO9x4Nt6CRSLOxKdkGdBhQCTSSCQNhRCFjkx22U15DKCfMxVlYB80WotDKTGosWkJkebmXbIGMMXFKVZ/0U3xlafSghcYTBAClhLTGBDNmCaa1vGsFLoaeAIFr6fiTRrdbTgNjLF1cubKS/6UGLZo3AnDFln3Ej1S1Gg88RvPexHerfPKd36Q7FAkggcK68A1h92vynE+bRe0/ZL7f9tdiChRlSyC2jave+XZbOfItz/kP9ACH7joT+lsh6Hdy79+8GPIRRi8lox//ck/woYtmHd7+aWXvJpNGjLpVr2fEKdu3hO1AStAxFxpcQJLHOeDF7wBTdv84jOeRpw2WNnh1895IYUGHY1mrvu416k/RCGytHxseYBYlE5r2hYtEKRBuhlSdsCUICAlITaAlbr4QCEj5BsNV0wbhjTQANrU6H3oFwQCUR16I3ghjLs+urBmRkqZnEEap5SO6AmJAR8SyZwdQL6EvVFKj7ZGzj0qIF5TyqKBoThTgzgsmUiiwRFzWo1kSSQF9UIgVGNywPXY8wBTggcKD7r3t6N+HWYt77nysxSvnlYA8brMDrzi6T9F7rf5hVe8jm2g3MK5OANvgPt++53pitF6z6tfcRbEBu+mDJZpbKDzTC8tRSYQG+718MfT65T9O5tsRNjKYALZOxL/NB5ADCe5lf24JFwacGfmmZZKPsxAI2AGjcIvP/1HCHkTmZ7Ec85+FYUp2/61AYe+ZqbmFNoYyOKEJhJjxBWSB3qB7DBIy3XUBYjDJl3ZHG9Qx9Dtpq9BJohENLQ0GhARJmsTwkTpZM607LDWTig6Ya1tmeRNJsxp3Ii1asDVuXod+TLTsVwMp1RLtsK0mzIQSBroHVSVZKDSMhi4dzShZb69Uz9fv3YeIH7tDAD6XMjMmA8ZMaHPEBGMiNBQvK1u3BdsaYtOj6OH8fy/+VvNPuUAiaVMUHVaben7JR6cLC2TJjAMmxSNLFNiiHuY+wbz0KKS6Ci4QPEKTwR60j/5aSdUYlkCAovlEpiSPRCCYRQ0FIxMFCAG+uR4EzGB4uXYOQIi6opiZERrpKwV7CWGSCGSy/IG96Gy183ncCsDsUNKMg5z9mK84Tk/SiHwoFNPJWhDSQuSBPazwb95+L9ncGV9bUpjxhd2tijasGGJ//7C/4w7/Pizf5NNWnqGr8p7anTD8S3MQQVGrgqzact8MeCVtSa3aQ+Qg4EZjQviPqY7hgGptDcJ9Rul+mL/Ui1aCAgK9CUjwUgilLJAGmFAaJpCo5k+Q5J1ko0vwhIG5FyYdHV3ZB1uth7x5VzJq2tcxT8NDQ6EZYtqITUR+v627QEAb4G/+V/vw9W527+9Lxno6fAvOciaedSEm2MElLF4Q8GoxAsh7zJ9X/vcH6d1pbcFWQM/e/ZrWQB7gN/65R8Hbfjhs3+PHeB3nvbD7BsGXOCb/tkaJU3xoCTgR57xm1zDFNfDKvx14ayuolEosotvQzDI68D2rXjGDZ/FRMxLPvj+S4k0/Kt735fcKfT2VV2jr0m0EWqihnnAxyWqZ+SXaK2yoFgidA2OIUFwEobhYrTqFWETqR7GM8l3UATCpO6uGHYhW6xHBEzbSiAvS/BEXwJDyQiGec8S0GmiDRmPjmuhWI/RY5IpWk1QVjvaFbJykIR+Sw/WkHP1ilGtglKBm0K/bgMeoDvZ6efM2Oa/Pv+n0KQ85MH3B5S/uOASlp5IzV7O+bXXcU2O7JR/uOn7iN/i5C1iyGS7DnFG3N753Rf/Ml3ZRErioksvIyK84R0fZntVawhQSnXvPfCSc56JiJFRnv6MF9E5POsnH0dHw5pdS07btKHlO+58V66xlh9/1iuYAwvAIkwL/NyTHkksA4//gceRvcHbNe5z2uOwMCLWDkEqHtQTcdbGQtbVN/2MsteD79CQed+FryGUhk99+EqsRH7yGS/lap+BboB95QmpX50YoF+iklh32FMWWIGiheggtqBlgRZD+i+wpuFmKm5A/iIqS0oZdiPs7Bn1jA/bbDRLGus5jiUHrBZkEhEn41azjHlNytC2I/bXEdrjGKy6v2a5zZomSil4mLEswqANs87YATa1YS0oknomwD7bZqKZk2XJVk5spxHH87ayjOhRBxHoBJa6DXlyCy/MQIwQwMImUSY0y206OoobaH+LafBRdgQo5okE+GCIFmYIiCGaCUUg1ZRHpbuFhKpnwwf2AXuBdZZ0ZPZF2Jgogy3JlEr+kIrEu1TQJXtkIU6mqXaZC0zXyVKLSEUhdA3JelwEL0ZHQnygeM1WsMJMe+LqdO+d3Bs72wticGaxLk20AfGeoA2dCu7Vna/nwp5m5+bdsGstdmVAAoMOIInSVsMV84oa3RazgAc/+MFkKSQruDa4KEV0N7hvbc43qXiWNXovzG1JAqybIv2c//nK53D8/Au0lsAbBo1c1R9AWrByXV1FAXSB+fg4rmNYOB6iUqleP/+0swnjQz/iIXeHYc7dvuWOTMrxfPiT/0CWFvGBj3/ib3Ct4OwE44PvfB1NXhAEXFvMEvPtawk+JwxzrnjHb9CXhgd870/Rl0LWmujOzHjTa14I3nLqjz3NjUio9UI8GKhBdpwDFIFstWU5mPM99/y3lL6arksGH257BqBUerQ0QgyBIob1PSqCSqJxSApmTsM2IcB+qXCp9HPWgGa5ZJqNaEpBMYzOC/O+QIj1M6ShlzXw1QM1GKn+9viz2LQkB7cBMeiK0cWANx1FAqrK1HpynpPijJ0YGUYTGmRGI4mm9KS8oFGlDRPcneBOFKNr6q4nOEMxZpOWshwItsSC4AFcBHJGEawUpARiDR/J7mNAZpgUBjFi16FjfaB8lZz1V90DqFZ0f751gBhb7nSHkzAD1wmPOvUeaBf4xac9HfOBbem4x0Mfjxpc8SevYpYTnS/odIM+zfn8NVfjUcl9QcS5/NILsKLM4/H84ds/iSssBaL3rAEfOPf32NAT+M1X/jZFjBCEUhIqiWgZiHzbt34r4spd7/adBBtYNHu428N/mE7gtf/leayxYH3YwYrj7Yy2LGrWUQzTiMuYGObC+972agYPkPMIZhXe9EevYh730BVhSanVSsvsAy7+01eBCqf8uyeRBCYO61dvo2a00zXcE297zYtI2rIjGzzsR57qMAX+UW4TBmCjBwhBWQuRknuiF2JsUTWmvk05MLCWFyxtTtMGzJQ9wEb+R6InTAKb2YkhEN2x4vTa0c2EbAnxKUX3slQYpHrVtTAllAXHTdbI/dV0XIcMhmWni111t6GAGBvBSWkYvVXPjmQWwOAwTQP77Dpk2GG2NqUfNgmhwUQooVLM1H0s5yo5DXhxNhowjSyZUboWsU0Mp4tKnwtdFCw7IV9FCbUK2Dt0QKuB3C9hNqWIMLUFa3mBREfZxqT/ilLHvqoG0Aq16IOxXLk+nL4kfBjIQ4+2SmLA8hJaKEHZLpnoRmtGESMqlOIIijh02rCzAI/rdFFJeY6NoGEDdCxQIG8tibO2HjlB6ZpAKQXFaVxwAjnXPoA+rrFs99BbII6wrE46lsMMunWWyx3ariFbRG0s25YqKlLpLYp6BA1YSWCRfrFAesMl1iqgFWZAkyvFdU3X0BA5USoSeLyA9Ik2dCNt3cGVFCBpwOm+4rzBr44BhBq1Dg4XvPsiWp9wn/t+F23jaGgoDlGcRz/2sVjIfPSjH6U157p4HZRIpPCBD3+GNVvgahQCcSyQ9DrlP7z4NWwBV135NtbyNXxR1vnjt30/jcNnrngzbfkiwSf0/7iDLHa473d/N0jg7ne/OxrGuNAUp8FQpEnc7WE/wn6EKYESOgI933KXb+O4dA1NWaKhYZ4yf/j63wcT+p0lQevry+PxvGfPPogNDz/9oWCJfZOGM854BClMeOmfvh8H3v3m/8bevIXYgNNjacmTHvWdlFKxTJdaDRWMEBS8IC50QRD6kR19tBuAB8LIbHNfICjutTNXV9mMGOqKuY7hYgIygWXlzjcJLT0DQtKImBPcKEFqeqmCiCCuKBGjtl2VuIb6fiQbViA0HUgYkcQxwhzr8uIZJ5MqeIuJkzwzlNoUamaVK6iVmKhk8LHpq21Jo1EWFYooRUDyQKGAgFBIltDdzwdxAy+oB4olHCelRNd1pJTwMRh0d4o4EhQ1wcwrcUy4DRwBdq0U4HPA97/wzT6xzNte8Y2o7dDQIRIwHTBRAhkkkjRizQRXpXdjGWdoO+VJZ72Sa8d4wgFDq3uk4Zov7Md8wbydkWN9nG/6zocTMSbAx/78NZB6FotFvS0zwnjmAixj5JvP+GkMIdCgCm1JXPmu3yCbkPu/Y1MDiy847dACSthpKTrhFW94G1eP2MDKhN/xG8+gK3M+/9lPY65MXfEAC09MFZLB5z73f9lI1yFpIDQRd+f0009nGAaapmFjYwMDTjjpJBzjwx/5BI0GtlqjCZFkt4Uj4FBn4BWcKRjqeazVFYSEi9JaT/HAECLRC80IePjEGcj0wCCVGx6wkXQZaVFCcaJDZ9WztCGjKGEEX2PZwWMLumr10pqK7TqhmkZmCbSeKiAHpEVGPGMOQxCKFpDx3gOYNNVrhEgxI7pVoKgoYXBi45gGQq5VzRzjyvFUF+9CVK/3BKSUiDHuvi9EcK9ppa7IIea141hucwZQZAmc+eRzPI5B2ipD4HrerAAWJlgZeMKzXkkYMXwcjsP4+R86DQ0dv/racxkss2yc3ow9tuSTb/tDSjNw34f+GNeJEt1qEWj8hBACIYRdgYjVMdQEsNa5+C2/ByzR0jCJPcUH8EoXv/iidxE2lQUdr3jD+QC8/rdeShi2RkM2+tDyfT/3fPL4HDJ+BSr9a4hVgiZ7pmj92YrprlpZycMw8IlPfIJsBvp/UJx3v/s9UIx+diKqivltzAB2P2hyPGab7JR6nkGmtlTarjkI0JQlUSF5JLmhsWNNjC71TNIOjdRllQCxCJIdj9tMlks2854K3oxvVjww144iSrypg1MgLwtaAm1wgi6xRvDlWg3G3LB+DiUwTCb0QIhgw//ljsv95FAoNJjPMGC7E7oca1UxQJMblk2kiNPYksacYIDo9SqdQowRM6ONkZz6arBpQCXS9/2oa3QbNYCSwSxiNkK3HhHi6NINJOIOQy3aUgUZMkJhSEMlUsYpQylIAC8wyU4nQm+F2AU2pNBS8+mVp5nakuBWI7Drg1QOTa4KI2suhN6IQchLUPqqGOLgPoHpcWRtmQGSQVJDkXWS5LrTLRBDfcZcFBXBUJJ0uDleEpOmft+rUaQZ+QPswtfZMm0bWZihTYuI0LfrmAdKt48ht+PhNr/tGUDK1x58XL+h+z/sm0MCnZyP97bdxIaMDQdoJusMBSRMedu5b2W9v5okHY/7/seCJz5y7m/XiF219vgV+PSnP02MkZTS7jl7v/vdj5K3+ez5r8bMUAX3PYgI73vf+0CMQofS8+uvO58dlAbjnf/95UxJXPf5f2CQAl4wcRZNYLMAmke+gyOpYGzTAEWUuRn/7snPwb2BkA57zhUR1WXFElqpi9ioVbiPyoreuW16gC/Dd0AuNfWLE4K3tICVhIeOpbS4Z8x2EGnHl6aY1XJQ3/e4+26glUeYti66jjw8oRRDRAghYOY4BYmCp8o8ygh7gWjKJEZaDYScUasLVUJTGUq56g4VAK/sJFTxPEPHQNiJlOK4yq61++6RUNvIfRU1SgWD/in0uKOFEvZPw5Jk3d13+JUnPpK9y20sONLPaeKMZs+UZS6c/fvvZEth3eDFT/xeXLYwGalhIvQpISI8+tGPJsbIG97whoodjF9mxvbm1sFIe4Su27ZFzbj0vVcQvePSq5ZsBji5wM//wCOItsP97/vd+LCN+qrsZWzZQG6mPP5pv8O1QGDk9hFwG47Kd33USsQUd6SpLdRmuXb8xmkle8wX7NP6PvsRABqCU1xwq/p/mOPFwJwgOopAVsNYHQOrwGv136vvSymUwYkoSKAdY4rKNWgIRHywSj6VKvLgGmjDFEm1z08jZAayFFrtjlr/ehRa5YkOS8LIj18bcf0pcOGrn8uQE++54gpcJ7zolW9lOQZ9v/hTj2KaB04//fSaKYhz/J69WM688c/eREqJJzzhCbtHwG7oUWot4I1vfCMx1oaVO9/5zhUmHnrCdMrlH/wIS1Ny6HjV697CBPjx7z+VPVoDzCJQJNCFvXh2+slG7UJOhQc/+mH0OfCwJ/wsS5lhft3tKmE3b5L7Uck1GCp1h4sonRuWC0GESQzs9x2Gsc8gYLgKgwa8abCRH5zcwK1yEkR2g8DDQMsxFqjxgO/+bhaj6wKZJWFxHfu04zqMLWrDeGpn5JTBc8UvEBZpSasd3u/U1pBkrJVMmwZmVALqjt9+BNxCBbEwjcpaqenZZDLF3VgA/cYdWDZ7uC63mM0QgxAi2kDQGTbpmHYNUbsK29qAuVJMkBDIZjiB2EzIZkgI1eWPhlG8egMZwSJ3JxTBu8AQF/gYZGZg7pkh7qFMNhgsYaUhasCl4DEyhBlbe06gMGUpFT/QkL5OjgA9yWG7JutSqVziFdAofiNtz3Kyo/vHNhhjHeP83/kVptOO0570LK6RqvMTMNpYGwkrVUpIOkFE8bxDB1z81j+g8zmaEidNGlQD773sPcSg3Oc+92EYEk3T8Gd/9iZSyRR32hj59rvdjVQyqkojyrYuUFdiifzVB/4Ktcw17Qn8xp+cy2IsF68BU4OL/vj59AcGtNuLacMZP/pkNsfqj7pTBAYXPDpDhkDE2MA48sfBV6kYNCeyRPERuqwt3P1NtT37Dmulgj2DVv6jTiJLqSlSdEbKheLZ6IAYO+a5p2WB50Os2TJorilcEAY3cqMMXtiygW42YZEzcykQlFYDaTmMxJXAkBOugWmeklUpkumDgjaoG9kAAiEIVgJGzzIp7XQPNBPmyVgCWcDFd+n9GzjLDClALoCsgV93rMUAx3kgc/dv2kOTOzp37n/q95Bo+O03nIuTqb17q4/NiCx4+++9hD15k14ScdbSSuIvz3sHZsYv/dCD6XU6tpAbWZWX/MG57OTEd9z1rohvE134P5/8e3rg8v/9CVqrxZvT7ndPQuz4v9tVMs7W9rJ0R5qOsO9Eghvfd+pDwAt//defpKyqhQ4xwMc//nEGW/DSP76UFGErN1R14sK3fPMpHorT6Bb/348+m+CVHVw5hJVsEi1z3+/4JsSE0x/wQCQmzvrd/8EmGXzzGAwCZY55gRKZSKbxnk6vRWRad2RRom7jpZJ5NUBMoOlq2nQVnSjHxzuQSs8gkaKBYDDzHYIZgcIidJQRIYuyRKxnaQ07EkEzy/HvlQXt+oTlMjOI0rQNMpmyXC6ZTCaU2FByJokwabpaaQu+GxbtkFn2ib3NBAOuyw0ej4f8BQA+/alLdt23tHgwrU1pJWPuBDJ7gWnexAJ4ewCVmk6udRPm/dExiOIrGwSqElSYTKCULShDFX3wWrQRzxV3ByYG0wQnUHfb4A0uDTsMlKbSsxtZkvtNwujjCw0+EjIMGNwpFmhjV71JoRZb6DF3NhfCwDpDnLCQyBfnPaWZcc3OwEIiWVuSlZr3l3JYaDSLEe9mXEWs4OtsD/jixh/bIbhhORG8uv21lbC4QkzbtF7xhgCEfkntNzrWPEDJWIAH3v8+TNN+8IbTTzuV0m7wq//jMtSU5/3Hx9INm2RVvuuu/xLaCMv9qHaYGH/7ub9FTPjmf3ln3ITP/t1VuGwTQqBkw+Wg3u6HP/6ZKh/jjsSOpgm4J1wLyafc+7Qnsiw97bhXn/ui1yAOQYXBnA646zecQCyFJkqNWcQJMbKVjWf/t7dxgMg33/kBfOZv3n2TAZsXpVM462ceQSjOaac/DO8qj/+8t11IxDnztNMQMssv7idaYiuexEv/5FxfyBTsGJGKVRG8DHUaXzEWw5y1EBjywLQYA8amQttMaAu0saOooyFiRUjDgFglWpr1NEEhb2Pa492MTZ3i04BG6JBROwiKgRDABIkbDGmLCGyU2tFzfcUPHxc/Ak2Y0kXFhkUli7gz9E7QCWvAQKGxm27K+MZ/cYp//nNXMC/1+FlrJ2izl365zZrAdFCsKVVF3AUxpwkBWWH7YkfUA3xFLa+NU095wWcv/Z+s9Vfj1vD8X3kmg7a8/vLPcAAliqFe27df8BP/nmk8wL/6lm/Fi+NkNIZdMAZzLrv0AyxjYtmcwG+96WJyhKs+97eYBu74TXdCvCq6Swh4G4nFkWFgj8Nj7nlXigyIp0NOKSWlnuc+97kslwOf+MRfEwwe8rAHIaoEU87/iwsYDM562W8xZ0b3z7+bj3763bf8riR6o8pPP/FJiC3YyNvc5eQZQs9jH/lIAP7+81cRbOCLspdTnvBz9DR86SIYR6kHSDkjCDEqYRBSSUxipNCMOl9Cphl5OonYFNTCSBg1mhBAlCJCQsYW7mowXTet/44Xeg+oVczdHJpWwSAMPUVbyph7Ba91c5EIxUgpERrFh1rTb1BCrkxc0baSOsdKnIRAzDCRAbFbycIQIVmGaGgJNOqsySZDacYXbZTlQOz8y9YhOioNQNoIZjzzmc9kX96PEXn+c56JaGTPf/kNkkx59dv/1274kwJMXPj85z/Pcj6nVeFv//5zDBJ5+duuJI84fwEInyaRhAJ3/Gff7CLGDzz++wixxV14/R/+DwaFH/jBRxPEOZnEzz30oeRS+MTHP4mIcJe73KVy78Tw7AyLw117XZSV/EOocLRkPvOZKyAe5+RUf0ki2IEb7lqrO/lVr3mLl3Qtx0nhUxe+kkZnpL6nbSN3+MZvIGoixBOPPQOwIdG2DWYQRAkScBNEhZlEsuSxXj/y5TyjwHK5ABWyOaIN86GKJfTUHvtChtIccohPidqzMVtj8EIMLXEsmR/fTMm2RUmZIcbKHmqlRuid1MFQQLaBydpkpIePEnWHEDfrpADIEon0tN5joUb8ie5mU7h+GO/aofE1UknEth0JqQk01Jjl2CsGzTBTkqyxTaKJHXOd0oQpC50xWBVBTQQShYWug/cMXlACMTgHmMLGOkvCqBLajGSIgyVVCRGzniGDh8gyVxWIQTu2LRMk0IQpc51BSWzJDBq4jhlN2xBCIOeMu7PVrCEOO3G6y9zdamrzxU6c1MbTvIWXjowRSKiGm6XmjY3l1Zd4X481SwRtqgpYKRQtRwUO8FUKPk522Bwr9Tp+kO3uLrg+BUp3O2MdRcIGXg7c5L017ZqntMPzXvhSshRMAw877SEQIk996pNH9myka/dUyZhwE7tNDLNtRKrOkLtjBXTUGXzMox/HMu2wdSDjuSOGOS989tMxGig3rf2jnOTKAfYx8NmL/gjXhLqBK/M+oZrZbE7kLg9+3LEVBB6GjOx24YyVtesRwncpUJLBxwm+bqCC2833wrtJ1flnpanXUDxQhiUiUnF9Hatz6MhCvnED8N3KnxCbUEfL4LgIy6EnaERtWY3Uyq6a6c0lb04PpBrs6urYWxm5IqZVFOKY5QPYjenhXL8UWm7870q5RZTMpPYJnX/hO5Ao9LnhzIefwayd8LKX/TpmlZ0738mAjNy7G18qsZ0xFzfcjRgjH/nIR3aLT5TMC573y1CMKAJSD4JbAlgLodY+XFEvhxiNHfHc/6sHBX+NLksJgqBWd9W0idjQMwxD3cmiY0dwHR8bRRCz3T93v8bePlkJ2KuSkmFWew5lnClMHgjBcMt1jpEK/+JbH+A3nQ2u1NDA1WnbWmtQVSwIEqB4PoY9wFf5CmFGSTuc+bDH4FJnArzg2c8me+GiC8+vhDyTsUVn3G0xcvbZZx+O+btyxiMfRYyRX/qlX6q9g1rp4zKqmIhFKHUIFD7lW+5yLz79yUvk7/763TdtoF5l7f/Zne7qj/+Jp9Cqc86vvRDxHbpuioljcrsB/NMvF6BDrcO8p+RcU7nUIyXjZQU7VUTIXdBSyIstmqY5zACmGrHkxAxmlUvY0Vb5VhfEW+pMsAQ0fPqTl9zqgK3EffS6zbbNWbZTJAlRAm4J0aODGnibPALKiCSIjgyeoOSc0FiDycr8NZxUF7/KfWGW61iX1ReFPGS8KGa6yxoWEYI4IgE0jcrfDSqJb/22B/qt91SCzbraDRSPZ8vX6IOyM9lDr6s+//ZYTAO/Wuaqjre84IUvIcbIIx7+iHq2Suad559LiM5TnvKUWjks5Xr/q3LGGWfcwP77RaBr13jAKQ+sBZrdfWG7f15zzd8zDD1t2/HiX38hlFsrAQtxNf6hCj/X8FFgcK3Hk085koMjb2MewBHJN2Dwrr5yzrtp4PUgeqB2/rj7+FXz/rZtq0jk7s9XX7XHwN1pmoYQhWLLqn2uyp3vcsqt8gRGQwmBwYDQkFCKNlXMiDiC3bfHADdznVBHRkX4jrv9K2K7xhlnnIGIcM973HN0Y1UflDGwWi30quOnjpFTzjvvPErxUS2s4C687CW/ixWleJVkiTFy6qkPBuDid11KLtUgagNJGnu6l3z2Mx8COdHxAHxBAE5ov8EpS6yA40zjNu+75K14G/ju73koFOcAVuVgdA18R2D/7QZwS7seWdRu4kkg21Chlr4/zE0fnlvX6aAVAKo7tnYXQdCGnCvYoxoOMRTBvdD3/dg8YvTDgjpMLBGik3PBvNY0h2E/SAPMDtYA8iaRBVEi3awj7RREBpoQ2IjgbcPWPJMFsKNkbPPRbwB7XGQLkSl/eu6bwZV/fvI/J4TAvf/tvcglVw8g6SDK6HVy+HOe/SuEEDj77LMwM+5xj+9kMpmxXM750IevJGjDX37gI5QsYyWolozbttI7hyHTNA0HDnweUaNtlYsuvoTN/Vu8/GUvrdyCYiBTcOMHH/gdNLLg7Oe/FFNFZEGHMp22zOc9g3d82wPPIGtHsQ7YPOLv/+iPAWQCHjFbjh2/Ths6ggWsjLAtBXU/5HEMHQtJxcbhE6pMpnvJQ0BlUgszZqSc0VjlvcWhaZoxPpAxZTSapsNNKMXZOrAJGMWNVDISIMSeRhY0nghlSdtBF3parZ5ouRwgCFOtEHfRo8f5Hv1HgO/gQapQA7W+kEIVn7QoB6HXXHbVtUAwNzIGnnHPiAv9cpsmTgGhSK0nEGpAWdvCuSHKL16nhktkvlgg2pKtIM1kbGRxSkoEAfU5EzHKcj/TNmAEwqrWgBDdx0GYha/aGJJjxwD2OGHgsssvqYOfitN2M5ZpYKffAhPeeckF5DwQMB526imH6/+o0Ux0VPlQNMCHPnTlbgn2gssurXOExoaQnHPt2b8eTm9iaGzr1LMmcOb3Phoz49rrNhE3oiqvftXvETDufPId0LRN2N7CxRCPdaCEVIEIGyXqo1CN83Yg6KavRh0thW42pWjEYmBZelRBg4MWhjLgOgZxuxIwcdTfcQZJWFTQ2vKtwUATSJ1TnEePMQwD2cpuqboGR7b7ilwE0zByD5w8chVE68yjEALFYShLstdYRAHRgpdCgxFK1Q3pgJwNDdPbPcCNXyc7DPzys55FPyzYf90WSevixBhQZGTvCtO2Q6LQWpV/RZXnn/1CDiwXtJOWi979LmxwHvjQ0wglc9mlF1NS2d3ZqwmdJoxCD+x+H1ZaRiNkrOOgKzBKcR73uMexd7bOYr7JH/z+qwD4j098EhvB+a3f+T0mURFt+E8/8WMsU+JVv//fiOhu3dNKut0D3Ph1LZM2MV8MaJzWc7nUyWMyaucVHxepbWrRZtQB9ADJnXY6o4hgBdpmfZwOpqTiu4mP4ru4weEu/8ZSpXEklQOeaAJsrK0zDEvW19frHGmg27NOL8agzoCxIHEg9XTTKSU7FGMSxjjjKKkFHIUeINMPFbrNXqNtUanSqxJGaZeMSKBYDcIyUnV1RCl4lXcbe/5Fq/SqqNRaQW/4SnPUw00mwqvjYOUZqlSPMWlaSnFS6mmbhiEncoZWYWuIRJmR4zpLL2RXfLKXa3ro23WSOfNCRf+OEkrAUYcDtE3wnOBdF105CjAOZEmHLIaOhBB2Ub62bbn44ot3vcGqnHvJJZcAzimnnIqnxDnPO2skKCkXvvdycjbWwzpiPuqLgsaaHrofPCpW5Ca7CSLH5Zdfjjo842lPpuQBxQniZD+EFDVK49W+4aPnOuo8gJVDtANXo9hkhQhyUF5ztVPHmsBKdnWF5deK4CF0r1hH1zF2/7h7PV5C9Sz4qCU8ikcpupsRuNwKhWap3mp1r5WF1gEt6BLINTi1o+t9HyUGcIKjSzDhF37habu6uTcsrIy++BDHtar8nXnmmQCce+65h0jC1t+LbcCL8bxzfo3UD6SSueiSiwFlkifVs1g1Ghfl9NNPrwJTuyFSPVZWFPIbvzflQac/HFHjoj9/e9UdtCn4fjloO8PRtt+OliAwge2gODE2VeSr8nRrl44J7jrubg6rAKrqYULLqjpWCcMIEAlpqNW+VDKEQGza3fzfvYyS33WYhVkmex53/yEytiI3WPwY467cnKpiOsrfj0JlHCXc/9uAB6g0SxfjEd/3KMyESeiAqtfvYru738WYp51duTcOyeVF4EEPehBuga6bEnQCrlz4rgswM+5///vTNA3T6ZRT7ntfVITzz30HrbRYrri/meFSMD3036+dRCtDWAFO/dDTdR33u/f9UFWWi0RU5dJ3/gVmidvCFY8eRxRxN4olmlgFoBCIHvCVIoCDSTnkjOewsu+u7p+FOnzBhBAiMcwwMUKzhovQJ0FlQhqWtJOOknKlo4+yrzXwk93A090qs4iVN5cxhnBSyoRQFUgbiURilUYaqxRH+6VHzW3EBlWhkZa8NIrUI8Aou+SN1RHQ0I4I3cEdadS/SynVyRoqSIgUCyyXy2oQuYznfaZYIkatZWV1miZgYnRdV2Xj/GDWsUo/V/HAqowQY51Ukq0Wn1pp6JdbVb0kzm4THuAIpyRrjgxc/p73kwcI2tF1DduL/Uwn6zdqnybGvOxQlBFvr8Geo3iB97znvbtNKCusf2U8F154ISEERJRTTjkFFTj1AfcipZ6uaRFxYmwPo5StjOCwOsN4FT94BCnw3vdcTu5znYqGU+h5xjOfOiYQ6Xap2Bua30DbOFYSMUxqjo+P9fhbjhsOpmbj1C5tiKEjaAvekFKuo+WtNnx0XXcDmw8hjCXg+m8Nw7CbUh5EBm+Yu9XJHn743Vggdi0ihT4vqILxclQ1ghxVMYB4wzAMfOyjnxx3rXGPe9yTJqyPXbw3/uJ2c31V3AwrwrsuvhjxSIwtxXpUY0UTS9r1BGXkD6z+dDcuuOAC3AunP+Q0bi5Jr4TRg57AdRQLFEc4GI/s5osutedwtwFkhSma3O4BDvv4mnub1NqMq+1O/Lipy10IYXTzoSHGBtWqEzAMA0hBNGNWaJvDvYmZ1Y6hWBlA128cbdt2DCrtRuoDhonVez1s9MzoDUbE0rwjhhmqEVGlCtoYona7Bzgcbx/GySDgRESM8y85j7w0Hvmw771puLid0K41/Pl554EJKlPSYMSgPPCB96edBFIeuPSS96IWDnP7ooWcC5/85McQnLve+VsppXDppZeS80DbTmoquRrxhh5mBLI7h8h3A9EKBArqDa4GukCD4iXy1rdewCLt5wmPfXydDP4VnPZxDKSBStBR3asYyQc0NITJKL98Yx20AjHCsBhwi6hGcnZiUBoNNK2QfEnbTojajClelX4xc1RbQlsqU0iMkgZiVIacgOpB1CH7QZTx0HkCq5qBFTsMi9g9JmxkJqWChoBYoJM9JO/xQ0UubjeAlVMtLNMc4pQY6mC44kYOh2L5h4IwUIqMqVlgOWSCK8HALaFe1WJBIRWaUBE8IdNYwi3TNIKWCuJIAAqERrFciKGh4KiOnT1Wewh2ASCpmkKuZRwZW5/CRRnEd4dBVa2BxLDqJm4mRJ2Q+/23G8Dh53nm6mu+SPKIS63sGcqfX3R+XcyRrKGqEGrrVsljIKeBEBpkGDjtQadCUC66+EKSQ6ctjWiVZ5Mwoo09SkEL/PFrXgMqnP/uy2jalssuu4wSAlEDn/rbv8EF7nSnO1FKqZDvCP5UIQkY0nBYHGCiLErZDRRre5mx96TjKcV47tnnEEPHc37pKY4WKBvANfJ1bwCIYFZwrYs9WEG1qmquzl2TGmiF8ftcBGjAKi4w0VAHNxRQaWlQvBQ6FdQqIVMUyAOuiWKMqF7AMIaScJU6Fj5AIhNDJFnC3FCp9YY01IwCDIkBc6OMM4IYq4dWKkBUh0lBkZ7SKEuEpgBawAbg9u7gG0TZfgOM6uARUGv0qwpfvImE6mCUraqE4Kg3IBXlk7AaR3cweLvyyivpU+be9743ZRwu8Zf/6wN0XcdVV13FMAzc8573pG3bsfCTDvFegZwH3v++yxEJqDghgkjByONY+SoX4VJGsWxFXYD2qKgMH3kDcN119exW4MJh5rAKwnZdrvsNMMxDq8SmBci4BrAOtFQU31Zn9OpzhCY0pCEzmUxYDj2TdkrTdOScyTkTQqBt290Ss/tBWRnVijuINFVkwudkW6Bau47qs8VKZZDayaQjTG3ko4IbcGQNQOr+WKFtcti6yiG5+6r4c7AMXBe9oMi4ozgoNCVVbhbVyh/xUhVDVt/vlnXy7mKW4mgRch7GgO9gz4GV+v+pNpWONmI6NiqU4Fp3fBjrBHUI4cggqtmMuiFScFGcWC3269MA9nkdfqg8/azn4uqkUaETV9zCDVgXIhxyHEDbRuZb2zz0IQ8mIoSRiFNGCbYKEgfEIiLDOIx5SrFIKTsVqw9KLsZiscBD5Rl6qSNo+n5Rf0fBLHP55e9HaMDDLjf4hqGMUJLV1rN+ToyVl+DquBoNDak4z37Ry2rXkRd+5elPHk3+WFMJu4XETyj4apG1TtYQEXxXzetwCtahNXgRwfJQswUXsshBkEYbXHTU46qzN8UVCQ2Wnai1ENS0U7LPgB6VFpPachaaOnDShaoPFAJll0l8y6CpiJDLgIiNmEMEj7goeeUtVrHKUaIVewQMQA/j/NUzVUfsP+5yaA6lha1YN6UUxIwHPfBBpFTRO5GwS9iUcQqFe9nF5ys02xMiXHDhubikcQxrFXh49lN/FoBfefnL3cxoQuT+97sfjUbefdmlSGirZxrHgdvNgNoVog484IEPJGiDMOGC8y/BNBCZVMYRcaxgpq9TA9AGpIVRtSs0LVYEM6X4wZr79Ys/Kxy/bVrKkIga65wAFTIZB6Iao4gX4tXMGHe9MYI5hPr5fiNViTHQi1L7BF1qibm4EQSSZaIoN15FV9o2kvOq+FQ9XQihEkRCGCXwVilP5GggZX/tDeAQDcFfe+E5XtLAC371RXho6tg2seqSDykIrca5nvnQh9Jowxc+9Q/E2LIxmdVGTVEWwwKTgw1dxYQewTwgRccegBaVvo612T1t1hwGlttbJBfK4HzgsisA4TFnPIbF0HPlBz9MnwZG2bHd4+BQtVNxQ3RSj7gs2FAwW3LBeefiLjz84Q+lWKmqY9Sil6jih2evX19ZQFkabRNoqRLtRQI9dnjKhxFjVe9aScPU2X5ALkR1CgaW8GhjB3Ekj7GAi4AMRC+YZgJh3H0r9zLm6uZEUaJ2iAeiB0JWJkTycoFYqbSyMGLH109Bx9jFXUjJEWloGmii49koeUHQQBjbQmvlE7AjW5A9wuXgCYMHcoIy9BQKW8OSEAJhTPm6riWlYRXX10UdGbwrVm4bIlHr7ldXIBBiR18y0YWOrmIARShMRmWP1RY4DsIeSorkRaId1UQyzpDrxPG2bWgmHZNmclgP4fWv1A9M2g6sMCwXDMsesYBSA0G0ziKaaKTPAC00+458Jn7krxMcroFJx9Oe9Tz27VnnvPPOI8aWU045hUKhbSNDHvDiTPKESTPBC6COBWNzcYBB44j315p8PzhrE+cFz3oaKuuY3YyyV9jr+AHwwItf9JskAloEvPBd9/pOZmsTdrauI06mY+/vIbtodRRoxRre9KY3jXoDxoknHk8uA02zgZXMi856xtjM0nFrlcaOYQ+w64cJXQt5oGsqGKNimA3kPIArQypjZc5vVAmsmrPtuuRgwkQnqM3q5NJwSzSzSiOLYUrQrnbvSm3iLO4UM9rZhCLVa/tB4g9lrGOUUnaHU69oaLY7izAT1cjZsRKoUwaP/HXUERV1Y2+lYWqN7B/+8EeisQ5ouNvd7oa4cly7gXpV3DYKicR2v4Vr4dfOen6V37MMoalQsH+pWjwnOix48a+9mMUy4bNIFkPED9ENYHfmQAgBdTj5+JPp+563v/3tuz8/9dQHk5Y9zz/rF8ECR1tv4FHXHi4imCdUZ5QcxxjNRvkXuRE9v7H0uqJ2FUOs7t7QJOrMgi/1WgIBIRKjgmewSk8XK6jVPymZto0VMRQj50zbtocZSCWYyqhhdPRdR11zaNncL8Audeqid33Al8N1QOEzn/obMGGj3VOjeRNcDI+OhYIFB81VIKpsUJbXyT+tH6+ezU97xlnetj1DPlAHYa8YSnLQdzbra9z/AQ+oEnR0hBB45DghDODaa6+ttQtvuBUtprcbwA0MYlFlYcwLzoBpRygCKeHtKAkvRlEjRyBESqpNIl/+1TAM27XAs7vyYaQEOhactFxiGihuqCfUYBYaEv04Uh6KBEziqj/gdgP4knAjF4JEZOg5IQ/M+zmzdSMGWBYj0JClRdoZwTLkKc4E2jUYvszp3MHBIs6stnlJgLGsi9d2cwF02dM0ERig9MAckYHoxlpeEDzR+QJQ+ts9wJeYH8wPIGyxBvzMo/8NXow1bQgO7//gXxGbjrnO+J0/eTv74wRsKbAFw9VfAffz93IjCct4DVDqyXDphZf5tOl52Qt+hjIkOPBhGs20acZ6SfQ5clKA7MpVZrcbwJfkAWRCZoviUGRBCBBTQM2ZiWFlTvG1OmSmHJl7LMHovbD0GR56CBnIhOJIKkxRoq1o5rd7gFt5rTv0vPolP020LdoyZ9J/EbcIEqpL9pHYITYOnTpCt5qWkoDnPvscz4NzzoufUvsETAkOZcT8TfQGCie3p4E3ef5CDJlm+Edm6QvM2GJIc6RVkHRQsQPbHUB5pB9nPjR1LsCq9UwTORTEa5XyaEwEj1oP0LFNsHqDiqMSCe065nJI+10t7xba8eUe4V5XIuqFQAssx8KUomSiM5JCbzeAg0lW2OMuS0KpUgqDAFaYYFzxP88hWmXOtPGO9Evnwx/+K7ooWGohGPe8+7dTHL7YnET80z+nl+GIbjOjp9GxmyjqLiStLvzqU/8TQxCecs4r/QBQmOJHcFLIUWEATqEw1PzdGyYBQja0QCICieCZYUhM104gheNHidYGXAlqddDjLs5/ZJ1sg5BLpp00pLxdO4ekch6NhqTKkvrfVTR2ccQ9wBGwwH2OLBB3QkiUIhBgUoQ1Cu8991dp3PnglR9DvWoCLkNkEY7nPz3j5aPU3sFREcLYYqFa6/w+HLFdNaXxrlX+8srzwPYz7QPNvBCswtSDRu52ypn0gMUJKS/JdED/9UUKxSscUmc+N5gJJpnk0HtDEiGpjnq9NYBaLjJKZMhUzpfLbtYn7uCG+4wjKcVWYqQvGclQ5pm26UAygw64RpZp5ddA84oZ6UeUHR6PjKM8GKwVBpyGASMHuM+jn4ZCHbLEKNIk9ftykPp/Q2zG4UjP3xlKJnpiSgQiMw+8+NdfgRbhF57xdCat8YNn3pvimTCb8Lxn/jJzCdzlux/m20yh3QfD5+UYNwDHx+oeK4zdvc79MNj2hjAutbpSJGPSUNgArj3KYauAYDQWmIYZYVkIRRANxBhwg6b0tArDzrVoWRBDNy5ChqEc+x5Auo1RsLli6ubd9bbyCtBzihrQgXTQrEE6ug2gnW7gi2tITcswdOyZNezohKywCB3JEjvS0cSGIXckmeIyHR3a0cESvv36snbTHg9Eb1VG3KeKzUkVGNr9ilFr75rgMsGZVJEz2OPHvAc4lq8sdVy9We1gjqPApaiSS8YRgiolW1UyMyEOjgZjYX5EluP/AWYceYRWcg3VAAAAAElFTkSuQmCC",
    "wocksmahoraga": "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",
    "wocksgojo": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAAudklEQVR42u29eZilV1Xv/1lr7/c951RVdyedAUKABDACBoIDDswK+LuoCDLIjTiACgTjwEWQC4gg6BUM6s+L0+WCoDggToDMCF5FDeCjF+QaIDeAIBrSCZ2equqc9917r3X/2O85Vd1dnQTSY9L7ec5zuqqrTp2z99pr/K7vEk6vLdcLX/wnjju/8HNPEoDfffWHPLoBIAQ6L/zgjzxQTvXPqaePeusl5gTTzd8ghICIoBixDbeNz3l7PeCXveSdLm78zMsefdAe/PxL3+KRwqwrJFVi05BS4imPexzWdzRNw3vf/R5cIIXASAKKYSh792ZolRe89FGnzL7G26sANBaQreQ/FUZqJFGKBLqupxHBzNC2IYmisaHVSCwZD45giAekaZiVfErtw+1WANwB3/j4v/Dit3rwnu//gcejGX7z9X9EH4ynPPW7aQRsX0ENwHn4tz4cLY44ZFU+8FfvxxGe/7JHnnIa9XYrAKhhxRZfWr/GZNygAYJCO1IERQWg4JoxV8Bwh6LgKCYZFzBPp32Ak3n9whVv9t7gZ5//OAF4xcvf5vQ9utyQrfCd3/IIGgEa8NSz3oE0gaWlFs8ZyYL6xoZ1IvQAkvm7//W3mBlTCo4S3NB2xE89+9FyWgOcJKuUNRpd2lAAIaEjo5SOIIZrIjl4hkChGcd628usBkti9eHzqyOIQQlKDhlRkJSIEimWKNlPm4CTaY1Dg6jyilf+uedSeOQjvoXiCTzUWy3VeROPFFHEAYxSHNwpJiACVLPhCIgTVXnQQx6CmdFqQATe/d73nDLx9e1IAxQazahDxHEvFBxwgh85PeLuIEpGKVKFQsQRd4SAuhMEQlDcnFRKdSJO+wAn17rilW/ypml46EMfCgizvqeNYbj1sBQjCmQznHLY72dXbKvtUpi4AcoMITk0Qeiz8c//fDXmgR95+jfJaQ1wosM+dQ6sH8DM6LvC0tISJXe4AGKICAHHBi9/ER3czNEFh0YUd8dLQVXxAlECVgp5U6RxWgBOpAlILUtxRPRIbBVP/WDTHbyq7HrDFWNDAub/MgTfwrKLGz78lKpS3CAE+pQJsSWVkzs8vN2lgv/bK//MVQoP++YH00oLrghGI4I4VSMMjp5s0gQ9MvwfmFWN4e4sNy1NSbgEVs1I2fi7v/8As9540QuedDoMPNlWW3osJ1akwYvjUm9o2HzlJYNVk4BJTfVqi7nWpE9x2nFLSZnpdMqobRAETdBICx0shfFpJ/BkWr/8kt9zd+M7v/M7UVVEFLOECYTo5FJADBMn4OS1Ka3WWx5CgLiMEzEx1BUT4zPXfIbsma/8iq8g0PL+v/7gkC0EYoM3DaaBH7v85C0b337KwdKRyzpOR4iFYusUS0TRqtIBG3S+mdUkUE7EqKTUDa9hKCDqlJQQrV6BiJCt4O6IK24GuaBNRGM4rQFO5HrFi9/rWmZ81+MehKrylre8BRHhMY95DFYSb3/n2yg4j3nMo/FBAESc973jHYyAhz38WxARpNmOy8H5AVWllMKb3/xm2maJ0fgM8Iaun6Kh4b+86ORPBd/mNUC2gojQxAheaKKCO0FBtCAUxDOqgohQynCTBydvfsib19wJzDnTti2j0Qgzq6GgO2JO3/enfYCTaf3WFa9xpwqDSqRPM1SaegtCw/61dUQj3/Vd30Upib9617tozDCp4d2DHvaohQaoPoRw5ZVXbmgDaVmfOnhT8woaCdtWKCHwo5edTgSdFKtpGsxqGbhtW8xyTdxQbX69xYckekLYUgMw2P7NJqFqjSFs7Hu2x4gUP60BTqb1ql/8n94GePNb/5wRIy78yq+gWRrzkAc9Elfnk5/6JKFXHvvt34amjp96znMJIXCXe9yTkoHxCve9330YFUMcSiz8xm+8FvGOH3z6i5gIrOZCCM7lz3vU6TzAybbGsdprA6Z5laYV0nrHWAo5GU1X8OD0ecpIFRqlywlrJpQmQDHGOVOCkAkEswoiIeBamOUZGafz9pTYj9udAOzatY8QAu/727+hYYWX/fxvMAkNv/Wqn2Qc4bLLn4Fk4/W/9gJSP+PlL3omzShwj/s9kFQKDcYfvPhnmY2UsHQmyeCOowOYBtZSosiIF7zgNCj0pF2dNFACISyRS09oFEkNMeyjkYZWpmickFNHCAGNNTIgBGIMUDIzE1IvpCUlhJ4QphAaNDqWyqmVHuF2ujSc417W+PAH/olRv4KV/8Vy3IaoQii4CQXHzCilMF5XKKCjhivf+g4y8PZ/+DBpssI/fPBKDOGGRbXgFNqH26sAmM2re4EikRC03na36rkXIyK0KKE4o1TY4ZHQO9ZO8DCmb5fIqaMAmeaU3IfbISp4p0OP+H5CmPGaX3ohk+UVHv2Nd8BTz92/8l5oK6gPOEBXJmLACqUU1AriiR7lff/wIWIYUwgkDJFt7gSgLH4XD8DegzTDY3/6DR7bM/izlzzmMI3xxBf/kXcJ3vbyS+W0AByLFVZR7zEDK0IzMrB9jOw8elpGQQjZhtLwxrMbQ+lYKFnQyYSEMrMesAoK5QAyt6seQTKuI+wQt0BlG2th6yhhb2jYLkfGEKzc6Z6+eu3VR004brM+QFw5z62fYX0FfQiCyBSRKWoRx2lxCkYA3vjC72NmRm4bQimcddZZiAj3ute9KKXwgb/8CNFG9CXzvne9l6ko7//XfyUPYBAThaVtJAn0B3bXfW2CYwV8XDOEfuCI+/2kn/l9n7UT0mSJ0WrPW372sac1wK2S7LSbkRaKGipOKKAu4FAxPE5Wpw8CyVmzCgMfl4CIEiziXrDOa6UwOZ1lGI/omoCFQFGnKRUP1FP/Vq/OGXc73/f+638IWQi0qAdMOm4qPtg1PocoM0hTlvz4uWa3LQ2gFzi2hxATF971DnhpyRRMe/bu6hEySIfTENuGSMSZgTf0e3dRgPf93q8SUiHGhpwT73vf+0mp5/Vv+yvWS6BZniBdR+uR9ckSxQDJFFH27Nl9s/v50Pt+o7/qpc8jNNPacWyRtXaFpzzrFaw3Y77+kd/P+mjCZPWLtNLyh7/+DDmtAW7xWkNkjZLL4mAUQ7zBZVaVtTQEbUjFQRX1iGEcQJlgrJeGJbSmfWnoMsRmiVWUWRvxnFDVAS3UIxKAWjm8ufX1X3mx+3QfO/QAo34PGSeaM7EJ5/FF9qSdMJ0N2cUx/XHAk96mwkDRDqiFHtnUxCHUGr+IIATMjICQPSMSECr2HwFZ2k4XlRSULio+aln1Um08WgEfKGWBDbDF37m5tcIqS3kXZpmZLNOXhkJgmluEPbS5p4nQzxKpcFz6C24TJmB85p1c0z7Ou8O5C5k+uIKniIw2PrQIu3fvhqCcfcaZlNTzb//+b5j3RCCjw+tYbf4IMB4f7LWLyIIwAmqj6L69N97kfv7Gcy71Hd0B3vCOf2I9rPC7VzyPia8hTSTYlGubu3P/p7+Rlp5HP/4x5AGT4Lnwlv/xTDltAo4kxb2htgPJDRaO3J/fti1939d4XhWjYkBjjJhnUCG7E3zzrbYa1nt7UJ4v51yxgrdg3euuFzhpjVQm9KGQ+/1MxgIaWPdtaJcZj0Z4v8p54d/Z32WyFUJoyDjaHLtjOrUFIG5zbJUo+0EjJSjCkatwpRR2796NmbFz506CwryH88IL70zUhutv2IOTFhDx+fMcAwAVEKKq7Nu37xbdyud/35O5o3dc8cY/o10e85pfu4KJ9vzQs3+KddnB2W3iF3/+edzZ1/jwf38i18v5fPXjniwAj7/8f7rqsVPUp7YPUBzxMXhL7dufHPmDagV/znP7c/Vdv1eBIYphfQdWoV2bnw8VpFvi9M1Xv23E3rEhFNZmzrpsY600mAsTLax2B9iGMs0zVptl4ibNElUO6k84rQEAIbpitKxSRFCcZIUQK45/q8PZdd11iy4f1aGVCyEKCApEMnDu+ecBeeEDrK1NMctMp93iddfX12/6Si4te9xkLy5/2S8B8A13visTyzzrWS9BAvzWr/wKS7afQCKVQhxFlvMUD5uORQNB9bQGOPRNO0IXAr1GkkdUlqDEBTDz8GUIttHnLxsq3Rly9vPHwglUVCOgG4BPuXl1HF1Q8cMeTd5NdsObBiGRyLhmGu1o45lMmVAEZmHDYZ2WwJTutAbYvLafuVw9ewx148yz7kAqmRtu+Dx2hIqsaFiEPY4OajwPfYFKjBFxrT/h44UGaHSF8UToZp+vuf1boPolJ1wP/7m///wa2Z1Xv+CpjPONPOa/vJyZjJC0l5d+36OxkXHxvb8WuIZvvff5vlbgbb/xlNOJoMO8eR+TSsabDBSSOa6j2rHDBqT74LDNF9Bt0eoougiKAPXm+3w7JC+iAI0smj9vuYbyBThUB/VdNYihlnDLuFVhK0RGzRlEqcmnGJZJXptUm+bYl5hPKQFYPuNsX9bC21/7AsZhTOwSSZXHPeM57A0r7Dz3rIVVu/766w/63fX1dUSEpaXxpuqcVtj35vN1rUmho7RyzqysrKCq3LhnHYLwzJe/Dg1w1vnnUaKxc3YA00Isgfe+9y/YN9rJX37i86eLQYeuUXGWihKLEPIaRZvBlish95QcUHFEnKgNJYOL13Lu0OQBtcETV4KEGj1sjvmH1/ty1vl3uaPjzvVf2ANBUTJGppRCik70FrKTJWB5ikvDWJRVWaYnIs0KaXkN8tJxdKiP0Xros9/iaRL54C/cmvaoxhk3nL0ypsmBX3z+dxHTEve9z51r753U8G+Xb8fbZb7t8d9LX+a5X1CrgbwLBI2Ljh7zwJlnnF01wvK4CoNu2P2tBODGGzd8gAMHDi7rXnDhnfxzn71Wdp55njs907UZRaZEUwotDQ29JF713B9iKU9Rb3AJPO2K19NrrCar7DshWdljFgU00jK5ldwILQnp1imieFln2WBbgDwtRBsNRI+RNrSUWU8oEBHUBfGAU5s1MR00wBANiDD4hId49XoTjyOvz3322iEfPMNlP8V8cCSNLAmzVZQekREWJqQmUrwnojS+hHPiIOTHzAQ4keLGI5772w7O+3/paV+ShF9814v8Ta/6aUY4q2RyLnz+qg+RYyE0EZGKzkGEd77znZQQ+cqLzofilNBw1TWfQ0UJYYQXY2mpXTh2omP279+PSjv0/jnbty0N9p8FYwjAnj17DhISEWFlZcXn3ysGUVvwzIG1VTSMSHlVAMJoxcfa8c0XfxUTXabt9hGCkrKw1EZgRnJBy+SI5aS3v/lPfTTLvOznf46SjSuv/oScEgKATukFKCuk5kuHSm/nRsb9HmJJLMcRU3NElpnmnqiC5ymogCtqic5mFF+nCYaxDBIoXihlethHNZtTwoGKYJSaI2Dw/mVzBjEdlAaG2i42jyhi43iZUVjHRcmb4FySCiEmRv0BlktiFAIzAmFlhWm/tx56UCJWTddWOaXuRlZCoCl7GY+PfkrwqNud73/Rr3rpM/d+8MOJufCu93+YWev8w///4wLw8Kf/nEcd8d5XP2/xtx9/yVc7UpAkaAMvevGz2Ra3oWvXImMheEMnPRNrsVZ4x7vexyS2g/umvOHtH2A19Vzz79exqqDNWaSugjOCjn08ikjYdIjSYFZTrLNujVIKK8tnDhrCh22p/sBZZ51DCIKzERrOu4jX1tZwF/btv4GclCNRSp2hZ3owY419LEd4xX/9Ce7AHn769e9hrT2H7aPCsy59KNHOZvf+vSzFJe7/sIcQ+xkfvfIdGA0PfMiDaYty4aUvgNKAf05OSg3Qe4eHyNj34q1C7FjKG+I9apZYGzSs3uH+brv+UXbkNTxMUTPybMwOXyNMExZaLCslRKIpSQzrlW06xosTNZBTh3XGKAR6lBDGZN+oCGqcUcrkoPw6XlABc6OUCvBAts62xWbI+2/KK8wzgiEEivdUmuAJsLbla+xlQmj3oQl2A+O4j9wXPEDUGba+n7P6NYoWPK0T0l7O6XZV0zNLBMmM+gGIkqeY9rifZCbgCT/5O24ifP0DLoAUeO4zfrBq1N2fqpJ61v2d3f8o7/rN5wxff53brn8UgNd//JqFND/g3l/nbmNmISDSMcoQhwMtqogbWQ134bm//gZmQA8kGZR3Wj/ofaUeMnnLAQ8hBJaXl1FVzj777C0/1+7du+m67rDS77yQ1DSjyhrKTfAB2LVSeiomMMPTXvqHvkzirIsuIqXEZjahCy+8EM8bHAUXXHABIQRijId1KZ9UUYAJZFPUdJAqZzQcq57zdd4cuv+7/0mac+9/mBx/8BP/JO6F6IlJrhw+XTT6UFE40ah9+h7ogAM0FBrM4xGNnB8BjjnPFs43e6tHSokQwqIW4O6LqmL95VSpZcItnxPQacsehWkpIIdHADHGheO5VVbzpHQCC85EhJ/8wR+G2PJVX3M/pMCbfurVzmBZTWqKXICn/tBTcNvFP23xWnf/z5fJgy7+Jv/Dl/woxVeJ2QgSefdfv582NvzEq34PgP0gkMg3HY4IGKurqw4wmUwOus3zjd6/f/8mJ9GYzWbVpPU9IQTatj3MBMxmMyzvqHDvL4UHwNbEgS98fo+3aQ/7Ngnj5z73OUax4YK73w135x73uAeqyrve9R5Go9HJnQeQCKQEXY8hTIuzo+xmR9nDGWUPO8oedtgeziy72Z5uYCerXHLnO225c39/1YckayQQaCQQPRBVmKbMLMK+L+Otz+32lmcy3GozW9z4+W080g3MOTPtZl/+pcnQyai6l2aLMnVKiVLKQuV3XcdkMiHnfPJqABCSJzTqgnGzXV4iS0G9DFW46ktlQJqIujAOR7450W4k6hI3BliSli40SFyiyxNgiepSfelCsNWBbo715+p9njk8tCgzfw0RQUdK+XJlQCNuFZXcjbej1tI23WB2GkzAi6Ma2U9ARksURmxiNTzxYeCjnvsaDz4hqiG+zjteewUp9PzSa16HqfDOZ3wHTdNw2WWXLSTaBL7p/l9PK9uw1vjpn3gmB9rzePM/f/Sg9/OUe9/FVZXXX/Ufw3yfhOsy2Jp8GQfvqsrS0tKWArCI62NcVPAO/f9D14EDB0C3gR249SFZg2/LgV+7/FKKBFas0GF828MeTtcqd3vSM8mp4DfLXnycNcCyOyOmSNqLS8N2U8wazk2CRiFGI6U1RBIipSZuUJZG0Hd7KDngcYWwhZe+tz2H1gXki7gL0A6AjS8jM7nJgdvqgDeDPbYSkDkMfI4TLG4DlPwoWdG0g0TB2wkK7C8Na24cWNrB1DpSivXzHyHUPOGJoBVa76Xn/7z1bSDOc/7r81Ar/KdH3BdR56qrrqKUVKtxKJc/7WlIUIyGl7741XRB+fAXpjgBkUQODftuvOaovb8zzzzzJr20m6N1S6HBRRZpovkzNiEduFaO4okMvWix9im4EQWS28kNC7fQMyoQDQQj9h2NRKw0KPXWpTRn5XJECyW25KQcaCaspUQK8+LsdtZv/NhJ1bPgwjAw4pDzCkc5RPPtiHf1ojg4geQAqyd3GBhLVZNvfce7iTFTFKI0vO51b0IVvvb+96Jpl/nhpz0FEeHpT3k+XdNQwojr9E7MVDmw5zNH/dBDnLjZ9NhJhnTI2Tud4viePUfh/e+X40ksd9TCwKluI2pgpoJZi/iY3oT1MGHNIhaWMR8T4hlo2IZFKg8vQvFMkWPDru02pSEsPqqjiEywMoBBJFfAyCaQaPD6kE3Pcy3gxFpLcKkFpy7jfcLLqcEKdsyLQYeuR/zY//BJEN7+3y87QSpdHRp+/Hk/W4c7aMXn/95rX4UUWQhG32+kkO2Qa2FADm31v6VgyQhxhcue8RMESbz6d19JSS1l942nB0ceniFsMDmByLOBqsU0bjRYaGZqxliHBlLXxaEbVHqYoRpYm0KtbpUr0BOalhgacKHkljQ9dQdJ3/ZZwiS4Ujj73J2kMuHFL3sliZbgGcRr0spbPn7V1UOruBJDhX4ZsLpana/967sGYWq4y13ugvkav/3a32TUBpIltDj5QA/SgK2e5gk8WZYScC90XT2bYh2ugYLg0mMoioMmsIKirOeKOFJVPFQIOlYDWAkwjkpvSlAnd0YMYwKGhEzK66c1wEki2k5W7nXPe1DyhP0l4OoYTnEZiCMUvI6E9VwWo2HFew4cqBPGtm/fjjaR/esHat7CE+Nxi7sQY0vQzK4vfBZPGSm12uU2gdDCCQJ6ntYAACWgBMzG6ChQplByLfSoe42zN0HAA6kOkNRQB0XmvCgeeTGCgJdECJUkQoeexEYbbMbwejpMnUpg+bQGOF7rla95u88mHT/zA/+5pujChEsvfxZZIQYgFbY3S6gqf/zHf7xR+BkcxOAg/YwGZfeevSiy+JkzzjgDd+e63deC1lSyxIoJvOMd74ghPPGxj8VCIMURPhRqVOC1V7x8eIdrp+cFHNPLnhyPOswB7vECImM0FKxkRjq+2eZOl/m0QMNlPid4/n0HFdw3qoRzTJaqksxJuceblSFqALUEulYVTD6tAY7Nas91+h6aStj0zJ94FlNXioxZw2jGziUX3YeYGyZNJsZIztXD/+QnPznw/dTU9a5//yxR4N3vfjez1C8mg82fc3dwrSCOWp761KeSy4xJHJOloWtXKKqoG5jTaocZ/Pav/Dp4QBUsZuj2yGkNcDRWvw/oIMPIYV+G4tBEZ+Jgq07D0IQRW3KuQjAv/JjZMAXckMbprWfV1lCVzc1ilVyityE/UEEi/XQAAXidFlqsLFrOBYN2xP4ZrEgDsh/xTNRAKgU/rQFupdSOz3IvziO+4z9R4jbOvfNORmr0cibZp6hGvuqrvmrjQ7qxfSuShcH+JzX++i//AoLz1j94I2CMtp1BcSMfWAU3NG7HFESNbUs7UEvs3XsdSOSZP/pssgbOv9d9KBIRrNLKuNO4EEjgypV/+wGkm/KuN79leAMnPl9wShJESOkZtQlrIqsl43GJA52QuimYkPtUSRoQogtx4PErw2P+7yyOW6WOiFGpBMKCuIOl+txU0ugaMdTm0UJBYlOxABoo1MbTWsndGDsbEExqNrRIoC/OaHl7BfRIf1oDfOnrLIfED1/+Y5Qo6LjlQN8TbIk87bnf/e5NaCqmLqiCyEbtfkvghhMtkLXw0z/+Q2CF8845j7bZxrXX30BKPU/4nksJAn/2ljfVyaIYeKBtljj7rLOYTqesre1D2wkveMl/q8zD8+hiwB/O/3LupiyNxsymB1gatzzn2S8k6DLSOHnfNSfkLE4pH0DYj0uiG7dMTYkzQ1Sxzgg+IroguTCSMAAQBzsubCJ23PyCtvH9nMCdGFvMAyUL6JimWSaLQxzhpUNF8CD0JWMyJk6Usrqbvl9b3Cd1x70QNQzTROufmLQj3J1mskLCIAoiM7wsnzYBt2Q5EwiRWZmBdMRRzcgFdbAZKaUv4zUrX+CCP8iHuE16hARSQArFHKOhGS0v3MOq8HWoEs7byg7e0kOL+7J56y2RPRP1xLmFp4QGaEL0ZJnv//HnksZGOSBMGuGe970IMaExI7iTvkTYdN33gQJ2QetSGcMq33/NLRjCE777+2g0gPf86Z/8LkXyZqdk08ErJoMfcdiqwySCZyByxS//KiZGzMp7/uYvvaXwzj99A+5nAsentHxKaIBkArqCyQxPoGOhD9Dngkel4JQBwr35sbjlN9lZk4neUdmD42Ay8nCjM0JlDhUaiteRMhWdt2nrvBJGV3RBTxjU/ubbPzSTD5YpblDWudLT49ZCUFw3OI5Pa4DxyLWDJz77BZgL97zkEvCC+JzAqaGUguSCmKGbuHvnBz/H9m8l6SbzqSAKEnCv3r7aeNAAwxRxLTU9jNR+ZFeKR8QjynQRUjoM1cVS0UOy4Yf4TQiiAd/+iAfRWeRrHvj/sRJWeeGPPd1NWyj97ZglLHeVV6cEoipivgjvTKB47RC2eZPGFmleGVS9+eG3KngFeooDHodB0oB2Q5hWOQIrFvzgI1MSyLQe7dxcHPRXh75D4WaZPifNmGI9OUbyzJkhWGjBGm6y6fS2LgBBIhYSl3z1PVEJGEbC6+weV8QMozZzBJ+TuW06KRE0DE7aIY0dIlK9fjfU4edf9ovEYDz/hc8DKWhcoiKxB8WejSZAiE1V01K47oufRXTCE5/wPWhs8OIDW+lgEMxvUZwt2elDC5LYPhGKnMFLX/1ntDnzoh+51EPT0Hertz+28JIhjMdEiziFGAQvUCxXBs85h6875gf3zBxkCgaf/SDnRzY0iTv0BFwcoiIaUA2IChoK0TPSjhFRulkCGVH6GYQx2lR+wZzmWohhII3c4kTLTDua0lJUSMExCpQZWTMlNBRb5ljBwuUkvfqOOY990pMx28k3POzBgDEZt5gV+r5HRBeVN3GrQx+qLNSDUD2oiSOVfJBvMB6Pq+8v9agmBGIoZMk0LjzzaZdBKTzlGU+HCPvWCxIiGHzmU1fT58y9730fpDE8KbgymrQIhfvd536HNaTrokd6C0GPhaXSkjWwb2Aqj1mQxvnYx69iicAbfu0XqrfgJrd9DSABZIL5Njrp8CHkKvMjleFwfTPfryxEemhF58hbPhA8uIEPIduoUCp9dHXeYjUhIk4pQoyjSjFLolBHypo4ZMWtOotCiwxk1bc0vHJ3YolkhaxGLFUrWes0tOQS6Jv6PoMaR3sa/cklANI40vLox9YGyQc+9CFIDPQDPXvXdTW8EjnqivBDH/oQgqMOvTiX/sBTaILwDx/56AAFGw3977Bz5xlVwxRHBM4++2xUhLvf/W4VXnYLCR3mlPVb9iI6UIyvud9XQ1kFvM5Bum3nARJ1lGugxAxtWZB639pDn88LmDeGzjfeXar/YEYQp1GhpTAKFQTaiNGqEyXRhtpTMKdswR0VqXG/GWK+BUfxwWHpZjbzIzObg1CFo1gaGlFDRbXeNn2AkRPGfPtjHo8TeMi3PhyTGVEbJDV0m7Jut1QDyCEDl+YYv0984hOo6kC24EBAHBrtGAfnNb/261UQF1yBUvVkqT+LNDz5GT+CD+STMkwTCSFsdB0vUsp1XXLJJZuoarc2A2ZGGmoWNuQQgtV/i2Y+9y//Qg+88Td/FbcMluQ2YwLGo8SsCLQjDCMQ0LJS0/By9IiR3H3B/qGqwziY+hxjxNIMaQKSuqH8O6jnPL8pGVcIXhtGAqEmAcOCdnRIHi0GyNbS82DC9GYGPxxESLnwb5TenXVXfLSM5g4PLUY6xTVAONejd2SBb33SE4il4e4X3g1RuOtd73pwmOS25UZtlWApXjN/c2qXOWv4DTfcsOEuSp0X0Disx8I4Bv7gV36ZqJls5RaoF1y8QUk020Y87tLn09sBVlrBbAc5rhFsbt833ntJy4gI9//6+1JsisxjBQ/Myqz2K0hDUTvss+WcaduWn33G92zKY57KPoA7It2AwwcbSJ19uEnzaq7fwps9f8wZtkopW9YF5rfa3UEbdDZB+xGIk2/paJbhfRYBt21EM5baUVXdOqu1A5HD3r1JJrQBG9jLayu8I0FpmhGl2FBD0C0FfuEvHEUn+MSZAE8YswqWJOAqmNbD8k0kTQDNEYR9vk3T2Ub7dzerN24+Hez666/H3bnDHc49SOFVcwC/d8VLEXXwXm4xetcqOxkO3doX+cPfeYW7NjzyMU/GpBaPzIVzzjln0ykaJkJvhY9+7COkPNuUlGq46KJ7kIoxWVohurGZB0gQPv3pzyymldlRpI07gT5AhVV5FlQjyayC6aVW3Dbby2A3Z8A2NiTOb70ZjSqeM03TIObkuXkQQayvtDMGqsat8TSchOVakjbvCTKwiQz2X0M9RNWaj+xz2jhah+yFbIUYRkQJg7O58ZnMjCixlh18PhHlVBWAcKFTbuCh3/ItZInoGMZLE7Rzdu3aRQiBCy644Et6yX/5l3/ZEKthJNx973tfUkpce+21mBn79++nL5np6hpRCm994+9XvJ93Um6lP2UFgcK7/vxNTuh41OO+Fzxwww03oKE2lzRNQ4EBar4hvS5QcuJTn7oGt8jSZAdbOTjzSOPUzwP4bkTXMHHi6Ay6XO39qJ0s6Fdv+rrLTfoAqlpviBlt01RtMCBuAjWutjKrG5xnR/nDzcAFKwG3Olm05A3vf55oWoBQBszAuB3hzhGjhHlq+7ZRDLKNvrw+rYM0iDo+DHJOqeMjH/kIbdty8cUXb/IFDnkW49r/uI6u67nvJRcvvOkQGnLf8c8f/RjjyQjz2giyeuMe0nTK+9/5x5We1WfHIALKgsF73/wGR1se9YQno6rs33uAlDNpUZKqgn7WWWdVDuDMkOkrG2SQx4ko5oT4ALXdan4rbOETuAeaZjQIQp2da2YM3ZeHra6f4q61PiJDXr+k6ls3hWleR0OLFcM8sr01Gu0glDqd+5iltAtYD6VDpFl0I21UCX1BP2s2n1PsB3v63IYFoP7ZwAL65Buj2HMuxFgh1aUMRM024uB5PnPs/ZgYmwr5llr0Ne1pYgBXmhBo3DBPGD3Z1kh5gsgY2HMM/ZwGclmYNFkc7AawJOeMGajGxQALxDY1rnIbEwCZOHHKdzz6CXgzQhVycbI7y5NtC5KmuedsZnz0ox+tv9tvY17YFVFyTgtbDx3uheLr7PrCdeSBNXwcx8Qy5U/+4LfwXCiuuIyAqXiaHtvPah0wH1IVgVozuOO555JtnhWMC+eufg7ZyDyKH1EBHG3m8OMnAN6gpaMZRdbJWOc1PHMdhj/ZBrTaZWO0qyuu/SYXwomjgHvGbIBwyQgVpW3HeCkstS3Wr+GlkH0n7h1QYDSB2fQ4fNYwhLO1ZKybij+1AhgOdna94XgCQU+QCaix/QO+8cF0Qbnmk1dXuyix1ll8YzqXHgKvS3ZgofrN4frrbxgQXjVztvvGlqhgJaNtQ17/Am9705+CjMA39ebP1o6PsvOAU5nHs+WFAOzevRufl49VCDrCXRAJm264HXb7N5NTB6BogaPkwxy/MFAzGSNZQewQ9N4CQnvTAlQ3Yz4CttpYlA3NYT2xFMbNEnAmyLYTlea8me32TV/f/BHMq4UApd1WfYxTRQO0bet9cp70/U+CpsUjqNy6hMa555475NbrZkoqNAJ/9Po/BJ+BLwEH5ARp1aOvO8349Kc/jbvz+Gf+OCNV/uS3XuW57K2tCyezBih9D55AIrnU9mqzsqjWzYck3JRzs7mos3kY88YNqTBCBmIG/CTowN+iYDO/xXXa2Kak1SFAkcOCiqE2IiKEaOBjcpeOCvPIcfABIpA3hjJSCx0XXXQRVgrZlY9/8l/rhztCtuvQES9zggf1qgX+7fOfZ1zBA0NvfuFkYGEIIaChWfgAD3jIQ0ml54MfvJL19Slnn9Vs5DrmuxW3PpKLL764ThKxHpM5BjEO4+xOZg0wDGKUYY5IbbSIQxxsXxbUazOgQ70Wk4QGitcEk5wEun8LPqJSyuLWzzXZLR0DM5vN6kWwSY2KQndUkgXHXAPo4LCIQGAgZNAeddlwhcIw882PROB0sBrdvn077s5nPvOZAVShmCo0HVIMtzHQnbizjwZF0CbDzJDRMqlbJ4iScs8DH/AAVAL//vnrMauaYu/qKlGU3Oeqydo4hMSJKC1NbCkOWfcwSWcgox2E9f232goccwEQag++E+jKoAFKZd5SrZ207l5ZNmRrnMvB5eCB2LHCJhFpUN9X2UHSyjAKfgnYd+Juf1mCGLDOaLypvECtkzwhTUvxTPZSkT+h9iRqcNwy85EUkVgLRKJYyXXfxIhpmRx24/0BMsqtjQePecIx6JIXD/zAZZfhQcGEQOCBD3wgXe7w0LD7wAwN8MlPfnJrKe27g9T/HGr1mc99lkDkyr9+B0Fn9KvrJ1WjS2iX3UvPN3/nE5nJmLatE8Uf/OAHDgjlFjfBKVxzzTUEN8bDmHtXQzRxYPXGCgTxmgf5k9e9rtYaip0aoNDa1hRQGyNacJxsjuUaCRRRRJ3kPjg3W0mpH+Rci1QNIF4QFLUCZcrJttSEQqB4IGum0cpBkB1EA4UyXGynkAgI7rm2l7lAaWiofY9WepoQiZbIxKOWOTwOUcANAvA7r/kdx/fz1Mt+BNWGKz/0QVydHrj3JV97ix03EeHTn/70kEswConcGap+0glAyl21eAvqGCCERUy/0BQMTmGZdxTbkB6u6r3knj/+3d+fJ5DkaDJPHr9MoBuEOEz/MlSptYCbQPgemgWcv4yIQDFEAlKx3Zx8xz83sAmRHvFmEesvysOLr22RBpZN8ZOQQTIaCpBp4tGPbo5fLWCbotrSlyneG0KgdIbTcPXHrkbbZlACtqngWyV0abINEeGqqz5B8UxQx4Pzd+/7G+hXgVXxchIKgCfB4W/f/n7H13j4Yy9Fc8O2EAdm8iq2KTaY5oGqzpn2hauv+hhB4X//3XsGeLRJSpzCAiCCxUyiQxSKVJIFw2mloUsJ1QCD9zsP/erk9sqto6EsEEUiBqWjaRqOxcYc1ZWdpp0yKj0m0PqcuUxwgdbXCTmSVekVVsZjihoxVIEYaaTzdOyU1HHxiJcvdKXj/LvcGVS4853Pw2WG+ISvuMc3VNJGDm7h/tSnPoW708ZClMLfvPvdgxkcmDvYfUrxHE7ueD8vJRFxojrnn38eIQRyENqiFBHCUkubE//44Y+CTaB85rZBEeMqJAqprfi/4gphJ50JB0gEDQdNaxIVeq/w523akHpfOEYytEU5p9YaeSKOnN6VvhTCaLkyk5b1GhaSGRVIudCwiolzrC3bcRMA61ehu4FnPuiJLKvzFx/8MKt+Bkmdj+36v1if+fTHr96w/iFAKaCKND3eT5hz655qBz9fe3d9vN7meCcP+Qa++3EP48xxg2QommtqWybckOETH/nfZBsf8/d0/HyAboZqZEczY2eaQhKy1uyfFGc87mlRsk4xa6CkoXZktWtc9NQ9+cN8gn2M1djRdiyvr6JmhLYgPoF8A83obMBYZnqMiGFOgACMmTKxzFKzzFSUsTpn5D304hirNGFC0lTPWEeVDWWhPhTYBuy/jUiAkDTSjZex3GOeOS90rE972qWGQGK5X6chH3MBOOZOVCPqQZRXXf69LKdEpLDajAilRZoOSULjwl4dc/lv/g4u8WAY121yLTv0nHP2MjEHlvOUn/u+R5NywMaGFXBdpnjPT736L1kPQuqvOzVZwrIvYxKYhhHRCmbgFgi+n84clTF7xmOm7pzICt5xtgE0QClOQWmbETdMlghpXB3dIavpCr0O5FSnnAmId3K1/Zy5YydBIhNvKJppPNFYwGlpU2DPOPKs17+RUdvW0M6b24EgzFNddXbxgaD86l/8FY2NWCsto+KkuETo1th2h7vSpo4v+tg9T+nLLjwGSOXkLgYp64hMSWKIGet9g4y200vBaXApxBJYawtNUcoabO6QuW2vQCHjQ4ucFEPKBHenl0BrmVIysQ1IWWUUGkrej7QBXR9RUsPR4g2UY/DZnBK50/l3BldmUz8ouVOTgo5oBp+QQmK9rDIqY9b2/Qewk+PFlH3i1nbXsB8po4GWNnCPu96dbEKWEaUUpqvz6matebhX4Mt40uAGX7ju84OmtJMMFOpDl4u34KN62OIDqHMOk4okG9HRQ3GWLLM22wNsB91+21cAOsJYpugyRZaRsBNph5Gz1iGeD9q3OQRepLKQmyeayFGBvh39m6biWORO590dUJL1B2mABYWLZlyUYMr1/3E15iucDEOUTphMBNzLMi6JqA259JsOaRMqGiFZx6YK6a3as2PiAwiOilHcNrV1Ke6lNgCJLyZ1M/CC3Q7mWN/kMhvgXVLI3i9Q5XPKedf6nEWRYJUSlxa3/mTTAHhwrdgG2egAFjaTHM159Gxo3+qE0+uExSNH+frvqIWeOUnW0PZVgSBDK5QP0G1R8NHpUziB6/8B1CXk/u/kFUwAAAAASUVORK5CYII=",
    "wocksgarou": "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",
}
try:
    import extras
except Exception as e:
    print("extras failed:", e)
print(f"Starting wocks shop bot (emoji set v{EMOJI_VERSION})")
bot.run(TOKEN)
