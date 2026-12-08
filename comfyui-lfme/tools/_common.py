"""도구 공용: 노드 패키지의 lfme.py·bip39.py·media.py 를 ComfyUI 없이 불러온다."""
import os
import sys

PKG = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PKG not in sys.path:
    sys.path.insert(0, PKG)

import lfme   # noqa: E402,F401
import bip39  # noqa: E402,F401
import media  # noqa: E402,F401


def read_secret_line(prompt: str, stream=None) -> str:
    """표준 입력에서 한 줄. 터미널이면 화면에 안 보이게(termios). 내용은 어디에도 기록하지 않음."""
    stream = stream or sys.stdin
    if stream.isatty():
        import termios
        fd = stream.fileno()
        old = termios.tcgetattr(fd)
        new = termios.tcgetattr(fd)
        new[3] &= ~termios.ECHO
        sys.stderr.write(prompt)
        sys.stderr.flush()
        try:
            termios.tcsetattr(fd, termios.TCSADRAIN, new)
            line = stream.readline()
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
            sys.stderr.write("\n")
        return line
    return stream.readline()
