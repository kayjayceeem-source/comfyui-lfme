#!/bin/bash
# comfyui-lfme 워크스테이션 설치. accel 계정으로 터미널에서 실행(필요한 줄만 sudo).
#   ./install-ws.sh --isolate       ComfyUI 를 전용 사용자 comfyui 로 돌림(M-3 권장). ComfyUI 코드는 root 소유 읽기 전용이 됨.
#   ./install-ws.sh --shared-user   지금 사용자 그대로(키는 같은 계정의 다른 프로세스도 읽을 수 있음 — README 한계 참고)
#   ./install-ws.sh --no-swap       (선택) cgroup v2 이면 drop-in 에 MemorySwapMax=0. 스왑으로 평문이 못 가게. RAM 부족 시 OOM 종료 가능.
#   ./install-ws.sh --dry-run       systemd/파일에 쓰지 않고 생성될 drop-in 과 점검만 출력(데모·검증용)
#   ./install-ws.sh --undo          --isolate 가 바꾼 ComfyUI 폴더 소유자를 기록에서 되돌림
# 하는 일: 노드 코드 /opt/comfyui-lfme(root 소유, 읽기 전용) → custom_nodes 링크, 키 만들기(복구 문구 1회 표시),
#          보관함 비밀번호(해시만), systemd drop-in(키 credential + 하드닝 + LimitCORE=0), 스왑·코어 덤프 점검, 설치 검증.
#          재시작은 하지 않음.
# 키 평문·비밀번호 평문은 파이프/터미널로만 지나감. 이 스크립트가 출력·기록하지 않음(문구는 keytool 이 /dev/tty 에만).
set -euo pipefail

# systemd 주 버전 → drop-in 한 줄(A-M4r). 이름:새이름 문법은 257부터.
lfme_credline() {
  local v="${1%%.*}" cred="${2:-/etc/credstore.encrypted/comfyui-lfme.key}"
  if [ "$v" -ge 257 ]; then echo "ImportCredential=comfyui-lfme.key:lfme.key"
  elif [ "$v" -ge 254 ]; then echo "ImportCredential=comfyui-lfme.key"
  else echo "LoadCredentialEncrypted=lfme.key:$cred"; fi
}

# cgroup v2 여부. 테스트용으로 LFME_CGROUP_V2=0|1 로 덮을 수 있음.
lfme_cgroup_v2() {
  case "${LFME_CGROUP_V2:-}" in
    1|yes|true) return 0 ;;
    0|no|false) return 1 ;;
  esac
  [ -f /sys/fs/cgroup/cgroup.controllers ]
}

# --no-swap drop-in 본문. 0=출력함, 1=옵션 없음, 2=cgroup v1 이라 적용 안 함.
lfme_noswap_conf() {
  [ "${1:-0}" = 1 ] || return 1
  lfme_cgroup_v2 || return 2
  printf 'MemorySwapMax=0\n'      # 본문만(섹션 머리글은 부르는 쪽에서 붙임)
  return 0
}

MODE=""
WK="${LFME_KEY_MODE:-auto}"
UNDO=0
NOSWAP=0
DRY=0
for a in "$@"; do
  case "$a" in
    --isolate) MODE=isolate ;;
    --shared-user) MODE=shared ;;
    --key-mode=*) WK="${a#*=}" ;;
    --no-swap) NOSWAP=1 ;;
    --dry-run) DRY=1 ;;
    --undo) UNDO=1 ;;
    *) echo "모르는 옵션: $a" >&2; exit 2 ;;
  esac
done

HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="$HERE/comfyui-lfme"; [ -f "$SRC/lfme.py" ] || SRC="$HERE/src"
CU="${LFME_COMFY:-/home/accel/ComfyUI}"
UNIT="${LFME_UNIT:-comfyui.service}"
OPT=/opt/comfyui-lfme
CRED_DIR=/etc/credstore.encrypted
CRED=$CRED_DIR/comfyui-lfme.key
MODEF=$CRED_DIR/comfyui-lfme.mode
STATE="${LFME_STATE:-/var/lib/comfyui-lfme}"   # 시험용으로 덮을 수 있음
DROP=/etc/systemd/system/$UNIT.d
TS=$(date +%Y%m%d-%H%M%S)
PWF="$STATE/route-password"

