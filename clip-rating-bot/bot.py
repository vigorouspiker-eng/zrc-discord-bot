import discord
from discord.ext import commands
import aiosqlite
import os
from dotenv import load_dotenv
from collections import defaultdict
import asyncio

load_dotenv()

# ================== CONFIG ==================
TOKEN = os.getenv('DISCORD_TOKEN')
RATING_CHANNEL_ID = None
ANNOUNCE_CHANNEL_ID = None

RATING_EMOJIS = {
    '1️⃣': 1, '2️⃣': 2, '3️⃣': 3, '4️⃣': 4, '5️⃣': 5,
    '6️⃣': 6, '7️⃣': 7, '8️⃣': 8, '9️⃣': 9,
}

MIN_VOTES = 5

# === YOUR EXACT POINT VALUES ===
POINTS_PER_RATING = {
    1: -50, 2: -45, 3: -40, 4: -20, 5: 0,
    6: 10, 7: 40, 8: 60, 9: 85,
}

RATING_THRESHOLDS = {
    1800: "Legendary",
    1500: "Pro",
    1000: "Elite",
    750: "Challenger",
    500: "Amateur"
}

intents = discord.Intents.default()
intents.message_content = True
intents.reactions = True
intents.members = True

bot = commands.Bot(command_prefix='!', intents=intents)
db = None

# ================== DATABASE ==================
async def init_db():
    global db
    db = await aiosqlite.connect('database.db')
    await db.execute('''
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY, 
            username TEXT,
            rating INTEGER DEFAULT 100, 
            total_points INTEGER DEFAULT 0
        )
    ''')
    await db.execute('''CREATE TABLE IF NOT EXISTS processed_messages (message_id INTEGER PRIMARY KEY)''')
    await db.commit()
    print("✅ Database ready (Starting Rating = 100)")

async def get_user_rating(user_id):
    async with db.execute("SELECT rating, total_points FROM users WHERE user_id = ?", (user_id,)) as cursor:
        row = await cursor.fetchone()
        if row: return row[0], row[1]
    await db.execute("INSERT INTO users (user_id, username, rating) VALUES (?, ?, 100)", (user_id, "unknown"))
    await db.commit()
    return 100, 0

async def get_clip_tier(rating):
    if rating >= 9: return "👑 GOATED", "#F1C40F"
    elif rating >= 7: return "🔥 DECENT", "#FF9900"
    elif rating >= 5: return "😐 AVERAGE", "#95A5A6"
    else: return "💩 FLOPPY", "#784315"

async def assign_roles(member, new_rating):
    if not member or not member.guild: return
    for threshold, role_name in sorted(RATING_THRESHOLDS.items(), reverse=True):
        if new_rating >= threshold:
            role = discord.utils.get(member.guild.roles, name=role_name)
            if role:
                try:
                    await member.add_roles(role)
                except:
                    pass
            break

async def update_user_score(user_id, username, points, member=None):
    current_rating, total = await get_user_rating(user_id)
    new_total = total + points
    new_rating = max(100, current_rating + points)   # Direct use of your points

    await db.execute('''
        INSERT INTO users (user_id, username, rating, total_points)
        VALUES (?, ?, ?, ?) 
        ON CONFLICT(user_id) DO UPDATE SET
            username = excluded.username, 
            rating = ?, 
            total_points = ?
    ''', (user_id, username, new_rating, new_total, new_rating, new_total))
    await db.commit()

    if member:
        await assign_roles(member, new_rating)
    return current_rating, new_rating

# ================== EVENTS ==================
@bot.event
async def on_ready():
    print(f'✅ Bot is online as {bot.user}')
    await init_db()

