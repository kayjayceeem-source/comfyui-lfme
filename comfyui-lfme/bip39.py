"""BIP39 영어 단어(24단어 = 32바이트 키 + 8비트 체크섬). 표준 라이브러리만. 키를 출력·로그하지 않는다."""
from __future__ import annotations

import hashlib
import os
import unicodedata

_WL_SHA256 = "2f5eed53a4727b4bf8880d8f3f199efc90e58503646d9ff8eff3a2ed3b24dbda"
_WL = None


class PhraseError(ValueError):
    """문구 형식·단어·체크섬 오류. 메시지에 문구 내용은 넣지 않는다(틀린 단어의 '위치'만)."""


def wordlist() -> list[str]:
    global _WL
    if _WL is None:
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bip39_english.txt")
        with open(p, "rb") as f:
            raw = f.read()
        if hashlib.sha256(raw).hexdigest() != _WL_SHA256:
            raise RuntimeError("bip39_english.txt 가 표준 목록과 달라요")
        _WL = raw.decode().split()
        assert len(_WL) == 2048
    return _WL


def to_phrase(key: bytes) -> str:
    if len(key) != 32:
        raise PhraseError("키는 32바이트여야 해요")
    cs = hashlib.sha256(key).digest()[0]
    n = (int.from_bytes(key, "big") << 8) | cs
    wl = wordlist()
    return " ".join(wl[(n >> (11 * (23 - i))) & 0x7FF] for i in range(24))


def from_phrase(phrase: str) -> bytes:
    words = unicodedata.normalize("NFKD", phrase or "").lower().split()
    if len(words) != 24:
        raise PhraseError(f"단어가 24개여야 해요(지금 {len(words)}개)")
    wl = wordlist()
    idx = {w: i for i, w in enumerate(wl)}
    n = 0
    for pos, w in enumerate(words, 1):
        if w not in idx:
            # 완전 일치가 아니면 정확히 4글자 줄임만 허용(B-L2)
            cand = [x for x in wl if len(w) == 4 and x.startswith(w)]
            if len(cand) == 1:
                w = cand[0]
            else:
                raise PhraseError(f"{pos}번째 단어가 목록에 없어요")
        n = (n << 11) | idx[w]
    key, cs = (n >> 8).to_bytes(32, "big"), n & 0xFF
    if hashlib.sha256(key).digest()[0] != cs:
        raise PhraseError("체크섬이 안 맞아요(단어를 잘못 적었거나 순서가 바뀜)")
    return key