if [ "$UNDO" = 1 ]; then
  OWN=$(ls -1t "$STATE"/cu-owners-*.txt 2>/dev/null | head -1 || true)
  [ -n "${OWN:-}" ] && [ -s "$OWN" ] || { echo "--undo: $STATE/cu-owners-*.txt 기록이 없어요" >&2; exit 1; }
  if [ "$DRY" = 1 ]; then echo "[dry-run] 아무것도 바꾸지 않고 $OWN 기준 계획만 보여줍니다."; else echo "소유자를 $OWN 기준으로 되돌립니다."; fi
  echo "  링크·하드링크·기록 당시와 다른 파일(inode)·ComfyUI 폴더 밖·시스템 경로는 건드리지 않고 건너뛰어요."
  # 형식: uid:gid<TAB>mode<TAB>종류<TAB>inode<TAB>dev<TAB>path (예전 기록은 uid:gid<TAB>mode<TAB>path 만; 링크는 항상 건너뜀)
  # root 로 도는 부분: 폴더 fd 를 O_NOFOLLOW 로 한 단계씩 열고 fchown/fchmod(경로를 다시 해석하지 않음). 인자: 기록 DRY ComfyUI폴더
  UNDO_RC=0
  sudo python3 -c '
import os, stat, sys, errno
p = sys.argv[1]
dry = len(sys.argv) > 2 and sys.argv[2] == "1"
want = sys.argv[3] if len(sys.argv) > 3 else ""
DENY = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/etc", "/boot", "/proc", "/sys", "/dev", "/run", "/snap", "/opt/comfyui-lfme", "/var/lib/comfyui-lfme")
C = dict(ok=0, same=0, link=0, missing=0, changed=0, hard=0, outside=0, other=0, bad=0, err=0)
NOTE = []
def note(kind, path, why=""):
    C[kind] += 1
    if len(NOTE) < 30:
        NOTE.append("  건너뜀(%s): %s %s" % (kind, ascii(path), why))
def dirflags():
    return os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
recs = []
for line in open(p, encoding="utf-8", errors="surrogateescape"):
    line = line.rstrip("\n")
    if not line:
        continue
    f = line.split("\t")
    try:
        if len(f) >= 6 and len(f[2]) == 1 and f[3].isdigit() and f[4].isdigit():
            recs.append((f[0], f[1], f[2], int(f[3]), int(f[4]), "\t".join(f[5:])))
        elif len(f) >= 3:
            recs.append((f[0], f[1], "", None, None, "\t".join(f[2:])))
        else:
            C["bad"] += 1
    except ValueError:
        C["bad"] += 1
if not recs:
    print("기록이 비어 있어요. 아무것도 바꾸지 않았습니다.")
    sys.exit(2)
rec_root = recs[0][5].rstrip("/") or "/"
real_root = os.path.realpath(rec_root)
parts_root = [x for x in real_root.split("/") if x]
bad_root = (not os.path.isabs(rec_root)) or len(parts_root) < 2 or (parts_root[0] == "home" and len(parts_root) < 3)
bad_root = bad_root or any(real_root == d or real_root.startswith(d + "/") for d in DENY)
if bad_root:
    print("중단: 기록의 루트(%s)가 ComfyUI 폴더로 보이지 않거나 시스템 경로예요. 아무것도 바꾸지 않았습니다." % ascii(real_root))
    sys.exit(2)
if want and os.path.realpath(want) != real_root:
    print("중단: 기록의 루트(%s)와 지금 설정한 ComfyUI 폴더(%s)가 달라요. LFME_COMFY 를 확인하세요. 아무것도 바꾸지 않았습니다." % (ascii(real_root), ascii(os.path.realpath(want))))
    sys.exit(2)
try:
    rootfd = os.open(real_root, dirflags())
except OSError as e:
    print("중단: 루트를 열 수 없어요(%s). 아무것도 바꾸지 않았습니다." % e.strerror)
    sys.exit(2)