@bot.event
async def on_raw_reaction_add(payload):
    if payload.user_id == bot.user.id: return
    if payload.channel_id != RATING_CHANNEL_ID: return

    channel = bot.get_channel(payload.channel_id)
    if not channel: return
    
    try:
        message = await channel.fetch_message(payload.message_id)
    except:
        return

    async with db.execute("SELECT 1 FROM processed_messages WHERE message_id = ?", (message.id,)) as cursor:
        if await cursor.fetchone():
            return

    reaction_counts = defaultdict(int)
    for reaction in message.reactions:
        emoji_str = str(reaction.emoji)
        if emoji_str in RATING_EMOJIS:
            try:
                count = 0
                async for user in reaction.users():
                    if not user.bot:
                        count += 1
                reaction_counts[emoji_str] = count
            except:
                continue

    rating = await calculate_rating(reaction_counts)
    if not rating:
        return

    author = message.author
    if author.bot: return

    points = POINTS_PER_RATING.get(rating, 0)
    member = message.guild.get_member(author.id) if message.guild else None

    await db.execute("INSERT INTO processed_messages (message_id) VALUES (?)", (message.id,))
    await db.commit()

    old_rating, new_rating = await update_user_score(author.id, author.name, points, member)

    announce_channel = bot.get_channel(ANNOUNCE_CHANNEL_ID)
    if announce_channel:
        change = new_rating - old_rating
        arrow = "🟢 ↑" if change > 0 else "🔴 ↓" if change < 0 else "➖"
        tier_name, tier_color = await get_clip_tier(rating)
        
        embed = discord.Embed(
            title="✅ Clip Rated",
            description=f"{author.mention} **{rating}/10** • {tier_name}",
            color=int(tier_color[1:], 16)
        )
        embed.add_field(name="Rating Change", value=f"`{old_rating} → {new_rating}` {arrow} **{change:+}**", inline=False)
        await announce_channel.send(embed=embed)

# ================== COMMANDS ==================
@bot.command()
@commands.has_permissions(administrator=True)
async def setchannel(ctx, channel: discord.TextChannel):
    global RATING_CHANNEL_ID
    RATING_CHANNEL_ID = channel.id
    await ctx.send(f"📍 Clip rating channel set to {channel.mention}")

@bot.command()
@commands.has_permissions(administrator=True)
async def setannounce(ctx, channel: discord.TextChannel):
    global ANNOUNCE_CHANNEL_ID
    ANNOUNCE_CHANNEL_ID = channel.id
    await ctx.send(f"📢 Announcements set to {channel.mention}")

@bot.command()
@commands.has_permissions(administrator=True)
async def resetrating(ctx, member: discord.Member):
    await db.execute("UPDATE users SET rating = 100, total_points = 0 WHERE user_id = ?", (member.id,))
    await db.commit()
    await ctx.send(f"✅ Reset **{member.display_name}** rating to **100**")

@bot.command()
async def leaderboard(ctx):
    async with db.execute("SELECT user_id, username, rating FROM users ORDER BY rating DESC LIMIT 15") as cursor:
        rows = await cursor.fetchall()
    if not rows:
        return await ctx.send("No scores yet!")
    embed = discord.Embed(title="🏆 Rating Leaderboard", color=0x00ff00)
    medals = ["🥇", "🥈", "🥉"]
    for i, (user_id, username, rating) in enumerate(rows, 1):
        member = ctx.guild.get_member(user_id)
        display_name = member.display_name if member else username
        mention = member.mention if member else username
        role_name = "Unranked"
        for threshold, rname in sorted(RATING_THRESHOLDS.items(), reverse=True):
            if rating >= threshold:
                role_name = rname
                break
        title = f"{medals[i-1]} {display_name}" if i <= 3 else f"#{i} {display_name}"
        embed.add_field(name=title, value=f"{mention}\n**Rating:** {rating}\n**Role:** {role_name}", inline=False)
    await ctx.send(embed=embed)

@bot.command()
async def myrating(ctx):
    rating, pts = await get_user_rating(ctx.author.id)
    role_name = "Unranked"
    for threshold, rname in sorted(RATING_THRESHOLDS.items(), reverse=True):
        if rating >= threshold:
            role_name = rname
            break
    await ctx.send(f"📊 **{ctx.author.display_name}**\n**Rating:** {rating}\n**Role:** {role_name}\n**Total Points:** {pts}")

async def calculate_rating(reaction_counts):
    total_votes = sum(reaction_counts.values())
    if total_votes < MIN_VOTES:
        return None
    weighted_sum = sum(RATING_EMOJIS.get(str(emoji), 0) * count for emoji, count in reaction_counts.items())
    avg = weighted_sum / total_votes
    return max(1, min(9, round(avg)))

bot.run(TOKEN)