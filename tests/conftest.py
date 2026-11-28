from __future__ import annotations

import os

from app.config import ENV_PREFIX, LEGACY_ENV_PREFIX, Settings

# 테스트는 개발자 PC의 실제 API 키를 쓰지 않는다: .env(NEOMGYEOJWO_AI_MODE=live와 키, 옛 SEOLMYEONG_ 이름도)도,
# 셸에 걸린 ANTHROPIC_API_KEY·OPENAI_API_KEY도 읽지 않는다. 읽으면 키를 정하지 않은 테스트가 실제
# Claude·OpenAI를 부르고(비용) 결과가 PC마다 달라진다. 키가 필요한 테스트는 가짜 키를 Settings에 직접 넘긴다.
Settings.model_config["env_file"] = None
for _name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
    for _prefix in ("", ENV_PREFIX, LEGACY_ENV_PREFIX):
        os.environ.pop(f"{_prefix}{_name}", None)