for ug, mode, typ, ino, dev, path in recs:
    try:
        uid, gid = [int(x) for x in ug.split(":")]
        m = int(mode, 8)
        if uid < 0 or gid < 0 or m < 0 or m > 0o7777:
            raise ValueError
    except ValueError:
        C["bad"] += 1
        continue
    if typ == "l":
        note("link", path, "(기록 당시 링크)")
        continue
    if path != rec_root and not path.startswith(rec_root + "/"):
        note("outside", path)
        continue
    parts = [x for x in path[len(rec_root):].split("/") if x]
    if any(x in (".", "..") for x in parts):
        note("outside", path)
        continue
    fds = []
    try:
        cur = rootfd
        for comp in parts[:-1]:
            cur = os.open(comp, dirflags(), dir_fd=cur)
            fds.append(cur)
        if parts:
            st0 = os.stat(parts[-1], dir_fd=cur, follow_symlinks=False)
            if stat.S_ISLNK(st0.st_mode):
                note("link", path)
                continue
            if not (stat.S_ISREG(st0.st_mode) or stat.S_ISDIR(st0.st_mode)):
                note("other", path, "(일반 파일·폴더가 아님)")
                continue
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=cur)
            fds.append(fd)
        else:
            fd = rootfd
        st = os.fstat(fd)
        isdir = stat.S_ISDIR(st.st_mode)
        if parts and (st.st_ino, st.st_dev) != (st0.st_ino, st0.st_dev):
            note("changed", path, "(열기 사이에 바뀜)")
            continue
        if typ and ((typ == "d") != isdir or (typ == "f" and not stat.S_ISREG(st.st_mode))):
            note("changed", path, "(기록 당시와 종류가 다름)")
            continue
        if ino is not None and (st.st_ino != ino or st.st_dev != dev):
            note("changed", path, "(기록 당시와 다른 inode)")
            continue
        if not isdir and st.st_nlink > 1:
            note("hard", path, "(하드링크라 건너뜀)")
            continue
        want_mode = m & (0o1777 if isdir else 0o777)
        if (st.st_uid, st.st_gid) == (uid, gid) and stat.S_IMODE(st.st_mode) == want_mode:
            C["same"] += 1
            continue
        if not dry:
            os.fchown(fd, uid, gid)
            os.fchmod(fd, want_mode)
        C["ok"] += 1
    except FileNotFoundError:
        note("missing", path)
    except OSError as e:
        if e.errno in (errno.ELOOP, errno.ENOTDIR):
            note("link", path, "(경로 중간이 링크이거나 폴더가 아님)")
        else:
            note("err", path, e.strerror or "")
    finally:
        for x in fds:
            try:
                os.close(x)
            except OSError:
                pass
os.close(rootfd)
head = "[dry-run] 바뀐 것 없음. 되돌릴 예정" if dry else "되돌림 끝"
print("%s: 기록 %s" % (head, p))
print("  %s %d · 이미 같음 %d · 건너뜀 링크 %d · 없음 %d · 바뀜 %d · 하드링크 %d · 범위 밖 %d · 기타 %d · 형식 오류 %d · 오류 %d" % ("되돌릴" if dry else "되돌림", C["ok"], C["same"], C["link"], C["missing"], C["changed"], C["hard"], C["outside"], C["other"], C["bad"], C["err"]))
for x in NOTE:
    print(x)
if sum(C[k] for k in ("link", "missing", "changed", "hard", "outside", "other", "bad", "err")) > len(NOTE):
    print("  (건너뜀 목록은 앞 30개만 보여줍니다)")
sys.exit(3 if C["err"] else 0)
' "$OWN" "$DRY" "$CU" || UNDO_RC=$?
  echo "건너뛴 것이 있어도 나머지는 계속 되돌렸습니다(위 요약 참고). 키·credential·비밀번호 해시는 건드리지 않아요."
  echo "서비스를 예전 계정(accel)으로 돌릴 때만: sudo rm -f $DROP/lfme-user.conf && sudo systemctl daemon-reload  (이 스크립트는 drop-in 을 지우지 않아요)"
  echo "--no-swap 되돌리기: sudo rm -f /etc/systemd/system/${UNIT}.d/lfme-noswap.conf && sudo systemctl daemon-reload"
  echo "  (큐가 빈 뒤 sudo systemctl restart $UNIT)"
  exit "$UNDO_RC"
fi

