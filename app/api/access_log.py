"""접속 로그에 토큰이 남지 않게 한다.

`<img>`·`<audio>`·`<video>`는 헤더를 실을 수 없어 토큰을 주소(`?professor_token=`·`?session_token=`·넘겨줘의 `?token=`)로
보내는데, uvicorn의 접속 로그는 주소를 그대로 적는다. 로그를 적기 전에 값만 가린다.
"""

from __future__ import annotations

import logging
import re

_TOKEN = re.compile(r"((?:professor_token|session_token|(?<=[?&])token)=)[^&\s\"']+")
MASK = "***"


def redact_tokens(text: str) -> str:
    return _TOKEN.sub(rf"\g<1>{MASK}", text)


class TokenRedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_tokens(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(
                redact_tokens(arg) if isinstance(arg, str) else arg for arg in record.args
            )
        return True


def install_token_redaction(logger_name: str = "uvicorn.access") -> None:
    """한 번만 붙인다(앱을 여러 번 만들어도 필터가 쌓이지 않는다)."""
    target = logging.getLogger(logger_name)
    if not any(isinstance(item, TokenRedactingFilter) for item in target.filters):
        target.addFilter(TokenRedactingFilter())
