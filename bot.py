import os
import json
import random
import asyncio
import tempfile
from pathlib import Path

import edge_tts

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
        # 전역 명령어를 동기화해 삭제된 명령어가 전역 목록에서도 제거되도록 합니다.
        synced = await bot.tree.sync()
        print(f"전역 명령어 동기화 완료: {[command.name for command in synced]}")

        # 서버별 동기화는 전역 명령어 반영 지연을 줄이고, 오래된 서버 전용 명령어도 정리합니다.
        for guild in bot.guilds:
            bot.tree.copy_global_to(guild=guild)
            guild_synced = await bot.tree.sync(guild=guild)
            print(f"{guild.name} 서버 명령어 동기화 완료: {[command.name for command in guild_synced]}")
    except Exception as error:
        print(f"명령어 동기화 오류: {type(error).__name__}: {error}")

    # 저장된 모집 메시지의 버튼을 재시작 후에도 다시 연결합니다.
    for guild_id_text, guild_data in data.items():
        message_id = guild_data.get("recruitment_message_id")
        if not message_id:
            continue
        guild_id = int(guild_id_text)
        if message_id not in registered_recruitment_views:
            bot.add_view(RecruitmentView(guild_id), message_id=int(message_id))
            registered_recruitment_views.add(message_id)

    # discord.py는 Opus 라이브러리를 자동으로 로드하지 않으므로 명시적으로 불러옵니다.
    opus_load_error = None
    if not discord.opus.is_loaded():
        for opus_library in ("libopus.so.0", "libopus.so", "opus"):
            try:
                discord.opus.load_opus(opus_library)
                break
            except Exception as error:
                opus_load_error = f"{opus_library}: {type(error).__name__}: {error}"

    try:
        import davey
        davey_status = "설치됨"
    except Exception as error:
        davey_status = f"가져오기 실패: {type(error).__name__}: {error}"
    print(
        f"[음성 환경 진단] discord.py={discord.__version__}, "
        f"Opus 로드={discord.opus.is_loaded()}, "
        f"Opus 오류={opus_load_error or '없음'}, davey={davey_status}"
    )
    print("봇이 실행 중입니다.")


@bot.tree.command(name="이동현", description="디스코드 봇 프로필 사진 크게 보기")
async def show_bot_avatar(interaction: discord.Interaction):
    if bot.user is None:
        return await interaction.response.send_message(
            "봇 프로필 사진을 불러오지 못했어. 잠시 후 다시 시도해 줘.",
            ephemeral=True,
        )

    embed = discord.Embed(
        title="🤖 봇 프로필 사진",
        color=discord.Color.blurple(),
    )
    embed.set_image(url=bot.user.display_avatar.url)
    await interaction.response.send_message(embed=embed)