[ -n "$MODE" ] || { echo "사용: $0 --isolate | --shared-user  [--no-swap] [--dry-run] [--key-mode=tpm2|host]  또는 $0 --undo" >&2; exit 2; }
if [ "$DRY" = 1 ]; then
  SDV=$(systemctl --version 2>/dev/null | awk 'NR==1{print $2}' || echo 0)
  CREDLINE=$(lfme_credline "$SDV" "$CRED")
  echo "== dry-run (파일·systemd 에 쓰지 않음)"
  echo "  mode=$MODE no-swap=$NOSWAP systemd=${SDV:-?} drop-in dir=$DROP"
  if lfme_cgroup_v2; then echo "  cgroup v2: 예"; else echo "  cgroup v2: 아니오"; fi
  echo "  생성될 $DROP/lfme-key.conf:"
  printf '[Service]\n%s\nEnvironment=LFME_PASSWORD_FILE=%s\nLimitCORE=0\nNoNewPrivileges=yes\nPrivateTmp=yes\nProtectSystem=full\nProtectKernelModules=yes\nProtectKernelTunables=yes\nProtectControlGroups=yes\nRestrictSUIDSGID=yes\nLockPersonality=yes\nKeyringMode=private\nUMask=0077\n' "$CREDLINE" "$PWF" | sed 's/^/    /'
  if [ "$MODE" = isolate ]; then
    echo "  생성될 $DROP/lfme-user.conf: User=comfyui 등 (실제 경로는 설치 때 채움)"
  fi
  if body=$(lfme_noswap_conf "$NOSWAP"); then
    echo "  생성될 $DROP/lfme-noswap.conf:"
    printf '[Service]\n%s\n' "$body" | sed 's/^/    /'
    echo "  MemorySwapMax=0 적용 예정(cgroup v2)."
  elif [ "$NOSWAP" = 1 ]; then
    echo "  경고: cgroup v2 가 아니라 MemorySwapMax=0 을 쓰지 않습니다. (커널이 cgroup v1 이면 이 제한이 동작하지 않아요)"
  else
    echo "  lfme-noswap.conf: 없음(--no-swap 안 씀)"
  fi
  echo "  되돌리기: sudo rm -f $DROP/lfme-noswap.conf && sudo systemctl daemon-reload"
  echo "            (큐가 빈 뒤 sudo systemctl restart $UNIT)"
  echo "  경고: RAM 이 부족하면 스왑 대신 OOM killer 가 ComfyUI 를 종료할 수 있어요."
  exit 0
fi
[ -f "$SRC/lfme.py" ] && [ -d "$CU/custom_nodes" ] || { echo "노드 소스($SRC) 또는 ComfyUI($CU)가 없어요" >&2; exit 1; }
PY="$CU/venv/bin/python"; [ -x "$PY" ] || PY="$CU/.venv/bin/python"; [ -x "$PY" ] || PY=python3

echo "== 1/8 사전 점검"
SDV=$(systemctl --version | awk 'NR==1{print $2}')
echo "  systemd $SDV"
CREDLINE=$(lfme_credline "$SDV" "$CRED")
echo "  credential: $CREDLINE"
if [ "${SDV%%.*}" -lt 254 ]; then
  echo "경고: systemd $SDV < 254 → 키를 못 풀면 ComfyUI 가 안 뜰 수 있어요(M-4)"
elif [ "${SDV%%.*}" -lt 257 ]; then
  echo "  systemd 254–256: 이름 바꾸기 없이 ImportCredential=comfyui-lfme.key (노드는 이 이름도 읽음)"
fi
if [ "$WK" = auto ]; then if systemd-analyze has-tpm2 >/dev/null 2>&1; then WK=tpm2; else WK=host; fi; fi
systemctl show "$UNIT" -p ExecStart -p User --no-pager | sed 's/^/  /'
"$PY" -c "import cryptography" 2>/dev/null || { echo "ComfyUI 파이썬에 cryptography 가 없어요: $PY -m pip install cryptography" >&2; exit 1; }

