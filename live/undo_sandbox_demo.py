#!/usr/bin/env python3
"""C-H2/C-M1/C-L1 재현 샌드박스(실제 시스템은 안 건드림): 가짜 '시스템 python'(755)과 ComfyUI 폴더(venv 링크 포함)를 임시 폴더에 만들고
rv3 의 --undo(예전 코드)와 rv4 의 --undo 를 같은 기록으로 돌려 결과를 나란히 보여 준다.
usage: undo_sandbox_demo.py <rv3 install-ws.sh> <rv4 install-ws.sh>"""
import os, re, stat, subprocess, sys, tempfile
from pathlib import Path


def snippet(path):
    m = re.search(r"sudo python3 -c '\n(.*?)\n' \"\$OWN\"", Path(path).read_text(), re.S)
    return m.group(1)


def mode(p):
    return oct(stat.S_IMODE(os.lstat(p).st_mode))


def build(base: Path):
    sysd = base / "fake-usr-bin"; sysd.mkdir()
    sys_py = sysd / "python3.12"; sys_py.write_text("#!/bin/sh\n"); sys_py.chmod(0o755)
    cu = base / "home" / "accel" / "ComfyUI"
    (cu / "venv" / "bin").mkdir(parents=True)
    (cu / "venv" / "bin" / "python").symlink_to(sys_py)
    (cu / "input").mkdir(); (cu / "temp").mkdir()
    (cu / "main.py").write_text("x"); (cu / "main.py").chmod(0o640)
    (cu / "temp" / "gone.png").write_text("t")
    victim = base / "victim-secret"; victim.write_text("s"); victim.chmod(0o600)
    (cu / "input" / "a.png").write_text("a")
    return sys_py, cu, victim


def record_old(cu, rec):      # rv3 형식: 링크 포함, uid:gid mode path
    rec.write_text(subprocess.run(["find", str(cu), "-printf", "%U:%G\t%m\t%p\n"], capture_output=True, text=True).stdout)


def record_new(cu, rec):      # rv4 형식
    rec.write_text(subprocess.run(["find", "-H", str(cu), "!", "-type", "l", "-printf", "%U:%G\t%m\t%y\t%i\t%D\t%p\n"], capture_output=True, text=True).stdout)


def scenario(label, snip, rec_fn, extra_args, missing=True):
    with tempfile.TemporaryDirectory(prefix="lfme-undo-") as d:
        base = Path(d)
        sys_py, cu, victim = build(base)
        rec = base / "cu-owners.txt"
        rec_fn(cu, rec)
        if missing:
            (cu / "temp" / "gone.png").unlink()               # 설치 뒤 사라진 temp 파일(C-M1)
        (cu / "main.py").chmod(0o600)                         # --isolate 가 바꾼 권한(되돌려야 함)
        (cu / "input" / "a.png").unlink(); (cu / "input" / "a.png").symlink_to(victim)   # 서비스 사용자가 심은 링크(C-H2b)
        before = {"system python": mode(sys_py), "victim file": mode(victim), "main.py": mode(cu / "main.py")}
        r = subprocess.run([sys.executable, "-c", snip, str(rec), *extra_args], capture_output=True, text=True)
        after = {"system python": mode(sys_py), "victim file": mode(victim), "main.py": mode(cu / "main.py")}
        print(f"--- {label}: exit={r.returncode}")
        for k in before:
            flag = "" if before[k] == after[k] else "   <-- 바뀜"
            print(f"  {k:14s} {before[k]} -> {after[k]}{flag}")
        tail = (r.stdout + r.stderr).strip().splitlines()
        print("  출력:", " | ".join(x.strip() for x in tail[:4])[:400])
        return before, after, r


def main():
    old, new = sys.argv[1], sys.argv[2]
    print("== 샌드박스 --undo 재현(임시 폴더, 실제 시스템 경로·워크스테이션은 안 건드림)")
    print("   기대: 시스템 python 755 유지, 링크로 바꿔친 파일 600 유지, main.py 는 640 으로 되돌림, 사라진 temp 가 있어도 끝까지")
    scenario("rv3 (예전)  --undo  [temp 파일이 사라진 경우: C-M1 중간에 죽음]", snippet(old), record_old, [])
    scenario("rv3 (예전)  --undo  [사라진 파일 없음: C-H2 링크를 따라가 대상 권한 변경]", snippet(old), record_old, [], missing=False)
    b, a, r = scenario("rv4 (수정)  --undo", snippet(new), record_new, ["0", ""])
    ok = a["system python"] == "0o755" and a["victim file"] == "0o600" and a["main.py"] == "0o640" and r.returncode == 0
    b, a2, r2 = scenario("rv4 (수정)  --undo (예전 형식 기록)", snippet(new), record_old, ["0", ""])
    ok = ok and a2["system python"] == "0o755" and a2["victim file"] == "0o600" and a2["main.py"] == "0o640" and r2.returncode == 0
    b, a3, r3 = scenario("rv4 (수정)  --undo --dry-run", snippet(new), record_new, ["1", ""])
    ok = ok and a3 == b
    print("RESULT", "OK" if ok else "FAIL")
    sys.exit(0 if ok else 1)


main()
