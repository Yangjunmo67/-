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
registered_recruitment_views = set()


def load_data():
    global data
    if DATA_FILE.exists():
        try:
            data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
    else:
        data = {}

    # 기존 scrim_data.json 형식도 유지하면서 새 모집 메시지 정보 필드를 추가합니다.
    for guild_data in data.values():
        if isinstance(guild_data, dict):
            guild_data.setdefault("players", [])
            guild_data.setdefault("recruitment_channel_id", None)
            guild_data.setdefault("recruitment_message_id", None)


def save_data():
    DATA_FILE.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def guild_data_for(guild_id):
    key = str(guild_id)
    if key not in data or not isinstance(data[key], dict):
        data[key] = {
            "players": [],
            "recruitment_channel_id": None,
            "recruitment_message_id": None,
        }
    data[key].setdefault("players", [])
    data[key].setdefault("recruitment_channel_id", None)
    data[key].setdefault("recruitment_message_id", None)
    return data[key]


def players_for(guild_id):
    return guild_data_for(guild_id)["players"]


def lock_for(guild_id):
    if guild_id not in locks:
        locks[guild_id] = asyncio.Lock()
    return locks[guild_id]


def recruitment_embed(guild_id):
    players = players_for(guild_id)
    player_list = "\n".join(
        f"{index}. <@{user_id}>"
        for index, user_id in enumerate(players, start=1)
    )
    if not player_list:
        player_list = "아직 참가자가 없어. 아래 버튼을 눌러 참가해!"

    embed = discord.Embed(
        title="🎮 롤 내전 모집",
        description=player_list,
        color=discord.Color.blurple(),
    )
    embed.add_field(name="참가 인원", value=f"{len(players)}/{MAX_PLAYERS}명", inline=False)
    if len(players) >= MAX_PLAYERS:
        embed.set_footer(text="10명이 모여 모집이 마감됐어.")
    else:
        embed.set_footer(text="참가/취소 버튼을 눌러 신청을 변경할 수 있어.")
    return embed


async def refresh_recruitment_message(guild_id):
    state = guild_data_for(guild_id)
    channel_id = state.get("recruitment_channel_id")
    message_id = state.get("recruitment_message_id")
    if not channel_id or not message_id:
        return

    channel = bot.get_channel(int(channel_id))
    if channel is None:
        try:
            channel = await bot.fetch_channel(int(channel_id))
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return

    try:
        message = await channel.fetch_message(int(message_id))
        await message.edit(
            embed=recruitment_embed(guild_id),
            view=RecruitmentView(guild_id),
        )
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        return


