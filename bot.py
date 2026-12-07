import asyncio
import base64
import json
import os
import random
import re
import time
from datetime import timedelta
from typing import Optional
from urllib.parse import urlparse

import aiohttp

import discord
from discord import app_commands
from discord.ext import commands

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

# ---------- Design ----------
BRAND = discord.Color.from_rgb(172, 124, 255)
DIVIDER = "▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬"
BANNER_PATH = os.path.join(BASE_DIR, "banner.gif")  # upload banner.gif next to bot.py


def banner_exists() -> bool:
    return os.path.exists(BANNER_PATH)


def styled(title=None, description=None, color=BRAND, banner=True) -> discord.Embed:
    """Every public embed goes through here so they all share the same look."""
    embed = discord.Embed(title=title, description=description, color=color)
    if bot.user:
        embed.set_author(name="wocks shop", icon_url=bot.user.display_avatar.url)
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
        "🎫 New Ticket",
        f"Hey {user.mention}, thanks for reaching out! Staff will be with you shortly.\n\n{DIVIDER}",
    )
    embed.add_field(name="🛍️ Order", value=product, inline=True)
    embed.add_field(name="👤 Customer", value=user.mention, inline=True)
    embed.add_field(
        name="📝 What to send",
        value="Tell us exactly what you want and how you'd like to pay.",
        inline=False,
    )
    await channel.send(
        **banner_kwargs(
            content=(staff.mention if staff else None), embed=embed, view=CloseView()
        )
    )
    await interaction.response.send_message(f"Ticket created: {channel.mention}", ephemeral=True)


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
        await interaction.response.send_message("Closing ticket...")
        await interaction.channel.delete()


# ---------- Purchase panel ----------
class ProductView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.select(
        custom_id="buy_select",
        placeholder="Choose what you want to buy...",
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
        await self.tree.sync()
        resume_giveaways()


bot = Bot()


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user}")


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
        topic="Free account giveaways. Tap Enter on a giveaway to join!",
    )


async def clear_bot_messages(channel: discord.TextChannel):
    """Deletes the bot's own old messages in a channel (nobody else's)."""
    try:
        await channel.purge(limit=100, check=lambda m: m.author.id == bot.user.id)
    except discord.HTTPException:
        pass


