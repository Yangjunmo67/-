# 롤 내전 모집 디스코드 봇

## 명령어
- `/내전참가`: 참가 신청 (최대 10명)
- `/내전취소`: 참가 취소
- `/참가자`: 참가 목록 확인
- `/팀나누기`: 10명이 모이면 무작위 5대5 팀 배정
- `/내전초기화`: 참가 목록 초기화 (서버 관리 권한 필요)

참가 목록은 `scrim_data.json`에 저장됩니다.

## 디스코드 봇 만들기 및 서버 초대
1. https://discord.com/developers/applications 에서 새 애플리케이션을 만듭니다.
2. Bot 메뉴에서 봇을 추가하고 토큰을 발급합니다. 토큰을 공개하지 마세요.
3. OAuth2 → URL Generator에서 `bot`, `applications.commands`를 선택합니다.
4. 봇 권한에서 `Send Messages`, `Embed Links`를 선택하고 생성된 링크로 서버에 초대합니다.

## 실행하기 (Windows)
Python 3.10 이상을 설치하고 이 저장소를 내려받아 폴더에서 터미널을 엽니다.

```powershell
python -m pip install -r requirements.txt
$env:DISCORD_BOT_TOKEN="여기에_봇_토큰"
python bot.py
```

토큰은 채팅이나 공개 저장소에 올리지 마세요. 봇을 계속 켜두려면 실행 서비스에 배포해야 합니다.