async def play_korean_tts(interaction: discord.Interaction, content: str):
    """한국어 TTS를 생성하고 Discord 음성 채널에서 재생합니다."""
    import shutil

    if not interaction.guild:
        return await interaction.response.send_message(
            "서버 음성 채널에서만 사용할 수 있어.", ephemeral=True
        )

    voice_state = getattr(interaction.user, "voice", None)
    voice_channel = voice_state.channel if voice_state else None
    if voice_channel is None:
        return await interaction.response.send_message(
            "먼저 음성 채널에 들어가 줘.", ephemeral=True
        )

    permissions = voice_channel.permissions_for(interaction.guild.me)
    missing = []
    if not permissions.view_channel:
        missing.append("채널 보기")
    if not permissions.connect:
        missing.append("연결")
    if not permissions.speak:
        missing.append("말하기")
    if missing:
        return await interaction.response.send_message(
            "봇에게 다음 권한이 없어: " + ", ".join(missing), ephemeral=True
        )

    await interaction.response.defer(ephemeral=True, thinking=True)
    audio_path = None
    stage = "음성 채널 연결"
    try:
        if not shutil.which("ffmpeg"):
            raise RuntimeError("FFmpeg를 찾을 수 없어. Codespaces 터미널에서 sudo apt-get install -y ffmpeg 를 실행해 줘.")

        voice_client = interaction.guild.voice_client
        if voice_client and voice_client.is_connected():
            if voice_client.is_playing():
                return await interaction.followup.send(
                    "지금 다른 음성을 재생 중이야. 끝난 뒤 다시 시도해 줘.",
                    ephemeral=True,
                )
            if voice_client.channel != voice_channel:
                await voice_client.move_to(voice_channel)
        else:
            voice_client = await voice_channel.connect(self_deaf=False)

        stage = "한국어 음성 파일 생성"
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as audio_file:
            audio_path = audio_file.name

        tts = edge_tts.Communicate(content, voice="ko-KR-SunHiNeural")
        await asyncio.wait_for(tts.save(audio_path), timeout=45)
        if not os.path.exists(audio_path) or os.path.getsize(audio_path) < 1000:
            raise RuntimeError("생성된 음성 파일이 비어 있거나 너무 작아.")

        stage = "Discord 음성 데이터 전송"
        if not voice_client.is_connected():
            raise RuntimeError("음성 파일 생성 중 Discord 음성 연결이 끊어졌어. 다시 시도해 줘.")
        if voice_client.is_playing():
            voice_client.stop()

        loop = asyncio.get_running_loop()
        playback_finished = asyncio.Event()
        playback_errors = []

        def after_playback(error):
            if error:
                playback_errors.append(str(error))
            loop.call_soon_threadsafe(playback_finished.set)

        # 시스템 Opus 라이브러리로 PCM을 Opus 인코딩합니다.
        if not discord.opus.is_loaded():
            raise RuntimeError(
                "Opus 라이브러리를 불러오지 못했어. "
                "터미널에서 sudo apt-get install -y libopus0 를 실행하고 다시 시작해 줘."
            )
        source = discord.PCMVolumeTransformer(
            discord.FFmpegPCMAudio(
                audio_path,
                executable=shutil.which("ffmpeg"),
                before_options="-nostdin",
                options="-vn",
            ),
            volume=1.0,
        )
        print(
            f"[TTS 재생 시작] 서버={interaction.guild.id}, "
            f"채널={voice_client.channel.id if voice_client.channel else '없음'}, "
            f"연결={voice_client.is_connected()}, "
            f"파일크기={os.path.getsize(audio_path)} bytes"
        )
        voice_client.play(source, after=after_playback)
        await asyncio.wait_for(playback_finished.wait(), timeout=60)

        if playback_errors:
            raise RuntimeError(playback_errors[0])
        print(
            f"[TTS 재생 종료] 연결={voice_client.is_connected()}, "
            f"채널={voice_client.channel.id if voice_client.channel else '없음'}"
        )
        await interaction.followup.send("🔊 음성 전송이 끝났어. 들리는지 확인해 줘!", ephemeral=True)

    except asyncio.TimeoutError:
        await interaction.followup.send(
            f"{stage} 단계에서 시간이 초과됐어. Codespaces 터미널 로그도 확인해 줏.",
            ephemeral=True,
        )
    except Exception as error:
        print(f"[TTS 오류] 단계={stage}, 유형={type(error).__name__}, 내용={error}")
        await interaction.followup.send(
            f"❌ {stage} 단계에서 실패했어.\n오류: {type(error).__name__}: {error}",
            ephemeral=True,
        )
    finally:
        if audio_path and os.path.exists(audio_path):
            try:
                os.remove(audio_path)
            except OSError:
                pass


@bot.tree.command(name="홍서준", description="원하는 문장을 한국어 여성 AI 목소리로 읽기")
@app_commands.describe(내용="봇이 음성 채널에서 읽을 문장 (최대 300자)")
async def join_user_voice_channel(
    interaction: discord.Interaction,
    내용: app_commands.Range[str, 1, 300],
):
    await play_korean_tts(interaction, 내용)


@bot.tree.command(name="말하기", description="자연스러운 한국어 여성 AI 목소리로 문장 읽기")
@app_commands.describe(내용="봇이 음성 채널에서 읽을 문장 (최대 300자)")
async def speak(interaction: discord.Interaction, 내용: app_commands.Range[str, 1, 300]):
    await play_korean_tts(interaction, 내용)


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
