import os
import json
import random
import asyncio
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

TOKEN = os.getenv("DISCORD_BOT_TOKEN")
DATA_FILE = Path("scrim_data.json")
MAX_PLAYERS = 10

intents = discord.Intents.default()
bot = commands.Bot(command_prefix="!", intents=intents)
data = {}
locks = {}

def load_data():
    global data
    if DATA_FILE.exists():
        try:
            data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}

def save_data():
    DATA_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

def players_for(guild_id):
    key = str(guild_id)
    if key not in data:
        data[key] = {"players": []}
    return data[key]["players"]

def lock_for(guild_id):
    if guild_id not in locks:
        locks[guild_id] = asyncio.Lock()
    return locks[guild_id]

@bot.event
async def on_ready():
    load_data()
    try:
        synced = await bot.tree.sync()
        print(f"로그인 완료: {bot.user} / 명령어 {len(synced)}개")
    except Exception as error:
        print(f"명령어 동기화 오류: {error}")
    print("봇이 실행 중입니다.")

@bot.tree.command(name="내전참가", description="롤 내전 참가 신청")
async def join(interaction: discord.Interaction):
    if not interaction.guild:
        return await interaction.response.send_message("서버에서만 사용할 수 있어.", ephemeral=True)
    async with lock_for(interaction.guild.id):
        players = players_for(interaction.guild.id)
        if interaction.user.id in players:
            return await interaction.response.send_message("이미 참가 신청했어.", ephemeral=True)
        if len(players) >= MAX_PLAYERS:
            return await interaction.response.send_message("10명이 모여 모집이 마감됐어.", ephemeral=True)
        players.append(interaction.user.id)
        save_data()
        count = len(players)
    await interaction.response.send_message(f"{interaction.user.mention} 참가 완료! ({count}/10명)")

@bot.tree.command(name="내전취소", description="내전 참가 취소")
async def leave(interaction: discord.Interaction):
    if not interaction.guild:
        return await interaction.response.send_message("서버에서만 사용할 수 있어.", ephemeral=True)
    async with lock_for(interaction.guild.id):
        players = players_for(interaction.guild.id)
        if interaction.user.id not in players:
            return await interaction.response.send_message("참가 목록에 없어.", ephemeral=True)
        players.remove(interaction.user.id)
        save_data()
        count = len(players)
    await interaction.response.send_message(f"{interaction.user.mention} 참가 취소했어. 현재 {count}/10명.")

@bot.tree.command(name="참가자", description="현재 내전 참가자 확인")
async def show_players(interaction: discord.Interaction):
    if not interaction.guild:
        return await interaction.response.send_message("서버에서만 사용할 수 있어.", ephemeral=True)
    players = players_for(interaction.guild.id)
    mentions = "\n".join(f"{i}. <@{uid}>" for i, uid in enumerate(players, 1)) or "아직 참가자가 없어."
    await interaction.response.send_message(f"**내전 참가자 ({len(players)}/10명)**\n{mentions}")

@bot.tree.command(name="팀나누기", description="참가자 10명을 무작위 5대5로 나누기")
async def split(interaction: discord.Interaction):
    if not interaction.guild:
        return await interaction.response.send_message("서버에서만 사용할 수 있어.", ephemeral=True)
    async with lock_for(interaction.guild.id):
        players = list(players_for(interaction.guild.id))
        if len(players) != 10:
            return await interaction.response.send_message(f"10명이 필요해. 현재 {len(players)}명이야.", ephemeral=True)
        random.shuffle(players)
    blue = "\n".join(f"• <@{uid}>" for uid in players[:5])
    red = "\n".join(f"• <@{uid}>" for uid in players[5:])
    embed = discord.Embed(title="롤 내전 팀 추첨 결과", description="무작위 5대5 배정 완료!", color=discord.Color.blurple())
    embed.add_field(name="🔵 블루팀", value=blue, inline=True)
    embed.add_field(name="🔴 레드팀", value=red, inline=True)
    await interaction.response.send_message(embed=embed)

@bot.tree.command(name="내전초기화", description="참가자 목록 초기화 (서버 관리 권한 필요)")
@app_commands.default_permissions(manage_guild=True)
async def reset(interaction: discord.Interaction):
    if not interaction.guild:
        return await interaction.response.send_message("서버에서만 사용할 수 있어.", ephemeral=True)
    async with lock_for(interaction.guild.id):
        data[str(interaction.guild.id)] = {"players": []}
        save_data()
    await interaction.response.send_message("참가자 목록을 초기화했어.")

if not TOKEN:
    raise RuntimeError("DISCORD_BOT_TOKEN 환경 변수를 설정해 주세요. README.md를 확인하세요.")

bot.run(TOKEN)
