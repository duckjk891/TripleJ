"""GuardSquad — 보호자 동의 요청 알림 어댑터.

인터페이스: send_guardian_consent_notification(consent_token, guardian_name, guardian_phone)
→ {"sent": bool, "method": str, "consent_url": str|None}

현재 구현은 mock — 실제 SMS 대신 로그만 남기고 consent_url 을 반환한다
(테스트모드에서 FE 가 이 URL 을 바로 표시). 실서비스 전환 시 이 함수의 본문만
SMS 발송 구현으로 교체하면 된다 (호출부 변경 불필요).

v3.233 — 링크를 보호자 웹 페이지(settings.guardian_page_url, 기본 https://maidol.ai.kr/guardian/) 형식으로:
  가입 동의 = {page}?token={consent_token} · 동의 후 관리 = {page}?manage={manage_token}
  + 관리 링크 발송(send_guardian_manage_notification) · 인증번호 발송(send_guardian_otp) 어댑터(둘 다 mock).
  mock 은 링크를 응답(호출부)에 돌려주고, 실 SMS 전환 시에는 None 을 돌려주면 된다(호출부가 그대로 생략).

로그 규칙: token 은 앞 8자만, guardian_name/guardian_phone/인증번호 는 값 금지(길이만).
"""

import logging

from ..config import settings

logger = logging.getLogger(__name__)

_DEFAULT_GUARDIAN_PAGE = "https://maidol.ai.kr/guardian/"


def guardian_page_url() -> str:
    """보호자 페이지 주소(끝 '/' 보장). 설정 없음·빈값이면 기본값."""
    base = (getattr(settings, "guardian_page_url", "") or "").strip() or _DEFAULT_GUARDIAN_PAGE
    return base if base.endswith("/") else base + "/"


def consent_link(consent_token: str) -> str:
    return f"{guardian_page_url()}?token={consent_token}"


def manage_link(manage_token: str) -> str:
    return f"{guardian_page_url()}?manage={manage_token}"


async def send_guardian_consent_notification(
    consent_token: str, guardian_name: str, guardian_phone: str, message: str = ""
) -> dict:
    """보호자에게 동의 링크 발송 — mock: 로그 + 즉시 성공, consent_url 반환.

    message: 발송 문구 override(선택) — v135 얼굴 인증 동의는 "1회 동의=계속 이용" 안내를
    포함해 전달한다. 실 SMS 전환 시 이 문구+링크가 문자 본문이 된다.
    """
    consent_url = consent_link(consent_token)
    logger.info(
        "[guardian] notify mock sent token=%s name_len=%d phone_len=%d msg_len=%d",
        consent_token[:8], len(guardian_name or ""), len(guardian_phone or ""), len(message or ""),
    )
    return {"sent": True, "method": "mock", "consent_url": consent_url, "message": message or None}


async def send_guardian_manage_notification(
    manage_token: str, guardian_name: str, guardian_phone: str
) -> dict:
    """v3.233 — 동의 완료 후 보호자 관리 링크 발송. mock: 로그 + 즉시 성공, manage_url 반환(목 모드에서만)."""
    manage_url = manage_link(manage_token)
    logger.info(
        "[guardian] manage notify mock sent token=%s name_len=%d phone_len=%d",
        manage_token[:8], len(guardian_name or ""), len(guardian_phone or ""),
    )
    return {"sent": True, "method": "mock", "manage_url": manage_url}


async def send_guardian_otp(manage_token: str, guardian_phone: str, code: str) -> dict:
    """v3.233 — 보호자 관리 인증번호(6자리) 문자 발송. mock: 로그만(인증번호 값·번호 미기록) + 성공.

    실발송 업체 미계약 — mock 에서는 인증번호가 어디에도 전달되지 않는다(심사용 otp_exempt 레코드만
    인증 없이 열림). 실 SMS 전환 시 이 함수 본문만 교체.
    """
    logger.info(
        "[guardian] otp mock sent token=%s phone_len=%d code_len=%d",
        manage_token[:8], len(guardian_phone or ""), len(code or ""),
    )
    return {"sent": True, "method": "mock"}
