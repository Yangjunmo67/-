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


CHAMPION_NAMES_CACHE = Path("champion_names_ko.json")


def load_champion_names():
    """Load official Korean champion names from cached Riot Data Dragon static data."""
    import urllib.request

    if CHAMPION_NAMES_CACHE.exists():
        try:
            cached = json.loads(CHAMPION_NAMES_CACHE.read_text(encoding="utf-8"))
            if isinstance(cached, list) and cached:
                return cached
        except (OSError, json.JSONDecodeError):
            pass

    url = "https://ddragon.leagueoflegends.com/cdn/16.24.1/data/ko_KR/champion.json"
    with urllib.request.urlopen(url, timeout=8) as response:
        payload = json.loads(response.read().decode("utf-8"))
    names = sorted({item["name"] for item in payload["data"].values() if item.get("name")})
    try:
        CHAMPION_NAMES_CACHE.write_text(json.dumps(names, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return names


def normalize_champion_text(value):
    import re
    return re.sub(r"[^가-힣]", "", str(value)).strip()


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
    """Analyze a League post-game scoreboard using local OCR and the highlighted summoner name."""
    import io
    import re
    import numpy as np
    from PIL import Image
    from rapidocr_onnxruntime import RapidOCR

    image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    width, height = image.size
    pixels = np.asarray(image)

    engine = RapidOCR()
    result, _ = engine(pixels)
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
        x1, x2 = max(0, int(min(xs))), min(width, int(max(xs)) + 1)
        y1, y2 = max(0, int(min(ys))), min(height, int(max(ys)) + 1)
        cx = (x1 + x2) / 2 / width
        cy = (y1 + y2) / 2 / height
        tokens.append((cx, cy, text, float(confidence), (x1, y1, x2, y2)))
        all_text.append(text)

    joined_text = " ".join(all_text)

    # OCR the result banner using several crops and preprocessing modes.
    from PIL import ImageEnhance, ImageOps, ImageFilter
    banner = image.crop((0, 0, int(width * 0.42), int(height * 0.24)))
    banner_result, _ = engine(np.asarray(banner.resize((banner.width * 4, banner.height * 4), Image.Resampling.LANCZOS).convert("RGB")))
    banner_text = " ".join(str(item[1]).strip() for item in (banner_result or []))
    def compact(text):
        return re.sub(r"\\s+", "", text).replace(" ", "")
    banner_compact = compact(banner_text)
    joined_compact = compact(joined_text)
    if "패배" in banner_compact or "패배" in joined_compact:
        outcome = "defeat"
    elif "승리" in banner_compact or "승리" in joined_compact:
        outcome = "victory"
    else:
        tesseract_texts = []
        try:
            import pytesseract
            raw_banner = image.crop((0, 0, int(width * 0.48), int(height * 0.28)))
            for scale in (4, 6, 8):
                enlarged = raw_banner.resize((raw_banner.width * scale, raw_banner.height * scale), Image.Resampling.LANCZOS)
                gray = ImageOps.grayscale(enlarged)
                gray = ImageEnhance.Contrast(gray).enhance(3.0).filter(ImageFilter.SHARPEN)
                variants = [gray, gray.point(lambda p: 255 if p > 135 else 0)]
                for variant in variants:
                    for psm in (6, 11, 7):
                        text = pytesseract.image_to_string(variant, lang="kor+eng", config=f"--psm {psm}")
                        tesseract_texts.append(text)
            tesseract_compact = compact(" ".join(tesseract_texts))
            if "패배" in tesseract_compact:
                outcome = "defeat"
            elif "승리" in tesseract_compact:
                outcome = "victory"
            else:
                raise ValueError("OCR 결과에 승패 단어가 없음")
        except Exception as error:
            diagnostic = ("RapidOCR: " + (banner_text or "빈 결과") + " | Tesseract: " + " ".join(tesseract_texts)[:220] + " | 오류: " + str(error)[:180])
            raise ValueError("왼쪽 위 승패 표시를 읽지 못했어. OCR 진단: " + diagnostic)

    # Common full post-game scoreboard row centers.
    row_centers = [0.292, 0.356, 0.420, 0.484, 0.548,
                    0.674, 0.737, 0.800, 0.863, 0.926]
    rows = []
    yellow_scores = []
    try:
        official_names = load_champion_names()
    except Exception:
        official_names = []
    normalized_names = {
        normalize_champion_text(name): name
        for name in official_names
        if normalize_champion_text(name)
    }
    for index, center in enumerate(row_centers):
        row_tokens = [t for t in tokens if abs(t[1] - center) <= 0.035]
        row_tokens.sort(key=lambda item: item[0])

        def zone_text(x_min, x_max):
            return " ".join(t[2] for t in row_tokens if x_min <= t[0] < x_max)

        kda_text = zone_text(0.62, 0.77)
        damage_text = zone_text(0.77, 0.87)
        cs_text = zone_text(0.87, 0.98)

        kda_match = re.search(r"(\d{1,2})\s*[/／|]\s*(\d{1,2})\s*[/／|]\s*(\d{1,2})", kda_text)
        cs_numbers = re.findall(r"\d[\d,]*", cs_text)
        damage_numbers = re.findall(r"\d[\d,]*", damage_text)

        kda = tuple(map(int, kda_match.groups())) if kda_match else None
        cs = int(cs_numbers[-1].replace(",", "")) if cs_numbers else None
        damage = int(damage_numbers[-1].replace(",", "")) if damage_numbers else None

        # 챔피언 이름 OCR: 기존의 좁은 한 줄 crop은 글자 위치가 조금만 달라도
        # 전부 놓쳤습니다. 각 행의 왼쪽 이름 영역을 넓게 잡고 여러 전처리로 읽습니다.
        import difflib
        from PIL import ImageEnhance, ImageOps, ImageFilter

        champ_candidates = []
        # Summoner/champion text may shift depending on resolution and UI scaling.
        # Include the whole left-side row, not only one assumed label strip.
        crop_specs = [
            (0.04, 0.50, center - 0.047, center + 0.050),
            (0.10, 0.48, center + 0.002, center + 0.065),
            (0.10, 0.48, center - 0.040, center + 0.025),
        ]
        for x_left_ratio, x_right_ratio, y_top_ratio, y_bottom_ratio in crop_specs:
            x1 = max(0, int(x_left_ratio * width))
            x2 = min(width, int(x_right_ratio * width))
            y1 = max(0, int(y_top_ratio * height))
            y2 = min(height, int(y_bottom_ratio * height))
            label_crop = image.crop((x1, y1, x2, y2))
            if label_crop.width < 2 or label_crop.height < 2:
                continue

            for scale in (3, 5):
                enlarged = label_crop.resize(
                    (label_crop.width * scale, label_crop.height * scale),
                    Image.Resampling.LANCZOS,
                )
                gray = ImageOps.grayscale(enlarged)
                gray = ImageEnhance.Contrast(gray).enhance(3.2).filter(ImageFilter.SHARPEN)
                # RapidOCR on grayscale, original color, and a binarized version.
                for variant in (gray, gray.point(lambda p: 255 if p > 145 else 0)):
                    try:
                        rapid_result, _ = engine(np.asarray(variant.convert("RGB")))
                        champ_candidates.extend(
                            str(item[1]).strip()
                            for item in (rapid_result or [])
                            if str(item[1]).strip()
                        )
                    except Exception:
                        pass

                # Tesseract can handle some thin Korean UI fonts better than RapidOCR.
                try:
                    import pytesseract
                    for psm in (6, 11, 7):
                        recognized = pytesseract.image_to_string(
                            gray, lang="kor+eng", config=f"--psm {psm}"
                        ).strip()
                        if recognized:
                            champ_candidates.append(recognized)
                except Exception:
                    pass

        # Also use text boxes detected on the full screenshot in the same row.
        champ_candidates.extend(
            token[2] for token in tokens
            if 0.04 <= token[0] <= 0.50
            and center - 0.047 <= token[1] <= center + 0.050
        )

        best_name = None
        best_score = 0.0
        for candidate in champ_candidates:
            cleaned = normalize_champion_text(candidate)
            if len(cleaned) < 2:
                continue
            for normalized, official in normalized_names.items():
                if cleaned == normalized:
                    score = 1.0
                elif normalized in cleaned:
                    score = 0.94
                elif cleaned in normalized:
                    score = 0.86 if len(cleaned) >= 3 else 0.70
                else:
                    score = difflib.SequenceMatcher(None, cleaned, normalized).ratio()
                if score > best_score:
                    best_score, best_name = score, official

        # Only accept a reasonably close match; otherwise report recognition failure.
        champion_name = best_name if best_name and best_score >= 0.62 else "챔피언 인식 실패"


        # Detect yellow name pixels in the expected summoner-name line.
        # Use a fixed image region rather than OCR boxes, which can miss colored glyphs.
        y_top = max(0, int((center - 0.025) * height))
        y_bottom = min(height, int((center + 0.010) * height))
        x_left = max(0, int(0.16 * width))
        x_right = min(width, int(0.36 * width))
        crop = pixels[y_top:y_bottom, x_left:x_right]
        yellow_count = 0
        yellow_ratio = 0.0
        if crop.size:
            red = crop[:, :, 0].astype(np.int16)
            green = crop[:, :, 1].astype(np.int16)
            blue = crop[:, :, 2].astype(np.int16)
            yellow = (red > 125) & (green > 90) & (blue < 175) & ((red - blue) > 35) & ((green - blue) > 15)
            yellow_count = int(yellow.sum())
            yellow_ratio = yellow_count / max(1, yellow.size)

        yellow_scores.append(yellow_count)
        rows.append({
            "team": "top" if index < 5 else "bottom",
            "name": champion_name[:50],
            "kda": kda,
            "cs": cs,
            "damage": damage,
            "raw": " ".join(t[2] for t in row_tokens),
            "yellow_score": yellow_count,
            "yellow_ratio": yellow_ratio,
        })

    if losing_team == "auto":
        if not outcome:
            raise ValueError("왼쪽 위의 승리/패배 표시를 읽지 못했어. 결과창 전체가 보이게 첨부해줘.")

        highlighted_index = max(range(len(rows)), key=lambda i: yellow_scores[i])
        if yellow_scores[highlighted_index] < 3:
            raise ValueError("노란색 닉네임을 찾지 못했어. 닉네임이 노란색으로 보이도록 결과창 전체를 첨부해줘.")

        highlighted_team = rows[highlighted_index]["team"]
        if outcome == "defeat":
            losing_team = highlighted_team
        else:
            losing_team = "bottom" if highlighted_team == "top" else "top"

    losing = [row for row in rows if row["team"] == losing_team]
    if len(losing) != 5:
        raise ValueError("결과창의 10명 행을 구분하지 못했어. 전체 결과 화면을 잘리지 않게 첨부해줘.")

    missing = [row for row in losing if row["kda"] is None or row["cs"] is None or row["damage"] is None]
    if len(missing) > 2:
        details = "\n".join(f"{r['team']} {r['name']}: {r['raw']}" for r in losing)
        raise ValueError("패배팀 기록을 충분히 읽지 못했어. 더 선명한 결과창을 보내줘.\n" + details[:900])

    valid = [row for row in losing if row["kda"] is not None and row["cs"] is not None and row["damage"] is not None]
    if len(valid) < 3:
        raise ValueError("읽을 수 있는 패배팀 기록이 3명 미만이야. 더 선명한 이미지를 보내줘.")

    for row in valid:
        kills, deaths, assists = row["kda"]
        row["kda_ratio"] = (kills + assists) / max(deaths, 1)

    metrics = ["kda_ratio", "cs", "damage"]
    for key in metrics:
        ordered = sorted(valid, key=lambda r: r[key])
        if len(ordered) == 1:
            ordered[0][key + "_rank"] = 50.0
        else:
            for position, row in enumerate(ordered):
                row[key + "_rank"] = position / (len(ordered) - 1) * 100

    for row in valid:
        row["score"] = sum(row[key + "_rank"] for key in metrics) / len(metrics)

    valid.sort(key=lambda r: (r["score"], r["kda_ratio"], r["damage"], r["cs"]))
    return valid, losing_team, len(missing), outcome


@bot.tree.command(name="범인찾기", description="결과창의 노란 닉네임과 승패 표시를 기준으로 패배팀 분석")
@app_commands.describe(result_image="롤 결과창 전체 스크린샷", losing_team="자동 감지가 안 될 때 패배팀을 직접 선택")
@app_commands.choices(losing_team=[
    app_commands.Choice(name="자동 감지 (노란 닉네임 + 승패)", value="auto"),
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
        ranked, team, missing_count, outcome = await asyncio.to_thread(
            analyze_lol_result_image, image_bytes, selected_team
        )
    except Exception as error:
        return await interaction.followup.send(
            f"결과창 분석에 실패했어: {str(error)[:1200]}",
            ephemeral=True,
        )

    culprit = ranked[0]
    team_label = "위쪽 팀" if team == "top" else "아래쪽 팀"
    outcome_label = "패배" if outcome == "defeat" else "승리" if outcome == "victory" else "직접 선택"
    embed = discord.Embed(
        title="🕵️ 내전 범인 분석 결과",
        description=(
            f"내 결과: **{outcome_label}**\n"
            f"패배팀: **{team_label}**\n"
            f"범인 챔피언: **{culprit['name']}**"
        ),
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
        lines.append(f"{rank}. **{row['name']}** · {kda} · CS {cs} · 피해 {damage}")
    embed.add_field(name="패배팀 기록 순위 (부진한 순)", value="\n".join(lines)[:1024], inline=False)
    embed.set_footer(text="챔피언 이름은 OCR로 읽었어. 승패는 왼쪽 위 표시, 내 팀은 노란 닉네임으로 판별해.")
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
