"""LLM 어댑터 (로컬 Ollama만). 덱 작업의 LLM 호출은 모두 여기를 거친다.

- 기본·유일한 제공자는 이 PC의 Ollama(루프백). 외부 LLM 어댑터는 1차 범위 밖이라 만들지 않는다
  (SECURITY 4절: 사건 개요·내부 자료를 보내지 않는 구조가 먼저).
- 샅샅 답변과 **같은 모델·같은 옵션**(num_ctx·temperature)으로 불러 GPU에 모델을 하나만 둔다.
  옵션이 다르면 Ollama가 모델을 다시 올려 샅샅 답변까지 느려진다.
- 시스템 프록시를 끈다(프록시를 거치면 자료가 PC 밖으로 나갈 수 있음).
- 오류 메시지·로그에 입력·출력 원문을 넣지 않는다.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

OLLAMA_URL = "http://127.0.0.1:11434"
SATSAT_NUM_CTX = 16384  # 샅샅 OllamaChat과 같게 (다르면 모델을 다시 올림)
SATSAT_TEMPERATURE = 0.0
DEFAULT_TIMEOUT = 300.0


class ModelError(Exception):
    """모델 호출 실패 (메시지에 원문 없음)."""


class JsonModel(Protocol):
    model_id: str

    def generate_json(self, system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]: ...


# (url, payload) → 응답 JSON. 시험에서 바꿔 끼운다
Poster = Callable[[str, dict[str, Any], float], dict[str, Any]]


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _post(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        raise ModelError(f"Ollama 오류 HTTP {e.code}") from None
    except (OSError, json.JSONDecodeError) as e:
        raise ModelError(f"Ollama에 연결할 수 없습니다 ({type(e).__name__}).") from None


@dataclass
class OllamaJson:
    model: str
    base_url: str = OLLAMA_URL
    timeout: float = DEFAULT_TIMEOUT
    poster: Poster = _post
    # 마지막 호출 뒤 모델을 GPU에 둘 시간 (Ollama keep_alive: '-1' 계속, '30m' 등).
    # 비우면 Ollama 기본(5분) — 샅샅이 '계속'으로 올려 둔 같은 모델도 PREP 호출 뒤 5분이면
    # 내려가므로 운영에선 '-1'
    keep_alive: str = ""

    def __post_init__(self) -> None:
        parts = urlsplit(self.base_url)
        if parts.scheme != "http" or not parts.hostname or not _is_loopback(parts.hostname):
            raise ModelError("로컬 모델 서버 주소는 이 PC(127.0.0.1/localhost)만 허용합니다.")
        self.base_url = self.base_url.rstrip("/")
        self.model_id = f"ollama:{self.model}"

    def generate_json(self, system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            "think": False,
            "format": schema,
            "options": {"temperature": SATSAT_TEMPERATURE, "num_ctx": SATSAT_NUM_CTX},
            **self._keep(),
        }
        t0 = time.monotonic()
        out = self.poster(self.base_url + "/api/chat", payload, self.timeout)
        text = (out.get("message") or {}).get("content")
        if not isinstance(text, str):
            raise ModelError("Ollama 응답 형식이 올바르지 않습니다.")
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            raise ModelError("모델이 JSON을 돌려주지 않았습니다.") from None
        if not isinstance(data, dict):
            raise ModelError("모델 JSON이 객체가 아닙니다.")
        log.info("model json %dms", int((time.monotonic() - t0) * 1000))
        return data

    def _keep(self) -> dict[str, Any]:
        if not self.keep_alive:
            return {}
        # '-1'(계속)은 숫자로 보내야 Ollama가 '내리지 않음'으로 읽는다 (샅샅과 같음)
        return {"keep_alive": -1 if self.keep_alive == "-1" else self.keep_alive}

    def warm(self) -> None:
        """모델을 미리 올려 둔다 — 덱 만들 때와 같은 문맥 길이로(다르면 Ollama가 다시 올린다)."""
        self.poster(self.base_url + "/api/generate",
                    {"model": self.model, "options": {"num_ctx": SATSAT_NUM_CTX}, **self._keep()},
                    self.timeout)  # fmt: skip


def make_model(spec: str, **kw: Any) -> JsonModel:
    """설정 `PREP_MODEL` ("ollama:<모델>") → 어댑터. 다른 제공자는 거부."""
    provider, sep, name = spec.partition(":")
    if provider != "ollama" or not sep or not name:
        raise ModelError("PREP_MODEL은 'ollama:<모델>'만 지원합니다(외부 LLM은 1차 범위 밖).")
    return OllamaJson(name, **kw)
