import ast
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
    return EMOJI_TEXT.get(name) or FALLBACK.get(name, "•")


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
            if emoji.name in EMOJI_DATA:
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
LOCKDOWNS = {int(k): v for k, v in _settings.get("lockdowns", {}).items()}


def save_settings():
    save_json(
        SETTINGS_FILE,
        {
            "verification": list(VERIFICATION),
            "talk": list(TALK_ENABLED),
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
TALK_COOLDOWN = {}   # channel id -> last time I answered
TALK_FALLBACK = {}   # channel id -> last time I said "staff will answer that"
STAFF_SPOKE = {}     # channel id -> last time staff typed there
TALK_MODEL = os.getenv("TALK_MODEL", "gpt-4o-mini")

THANKS_RE = re.compile(
    r"\b(thanks?|thank\s*you|thank\s*u|thx|tysm|tyvm|ty|appreciate\s+(it|you|that)|cheers)\b", re.I
)
BYE_RE = re.compile(r"\b(bye|goodbye|cya|see\s*ya|gtg|g2g|got\s*to\s*go|gotta\s*go|ttyl)\b", re.I)
GREET_RE = re.compile(r"^(hi+|hello+|hey+|heya|hiya|yo+|sup|hola|wassup|what'?s\s*up)\b[\s!.,?]*\w{0,12}[\s!.,?]*$", re.I)
HOWAREYOU_RE = re.compile(r"\b(how\s*are\s*(you|u)|how'?s\s*it\s*going|hows\s*your\s*day)\b", re.I)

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
]
BYE_REPLIES = [
    "Later! Come back anytime.",
    "See ya, thanks for stopping by.",
    "Take care! We're here if you need anything.",
    "Peace ✌️ hit us up whenever.",
    "Catch you later!",
    "Bye! Thanks for stopping by.",
    "Alright, take it easy!",
]
GREET_REPLIES = [
    "Hey! What do you need?",
    "Hey, what's up? Tell us what you're after.",
    "Hi! How can we help?",
    "Yo! What can we do for you?",
    "Hey there 👋 what are you looking for?",
    "Hi, welcome! What do you need today?",
    "What's up! Tell us what you're after.",
]
HOWAREYOU_REPLIES = [
    "Doing good, thanks for asking! What can we help with?",
    "All good over here 😄 what do you need?",
    "Can't complain! What are you looking for?",
    "Great, thanks! How can we help you?",
]
FALLBACK_REPLIES = [
    "Good question. Staff will get you an answer as soon as they're on.",
    "Not sure on that one, staff will jump in and answer it.",
    "Let me grab a staff member for that, they'll reply here soon.",
    "That's one for staff, they'll answer you here as soon as they can.",
    "I don't wanna guess on that. Staff will get back to you here.",
]


def is_question(t: str) -> bool:
    return "?" in t or bool(re.match(
        r"^(how|where|what|when|can|could|do|does|is|are|will|who|which|why|should|would)\b", t
    ))


def talk_answer(text: str, guild: discord.Guild) -> Optional[str]:
    """Rule based answers (used when there's no AI key or the AI fails). Wording is random each time."""
    t = text.lower().strip()
    if not t or len(t) > 500:
        return None
    q = is_question(t)
    r = random.choice

    def ch(suffix, fallback):
        c = find_channel(guild, suffix)
        return c.mention if c else fallback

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
    if q and re.search(r"\b(how much|price|prices|pricing|cost|costs|how many (dollars|bucks))\b", t):
        lines = [f"• **{name}**: {price}" for name, (price, _) in PRODUCTS.items()]
        intro = r(["Here's what we've got:", "Prices right now:", "Here's the list:", "This is what we offer:"])
        outro = r(["Tell us which one you want.", "Let us know which one you're after.", "Which one are you thinking?"])
        return intro + "\n" + "\n".join(lines) + "\n" + outro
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
    if q and re.search(r"\b(how long|how fast|how soon|when (will|do|can) (i|we)|when do i get|wait)\b", t):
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
        "- Vouches from other buyers are in the vouches channel.\n\n"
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
                    print("Talk AI failed:", resp.status)
                    return None
                data = await resp.json()
        text = (data["choices"][0]["message"]["content"] or "").strip()
    except Exception as e:
        print("Talk AI error:", type(e).__name__)
        return None
    if not text or text.upper().startswith("SKIP"):
        return ""
    return re.sub(r"@(everyone|here)", "@\u200b\\1", text)


async def talk_reply(message: discord.Message):
    channel = message.channel
    now = time.monotonic()
    member = message.author
    if not isinstance(member, discord.Member):
        return
    if is_exempt(member):
        STAFF_SPOKE[channel.id] = now
        return
    if now - STAFF_SPOKE.get(channel.id, -999) < 45:
        return  # staff is already talking to them
    if now - TALK_COOLDOWN.get(channel.id, -999) < 6:
        return

    text = normalize(message.content or "").strip()
    if not text or text.startswith(("/", "!")) or len(text) > 500:
        return

    reply = None
    if THANKS_RE.search(text) and len(text) <= 80 and not is_question(text):
        reply = random.choice(THANKS_REPLIES)
    elif BYE_RE.search(text) and len(text) <= 60:
        reply = random.choice(BYE_REPLIES)
    elif GREET_RE.match(text):
        reply = random.choice(GREET_REPLIES)
    elif HOWAREYOU_RE.search(text) and len(text) <= 80:
        reply = random.choice(HOWAREYOU_REPLIES)
    else:
        ai = await ai_reply(message)
        if ai is not None:
            reply = ai or None  # '' means the AI decided to stay quiet
        else:
            reply = talk_answer(text, message.guild)
            if reply is None and is_question(text) and len(text) > 12:
                if now - TALK_FALLBACK.get(channel.id, -999) > 120:
                    TALK_FALLBACK[channel.id] = now
                    reply = random.choice(FALLBACK_REPLIES)
    if reply is None:
        return

    TALK_COOLDOWN[channel.id] = time.monotonic()
    try:
        async with channel.typing():
            await asyncio.sleep(random.uniform(0.8, 1.8))
        await message.reply(
            reply[:1900], mention_author=False, allowed_mentions=discord.AllowedMentions.none()
        )
    except discord.HTTPException:
        pass


@bot.tree.command(name="talk", description="Turn on the smart ticket helper that answers questions and chats")
@app_commands.describe(enabled="True to turn it on, false to turn it off")
@staff_only()
async def talk(interaction: discord.Interaction, enabled: bool = True):
    guild = interaction.guild
    if enabled:
        TALK_ENABLED.add(guild.id)
        save_settings()
        mode = (
            "Smart AI replies are on."
            if os.getenv("OPENAI_API_KEY")
            else "Smart AI replies are off, add the OPENAI_API_KEY variable on your host to turn them on. "
                 "Until then I use my built in answers."
        )
        await interaction.response.send_message(
            "💬 Talking is on. In tickets I'll answer questions (shop stuff or anything else), reply to "
            f"thanks and hellos, and stay quiet while staff is talking.\n{mode}",
            ephemeral=True,
        )
    else:
        TALK_ENABLED.discard(guild.id)
        save_settings()
        await interaction.response.send_message("Okay, I'll stay quiet in tickets.", ephemeral=True)


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or message.guild is None:
        return
    if await security_check(message):
        return
    if looks_like_ticket(message.channel):
        if message.guild.id in TALK_ENABLED:
            await talk_reply(message)
        return
    await faq_reply(message)


# ---------- Reaction roles ----------
REACTION_FILE = os.path.join(BASE_DIR, "reaction_roles.json")

# Bump this whenever the emoji art changes, servers then get the new images.
# (5 = new orb-style icon set + Sukuna, Mahoraga, Gojo and Garou emoji)
# (6 = the orb, Sukuna, Gojo, Mahoraga and Garou are spinning GIFs now)
# (7 = back to normal static emoji, no more spinning)
EMOJI_VERSION = 7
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


# ---------- Emoji art ----------
# The emoji images live in emoji_data.py (next to this file). It can be your old bot.py renamed,
# or any file that has an `EMOJI_DATA = { ... }` block in it. It's only read, never run.
def load_emoji_data() -> dict:
    path = os.path.join(BASE_DIR, "emoji_data.py")
    try:
        with open(path, "r", encoding="utf-8") as f:
            src = f.read()
        start = src.index("EMOJI_DATA = {") + len("EMOJI_DATA = ")
        end = src.index("\n}", start) + 2
        return ast.literal_eval(src[start:end])
    except Exception as e:
        print("Couldn't load emoji_data.py, using normal emoji instead:", e)
        return {}


def emoji_image(name: str, data: str) -> bytes:
    """The image to upload. GIF art is turned into a still PNG unless the emoji is meant to spin."""
    raw = base64.b64decode(data)
    if name in ANIMATED_EMOJI or not raw.startswith(b"GIF"):
        return raw
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(raw))
        img.seek(0)
        out = io.BytesIO()
        img.convert("RGBA").save(out, "PNG")
        return out.getvalue()
    except Exception as e:
        print(f"Couldn't make {name} static (is Pillow in requirements.txt?): {e}")
        return raw


EMOJI_DATA = load_emoji_data()

print(f"Starting wocks shop bot (emoji set v{EMOJI_VERSION})")
bot.run(TOKEN)