class RecruitmentView(discord.ui.View):
    # timeout=None 및 고정 custom_id를 사용해 봇 재시작 후에도 버튼을 유지합니다.
    def __init__(self, guild_id):
        super().__init__(timeout=None)
        self.guild_id = guild_id

    @discord.ui.button(
        label="참가 / 취소",
        style=discord.ButtonStyle.success,
        emoji="🙋",
        custom_id="scrim:toggle_participation",
    )
    async def toggle_participation(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        if not interaction.guild or interaction.guild.id != self.guild_id:
            return await interaction.response.send_message(
                "이 모집 버튼은 해당 서버에서만 사용할 수 있어.",
                ephemeral=True,
            )

        user_id = interaction.user.id
        async with lock_for(self.guild_id):
            players = players_for(self.guild_id)
            if user_id in players:
                players.remove(user_id)
                message = "내전 참가를 취소했어."
            elif len(players) >= MAX_PLAYERS:
                return await interaction.response.send_message(
                    "이미 10명이 모여 모집이 마감됐어.",
                    ephemeral=True,
                )
            else:
                players.append(user_id)
                message = "내전 참가 신청 완료!"

            save_data()
            updated_embed = recruitment_embed(self.guild_id)

        await interaction.response.edit_message(embed=updated_embed, view=self)
        await interaction.followup.send(message, ephemeral=True)


@bot.event
async def on_ready():
    load_data()
    try:
        synced = await bot.tree.sync()
        print(f"로그인 완료: {bot.user} / 명령어 {len(synced)}개")
    except Exception as error:
        print(f"명령어 동기화 오류: {error}")

    # 저장된 모집 메시지의 버튼을 재시작 후에도 다시 연결합니다.
    for guild_id_text, guild_data in data.items():
        message_id = guild_data.get("recruitment_message_id")
        if not message_id:
            continue
        guild_id = int(guild_id_text)
        if message_id not in registered_recruitment_views:
            bot.add_view(RecruitmentView(guild_id), message_id=int(message_id))
            registered_recruitment_views.add(message_id)

    print("봇이 실행 중입니다.")


@bot.tree.command(name="내전모집", description="참가 버튼이 있는 롤 내전 모집 메시지 만들기")
async def recruit(interaction: discord.Interaction):
    if not interaction.guild:
        return await interaction.response.send_message(
            "서버에서만 사용할 수 있어.",
            ephemeral=True,
        )

    guild_id = interaction.guild.id
    async with lock_for(guild_id):
        embed = recruitment_embed(guild_id)
        view = RecruitmentView(guild_id)
        await interaction.response.send_message(embed=embed, view=view)
        message = await interaction.original_response()

        state = guild_data_for(guild_id)
        state["recruitment_channel_id"] = interaction.channel_id
        state["recruitment_message_id"] = message.id
        save_data()

        if message.id not in registered_recruitment_views:
            bot.add_view(view, message_id=message.id)
            registered_recruitment_views.add(message.id)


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
    await refresh_recruitment_message(interaction.guild.id)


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
    await refresh_recruitment_message(interaction.guild.id)


@bot.tree.command(name="참가자", description="현재 내전 참가자 확인")
async def show_players(interaction: discord.Interaction):
    if not interaction.guild:
        return await interaction.response.send_message("서버에서만 사용할 수 있어.", ephemeral=True)
    players = players_for(interaction.guild.id)
    mentions = "\n".join(
        f"{index}. <@{user_id}>"
        for index, user_id in enumerate(players, start=1)
    ) or "아직 참가자가 없어."
    await interaction.response.send_message(f"**내전 참가자 ({len(players)}/{MAX_PLAYERS}명)**\n{mentions}")


@bot.tree.command(name="팀나누기", description="현재 참가 인원에 맞춰 무작위로 블루팀과 레드팀 나누기")
async def split(interaction: discord.Interaction):
    if not interaction.guild:
        return await interaction.response.send_message("서버에서만 사용할 수 있어.", ephemeral=True)

    async with lock_for(interaction.guild.id):
        players = list(players_for(interaction.guild.id))
        if len(players) < 2:
            return await interaction.response.send_message(
                f"팀을 나누려면 최소 2명이 필요해. 현재 {len(players)}명이야.",
                ephemeral=True,
            )
        random.shuffle(players)

    # 인원이 홀수면 한 팀에 한 명 더 배정합니다. 어느 팀이 더 많을지는 무작위입니다.
    blue_size = len(players) // 2
    if len(players) % 2 and random.choice([True, False]):
        blue_size += 1

    blue_players = players[:blue_size]
    red_players = players[blue_size:]
    blue = "\n".join(f"• <@{user_id}>" for user_id in blue_players)
    red = "\n".join(f"• <@{user_id}>" for user_id in red_players)

    embed = discord.Embed(
        title="롤 내전 팀 추첨 결과",
        description=f"참가 인원 {len(players)}명 · 무작위 팀 배정",
        color=discord.Color.blurple(),
    )
    embed.add_field(name=f"🔵 블루팀 ({len(blue_players)}명)", value=blue, inline=True)
    embed.add_field(name=f"🔴 레드팀 ({len(red_players)}명)", value=red, inline=True)
    await interaction.response.send_message(embed=embed)



def analyze_lol_result_image(image_bytes, losing_team="auto"):
    """Read the common LoL post-game scoreboard layout with local OCR."""
    import io
    import re
    import numpy as np
    from PIL import Image
    from rapidocr_onnxruntime import RapidOCR

    image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    width, height = image.size
    if width < 700 or height < 350:
        # Small images are still processed, but OCR may be unreliable.
        pass

    engine = RapidOCR()
    result, _ = engine(np.asarray(image))
    if not result:
        raise ValueError("이미지에서 글자를 읽지 못했어.")

    tokens = []
    all_text = []
    for box, text, confidence in result:
        text = str(text).strip()
        if not text:
            continue
        xs = [point[0] for point in box]
        ys = [point[1] for point in box]
        cx = sum(xs) / len(xs) / width
        cy = sum(ys) / len(ys) / height
        tokens.append((cx, cy, text, float(confidence)))
        all_text.append(text)

    joined_text = " ".join(all_text)
    if losing_team == "auto":
        if "패배" in joined_text:
            losing_team = "top"
        elif "승리" in joined_text:
            losing_team = "bottom"
        else:
            raise ValueError("승리/패배 표시를 자동으로 찾지 못했어. 명령어에서 패배팀을 직접 선택해줘.")

    # Common post-game scoreboard row centers, normalized to image height.
    # League client post-game scoreboard (full-resolution screenshot) row centers.
    # The two teams have a visible gap between their player rows.
    row_centers = [0.282, 0.350, 0.418, 0.486, 0.554,
                    0.676, 0.744, 0.812, 0.880, 0.948]
    rows = []
    for index, center in enumerate(row_centers):
        row_tokens = [t for t in tokens if abs(t[1] - center) <= 0.035]
        row_tokens.sort(key=lambda item: item[0])

        def zone_text(x_min, x_max):
            return " ".join(t[2] for t in row_tokens if x_min <= t[0] < x_max)

        kda_text = zone_text(0.62, 0.77)
        # In this scoreboard layout, damage is the middle stat column and CS is rightmost.
        damage_text = zone_text(0.77, 0.87)
        cs_text = zone_text(0.87, 0.98)

        kda_match = re.search(r"(\d{1,2})\s*[/／|]\s*(\d{1,2})\s*[/／|]\s*(\d{1,2})", kda_text)
        cs_numbers = re.findall(r"\d[\d,]*", cs_text)
        damage_numbers = re.findall(r"\d[\d,]*", damage_text)

        kda = tuple(map(int, kda_match.groups())) if kda_match else None
        cs = int(cs_numbers[-1].replace(",", "")) if cs_numbers else None
        damage = int(damage_numbers[-1].replace(",", "")) if damage_numbers else None
        player_name = " ".join(t[2] for t in row_tokens if t[0] < 0.35)[:70] or f"{index + 1}번 플레이어"

        rows.append({
            "team": "top" if index < 5 else "bottom",
            "name": player_name,
            "kda": kda,
            "cs": cs,
            "damage": damage,
            "raw": " ".join(t[2] for t in row_tokens),
        })

    losing = [row for row in rows if row["team"] == losing_team]
    if len(losing) != 5:
        raise ValueError("결과창의 10명 행을 구분하지 못했어. 전체 결과 화면을 잘리지 않게 첨부해줘.")

    missing = [row for row in losing if row["kda"] is None or row["cs"] is None or row["damage"] is None]
    if len(missing) > 2:
        details = "\n".join(f"{r['team']} {r['name']}: {r['raw']}" for r in losing)
        raise ValueError("패배팀 기록을 충분히 읽지 못했어. 더 선명한 전체 화면을 보내줘.\n" + details[:900])

    # Use within-team percentile ranks for KDA ratio, CS, and damage.
    # This avoids comparing absolute values across roles, but remains a rough heuristic.
    valid = [row for row in losing if row["kda"] is not None and row["cs"] is not None and row["damage"] is not None]
    if len(valid) < 3:
        raise ValueError("읽을 수 있는 패배팀 기록이 3명 미만이야. 더 선명한 이미지를 보내줘.")

    for row in valid:
        kills, deaths, assists = row["kda"]
        row["kda_ratio"] = (kills + assists) / max(deaths, 1)

    metrics = [("kda_ratio", 1), ("cs", 1), ("damage", 1)]
    for key, _ in metrics:
        ordered = sorted(valid, key=lambda r: r[key])
        if len(ordered) == 1:
            ordered[0][key + "_rank"] = 50.0
        else:
            for position, row in enumerate(ordered):
                row[key + "_rank"] = position / (len(ordered) - 1) * 100

    for row in valid:
        row["score"] = sum(row[key + "_rank"] for key, _ in metrics) / len(metrics)

    valid.sort(key=lambda r: (r["score"], r["kda_ratio"], r["damage"], r["cs"]))
    return valid, losing_team, len(missing)


@bot.tree.command(name="범인찾기", description="롤 결과창을 분석해 패배팀에서 가장 부진한 기록을 찾기")
@app_commands.describe(result_image="롤 결과창 전체 스크린샷", losing_team="패배팀 선택 (자동 감지가 틀리면 직접 선택)")
@app_commands.choices(losing_team=[
    app_commands.Choice(name="자동 감지", value="auto"),
    app_commands.Choice(name="위쪽 팀이 패배", value="top"),
    app_commands.Choice(name="아래쪽 팀이 패배", value="bottom"),
])
async def find_culprit(
    interaction: discord.Interaction,
    result_image: discord.Attachment,
    losing_team: app_commands.Choice[str] | None = None,
):
    if not result_image.content_type or not result_image.content_type.startswith("image/"):
        return await interaction.response.send_message("이미지 파일을 첨부해줘.", ephemeral=True)

    await interaction.response.defer(thinking=True)
    try:
        image_bytes = await result_image.read()
        selected_team = losing_team.value if losing_team else "auto"
        ranked, team, missing_count = await asyncio.to_thread(
            analyze_lol_result_image, image_bytes, selected_team
        )
    except Exception as error:
        return await interaction.followup.send(
            f"결과창 분석에 실패했어: {str(error)[:1200]}",
            ephemeral=True,
        )

    culprit = ranked[0]
    team_label = "위쪽 팀" if team == "top" else "아래쪽 팀"
    embed = discord.Embed(
        title="🕵️ 내전 범인 분석 결과",
        description=f"패배팀: **{team_label}**\n가장 부진한 기록: **{culprit['name']}**",
        color=discord.Color.red(),
    )
    embed.add_field(
        name="범인 후보 기록",
        value=(
            f"KDA: **{culprit['kda'][0]}/{culprit['kda'][1]}/{culprit['kda'][2]}** "
            f"(KDA 비율 {culprit['kda_ratio']:.2f})\n"
            f"CS: **{culprit['cs']}**\n"
            f"챔피언 대상 피해량: **{culprit['damage']:,}**\n"
            f"종합 상대 점수: **{culprit['score']:.0f}/100** (낮을수록 부진)"
        ),
        inline=False,
    )
    lines = []
    for rank, row in enumerate(ranked, start=1):
        kda = "/".join(map(str, row["kda"])) if row["kda"] else "읽기 실패"
        cs = str(row["cs"]) if row["cs"] is not None else "?"
        damage = f"{row['damage']:,}" if row["damage"] is not None else "?"
        lines.append(f"{rank}. {row['name']} · {kda} · CS {cs} · 피해 {damage}")
    embed.add_field(name="패배팀 기록 순위 (부진한 순)", value="\n".join(lines)[:1024], inline=False)
    embed.set_footer(text="OCR로 읽은 기록의 상대 비교이며, 포지션·게임 상황은 완전히 반영하지 못할 수 있어.")
    if missing_count:
        embed.add_field(name="주의", value=f"{missing_count}명의 기록 일부를 읽지 못해 순위에서 제외했어.", inline=False)
    await interaction.followup.send(embed=embed)


@bot.tree.command(name="내전초기화", description="참가자 목록 초기화 (서버 관리 권한 필요)")
@app_commands.default_permissions(manage_guild=True)
async def reset(interaction: discord.Interaction):
    if not interaction.guild:
        return await interaction.response.send_message("서버에서만 사용할 수 있어.", ephemeral=True)
    async with lock_for(interaction.guild.id):
        state = guild_data_for(interaction.guild.id)
        state["players"] = []
        save_data()
        embed = recruitment_embed(interaction.guild.id)

    # 모집 메시지가 존재하면 목록도 초기화된 내용으로 갱신합니다.
    channel_id = state.get("recruitment_channel_id")
    message_id = state.get("recruitment_message_id")
    if channel_id and message_id:
        channel = bot.get_channel(int(channel_id))
        if channel:
            try:
                message = await channel.fetch_message(int(message_id))
                await message.edit(embed=embed, view=RecruitmentView(interaction.guild.id))
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass

    await interaction.response.send_message("참가자 목록을 초기화했어.")


if not TOKEN:
    raise RuntimeError("DISCORD_BOT_TOKEN 환경 변수를 설정해 주세요. README.md를 확인하세요.")

bot.run(TOKEN)