async def post_panels(guild: discord.Guild):
    def m(suffix: str) -> str:
        c = find_channel(guild, suffix)
        return c.mention if c else f"#{suffix}"

    welcome = styled(
        "Welcome to wocks shop",
        "Maxed and specific **Animemon** accounts, sent straight to your DMs. 🔥\n\n"
        f"{DIVIDER}\n**Start here**\n"
        f"📜 Read the rules in {m('rules')}\n"
        f"ℹ️ See what we sell in {m('info')}\n"
        f"💰 Check prices in {m('pricing')}\n"
        f"🛍️ Ready? Order in {m('purchase')}\n"
        f"{DIVIDER}",
    )
    welcome.add_field(
        name="📩 Sent to your DMs", value="Keep your DMs open so we can send your order.", inline=True
    )
    welcome.add_field(
        name="🎫 Easy ordering", value="Pick what you want from a menu. Staff does the rest.", inline=True
    )
    welcome.add_field(name="🎉 Giveaways", value=f"Free accounts in {m('giveaways')}.", inline=True)

    rules = styled(
        "Server rules",
        f"Keep it clean so everyone has a good time.\n\n{DIVIDER}\n"
        "**1️⃣ Be respectful.** No harassment, hate, or drama.\n"
        "**2️⃣ No spam or ads.** That includes Discord invites and links.\n"
        "**3️⃣ No inappropriate images.** Ever.\n"
        "**4️⃣ No scams or chargebacks.** You will be banned.\n"
        "**5️⃣ Follow staff.** Their decisions are final.\n"
        "**6️⃣ Keep your DMs open** so we can send your order.\n"
        "**7️⃣ All sales are final** unless staff says otherwise.\n"
        f"{DIVIDER}",
        color=discord.Color.red(),
    )
    rules.add_field(
        name="⚠️ Heads up",
        value="Breaking the rules can get you kicked or banned.",
        inline=False,
    )

    info = styled("What we sell", f"Animemon accounts, ready to play.\n\n{DIVIDER}")
    for name, (price, desc) in PRODUCTS.items():
        info.add_field(name=f"{PRODUCT_EMOJI.get(name, '•')} {name}", value=desc, inline=False)
    info.add_field(
        name="📩 How you get it",
        value="Once your payment is confirmed, your account is sent to your DMs.",
        inline=False,
    )

    instructions = styled(
        "How to buy",
        f"Ordering takes about a minute.\n\n{DIVIDER}\n"
        f"**1️⃣ Check the prices** in {m('pricing')}\n"
        f"**2️⃣ Pick what you want** in {m('purchase')}\n"
        "**3️⃣ A private ticket opens** with staff\n"
        "**4️⃣ Pay** the way staff tells you\n"
        "**5️⃣ Get your account** in your DMs 📩\n"
        f"{DIVIDER}",
        color=discord.Color.green(),
    )
    instructions.add_field(
        name="⚠️ Important",
        value="Keep your DMs open and never share your account details with anyone.",
        inline=False,
    )

    pricing = styled("Pricing", f"Simple prices. Order in {m('purchase')}.\n\n{DIVIDER}")
    for name, (price, desc) in PRODUCTS.items():
        pricing.add_field(
            name=f"{PRODUCT_EMOJI.get(name, '•')} {name}", value=f"**{price}**\n{desc}", inline=True
        )
    pricing.add_field(
        name="💳 Payment",
        value="Staff will go over payment options with you in your ticket.",
        inline=False,
    )

    menu = "\n".join(
        f"{PRODUCT_EMOJI.get(n, '•')} **{n}** ({p})" for n, (p, d) in PRODUCTS.items()
    )
    purchase = styled(
        "Place an order",
        "Pick what you want from the menu below and a private ticket opens with staff.\n\n"
        f"{DIVIDER}\n{menu}\n{DIVIDER}",
    )

    support = styled(
        "Need help?",
        "Questions, a problem with an order, or something custom? "
        "Tap the button below and staff will help you.\n\n"
        f"{DIVIDER}\n🛍️ Want to buy something? Use {m('purchase')} instead.",
        color=discord.Color.blurple(),
    )

    faq = styled("FAQ", f"Quick answers to the usual questions.\n\n{DIVIDER}")
    faq.add_field(
        name="How do I buy?",
        value=f"Go to {m('purchase')}, pick what you want, and a ticket opens with staff.",
        inline=False,
    )
    faq.add_field(
        name="How do I get my account?",
        value="It's sent to your DMs after payment is confirmed. Keep your DMs open!",
        inline=False,
    )
    faq.add_field(
        name="Can I choose the Animemon?",
        value="Yes! Pick **Specific Animemon Account** or **Custom Order**.",
        inline=False,
    )
    faq.add_field(
        name="What can I pay with?",
        value="Staff will go over payment options with you in your ticket.",
        inline=False,
    )
    faq.add_field(
        name="Something went wrong with my order?",
        value=f"Open a ticket in {m('create-ticket')} and we'll sort it out.",
        inline=False,
    )
    faq.add_field(
        name="Are there free giveaways?",
        value=f"Yes, keep an eye on {m('giveaways')}!",
        inline=False,
    )

    vouches = styled(
        "Vouches",
        "Bought something? Leave a vouch so others know how it went. ⭐\n\n"
        f"{DIVIDER}\nSay **what you bought** and **how it went**.",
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
    for suffix, embed, view in panels:
        channel = find_channel(guild, suffix)
        if channel is None:
            continue
        await clear_bot_messages(channel)
        kw = {"embed": embed}
        if view is not None:
            kw["view"] = view
        await channel.send(**banner_kwargs(**kw))


async def build_server(guild: discord.Guild):
    """Creates anything that's missing (roles, categories, channels) and refreshes every panel."""
    # Roles
    staff = discord.utils.get(guild.roles, name=STAFF_ROLE) or await guild.create_role(
        name=STAFF_ROLE, color=discord.Color.red(), hoist=True, mentionable=True
    )
    customer = discord.utils.get(guild.roles, name=CUSTOMER_ROLE) or await guild.create_role(
        name=CUSTOMER_ROLE, color=discord.Color.green()
    )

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

    await post_panels(guild)


BANNER_WARNING = (
    "\n⚠️ I couldn't find `banner.gif`, so the animated banner is missing. "
    "Upload it to your GitHub repo next to `bot.py`, restart, then run /update."
)


@bot.tree.command(name="setup-server", description="Set up the whole Animemon store server")
@app_commands.checks.has_permissions(administrator=True)
async def setup_server(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    await build_server(interaction.guild)
    msg = "✅ Server set up!"
    if not banner_exists():
        msg += BANNER_WARNING
    await interaction.followup.send(msg, ephemeral=True)


@bot.tree.command(name="update", description="Refresh every panel with the newest design")
@app_commands.checks.has_permissions(administrator=True)
async def update(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    await build_server(interaction.guild)
    msg = (
        "✅ Updated! I deleted my old panels and posted the new ones, and made sure every "
        "channel (including giveaways) exists."
    )
    if not banner_exists():
        msg += BANNER_WARNING
    await interaction.followup.send(msg, ephemeral=True)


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
        return "That member's role is equal to or higher than yours."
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
            "Restock channel not found. Run /setup-server first.", ephemeral=True
        )
    price = PRODUCTS[product.value][0]
    purchase = find_channel(interaction.guild, "purchase")
    where = purchase.mention if purchase else "the purchase channel"
    embed = styled(
        "📦 RESTOCK!",
        f"**New stock just dropped!** Open an order in {where} to grab yours.\n\n{DIVIDER}",
        color=discord.Color.green(),
    )
    embed.add_field(
        name=f"{PRODUCT_EMOJI.get(product.value, '•')} Product", value=product.value, inline=True
    )
    embed.add_field(name="💵 Price", value=price, inline=True)
    embed.add_field(name="📊 Amount", value=str(amount), inline=True)
    if animemon:
        embed.add_field(name="🎯 Animemon", value=animemon, inline=False)
    if note:
        embed.add_field(name="📝 Note", value=note, inline=False)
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
            "Announcements channel not found. Run /setup-server first.", ephemeral=True
        )
    embed = styled(f"📣 {title}", message.replace("\\n", "\n"))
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
        return await interaction.response.send_message("Customer role not found.", ephemeral=True)
    await member.add_roles(role)
    await interaction.response.send_message(
        f"✅ {member.mention} is now a {CUSTOMER_ROLE}.", ephemeral=True
    )


@bot.tree.command(name="remove-customer", description="Remove the Customer role from a member")
@staff_only()
async def remove_customer(interaction: discord.Interaction, member: discord.Member):
    role = discord.utils.get(interaction.guild.roles, name=CUSTOMER_ROLE)
    if not role:
        return await interaction.response.send_message("Customer role not found.", ephemeral=True)
    await member.remove_roles(role)
    await interaction.response.send_message(
        f"✅ Removed {CUSTOMER_ROLE} from {member.mention}.", ephemeral=True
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
        return await interaction.response.send_message("User not found or not banned.", ephemeral=True)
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
    await interaction.response.send_message(f"🔊 Removed timeout from {member}")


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
    await interaction.response.send_message(f"🐢 Slowmode set to {seconds}s.")


# ---------- Send orders (owner only) ----------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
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
        return await interaction.followup.send("That file is too big (max 1 MB).", ephemeral=True)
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
                    "For Custom, fill in both the username and the password.", ephemeral=True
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
            blocks.append(f"**Account {i}**\nUsername: `{user}`\nPassword: `{pw}`")
        embed = styled(f"🛍️ Your order: {len(picked)}x {kind}", "\n\n".join(blocks))

        try:
            await member.send(
                f"Hey {member.display_name}! 👋 Thank you so much for buying from "
                f"{interaction.guild.name}, it genuinely means a lot. Here's your order:",
                **banner_kwargs(embed=embed),
            )
            await member.send(
                "Please keep these to yourself and don't share them with anyone. "
                "If you have any questions or something isn't working, just message me "
                "or open a ticket in the server, I'm happy to help. Enjoy! 🙌"
            )
        except discord.Forbidden:
            return await interaction.followup.send(
                f"I couldn't DM {member.mention}. Their DMs are closed, so nothing was sent "
                "and your stock wasn't touched.",
                ephemeral=True,
            )

        if path:
            write_stock(path, remaining)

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
            "🎉 GIVEAWAY ENDED",
            f"**{g['prize']}**\n\n{DIVIDER}",
            color=discord.Color.dark_grey(),
        )
        winner = f"<@{g['winner_id']}>" if g.get("winner_id") else "Nobody this time"
        embed.add_field(name="🏆 Winner", value=winner, inline=True)
        embed.add_field(name="🎟️ Entries", value=str(entries), inline=True)
        embed.add_field(name="👤 Host", value=f"<@{g['host_id']}>", inline=True)
    else:
        end = int(g["end_ts"])
        embed = styled(
            "🎉 GIVEAWAY",
            f"**{g['prize']}**\n\nTap **🎉 Enter** below for a chance to win!\n\n{DIVIDER}",
        )
        embed.add_field(name="⏰ Ends", value=f"<t:{end}:R>\n<t:{end}:f>", inline=True)
        embed.add_field(name="🎟️ Entries", value=str(entries), inline=True)
        embed.add_field(name="👤 Host", value=f"<@{g['host_id']}>", inline=True)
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
            return await interaction.response.send_message("This giveaway has ended.", ephemeral=True)
        if interaction.user.id in g["entrants"]:
            return await interaction.response.send_message("You're already in! 🍀", ephemeral=True)
        g["entrants"].append(interaction.user.id)
        save_giveaways()
        await interaction.response.edit_message(embed=giveaway_embed(g))
        await interaction.followup.send("🎉 You're in! Good luck.", ephemeral=True)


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
                "I couldn't find this reward. Message the owner for help.", ephemeral=True
            )
        await interaction.response.send_message(
            "Here you go! The first message is your **username** and the second is your "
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
    embed = styled("🔑 Your account", color=discord.Color.green())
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
        f"🎉 Congratulations {member.display_name}! You won **{g['prize']}**! "
        "Here are your account details:",
        **banner_kwargs(embed=embed, **kwargs),
    )
    try:
        await member.send(
            "Please keep this to yourself and don't share it with anyone. "
            "If you have any questions or something isn't working, just message me. Enjoy! 🙌"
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
                f"🎉 Congrats {winner.mention}! You won the **{g['prize']}**! "
                "Check your DMs for the rewards!",
                allowed_mentions=discord.AllowedMentions(users=True),
            )
        elif entrants:
            await channel.send(
                f"The **{g['prize']}** giveaway ended, but I couldn't send the prize to anyone "
                "(their DMs are closed). Staff will sort it out."
            )
        else:
            await channel.send(f"The **{g['prize']}** giveaway ended and nobody entered. 😢")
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
            "Use a time like `30m`, `2h`, `1d` or `1d12h` (between 10 seconds and 30 days).",
            ephemeral=True,
        )
    kind = reward.value

    try:
        channel = await ensure_giveaway_channel(interaction.guild)
    except discord.HTTPException:
        return await interaction.followup.send(
            "I couldn't find or create a giveaways channel. Check that I have permission "
            "to manage channels.",
            ephemeral=True,
        )

    if kind == "Custom":
        if not username or not password:
            return await interaction.followup.send(
                "For Custom, fill in both the username and the password.", ephemeral=True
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
            "I couldn't post in the giveaways channel. Check the bot's permissions there.",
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
            "Restock channel not found. Run /setup-server first.", ephemeral=True
        )
    lines = []
    if maxed:
        lines.append(f"💎 **Maxed Accounts:** {maxed}")
    if custom:
        lines.append(f"🎨 **Custom Accounts:** {custom}")
    if specific:
        lines.append(f"🎯 **Specific Animemon Accounts:** {specific}")
    if pay_to_win:
        lines.append(f"💰 **Pay To Win Accounts:** {pay_to_win}")
    if not lines:
        return await interaction.response.send_message(
            "Put at least one amount above 0.", ephemeral=True
        )
    purchase = find_channel(interaction.guild, "purchase")
    where = purchase.mention if purchase else "the purchase channel"
    embed = styled(
        "🔔 Restock!",
        "**Wocks Shop is restocked, here's what's in stock!**\n\n"
        f"{DIVIDER}\n" + "\n".join(lines) + f"\n{DIVIDER}\n\nOpen a ticket in {where} to order.",
        color=discord.Color.green(),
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
MIN_ACCOUNT_AGE_DAYS = 5
SECURITY_FILE = os.path.join(BASE_DIR, "security.json")

ZERO_WIDTH = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")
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
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp")
IMAGE_HOSTS = (
    "cdn.discordapp.com", "media.discordapp.net", "tenor.com", "media.tenor.com",
    "giphy.com", "media.giphy.com", "i.imgur.com",
)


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


async def security_check(message: discord.Message) -> bool:
    """Returns True if the message broke a rule and was handled."""
    if message.guild is None or message.guild.id not in SECURITY_ENABLED:
        return False
    member = message.author
    if not isinstance(member, discord.Member) or is_exempt(member):
        return False

    content = ZERO_WIDTH.sub("", message.content or "")
    in_ticket = (getattr(message.channel, "topic", None) or "").startswith("ticket:")

    if INVITE_RE.search(content):
        await enforce(message, "Sent a Discord invite", content)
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


@bot.event
async def on_member_join(member: discord.Member):
    if member.guild.id not in SECURITY_ENABLED or member.bot:
        return
    age = discord.utils.utcnow() - member.created_at
    if age < timedelta(days=MIN_ACCOUNT_AGE_DAYS):
        days = age.total_seconds() / 86400
        reason = f"Your account must be at least {MIN_ACCOUNT_AGE_DAYS} days old to join. Come back once it is!"
        result = await kick_member(member, reason)
        await security_log(
            member.guild, result, member,
            f"Account too new (minimum is {MIN_ACCOUNT_AGE_DAYS} days)",
            detail=f"Account age: {days:.1f} days",
        )


@bot.event
async def on_message_edit(before: discord.Message, after: discord.Message):
    if before.content != after.content:
        await security_check(after)


@bot.tree.command(name="security", description="Turn server security on or off")
@app_commands.describe(enabled="True to turn security on, false to turn it off")
@app_commands.checks.has_permissions(administrator=True)
async def security(interaction: discord.Interaction, enabled: bool = True):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

    if not enabled:
        SECURITY_ENABLED.discard(guild.id)
        save_security()
        ch = find_channel(guild, "security")
        if ch:
            await ch.send(f"🔓 Security turned **off** by {interaction.user.mention}.",
                          allowed_mentions=discord.AllowedMentions.none())
        return await interaction.followup.send("🔓 Security is OFF.", ephemeral=True)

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
            title="🔐 Security is ON",
            description=(
                f"Turned on by {interaction.user.mention}.\n\n"
                "• Links (except images/GIFs) = kick\n"
                "• Discord invites = kick\n"
                "• Inappropriate images = kick\n"
                f"• Accounts under {MIN_ACCOUNT_AGE_DAYS} days old = kick on join\n\n"
                "Staff and admins are exempt. Every action is logged here."
            ),
            color=discord.Color.green(),
        ),
        allowed_mentions=discord.AllowedMentions.none(),
    )
    msg = f"✅ Security is ON. Logs go to {channel.mention}."
    if not os.getenv("OPENAI_API_KEY"):
        msg += "\n⚠️ Image scanning is OFF until you add the OPENAI_API_KEY variable on your host."
    await interaction.followup.send(msg, ephemeral=True)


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
            "Hey! Here's how to buy an Animemon account:\n"
            f"1. Check the prices in {pricing}\n"
            f"2. Go to {purchase} and pick what you want from the dropdown\n"
            "3. A private ticket opens with staff, tell them what you're after\n"
            "4. Pay how staff tells you\n"
            "5. Your account is sent straight to your DMs, so keep your DMs open 📩\n"
            "Any questions, just ask!"
        ),
        "price": f"Prices are in {pricing}. When you're ready, head to {purchase} to order 🛍️",
        "stock": f"You can see what's in stock in {restocks}. Want something? Open an order in {purchase}.",
        "legit": f"You can check feedback from other buyers in {vouches}. Any questions, open a ticket in {ticket} and staff will help.",
        "payment": f"Staff will go over the payment options with you in your ticket. Open one in {purchase} to get started.",
    }
    await message.reply(answers[topic], mention_author=False)


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or message.guild is None:
        return
    if await security_check(message):
        return
    await faq_reply(message)


