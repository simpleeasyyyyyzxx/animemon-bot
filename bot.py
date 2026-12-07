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
from datetime import timedelta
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
    def __init__(self):
        super().__init__(timeout=None)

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
        value=f"Yep, keep an eye on {m('giveaways')}.",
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

ZERO_WIDTH = re.compile(r"[​‌‍⁠﻿]")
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
                    print("Image scan failed:", resp.status, await resp.text())
                    return None
                data = await resp.json()
    except Exception as e:
        print("Image scan error:", e)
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

THANKS_RE = re.compile(
    r"\b(thanks?|thank\s*you|thank\s*u|thx|tysm|tyvm|ty|appreciate\s+(it|you|that)|cheers)\b", re.I
)
BYE_RE = re.compile(r"\b(bye|goodbye|cya|see\s*ya|gtg|g2g|got\s*to\s*go|gotta\s*go|ttyl)\b", re.I)
GREET_RE = re.compile(r"^(hi+|hello+|hey+|heya|hiya|yo+|sup|hola|wassup|what'?s\s*up)\b[\s!.,?]*\w{0,12}[\s!.,?]*$", re.I)

THANKS_REPLIES = [
    "No problem 🙌",
    "Anytime!",
    "You're welcome, enjoy it.",
    "Glad I could help. Shout if you need anything else.",
    "Of course! Let us know if anything's off.",
    "No worries, happy to help.",
]
BYE_REPLIES = [
    "Later! Come back anytime.",
    "See ya, thanks for stopping by.",
    "Take care! We're here if you need anything.",
]
GREET_REPLIES = [
    "Hey! What do you need?",
    "Hey, what's up? Tell us what you're after.",
    "Hi! How can we help?",
]


def is_question(t: str) -> bool:
    return "?" in t or bool(re.match(
        r"^(how|where|what|when|can|could|do|does|is|are|will|who|which|why|should|would)\b", t
    ))


