import os
import discord
from discord import app_commands
from discord.ext import commands

TOKEN = os.getenv("DISCORD_TOKEN")

STAFF_ROLE = "Staff"
CUSTOMER_ROLE = "Customer"
TICKET_CATEGORY = "🎫 TICKETS"

# Edit these: name -> (price, description)
PRODUCTS = {
    "Maxed Account": ("$10", "Fully maxed Animemon account"),
    "Specific Animemon Account": ("$15", "Account with the Animemon you choose"),
    "Custom Order": ("Ask staff", "Tell us exactly what you want"),
}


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
    category = discord.utils.get(guild.categories, name=TICKET_CATEGORY)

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

    embed = discord.Embed(
        title="🎫 New Ticket",
        description=(
            f"Hey {user.mention}, staff will be with you shortly.\n\n"
            f"**Order:** {product}\n"
            "Please tell us what you want and how you'd like to pay."
        ),
        color=discord.Color.purple(),
    )
    await channel.send(
        content=(staff.mention if staff else None), embed=embed, view=CloseView()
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
            discord.SelectOption(label=name, description=f"{price} - {desc}"[:100], value=name)
            for name, (price, desc) in PRODUCTS.items()
        ],
    )
    async def buy(self, interaction: discord.Interaction, select: discord.ui.Select):
        await create_ticket(interaction, select.values[0])


# ---------- Bot ----------
class Bot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix="!", intents=discord.Intents.default())

    async def setup_hook(self):
        self.add_view(TicketView())
        self.add_view(CloseView())
        self.add_view(ProductView())
        await self.tree.sync()


bot = Bot()


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user}")


@bot.tree.command(name="setup-server", description="Set up the whole Animemon store server")
@app_commands.checks.has_permissions(administrator=True)
async def setup_server(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild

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
        existing = discord.utils.get(guild.categories, name=name)
        return existing or await guild.create_category(name, overwrites=overwrites or {})

    async def text(name, cat, overwrites):
        existing = discord.utils.get(guild.text_channels, name=name)
        return existing or await guild.create_text_channel(name, category=cat, overwrites=overwrites)

    # INFO
    info_cat = await category("📢 INFORMATION")
    welcome = await text("👋┃welcome", info_cat, read_only)
    rules = await text("📜┃rules", info_cat, read_only)
    info = await text("ℹ️┃info", info_cat, read_only)
    instructions = await text("📖┃instructions", info_cat, read_only)
    await text("📣┃announcements", info_cat, read_only)

    # STORE
    store_cat = await category("🛒 STORE")
    pricing = await text("💰┃pricing", store_cat, read_only)
    purchase = await text("🛍️┃purchase", store_cat, read_only)
    await text("⭐┃vouches", store_cat, chat)
    await text("📦┃restocks", store_cat, read_only)

    # SUPPORT
    support_cat = await category("🎧 SUPPORT")
    ticket = await text("🎫┃create-ticket", support_cat, read_only)
    await text("❓┃faq", support_cat, read_only)

    # Ticket category (hidden, tickets go here)
    await category(TICKET_CATEGORY, hidden_category)

    # COMMUNITY
    comm_cat = await category("💬 COMMUNITY")
    await text("💬┃general", comm_cat, chat)
    await text("🎮┃animemon-talk", comm_cat, chat)

    # CUSTOMERS
    cust_cat = await category("✅ CUSTOMERS ONLY", customers_only)
    await text("🔒┃customer-chat", cust_cat, customers_only)

    # STAFF
    staff_cat = await category("🛡️ STAFF", staff_only)
    await text("🛡️┃staff-chat", staff_cat, staff_only)
    await text("📋┃orders-log", staff_cat, staff_only)

    # ---- Post panels ----
    await welcome.send(
        embed=discord.Embed(
            title="Welcome to the Animemon Store!",
            description="Buy maxed Animemon accounts or accounts with the Animemon you want.\n"
            "Read the rules and open a ticket in the purchase channel to order.",
            color=discord.Color.purple(),
        )
    )
    await rules.send(
        embed=discord.Embed(
            title="📜 Rules",
            description="1. Be respectful.\n2. No spam or advertising.\n"
            "3. No chargebacks / scamming.\n4. Follow staff instructions.\n"
            "5. All sales are final unless staff says otherwise.",
            color=discord.Color.red(),
        )
    )
    await info.send(
        embed=discord.Embed(
            title="ℹ️ Info",
            description="We sell Animemon accounts:\n• Maxed accounts\n"
            "• Accounts with a specific Animemon of your choice\n• Custom orders\n\n"
            "Accounts are delivered by staff after payment is confirmed.",
            color=discord.Color.blurple(),
        )
    )
    await instructions.send(
        embed=discord.Embed(
            title="📖 How to buy",
            description="1. Check the pricing channel.\n"
            "2. Go to the purchase channel and pick what you want.\n"
            "3. A private ticket opens with staff.\n"
            "4. Pay as staff instructs.\n5. Receive your account details in the ticket.",
            color=discord.Color.green(),
        )
    )

    price_lines = "\n".join(f"**{n}** - {p}\n{d}\n" for n, (p, d) in PRODUCTS.items())
    await pricing.send(
        embed=discord.Embed(title="💰 Pricing", description=price_lines, color=discord.Color.gold())
    )
    await purchase.send(
        embed=discord.Embed(
            title="🛍️ Purchase",
            description="Pick what you want from the menu below to open an order ticket.",
            color=discord.Color.purple(),
        ),
        view=ProductView(),
    )
    await ticket.send(
        embed=discord.Embed(
            title="🎫 Support",
            description="Need help? Click the button to open a ticket.",
            color=discord.Color.blurple(),
        ),
        view=TicketView(),
    )

    await interaction.followup.send("✅ Server set up!", ephemeral=True)


@setup_server.error
async def setup_error(interaction: discord.Interaction, error):
    msg = "You need Administrator to use this."
    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)


bot.run(TOKEN)