# ---------- Reaction roles ----------
REACTION_FILE = os.path.join(BASE_DIR, "reaction_roles.json")

# Retro pixel-art emoji for the server (images are built in, nothing to upload)
EMOJI_DATA = {
    "wocksorb": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAADdklEQVR42u3dvWsUQRzG8URSiIUGbSwkIEiKEAQDgkXKK4KkSJFGsQnYJlgFtQghjZJK4h9gpaZMcQSLFCIprCJISOAQhGBho2hqITY2O+qt687s7e19vt2wx97u5snveXZuXoaGAAAAAAAAAABAkxlu2g1dGp08SXn+T9/2G/XMTvkfGGwIgAAgAzTI05fndpNez/rWdKMygwrAAkAAkAHq6vlFPX26dS7q9ezufM+09zrFrmfn4H6tM4EKwAJAAJAB6ur5eZ4+diPbPnob1/PLEmaGumUCFYAFgAAgA9TF8xefdff8d8/jXk9sz++3TKACsAAQAGSAunh+bI8PGR253vV4+9VOpX+AzTePM+2jr+1KM4EKwAJAAJAB+tXzr00tZNof3+8nfWCXr05m2k/Xn5TqBwjpfN6tNBOoACwABICBZSS158ceo5fn+TeXriR9YNsb2e+bnWl17UcoOoZw/GLuvIOTmJlABWABIADIAFVR9L2/154fEn7f9saHrplgr7OqAoAAQAAYyAxQdNx+as+fO3jZ9fjWxK2omWBlKZsB1jZWVQAQAAgAdaBwP3Lqvv9wzF5sz390IXv8wZehqJkg5PD16Ux74e58qfPFHi+gArAAEAD0AzSFsp6fd76imeD3MYrzKgAIAAQAGWAof65eUY++fbac54e024fZB7a+kmn/WF4rdL6ivw2E7/0qAAgABIB+zQDhmjyzM3HP/+I4rueHHO91Mu0zkZ9Pas9XAUAAIABUlQHy1uEL59KF4+rzCPvm88b8lfb8zc1SzyN876/a81UAEAAIAKkyQNVr7xbNBFV7fq/f81UAEAAIAH+h9Jpz4TyB1kR27dup8WJ77S4u38u0Y88NDH/Pj+354dzAkDsPW6XOH3vdQBWABYAAIAPUJQOE5P02UPUaQVV7vgwAFgACQCJqPzcwb7xA6MHp1wqu1vNVABAACAB17QdI3S+Qt95+ONcu3NMn9R5CqT3fnkFgASAA9EsGKJsJiu6xU5QwM4T0ety+vYPBAkAAaEoGyMsEY+dnM8f/Yd+8pDTd81UAEAAIAL+ofDzAHzzupNvnU2eCQfN8FQAEAAJArzJA2UyQR15mGHTPVwFAACAA1CUDpM4EqT39P+5HBQABgABQB4abdkPheIMKMooKAAIAAQAAAAAAAAAAAKBu/AQi91vhvW5ZgQAAAABJRU5ErkJggg==",
    "wocksupdate": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAACDUlEQVR42u3dvyuEcRzAcSduMMhoUFa/5ktZbCZlIZMy+AtE/gT5MTHoUiSDMCgT3WCxyICQZCGD8SwWA6Pu0v1wd+6e5/t6beeucz3Pu8/30y3X1AQAAAAAAMRZotE+UFfHwJfb8uM1e1vTe9TsEodNAALADtBAZ/zpRSaoG5De3C34/GF6u6Y7gQngCEAABKvlv8/8Ymf81fW9u2ICIAAEQAR3gGJnvjPeBEAACIAwvgco1+LyTqwv+MLclAmAABAAdoASTC5tRfoC781PmwAIAAEgAASAABAAvgco0dnlZ1Xf72S2teDzI6ufJgACQADYAWKg2Jlf7PVx3wlMAEcAAsAOEOqZH/pOYAI4AhAAdgBnfpg7gQngCEAA2AGiKv8Mfjg7ynn8fDxe0ft3jx6U9fqe4TETAAEgAOwAdVDrMzhqZ7wJgAAQAAJAAAgAARCl7wFeHh4rfIf+un6epAmAABAAdoC66J25y3n88eb3CkwABIAACGEHyNfW2eeumwAIAAEQgR0gebPiLpkACAABEMAO0Gi/q2cCIAAEgAAQAAJAAPgeoHrW1zaCvgGpwZQJgAAQAEHuAPnO93PPxKGJi1g9bwIgAASAHeB370+ZvL+0x+p5EwABIABC2QHSm7uusgmAABAAAkAACAAB0BgStf4HXR0DXy7z371mbxMmAAJAAAAAAAAAAJTpGxC7eDI+LfN6AAAAAElFTkSuQmCC",
    "wocksannounce": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAACVUlEQVR42u3dL08bYRwH8CtBIgaamguZWHgBCwKFJGGyL2BqqZglqSTgyYJC8gIgQaIQpEFNEASiZmi2LHgwE9wTuGt3f+g99/m4pgTRfvP7fftc4ZIEAAAAAACIWc9LkG/1w/rTy8f3f26ies0WvMXdJgACgA7Amzv/12Qv83w/HSUxdQITwApAANABurrjQ+HOL9L2TmACWAEIAJ212Lkdv39Y8Bv+5j67u3FsAiAACAA6QCt3fGBQbue/cq2gVd8fMAGsAAQAHSDaHR/4ffkz83h5kJoACAACgA4Q4Y6vW9PXBp4ejjKvX2/lW88EQAAQAOahA8S24+dNuPPLdgITwApAANAB7HgTAAFAANAB8na+HV+tqs/2TQAEAAGgrnMAO75aVZ/tmwAIAAJAXR3AjjcBEAAEAAFAABAABAABQAAQAASAVpn5WsDl3W3u85sfP3lVTQAEAAEgwg6gI1TL3wVgBSAAxNIBynaErnWGpne+CYAAIABM2wHCe94MJ0nu/wj6kX5utDM4VzABEAAEgGbOAYrugxd2hO+D7H311q7PozpXOLj6mnl8ko5qfcPcLwArAAHgvTpAWadLqzP9/JfH+1o7w07SrvsGVn3twASwAhAAdIB5NZyMc58ve+3hbCt7LrFzsZ37OT+8T2A/+NxfdE5iAiAACAA6wP+Z9fsJVXeGps/+TQAEAAFAB5iuExSfKxR0hq0k91yg7Z/7TQAEAAEglg5QdWcIO8IwHUe1800ABAAB4J/a91l47+G6P+djAiAACAAAAAAAAAAAQEc9A7sitLM5l5AJAAAAAElFTkSuQmCC",
    "wocksrestock": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAACHUlEQVR42u3cMU7CUACA4WLQyRjiTIwxxolZOQATcfQMzh7AkTN4AM/gyOCIhpGJgRDDZBwYjIMm1MGJmrSWUkvp922GUOrrn/ceFQkCAKCKaoagXMLPQbh0Affama7hjiGtNgEIAAEgAASAAHAfgI16n//L7sXyz19P8Rc44T6BGcASgACwB6CcewR/C8ASgABYUb3oE2g2WmGVL8BsPqqZARAAAmAb7wMkrfH926NKX4BO76XQPYIZwBKAALAHyGuNnz42Y58/7E+Xfm4EJ1s94KedRarxuOrVc90jmAEsAQiAykr9t4Domp/8Pn5hlDNIGt9OLwiz7AnMAJYABIA9wKrGk7f4973B4VqPV/r7ABs2HmYASwACQAAIAAEgAASAABAAAmDr1bf9F+xep7v3Hv1M3uvkwAyAABAAAkAACAAB4D5ASZ1fTmMfv7sxAyAABIA9wF8Mxu+xj3dTfg4+6XhppX39TTuf5NffMQMgAARAIXuA9tl+rieY9/HX/frRNTvr+Sc9/374YQZAAAiAQvYAZfP8cBz7ePQzgWYABIAAsAcop6qt6WYABIAAsAf4Ef3fvnXfqzcDIAAEgAAQAAJAAAgAASAABIAAEAACQAAIAAEgAASAABAAAkAACAABIAAEwD/buO8KTnv8vM9/3cf3XcFYAhAAAkAACAABUKBa1gM0G63QMBZnNh/VzAAIAAEAAAAAAAAQ8Q2cGG+I+D44uwAAAABJRU5ErkJggg==",
    "wocksgiveaway": "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAYAAADDPmHLAAACqElEQVR42u3dMWsTYRgH8ItEl3ZwakGig5OVjgUddBAc8gHEMULRwdWxH8LVzQ8gzhJcHHQQKeIg0tmWQKWDS5YucRPuLeS4vu97ucv9fltok7x5++d5nrtcmqIAAAAA+mIQ+wCL86+L0gNeuz+wrd1xxRYIAAJAXw3btqDR9d1FzP1P/v4c9Hl9KgACgACQagYIj/MvuHqv1u/f3Hq+9OEO79yNekF7R8UipgdX9fhVr08FQAAQABLJ/l5A2FNje2isvaNfWWeQ1OvLPROoAFoAAoDzAOtie/ygdPt0+iWqx09Pfpduj0e3VAAEAAHADJDhuD/suXU9y7xhseurmiHC/QrfO0h9XkAF0AIQAMwAqYQ9Kuxhqz7X3nbeC0ALQADoygwQe5183ePkVWt6fVX7GzsjqABaAAKAGeCyPen4w+OkCzp9NVvrDd9+fWPpz4+L8s8/vZ0u/f3J+92o9wpUAC0AAcAMcFnzH4dJF7Q5iXyAP3k3bHMyi9yvmQqAACAArMUM0DbzrXfl4+7x09Lt8HMCofCavycHQxUAAUAAEAAEAAFAABAABAABQADosugT3d++n7X6BT4arffrUwEQAASApmaA8Lrz8Lr0UOrPDdT2MXKG2B9nXV71df/DWn8PFQABQABo6jxA2IPq/r+A1J8rCG0Ut6Pun3t9sfutAiAACAACgAAgAAgATZ4H6LuNl59Lt+dvHqoACAACgBmgBz22az1fBUAAEAC6MgN0vceqAAgAAoAZoJ/afh5DBdACEADMAOTR9vMYKoAWgABgBnBcrQIgAAgAZgDH1f2ZUVQALQABwAygh/ZjRlEBEAAEgKZmgKr/hXvBi52kz+/7AlQABAABQAAQAAQAAeC/Qe4nqPv9AZSl/n4AFQABQAAAAAAAeucf+jW4rV3pWW4AAAAASUVORK5CYII=",
}