def talk_answer(text: str, guild: discord.Guild) -> Optional[str]:
    """Answers the common questions people ask in tickets. Returns None if it doesn't know."""
    t = text.lower().strip()
    if not t or len(t) > 300:
        return None
    q = is_question(t)

    def ch(suffix, fallback):
        c = find_channel(guild, suffix)
        return c.mention if c else fallback

    if re.search(r"\b(dms?|direct messages?)\b.*\b(closed|off|disabled|blocked|not working|can'?t)\b"
                 r"|\b(can'?t|cannot|couldn'?t|didn'?t|did not|not)\b.*\b(dm|dms|receive|get)\b.*\b(dm|dms|message)\b", t):
        return (
            "Looks like your DMs might be closed. Click the server name, open **Privacy Settings** and turn on "
            "**Direct Messages**. Then tell us here and staff will resend it."
        )
    if re.search(r"\b(not working|doesn'?t work|does not work|won'?t work|can'?t log ?in|cannot log ?in|"
                 r"wrong password|invalid|login (failed|error)|account (is )?(banned|locked|broken))\b", t):
        return (
            "Sorry about that. Send us the username it's for and exactly what you see when you try to log in, "
            "and staff will sort it out."
        )
    if re.search(r"\b(free account|giveaway|i won|won a|the owner (said|is giving))\b", t):
        return (
            "If it's a giveaway or the owner is giving you one, pick **Giveaway** or **Free Account** from the "
            "menu above, or just tell staff here."
        )
    if q and re.search(r"\b(how much|price|prices|pricing|cost|costs|how many (dollars|bucks))\b", t):
        lines = []
        for name, (price, _) in PRODUCTS.items():
            lines.append(f"• **{name}**: {price}")
        return "Here's what we've got:\n" + "\n".join(lines) + "\nTell us which one you want."
    if re.search(r"\b(discount|cheaper|lower the price|bulk|deal|bundle)\b", t):
        return "Staff decides on deals, so tell them what you're looking for here and they'll let you know."
    if re.search(r"\b(pay|paying|payment|payments|paypal|cashapp|cash app|crypto|venmo|zelle|methods?)\b", t) and q:
        return "Staff will go over the payment options with you right here in the ticket. Hang tight."
    if q and re.search(r"\b(how long|how fast|how soon|when (will|do|can) (i|we)|when do i get|wait)\b", t):
        return (
            "Once staff confirms your payment, the account gets sent to your DMs. Keep your DMs open "
            "so it can reach you."
        )
    if q and re.search(r"\b(how|where)\b.*\b(get|receive|recieve|deliver|delivered|send|sent)\b.*\b(account|order|it)\b"
                       r"|\bwhere'?s my (account|order)\b|\bdelivery\b", t):
        return "It's sent straight to your DMs after payment is confirmed, so make sure they're open."
    if q and re.search(r"\b(what|which)\b.*\b(animemon|come with|comes with|included|include|in it|inside|on it)\b"
                       r"|\bwhat('?s| is) (in|on) (the|a) (maxed|account)\b", t):
        return (
            "Most accounts come loaded with these:\n" + showcase_lines() +
            "\nAsk staff here if you want the full list."
        )
    if q and re.search(r"\b(can|could|may)\b.*\b(pick|choose|select|get (a )?specific|request)\b", t):
        return (
            "Yep. Go with **Specific Animemon Account** or **Custom Order** and tell us which Animemon "
            "you want. Staff will take it from there."
        )
    if re.search(r"\b(refund|refunds|chargeback|replace|replacement|warranty|guarantee)\b", t):
        return (
            "All sales are final unless staff says otherwise. If something's wrong with your account, "
            "tell us what happened here and staff will look into it."
        )
    if re.search(r"\b(legit|trusted|trustworthy|scam|scammer|safe|vouch|vouches|proof)\b", t):
        return (
            f"You can see what other buyers said in {ch('vouches', 'the vouches channel')}. "
            "Ask us anything else you want to know."
        )
    if q and re.search(r"\b(in stock|stock|available|availability|do you (have|got)|got any)\b", t):
        return "Staff will check what's in stock for you. They'll reply here in a bit."
    if re.search(r"\b(anyone|somebody|someone)\b.*\b(there|here|online|around)\b|\bare you (there|online|here)\b", t):
        return "We're here. Staff will be with you shortly, tell us what you need in the meantime."
    return None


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
    if not text or text.startswith(("/", "!")) or len(text) > 300:
        return

    reply = None
    if THANKS_RE.search(text) and len(text) <= 80 and not is_question(text):
        reply = random.choice(THANKS_REPLIES)
    elif BYE_RE.search(text) and len(text) <= 60:
        reply = random.choice(BYE_REPLIES)
    elif GREET_RE.match(text):
        reply = random.choice(GREET_REPLIES)
    else:
        reply = talk_answer(text, message.guild)
        if reply is None and is_question(text) and len(text) > 12:
            if now - TALK_FALLBACK.get(channel.id, -999) > 120:
                TALK_FALLBACK[channel.id] = now
                reply = "Good question. Staff will get you an answer as soon as they're on."
    if reply is None:
        return

    TALK_COOLDOWN[channel.id] = now
    try:
        async with channel.typing():
            await asyncio.sleep(random.uniform(0.8, 1.8))
        await message.reply(reply, mention_author=False)
    except discord.HTTPException:
        pass


@bot.tree.command(name="talk", description="Turn on the ticket helper that answers questions and says you're welcome")
@app_commands.describe(enabled="True to turn it on, false to turn it off")
@staff_only()
async def talk(interaction: discord.Interaction, enabled: bool = True):
    guild = interaction.guild
    if enabled:
        TALK_ENABLED.add(guild.id)
        save_settings()
        await interaction.response.send_message(
            "💬 Talking is on. In tickets I'll answer common questions (prices, payment, delivery, "
            "what's included), reply to thanks and hellos, and say a staff member will answer anything "
            "I don't know. I stay quiet while staff is talking.",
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
EMOJI_VERSION = 6
# These ones are animated (spinning). Their art in EMOJI_DATA is a GIF.
ANIMATED_EMOJI = {"wocksorb", "wockssukuna", "wocksgojo", "wocksmahoraga", "wocksgarou"}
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
            name=f"{name}_new", image=base64.b64decode(data), reason="wocks shop emoji update"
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
                name=name, image=base64.b64decode(data), reason="wocks shop emoji"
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


# ---------- Emoji art (pixel-art PNGs, base64). Keep this at the bottom. ----------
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
    "wockssukuna": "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",
    "wocksmahoraga": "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",
    "wocksgojo": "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",
    "wocksgarou": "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",
}


print(f"Starting wocks shop bot (emoji set v{EMOJI_VERSION})")
bot.run(TOKEN)