echo "== 2/8 노드 코드 → $OPT (root 소유, 읽기 전용)"
sudo rm -rf "$OPT.new"
sudo install -d -m 755 -o root -g root "$OPT.new"
sudo cp -r "$SRC/." "$OPT.new/"
sudo find "$OPT.new" -name __pycache__ -prune -exec rm -rf {} +
sudo find "$OPT.new" -name '*.key' -delete
sudo chown -R root:root "$OPT.new"
sudo find "$OPT.new" -type d -exec chmod 755 {} + ; sudo find "$OPT.new" -type f -exec chmod 644 {} +
sudo chmod 755 "$OPT.new"/tools/*.py
sudo "$PY" -m compileall -q "$OPT.new" >/dev/null || true
[ -d "$OPT" ] && sudo mv "$OPT" "$OPT.bak-$TS"
sudo mv "$OPT.new" "$OPT"
L="$CU/custom_nodes/comfyui-lfme"
if [ -e "$L" ] && [ ! -L "$L" ]; then mv "$L" "$HOME/comfyui-lfme.bak-$TS"; echo "  예전 노드 폴더 → $HOME/comfyui-lfme.bak-$TS"; fi
ln -sfn "$OPT" "$L"

echo "== 3/8 키 (key-mode=$WK)"
sudo install -d -m 700 -o root -g root $CRED_DIR
if sudo test -s $CRED; then
  echo "  키가 이미 있어요(그대로 씀)"
else
  sudo python3 "$OPT/tools/lfme_keytool.py" init --cred $CRED --mode-file $MODEF --with-key "$WK"
fi
sudo install -d -m 755 -o root -g root $STATE
# C-L3: 서비스 사용자가 읽을 mode 사본(지문·backup 만, 비밀 아님). 마이그레이션 --apply 의 지문 검사가 이걸 읽음.
if sudo test -f "$MODEF"; then sudo install -m 644 -o root -g root "$MODEF" "$STATE/comfyui-lfme.mode"; fi
printf 'key-mode=%s\nmode=%s\nsystemd=%s\ninstalled=%s\n' "$WK" "$MODE" "$SDV" "$TS" | sudo tee $STATE/install.txt >/dev/null

echo "== 3b/8 보관함 비밀번호 (키·복구 문구와 무관, 해시만 $PWF)"
if sudo test -s "$PWF"; then
  echo "  비밀번호가 이미 있어요(그대로 씀). 바꾸려면: sudo python3 $OPT/tools/lfme_keytool.py set-password --file $PWF"
else
  sudo python3 "$OPT/tools/lfme_keytool.py" set-password --file "$PWF"
fi
sudo chmod 600 "$PWF"

echo "== 4/8 drop-in (키 + 하드닝)"
sudo install -d -m 755 "$DROP"
printf '[Service]\n%s\nEnvironment=LFME_PASSWORD_FILE=%s\nLimitCORE=0\nNoNewPrivileges=yes\nPrivateTmp=yes\nProtectSystem=full\nProtectKernelModules=yes\nProtectKernelTunables=yes\nProtectControlGroups=yes\nRestrictSUIDSGID=yes\nLockPersonality=yes\nKeyringMode=private\nUMask=0077\n' "$CREDLINE" "$PWF" | sudo tee "$DROP/lfme-key.conf" >/dev/null
if body=$(lfme_noswap_conf "$NOSWAP"); then
  printf '[Service]\n%s\n' "$body" | sudo tee "$DROP/lfme-noswap.conf" >/dev/null
  echo "  --no-swap: $DROP/lfme-noswap.conf 에 MemorySwapMax=0 을 씀"
elif [ "$NOSWAP" = 1 ]; then
  sudo rm -f "$DROP/lfme-noswap.conf"
  echo "  경고: cgroup v2 가 아니라 MemorySwapMax=0 을 적용하지 않았어요. (cgroup v1 에서는 이 제한이 동작하지 않습니다)"
else
  sudo rm -f "$DROP/lfme-noswap.conf"
fi

# D-I1: Host 허용을 이 기계의 tailnet 이름으로 좁힘(기본 *.ts.net 은 다른 tailnet 이름도 허용). tailscale 이 없거나 이름을 못 읽으면 바꾸지 않음.
TS_DNS=""
if command -v tailscale >/dev/null 2>&1; then
  TS_DNS=$(tailscale status --json 2>/dev/null | python3 -c 'import json,sys
try:
    d = json.load(sys.stdin); n = (d.get("Self") or {}).get("DNSName") or ""
    n = n.rstrip(".").lower()
    print(n if n.endswith(".ts.net") and all(c.isalnum() or c in ".-" for c in n) else "")
except Exception:
    print("")')
fi
if [ -n "$TS_DNS" ]; then
  printf '[Service]\nEnvironment=LFME_ALLOW_HOSTS=%s\nEnvironment=LFME_ALLOW_TSNET=0\n' "$TS_DNS" | sudo tee "$DROP/lfme-hosts.conf" >/dev/null
  echo "  D-I1: Host 허용 = $TS_DNS (LFME_ALLOW_TSNET=0) → $DROP/lfme-hosts.conf"
else
  echo "  D-I1: tailscale MagicDNS 이름을 못 읽어 Host 허용 설정을 바꾸지 않았어요. 필요하면 LFME_ALLOW_HOSTS=<기계>.<tailnet>.ts.net, LFME_ALLOW_TSNET=0 을 직접 넣으세요."
fi

echo "== 5/8 키 credential 검증(소유자 변경 전)"
systemctl cat "$UNIT" | grep -E '^(ImportCredential|LoadCredentialEncrypted|LimitCORE|NoNewPrivileges|User)=' | sed 's/^/  /' || true
sudo systemctl daemon-reload
sudo systemd-run --quiet --wait --pipe -p "$CREDLINE" /bin/sh -c 'test -s "$CREDENTIALS_DIRECTORY/lfme.key" -o -s "$CREDENTIALS_DIRECTORY/comfyui-lfme.key" && echo "  credential 로드: ok"' \
  || { echo "  credential 로드 실패 — README '키 문제 해결'" >&2; exit 1; }
sudo python3 "$OPT/tools/lfme_keytool.py" verify --cred $CRED --mode-file $MODEF | sed 's/^/  /'

echo "== 6/8 서비스 사용자 ($MODE)"
if [ "$MODE" = isolate ]; then
  id comfyui >/dev/null 2>&1 || sudo useradd --system --home-dir /var/lib/comfyui --shell /usr/sbin/nologin comfyui
  for g in video render; do getent group $g >/dev/null && sudo usermod -aG $g comfyui; done
  OWNERS="$STATE/cu-owners-$TS.txt"
  echo "  이전 소유자를 $OWNERS 에 기록합니다. 되돌리기: $0 --undo"
  sudo find -H "$CU" ! -type l -printf '%U:%G\t%m\t%y\t%i\t%D\t%p\n' | sudo tee "$OWNERS" >/dev/null
  sudo chmod 600 "$OWNERS"
  sudo chown -R root:root "$CU"; sudo chmod -R go-w,a+rX "$CU"
  for d in input output temp user; do sudo install -d "$CU/$d"; sudo chown -R comfyui:comfyui "$CU/$d"; sudo chmod 750 "$CU/$d"; done
  if command -v setfacl >/dev/null; then sudo setfacl -m u:comfyui:x "$(dirname "$CU")"; else sudo chmod o+x "$(dirname "$CU")"; fi
  # C-L2: 비밀번호 해시는 root 소유 + 서비스 그룹 읽기(0640). 웹 프로세스(comfyui)가 덮어쓸 수 없고 읽기만 함.
  sudo chown root:comfyui "$PWF"; sudo chmod 640 "$PWF"
  # C-I2: manifest 폴더는 comfyui 가 쓸 수 있는 StateDirectory(/var/lib/comfyui) 아래(기본 $CU/lfme-manifests 는 root 소유라 쓰기 실패).
  printf '[Service]\nUser=comfyui\nGroup=comfyui\nSupplementaryGroups=video render\nEnvironment=HOME=/var/lib/comfyui\nEnvironment=LFME_PASSWORD_FILE=%s\nEnvironment=LFME_MANIFEST_DIR=/var/lib/comfyui/lfme-manifests\nStateDirectory=comfyui\nProtectHome=read-only\nReadWritePaths=%s/input %s/output %s/temp %s/user %s\n' "$PWF" "$CU" "$CU" "$CU" "$CU" "$STATE" \
    | sudo tee "$DROP/lfme-user.conf" >/dev/null
  echo "  ComfyUI 코드는 이제 root 소유예요. 노드 설치·업데이트는 sudo 로(ComfyUI-Manager 설치 기능은 동작 안 함)."
else
  sudo rm -f "$DROP/lfme-user.conf"
  # C-L2: 공유 모드의 서비스 계정(unit 의 User=, 없으면 지금 계정)이 해시를 읽을 수 있게 root:그룹 0640.
  SVC_USER=$(systemctl show "$UNIT" -p User --value 2>/dev/null || true); [ -n "$SVC_USER" ] || SVC_USER=$(id -un)
  SVC_GRP=$(id -gn "$SVC_USER" 2>/dev/null || id -gn)
  sudo chown "root:$SVC_GRP" "$PWF"; sudo chmod 640 "$PWF"
  echo "  경고(M-3): 같은 계정의 다른 프로세스가 키 credential 을 읽을 수 있어요. 가능하면 --isolate."
fi
sudo systemctl daemon-reload

echo "== 7/8 스왑·코어 덤프 점검"
SW=$(swapon --show=NAME --noheadings 2>/dev/null || true)
if [ -z "$SW" ]; then echo "  스왑 없음(좋음)"; else
  for s in $SW; do
    t=$(lsblk -no TYPE "$s" 2>/dev/null | head -1 || true)
    case "$s:$t" in *zram*|*:crypt) echo "  스왑 $s: 암호화/메모리($t) — 좋음" ;;
      *) echo "  경고: 스왑 $s 가 암호화되지 않았을 수 있어요($t). memfd·텐서의 평문이 스왑에 갈 수 있음 — 암호화 스왑 권장" ;; esac
  done
fi
echo "  core_pattern=$(cat /proc/sys/kernel/core_pattern)  (서비스는 LimitCORE=0, 노드는 PR_SET_DUMPABLE=0)"

echo "== 8/8 설치 검증"
systemctl cat "$UNIT" | grep -E '^(ImportCredential|LoadCredentialEncrypted|LimitCORE|NoNewPrivileges|User=|Environment=LFME_|MemorySwapMax=)' | sed 's/^/  /' || true
if [ "$NOSWAP" = 1 ]; then
  if lfme_cgroup_v2 && sudo test -f "$DROP/lfme-noswap.conf" && grep -q '^MemorySwapMax=0' "$DROP/lfme-noswap.conf"; then
    SHOW=$(systemctl show "$UNIT" -p MemorySwapMax --value 2>/dev/null || true)
    echo "  --no-swap: drop-in 기록됨. systemctl MemorySwapMax=${SHOW:-?} (재시작 뒤에 프로세스에 적용)"
    echo "  되돌리기: sudo rm -f $DROP/lfme-noswap.conf && sudo systemctl daemon-reload && sudo systemctl restart $UNIT"
    echo "  경고: RAM 이 부족하면 스왑 대신 OOM killer 가 ComfyUI 를 종료할 수 있어요."
  else
    echo "  --no-swap: 적용되지 않음(cgroup v2 아님 또는 drop-in 없음)."
    echo "  되돌릴 것은 없어요. cgroup v2 로 바꾼 뒤 설치를 다시 하거나 drop-in 을 수동으로 넣으세요."
  fi
fi
RUNAS=(); [ "$MODE" = isolate ] && RUNAS=(-p User=comfyui)
sudo systemd-run --quiet --wait --pipe -p "$CREDLINE" "${RUNAS[@]}" /bin/sh -c 'test -s "$CREDENTIALS_DIRECTORY/lfme.key" -o -s "$CREDENTIALS_DIRECTORY/comfyui-lfme.key" && echo "  credential 로드: ok"' \
  || { echo "  credential 로드 실패 — README '키 문제 해결'" >&2; exit 1; }
BAD=$(sudo find "$OPT" \( ! -user root -o -perm /022 \) | head -3)
[ -z "$BAD" ] && echo "  노드 코드 root 소유·쓰기 불가: ok" || { echo "  노드 코드 권한 이상: $BAD" >&2; exit 1; }
[ -L "$L" ] && [ "$(readlink "$L")" = "$OPT" ] && echo "  custom_nodes 링크: ok"
sudo test -s "$PWF" && echo "  보관함 비밀번호 해시: ok ($(sudo stat -c '%U:%G %a' "$PWF"))"
echo
echo "설치 끝(재시작 안 함). ComfyUI 큐가 빈 걸 확인한 뒤 재시작:"
echo "  curl -s http://127.0.0.1:8188/queue   # queue_running·queue_pending 이 [] 인지"
echo "  sudo systemctl restart $UNIT && journalctl -u $UNIT -n 50 --no-pager | grep -i lfme"
echo "기존 평문을 옮길 때(systemd ≥257; mode 사본 $STATE/comfyui-lfme.mode 는 서비스 사용자가 읽음):"
echo "  sudo systemd-run --pipe --wait -p ImportCredential=comfyui-lfme.key:lfme.key -p User=comfyui \\"
echo "    python3 $OPT/tools/lfme_migrate.py --root $CU --apply"
echo "systemd 254–256 은 -p ImportCredential=comfyui-lfme.key 를 씁니다(이름 바꾸기 없음)."