ROLE_OPTIONS = [
    {"role": "Update Pings", "emoji": "wocksupdate", "fallback": "🔔",
     "desc": "Bot and server updates"},
    {"role": "Announcement Pings", "emoji": "wocksannounce", "fallback": "📢",
     "desc": "Big news and announcements"},
    {"role": "Restock Pings", "emoji": "wocksrestock", "fallback": "📦",
     "desc": "The moment accounts are restocked"},
    {"role": "Giveaway Pings", "emoji": "wocksgiveaway", "fallback": "🎉",
     "desc": "Free account giveaways"},
]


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
        topic="React to pick your ping roles. Remove your reaction to turn a ping off.",
    )


async def ensure_emoji(guild: discord.Guild, name: str) -> Optional[discord.Emoji]:
    """Adds one of the server emoji. An older emoji with the same name is replaced by the new art."""
    old = discord.utils.get(guild.emojis, name=name)
    if old:
        try:
            await old.delete(reason="Replacing with the latest wocks shop emoji")
        except discord.HTTPException:
            return old  # can't replace it, keep using the old one
    try:
        return await guild.create_custom_emoji(
            name=name, image=base64.b64decode(EMOJI_DATA[name]), reason="wocks shop role emoji"
        )
    except discord.HTTPException:
        return None  # no free emoji slots or no permission, the normal emoji is used instead


@bot.tree.command(name="create-roles", description="Create the ping roles and a channel to pick them")
@app_commands.checks.has_permissions(administrator=True)
async def create_roles(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    warnings = []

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
                role = await role.edit(
                    permissions=discord.Permissions.none(), mentionable=True, hoist=False,
                    reason="Ping roles never get permissions",
                )
        except discord.HTTPException:
            warnings.append(f"Couldn't set up **{opt['role']}**. Move my role above it and try again.")
            continue
        if role.permissions.value != 0:
            warnings.append(f"**{opt['role']}** still has permissions, so I left it out.")
            continue

        emoji = await ensure_emoji(guild, opt["emoji"])
        shown = str(emoji) if emoji else opt["fallback"]
        key = str(emoji.id) if emoji else opt["fallback"]
        mapping[key] = role.id
        rows.append(f"{shown} **{role.name}**: {opt['desc']}")
        reactions.append(emoji if emoji else opt["fallback"])

    if not mapping:
        return await interaction.followup.send(
            "I couldn't set up any roles.\n" + "\n".join(warnings), ephemeral=True
        )

    orb = await ensure_emoji(guild, "wocksorb")
    orb_text = str(orb) if orb else "🔮"
    embed = styled(
        "Pick your pings",
        f"{orb_text} React below to get pinged for what you care about. "
        "Remove your reaction to turn it off.\n\n"
        f"{DIVIDER}\n" + "\n".join(rows) + f"\n{DIVIDER}",
    )
    embed.add_field(
        name="🔒 Safe roles",
        value="These roles are only for pings. They don't give any permissions.",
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

    msg = f"✅ Roles ready in {channel.mention}. Reacting gives the role, un-reacting removes it."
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


bot.run(TOKEN)
