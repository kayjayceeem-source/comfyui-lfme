# comfyui-lfme — 암호화 미디어 노드 (LFMEv2)

## LFME 가 뭔가요?
LFME 는 ComfyUI 에서 사진·영상을 **암호화된 파일(.lfme)** 로만 디스크에 두게 해 주는 노드 묶음입니다.
워크플로를 실행할 때는 메모리 안에서만 풀어서 쓰고, 결과도 다시 암호화해서 저장합니다.
그래서 디스크나 백업에서 파일만 가져가도 내용을 볼 수 없습니다.

## 처음 설정과 보관함 열기
1. ComfyUI 왼쪽 사이드바에서 **'암호화 보관함'** 탭을 엽니다.
2. 처음이라면 **'처음 설정'** 화면이 나옵니다.
   - ComfyUI 를 켤 때 콘솔(서비스라면 로그)에 찍히는 **1회용 설정 코드**를 넣습니다. 다른 사람이 먼저 설정하지 못하게 하는 장치입니다.
   - **보관함 비밀번호**(12자 이상)를 두 번 넣고 '설정하기'를 누릅니다.
   - 새 키가 만들어지면 **복구 문구**가 이 화면에 한 번만 보입니다. 종이에 적어 안전한 곳에 두세요. 문구를 잃으면 파일을 열 수 없습니다.
3. 다음부터는 보관함 탭에서 비밀번호를 넣으면 열립니다. 한동안 쓰지 않으면 다시 잠깁니다.
4. **LFME 노드가 들어 있는 워크플로는 보관함을 연 뒤에만 실행됩니다.** 잠겨 있으면 "먼저 로그인한 뒤 다시 실행하세요" 안내가 나옵니다.

보관함 탭에서는 암호화 업로드, 미리보기, 여러 파일 zip 받기, 삭제를 할 수 있습니다.

## 노드 하나씩 보기 (카테고리 LFME)
모든 노드의 카테고리는 **LFME** 입니다. 대부분의 노드에는 고급 선택 입력 **key_id**(키 고르기, 보통 default), **owner**·**asset**(문맥 값, 보통 그대로)이 있습니다.

### Load encrypted photo (LFMEv2)
- **하는 일**: 암호화된 사진 하나를 메모리에서 풀어 불러옵니다.
- **입력**: file(사진 고르기), key_id / 선택: source(input 또는 output), decoder(auto|pil, 고급), owner, asset
- **출력**: image, mask, width, height, path
- **이럴 때**: 코어 Load Image 대신 씁니다.

### Load encrypted image (gallery, LFMEv2)
- **하는 일**: Load encrypted photo 와 같지만, 노드 안에서 **썸네일 격자**로 사진을 고릅니다.
- **입력·출력**: Load encrypted photo 와 같습니다.
- **이럴 때**: 사진이 많아서 그림으로 보고 고르고 싶을 때.

### Load encrypted video (LFMEv2)
- **하는 일**: 암호화된 영상(mp4/mov/m4v/mkv/webm/avi, 움직이는 gif/webp)을 메모리에서 풀어 불러옵니다.
- **입력**: file, key_id, frame_load_cap(0 = 전부), skip_first_frames / 선택: source, decode_frames(auto|on|off), decoder(auto|core|ffmpeg, 고급), start_time(초), duration(초, 0 = 끝까지), owner, asset
- **출력**: images, audio, fps, frame_count, video, mask, width, height, video_info, path
- **이럴 때**: 코어 Load Video 대신 씁니다. start_time·duration 으로 불러오면서 바로 자를 수 있습니다.

### Load encrypted video (gallery, LFMEv2)
- **하는 일**: Load encrypted video 와 같지만, **첫 장면 썸네일과 길이**가 보이는 격자로 고릅니다.
- **입력·출력**: Load encrypted video 와 같습니다.

### Load encrypted batch (LFMEv2)
- **하는 일**: 여러 암호화 파일을 한 번에 불러옵니다.
- **입력**: source(output|input), kind(image|video), pattern(이름 규칙, 예: image/*), key_id, max_files(기본 64) / 선택: files(줄마다 파일 하나, 있으면 pattern 무시), frame_load_cap, export_manifest(비상 복호화용 목록 저장), owner, asset
- **출력**(목록): images, masks, audio, fps, files + manifest
- **이럴 때**: 폴더 안 파일 여러 개를 한꺼번에 처리할 때.

### Upload files (memory only, LFMEv2)
- **하는 일**: 노드의 위젯으로 여러 파일을 올립니다. 파일은 **서버 메모리에만** 잠시 있고 디스크에 평문으로 남지 않습니다.
- **입력**: 업로드 위젯(staged 값은 위젯이 채움, 직접 고치지 않음)
- **출력**: uploads (LFME_UPLOADS)
- **이럴 때**: Encrypt uploads 와 이어 새 파일을 암호화해 넣을 때.

### Encrypt uploads (LFMEv2)
- **하는 일**: Upload files 로 올린 파일을 암호화해 저장합니다. 사진은 input/encrypted/image/, 영상은 input/encrypted/video/ 에 들어갑니다.
- **입력**: uploads, key_id, name_mode(keep|random — random 은 파일 이름을 무작위로 바꿈)
- **출력**: files (저장된 파일 목록)
- **이럴 때**: 밖에서 받은 사진·영상을 보관함에 넣을 때.

### Save photo (encrypted, LFMEv2)
- **하는 일**: 사진을 암호화해 output/encrypted/ 에 저장합니다. 사진 한 장마다 파일 하나입니다.
- **입력**: images, filename_prefix, format(png|webp|jpg), quality, key_id / 선택: mask(png/webp 투명도), owner, asset
- **출력**: files (저장된 경로)
- **이럴 때**: 코어 Save Image 대신 씁니다.

### Save video (encrypted, LFMEv2)
- **하는 일**: 영상을 암호화해 output/encrypted/ 에 저장합니다.
- **입력**: fps, filename_prefix, crf(낮을수록 고화질), key_id / 선택: video(코어 VIDEO) 또는 images(+audio), format(mp4|mp4-h265|webm|mov|gif|webp), owner, asset
- **출력**: file
- **이럴 때**: 코어 Save Video 대신 씁니다. mp4/mov 는 가능하면 다시 인코딩하지 않습니다.

### Create Video (LFMEv2)
- **하는 일**: 코어 Create Video 와 같이 사진 묶음으로 영상(VIDEO)을 만듭니다. 영상은 메모리에만 있고, 노드 미리보기만 암호화해서 temp/encrypted 에 둡니다.
- **입력**: images, fps / 선택: audio, bit_depth(auto|8|10), color_space(sRGB|HDR|HDR PQ), chroma_subsampling(auto|444|422|420|none), codec(고급), key_id, owner, asset
- **출력**: video
- **이럴 때**: 코어 Create Video 대신 씁니다.

### Preview image (encrypted, LFMEv2)
- **하는 일**: 코어 Preview Image 대신 사진을 노드 안에서 보여 줍니다. 미리보기는 암호화해서 temp/encrypted 에만 둡니다.
- **입력**: images / 선택: key_id, owner, asset
- **출력**: images (그대로 다음 노드로)

### Preview video (encrypted, LFMEv2)
- **하는 일**: 영상을 노드 안에서 미리 봅니다. 미리보기는 암호화해서 temp/encrypted 에만 둡니다.
- **입력**(선택): video 또는 images(+audio, fps), key_id, owner, asset
- **출력**: video

## 간단한 예시 워크플로
1. **올리기**: 보관함 탭의 '암호화 업로드', 또는 Upload files (memory only) → Encrypt uploads
2. **불러오기**: Load encrypted image (gallery) 또는 Load encrypted video (gallery)
3. **처리**: 평소 쓰던 처리 노드(업스케일, 보정 등)를 연결합니다.
4. **보기·저장**: Preview image/video (encrypted) 로 보고, Save photo/video (encrypted) 로 저장합니다.

> ⚠ **주의**: 코어 **Preview Image / Save Image / Save Video** 나 VHS Video Combine 을 연결하면 그 노드가 **temp/ 나 output/ 에 평문**을 남깁니다. 그러면 보관함을 잠가도 평문을 꺼낼 수 있습니다. LFME 노드의 결과가 이런 노드로 이어지면 실행할 때 "LFME 보안 경고"가 뜹니다(실행은 막지 않음). 보기·저장은 LFME 의 Preview/Save 노드를 쓰세요.
> ComfyUI 기본 업로드 버튼(Load Image 의 upload)도 input/ 에 평문을 남깁니다.

## 업로드 크기 제한
| 환경 변수 | 기본값 | 뜻 |
|---|---|---|
| LFME_UPLOAD_MAX_MB | 512 | 올리는 파일 하나 |
| LFME_STAGE_MAX_MB | 2048 | Upload files 가 메모리에 잠시 둘 수 있는 총량 |
| LFME_UPLOAD_MAX_FILES | 500 | 한 번에 올리는 파일 수 |
| LFME_ZIP_MAX_MB | 4096 | zip 받기 한 번의 총 크기 |

제한은 있습니다. 큰 영상을 다루려고 늘리려면 systemd drop-in 에 적습니다. 예를 들어 파일 하나를 2GB 까지 허용하려면:

```
sudo mkdir -p /etc/systemd/system/comfyui.service.d
printf '[Service]\nEnvironment=LFME_UPLOAD_MAX_MB=2048\n' | sudo tee /etc/systemd/system/comfyui.service.d/lfme-limits.conf
sudo systemctl daemon-reload
sudo systemctl restart comfyui
```

- 다른 값도 같은 파일에 `Environment=이름=값` 줄을 더하면 됩니다.
- 메모리에 올린 파일을 잠시 들고 있으므로, 값을 너무 키우면 메모리를 많이 씁니다. 필요한 만큼만 올리세요.
- 되돌리려면 그 파일을 지우고 daemon-reload 와 재시작을 합니다.

## 자주 묻는 질문
**Q. 로그에 `BrokenPipeError: [Errno 32] Broken pipe` 나 `ConnectionError: Connection lost` 가 길게 찍혀요.**
A. 브라우저가 사진·영상을 보다가 다른 것으로 넘기거나, 영상 재생기가 필요한 부분만 받고 연결을 끊은 것입니다. 고장이 아니고 결과에도 영향이 없습니다. 이 패치부터는 이런 끊김을 오류로 기록하지 않고 조용히 멈춥니다.

**Q. LFME 노드를 실행하면 "먼저 로그인한 뒤 다시 실행하세요" 가 나와요.**
A. 왼쪽 '암호화 보관함' 탭에서 비밀번호로 연 뒤 다시 실행하세요.

**Q. 큰 파일을 올리면 실패해요.**
A. 위 '업로드 크기 제한'을 확인하세요. 파일 하나는 기본 512MB 까지입니다.

**Q. 복구 문구를 잃어버리면요?**
A. 키가 있는 동안은 괜찮지만, 키까지 없어지면 .lfme 파일을 다시 열 수 없습니다. 문구는 종이에 적어 안전한 곳에 두세요.

---

# 기술 참고 (설치·구조)

## 설치·업데이트 (install.sh 없이)
1. **설치**: `custom_nodes` 에서 `git clone https://github.com/kayjayceeem-source/comfyui-lfme` 한 뒤 저장소 안 `comfyui-lfme/` 를 `custom_nodes/comfyui-lfme` 로 두거나, 업데이트 zip 을 `custom_nodes` 에서 `unzip` → ComfyUI 재시작.
2. **처음 실행**: 왼쪽 **'암호화 보관함'** 탭을 열면 '처음 설정' 화면이 나온다. 보관함 비밀번호(12자 이상)를 두 번 넣고 '설정하기'.
   - 키가 없으면 새 32바이트 키를 만들어 `~/.config/comfyui-lfme/lfme.key`(폴더 0700, 파일 0600, `LFME_KEY_DIR` 로 바꿀 수 있음)에 저장하고, **복구 문구 24단어를 이 화면에 한 번만** 보여 준다. 적은 뒤 무작위 2단어를 확인하면 화면·변수에서 지운다. 서버 로그·파일·콘솔에는 남기지 않는다.
   - 예전 키가 있으면 '복구 문구' 칸에 24단어를 넣어 같은 키로 되살린다(그때는 문구를 다시 보여 주지 않음).
   - 설정이 끝나면 그 브라우저는 바로 열린 상태가 된다. 이미 키·비밀번호가 다 있으면 설정은 거부된다(409). 비밀번호는 있고 키만 없으면 그 비밀번호를 알아야 키를 만들 수 있다.
   - 설정 요청도 다른 보관함 라우트와 같은 입구 검사(loopback 또는 `LFME_ALLOW_CIDRS`, `LFME_ALLOW_HOSTS`, 같은 출처, `X-LFME` 헤더)를 거친다.
   - **설정 코드(주인 확인)**: 비밀번호가 아직 없으면(새 설치, 또는 키는 있는데 비밀번호 파일을 지운 경우) ComfyUI 를 켤 때 **1회용 설정 코드**를 만들어 콘솔(`[LFME] 처음 설정 코드: …`)에 찍고 키 폴더의 `setup-code`(0600)에 둔다. '처음 설정' 화면의 설정 코드 칸에 넣어야 설정된다(로그인과 같은 시도 제한). 설정이 끝나면 코드는 지워진다. Tailscale 등 허용 망이나 프록시 뒤의 다른 사람이 먼저 설정하는 것을 막는다. 코드는 진짜 콘솔(서비스면 journald)과 `setup-code` 파일에만 나온다(ComfyUI 의 `/internal/logs` 에는 안 나옴, W-M1). 설정을 끝내면 코드는 무효지만, 설정 전에는 콘솔 로그를 다른 사람과 공유하지 말 것. 시작 때 '옛 설정 코드 파일을 믿을 수 없어요' 가 나오면 그 `setup-code` 파일을 지우고 다시 시작한다(W-L1).
   - **설치판(systemd credential 키)인데 비밀번호만 없으면** 웹 설정 화면은 나오지 않고 설정 요청은 409 다. 서버에서 `sudo python3 /opt/comfyui-lfme/tools/lfme_keytool.py set-password` 로 정한다.
3. **업데이트**: `python3 build_update_zip.py` 가 `release/comfyui-lfme-update-<날짜>-<커밋>.zip` 을 만든다(안에 `comfyui-lfme/` 하나만 — 시험·venv·로그·fixtures·notes·캐시·키 없음). 받는 쪽은 `custom_nodes` 에서 `unzip -o <zip>` → `sudo systemctl restart comfyui`.
   예전 `install-ws.sh` 설치판처럼 `custom_nodes/comfyui-lfme` 가 `/opt/comfyui-lfme` 링크면 `sudo unzip -o <zip> -d /opt`.
4. **선택(강화)**: `install-ws.sh --isolate`(전용 사용자)·`--no-swap`(스왑 금지)·systemd-creds 로 암호화한 키는 이제 선택 사항이다(아래 '설치 (워크스테이션)'). systemd credential 키가 있으면 그것이 로컬 키보다 우선한다 — 기존 설치판은 업데이트 뒤에도 그대로 동작하고, **비밀번호 파일도 있으면** 첫 실행 화면이 나오지 않는다(비밀번호 파일이 없으면 위 '설치판 … set-password' 안내). 두 키의 지문이 다르면 시작할 때 콘솔에 경고 한 줄을 찍는다.
   - 로컬 키 파일은 같은 계정이면 읽을 수 있고 디스크에 평문 16진수로 있다(systemd-creds 는 TPM/호스트 키로 암호화). 디스크 도난까지 막으려면 전체 디스크 암호화나 install-ws.sh 의 credential 방식을 쓴다.

### 목록 갱신(폴링 없음)
- 업로드·저장(Save 노드)·삭제 때 서버가 ComfyUI 웹소켓으로 `lfme.changed`(종류만, 파일 이름 없음)를 보낸다. 열린 Load 노드와 보관함 탭이 그때 한 번 목록을 다시 부른다(여러 번 와도 150ms 안이면 한 번).
- 보관함을 열거나 잠그면 같은 탭의 Load 노드가 바로 갱신된다(새로고침·R 불필요). 다른 탭에는 BroadcastChannel 로 알린다.
- **R**(노드 정의 새로고침)을 누르면 Load 노드의 파일 목록·갤러리 썸네일도 다시 그린다.
- 쉬는 동안에는 타이머·폴링·서버 스레드가 없다.

## 노드 (카테고리 LFME)
| 노드 | 입력 | 출력 |
|---|---|---|
| Load encrypted video | file(`encrypted/` 안: mp4/mov/m4v/mkv/webm/avi + 움직이는 gif/webp), key_id, frame_load_cap, skip_first_frames, source=input\|output, decode_frames=auto\|on\|off, decoder | images, audio, fps, frame_count, **video**(코어 VIDEO), mask, width, height, **video_info**(VHS_VIDEOINFO), **path** |
| Load encrypted photo | file(png/jpg/webp/gif/bmp/heic/avif), key_id, source=input\|output, decoder | image, mask, width, height, **path** |
| Load encrypted batch | source, kind=image\|video, pattern(glob) 또는 files(줄마다), max_files, frame_load_cap, export_manifest | 리스트: images, masks, audio, fps, files + manifest(JSON) |
| Save video (encrypted) | **video(VIDEO)** 또는 images(IMAGE)+audio+fps, **format**, filename_prefix, crf | `output/encrypted/<prefix>_00001.<mp4\|webm\|mov\|gif\|webp>.lfme` |
| Save photo (encrypted) | images, filename_prefix, format=png\|webp\|jpg, quality, mask(선택=알파) | `output/encrypted/<prefix>_00001.png.lfme` (장마다 하나) |
| Upload files (memory only) | 위젯으로 여러 파일 선택 | LFME_UPLOADS(서버 메모리에만 잠시) |
| Encrypt uploads | LFME_UPLOADS, name_mode=keep\|random | 저장된 파일 목록. 사진→`input/encrypted/image/`, 영상→`input/encrypted/video/` |

- 모든 저장 파일은 0600, 덮어쓰지 않음(같은 이름이면 `_1`, `_2`…). 저장 파일에 워크플로·프롬프트 메타데이터를 넣지 않는다.
- 예전 평평한 배치(`input/encrypted/x.mp4.lfme`)도 그대로 읽는다.
- owner/asset(고급) = LFME 문맥 값. 기본 `comfyui` / `media`. 비밀 아님. `:` 는 못 쓴다.
- 경로는 `input/encrypted/`·`output/encrypted/` 안만. `..`, 절대 경로, 심볼릭 링크는 거부(디렉터리를 한 칸씩 O_NOFOLLOW 로 연다).

- 출력 순서는 예전과 같고 새 출력은 뒤에 붙었다(기존 워크플로의 연결 번호가 그대로 맞음).

### 포맷
코드는 포맷마다 분기하지 않고 `media.py` 의 표(`VIDEO_OUT`, `PHOTO_OUT`) 한 줄로 ffmpeg/PIL 인자를 만든다. 포맷 추가 = 표에 한 줄.

| 저장 format | 컨테이너/코덱 | 소리 | VIDEO 입력일 때 |
|---|---|---|---|
| mp4 (기본) | mp4 / H.264 + AAC | O | 스트림 복사(재인코딩 없음) |
| mp4-h265 | mp4 / H.265(hvc1) + AAC | O | 프레임으로 풀어 재인코딩 |
| webm | webm / VP9 + Opus | O | 재인코딩 |
| mov | mov / H.264 + AAC | O | 스트림 복사 |
| gif | gif(팔레트) | X | 재인코딩(1/100초 단위라 fps 근사) |
| webp | 움직이는 webp | X | 재인코딩 |
| 사진 png(기본)/jpg/webp | Save photo (encrypted) | — | 메타데이터 없음 |

| 불러오기 | 허용(확장자+매직 둘 다) | 디코더 |
|---|---|---|
| 영상 | mp4, mov, m4v, mkv, webm, avi | auto=코어(PyAV), ffmpeg=자식 프로세스(`-protocol_whitelist file`, `-format_whitelist mov,mp4,m4a,3gp,matroska,webm,avi,gif`) |
| 움직이는 이미지(영상 로더) | gif, webp | PIL(프레임 상한 LFME_MAX_IMAGE_FRAMES). ffmpeg 7.x 는 움직이는 webp 를 못 풀어서 PIL 로 통일 |
| 사진 | png, jpg, webp, gif, bmp, heic/heif(pillow-heif 있을 때), avif | auto=코어 LoadImage 와 같은 디코더, 안 되면 PIL(포맷 허용 목록) |

### 경로가 필요한 노드용 `path` 출력
- `path` 를 다른 노드에 **연결했을 때만** 평문을 메모리 파일에 담아 경로를 준다. 연결 안 하면 빈 문자열(비용 없음).
- 기본(`LFME_PATH_MODE=memfd`): `/proc/<ComfyUI pid>/fd/N`. 디스크·이름 있는 파일 없음. **같은 프로세스 안에서 여는 노드만 된다**(cv2·PIL·PyAV 등). 노드 보호(`PR_SET_DUMPABLE=0`) 때문에 **자식 프로세스(ffmpeg 실행)는 이 경로를 못 연다.**
- `LFME_PATH_MODE=shm`: `/dev/shm/comfyui-lfme-<uid>/lfme-<무작위>.<확장자>`(램, 0700 폴더·0600 파일). 자식 ffmpeg 도 열고 확장자도 있다. 대신 실행 중에는 같은 계정 프로세스가 이름으로 열 수 있다(memfd 보다 약함). 스왑이 있으면 스왑으로 갈 수 있다.
- 두 방식 모두 **프롬프트 실행이 끝나면(성공·오류·중단) 닫는다/지운다**(PromptServer 이벤트 훅, 그리고 LFME_PATH_TTL_S=3600 안전장치). 경로를 낸 노드는 다음 실행에서 캐시를 쓰지 않고 다시 실행한다(닫힌 경로를 다시 주지 않게).
- 한계: memfd 경로에는 확장자가 없다(`/proc/…/fd/7`, realpath 는 `/memfd:lfme-path.mp4 (deleted)`). 경로 문자열의 확장자를 검사하는 노드는 memfd 모드에서 거부할 수 있다 → shm 모드.

### 기존 워크플로에서 바꿔 끼우기 (예시: `examples/`)
**Load Image → Load encrypted photo, Load Video → Load encrypted video 로 노드만 바꾸면 된다.** 뒤쪽 연결은 그대로.

| 코어 노드 | 바꿀 노드 | 연결할 출력 | 결과(라이브 비교) |
|---|---|---|---|
| Load Image | Load encrypted photo | IMAGE, MASK (순서 같음) | png·jpg·알파 png 모두 픽셀·마스크 비트 단위 동일 |
| Load Video (VIDEO) | Load encrypted video | **5번째 `video`** | Save Video·Get Video Components·Create Video 결과 영상·오디오 프레임 해시 동일 |
| Load Video → Get Video Components | Load encrypted video | `images`/`audio`/`fps` 를 바로 써도 됨 | decoder=auto 면 코어와 같은 디코더 → 프레임 동일(최대 차 0) |
| Save Video | Save video (encrypted) | `video` 입력 | 스트림 복사(재인코딩 없음) — 원본과 프레임 동일 |
| Save Image | Save photo (encrypted) | `images` | |

- `examples/photo-core.api.json` ↔ `photo-lfme.api.json`, `video-core.api.json` ↔ `video-lfme.api.json`: 로더 노드 한 개만 다르다.
- VIDEO 출력은 복호화한 바이트를 `VideoFromFile(BytesIO)` 로 감싼 것(프로세스 메모리, 디스크 X). `decode_frames` 기본값은 `auto`: hidden PROMPT/UNIQUE_ID 로 그래프를 보고, 이 노드의 IMAGE 또는 MASK 출력이 연결된 때만 프레임을 디코딩한다. 연결이 없으면 VIDEO·fps·메타데이터만 만든다. `on`/`off` 로 강제할 수 있고, 예전 워크플로의 `true`/`false` 도 그대로 받는다. 프롬프트가 없으면(직접 호출) 안전하게 디코딩한다. IMAGE 만 쓰는 그래프에서는 VIDEO 객체를 지연 생성해 이중 작업을 피한다.
- 코어에 VIDEO 타입이 없는 예전 ComfyUI 에서는 VIDEO 출력이 아예 안 보이고 IMAGE 는 ffmpeg 로 디코딩한다.
- decoder: `auto`(기본) = 코어 디코더(PyAV, 코어 LoadVideo/LoadImage 와 같은 값). `ffmpeg` = 자식 프로세스 디코딩(VHS 식, 값이 조금 다를 수 있음). 코어 디코더로 넘기기 전 확장자+매직 바이트를 확인한다(m3u8·concat 목록 차단). ffmpeg 쪽은 `-protocol_whitelist file`·포맷 허용 목록.
- 마스크: 알파 없는 사진은 코어처럼 64×64 의 0 마스크를 낸다.

### 다른 노드와의 호환 (데모 ComfyUI 0.47 + VHS 775ae69 에서 실제 연결해 확인, `live/vhs-result-*.md`)
| 노드 | 연결(LFME 출력 → 입력 타입) | memfd(기본) | shm 모드 | 평문 |
|---|---|---|---|---|
| 코어 Get Video Components / Create Video / Save Video | video → VIDEO | 됨(프레임 해시 동일) | 됨 | Save Video 는 output/ 에 평문 |
| 코어 IMAGE/AUDIO/MASK 소비 노드(모델·샘플러·업스케일·ImageFromBatch 등) | images·audio·mask | 됨 | 됨 | 메모리에서만 |
| 코어 Preview Image / Save Image | image(s) | 됨 | 됨 | **temp/·output/ 에 평문** |
| VHS Load Video (Path) | path → STRING | 프레임 됨(평문 경로와 동일), **audio 출력은 안 됨**(VHS 가 자식 ffmpeg 로 읽음) | 둘 다 됨 | — |
| VHS Load Video FFmpeg (Path) | path | 안 됨(자식 ffmpeg) | 됨(동일) | — |
| VHS Load Audio (Path) | path | 안 됨 | 됨 | — |
| VHS Load Image (Path) | photo path | 안 됨(자식 ffmpeg) | 됨(픽셀 동일) | — |
| VHS Video Combine (gif/webp/h264-mp4) | images+audio+fps | 됨 | 됨 | **output/ 에 평문** → 대신 Save video (encrypted) |
| VHS Video Info | video_info → VHS_VIDEOINFO | 됨 | 됨 | — |
| VHS Split/Merge/Select Every Nth 등 IMAGE 처리 | images | 됨 | 됨 | 메모리에서만 |
| VHS Load Video (Upload) / 코어 Load Image·Load Video / 기본 업로드 버튼 | (자체 파일 목록) | 암호문 못 읽음 | — | **input/ 에 평문** |
| 그 밖의 경로 문자열 로더(KJNodes·Impact 등 3rd-party) | path | 같은 프로세스에서 열면 됨, 자식 프로세스면 안 됨 | 대부분 됨 | 확장자 검사 노드는 memfd 에서 거부 가능 |

규칙: **값(IMAGE/AUDIO/VIDEO/VHS_VIDEOINFO)을 받는 노드는 된다. 경로를 받는 노드는 같은 프로세스에서 열면 memfd 로, 자식 ffmpeg 를 쓰면 shm 모드로 된다. 무언가를 *저장·미리보기* 하는 노드는 평문을 디스크에 쓴다.**

### 평문 temp/output 을 쓰는 자르기·미리보기 노드와 LFME 대체
데모 ComfyUI 0.47 코어와, 이미 워크트리에 있는 VHS(775ae69) 소스를 읽어 확인했다(새 커스텀 노드를 데모에 설치하진 않음. VHS 에는 전용 Cut/Trim 노드가 없고 Load Video 의 skip/cap 과 Video Combine 저장이 해당).

| 쓰는 노드 | 평문을 어디에 | LFME 대체 |
|---|---|---|
| 코어 Create Video | VIDEO 자체는 메모리. 미리보기 없음. 뒤에 붙은 Save/Preview 가 평문을 씀 | **Create Video (LFMEv2)** — 입출력 동일, 미리보기는 temp/encrypted `*.lfme` |
| 코어 Preview Image / Save Image | **temp/** 또는 **output/** 에 평문 그림 | Preview image (encrypted) / Save photo (encrypted) |
| 코어 Preview Video / Save Video | **temp/** 또는 **output/** 에 평문 영상 | Preview video (encrypted) / Save video (encrypted) |
| 코어 Trim Video (`Video Slice`) | **안전(파일 안 씀)**: `as_trimmed` 로 참조만 만들고 창(start+duration)만 메모리에서 디코딩. 미리보기·temp 없음 | 그대로 써도 됨(LFME 교체 노드 없음). Load encrypted video → Trim Video → Create Video (LFMEv2) |
| 코어 Trim Video (Advanced) / `VideoTrim` | **쓰지 말 것**: `save_video_preview()` 가 **temp/** 에 평문 MP4 (`ComfyUI_temp_video_*.mp4`) 미리보기를 남김 | 코어 Trim Video(`Video Slice`) 를 쓰거나 Load encrypted video 의 `start_time`/`duration` |
| VHS Video Combine | `save_output` 켜면 **output/**, 끄면 **temp/** 에 평문 | Save video (encrypted) 또는 Create Video (LFMEv2) + Save |
| Load encrypted video 의 `start_time`/`duration`(초) | — (디코딩 단계에서 잘라 오디오 포함, 평문 파일 없음) | 불러올 때 바로 자르기(코어 Trim Video 도 안전) |


## 왼쪽 사이드바 '암호화 보관함'
- `input/encrypted/image`, `input/encrypted/video`, (예전 평평한 파일), `output/encrypted` 목록과 썸네일(서버 메모리에서 만든 jpeg, no-store).
- 암호화 업로드(여러 파일, 같은 라우트), 여러 개 골라 **zip 받기**(복호화 스트림 — 서버가 1회용 표를 주고 브라우저 다운로드가 바로 받아 디스크에 씀. 탭 메모리에 zip 을 통째로 들지 않음), **목록 내보내기**(manifest — 비상 복호화 CLI 가 읽음), **삭제**(확인 창, `.lfme` 만).
- 노드 미리보기: Load 노드는 고른 파일을 메모리에서 풀어 보여주고, Save 노드는 결과 미리보기와 "⬇ 평문으로 받기" 링크를 보여준다. 미리보기는 실행이 끝난 뒤 브라우저가 따로 부르므로 실행 시간에 들어가지 않는다.

- 파일 이름: 한글·공백·이모지를 받고 NFC 로 저장한다. 멀티파트 `filename` 안의 `%XX` 는 **해석하지 않고 글자 그대로** 쓴다(경로 인코딩으로 폴더를 벗어나지 못하게 하는 방어). 브라우저는 UTF-8 이름을 그대로 보내므로 한글이 정상이다. 파이썬 `aiohttp.FormData` 처럼 이름을 퍼센트 인코딩해 보내는 클라이언트는 `%ED%95%9C…` 같은 이름으로 저장될 수 있다(W-I8).

## 라우트 (PromptServer, `/lfme/*` 와 `/api/lfme/*`)
| 라우트 | 하는 일 |
|---|---|
| GET `/lfme/list` | 암호문 목록 |
| GET `/lfme/view?type=&file=[&thumb=1][&dl=1]` | 복호화 스트림(Range 지원) / 썸네일 / 다운로드. 첫 묶음 검증 뒤에 응답 시작 |
| POST `/lfme/upload?mode=stage\|store` | 여러 파일. stage = 메모리 보관(업로드 노드), store = 바로 암호화 저장(보관함) |
| POST `/lfme/zip` `{"files":[{type,file}][,"ticket":true]}` | 여러 파일 복호화 zip 스트림. `ticket:true` 면 검사만 하고 `{"url":"/lfme/zip?ticket=…"}`(60초, 1회, 같은 세션) |
| GET `/lfme/zip?ticket=` | 위 표로 zip 스트림(브라우저 다운로드용). 받는 쪽이 끊으면 서버 작업도 바로 멈춤 |
| GET `/lfme/auth` | 잠김 여부, 첫 실행 설정 필요 여부(키·비밀번호 있음/없음) |
| POST `/lfme/setup` `{"password"[,"phrase"][,"code"]}` | 첫 실행 설정(위 '설치·업데이트'). 비밀번호가 없으면 `code`(설정 코드) 필요. 새 키면 응답에 복구 문구 한 번 |
| POST `/lfme/delete` `{"files":[…]}` | `.lfme` 삭제 |

- 모두 `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`. `encrypted/` 밖은 거부.
- 출처 검사: `Sec-Fetch-Site: cross-site` 거부, Origin 이 있으면 Host 와 같아야 함, POST 는 `X-LFME: 1` 헤더 필수(다른 사이트의 폼·이미지 태그로는 못 부름).
- ComfyUI 자체에 로그인이 없다는 점은 그대로다(아래 한계).

## 상한·환경 변수
| 변수 | 기본 | 뜻 |
|---|---|---|
| LFME_MAX_SIDE / LFME_MAX_PIXELS | 8192 / 8192² | 영상·사진 해상도 |
| LFME_MAX_DECODED_MB | 6144 | 코어(PyAV) 디코드 영상 프레임 총량(**float32 텐서 기준**). **디코딩 전에** 해상도·fps·길이(메타)로 예상 크기를 계산해 넘으면 거부하고 frame_load_cap 을 안내(A-I1/C-I3). 디코딩 뒤 실제 크기 재검사는 보조. `decoder=ffmpeg` 는 uint8 스트림 기준으로 별도 상한 |
| LFME_SESSION_TTL_S / LFME_SESSION_MAX_S | 1800 / 43200 | 보관함 세션 유휴 만료 / **절대 수명**(로그인한 때부터, 갤러리 폴링으로 연장 안 됨, C-I4) |
| LFME_TRUSTED_PROXIES | (없음) | 리버스 프록시(tailscale serve·nginx)의 피어 주소/CIDR. 설정하면 그 피어가 보낸 `X-Forwarded-For`(오른쪽부터 첫 비-프록시)·`X-Forwarded-Proto` 만 믿는다. 접속자별 잠금·`LFME_ALLOW_CIDRS` 검사·Secure 쿠키에 쓰임(C-L4/C-I4) |
| LFME_MANIFEST_DIR | Comfy 루트/lfme-manifests | manifest 저장 폴더. `--isolate` 설치는 `/var/lib/comfyui/lfme-manifests`(comfyui 가 쓸 수 있는 곳)로 설정(C-I2) |
| LFME_MAX_IMAGE_FRAMES | 300 | 움직이는 이미지 프레임 |
| LFME_MAX_BATCH_FILES | 500 | 대량 로드 파일 수 |
| LFME_UPLOAD_MAX_MB / LFME_UPLOAD_MAX_FILES | 512 / 500 | 업로드 파일 하나 / 한 번에 |
| LFME_STAGE_MAX_MB / LFME_STAGE_TTL_S | 2048 / 3600 | 메모리 보관 총량 / 수명 |
| LFME_ZIP_MAX_FILES / LFME_ZIP_MAX_MB | 500 / 4096 | zip 한 번 |
| LFME_THUMB_MAX_VIDEO_MB | 1024 | 영상 썸네일을 만들 최대 크기 |
| LFME_V1_MAX_MB | 16 | 예전 v1 파일(통째 검증) |
| LFME_FFMPEG / LFME_FFPROBE | PATH | ffmpeg 위치 |
| LFME_PATH_MODE / LFME_PATH_TTL_S | memfd / 3600 | path 출력 방식(memfd\|shm) / 최대 수명 |
| LFME_KEY_DIR | `~/.config/comfyui-lfme` | 첫 실행 설정이 키(`lfme.key`)·비밀번호 해시(`route-password`)를 두는 폴더. 내 소유·0700 일 때만 키 폴더로 인정 |
| LFME_PASSWORD_FILE | 설치판 `/var/lib/comfyui-lfme/route-password`(있으면), 없으면 `LFME_KEY_DIR/route-password` | 보관함 비밀번호 해시 |
| LFME_ALLOW_DELETE | 1(켜짐) | 보관함 삭제(UI 의 🗑, `POST /lfme/delete`). **기본 켜짐**. 끄려면 `LFME_ALLOW_DELETE=0`. UI 는 한 번 더 눌러 확인하지만 서버는 세션·출처·`X-LFME` 만 보고, 삭제는 되돌릴 수 없다(W-I3) |
| LFME_DEDUP_UPLOAD | 1(켜짐) | 웹 업로드 때 같은 내용이면 새로 저장하지 않고 기존 이름을 알림. `0` 이면 업로드의 해시 계산·색인 확인·색인 기록을 모두 건너뜀(W-I5). '같은 파일 찾기' 버튼(요청할 때만 스캔)은 그대로 |

## 평문 규칙
- 복호화 평문은 프로세스 메모리(BytesIO 또는 memfd)에만 둔다. ffmpeg 에는 `/proc/self/fd/N` 으로 넘긴다. 다운로드는 라우트가 스트리밍한다. input/·temp/·output/·/tmp 에 평문을 쓰지 않는다.
- Load encrypted photo/video(썸네일 갤러리 노드 포함)의 **암호화해 올리기** 는 코어 `/upload/image` 를 쓰지 않는다. `/lfme/upload?mode=store` 로 메모리에서만 받아 곧바로 `input/encrypted/{image,video}/` 에 `.lfme` 로 저장하고, 그 파일을 위젯에서 고른다. 보관함 비밀번호 세션·피어 IP·Host·크기 상한은 다른 보관함 라우트와 같다.
- 워크플로가 끝난 뒤 평문이 없는지 보려면 패키지의 읽기 전용 스크립트를 쓴다. 경로와 종류만 출력하고 내용은 출력하지 않는다.
  `tools/verify-no-plaintext /path/to/ComfyUI`  또는 `--input` `--output` `--temp`.
  - 숨김 폴더·숨김 파일도 본다. `lfme-manifests/` 는 검사 루트의 **최상위** 하나만 특별 취급하고 그 안은 유효한 manifest JSON 만 허용한다(그 밖은 평문 보고).
  - **읽을 수 없는 폴더·파일·없는 루트가 있으면 `ok` 를 내지 않고** `ERROR` 줄 + 종료 2(예: `--isolate` 의 750 comfyui 폴더를 권한 없는 계정으로 점검하면 오류 → `sudo -u comfyui` 또는 sudo 로).
  - `LFME` 로 시작한다고 암호문으로 치지 않는다. 머리(형식·키 버전·조각 크기·길이)가 파일 크기와 맞아야 하고, 키가 있으면(`$CREDENTIALS_DIRECTORY` 또는 `--key-dir`) **모든 조각의 GCM 태그**까지 검증한다. 키가 없으면 마지막 줄에 `gcm=structure-only` 라고 밝힌다(`--require-gcm` 이면 오류). 기본 owner/asset(comfyui/media)이 아닌 문맥(LF 연동 파일 등)으로 봉인한 파일은 `--ctx OWNER:ASSET` 로 알려 준다(모르면 변조와 구별할 수 없어 `UNVERIFIED` 로 보고).
  - 종료 0 = 평문 없음, 1 = 발견(`PLAIN`/`UNVERIFIED`), 2 = 읽기 오류·없는 루트(발견이 없을 때). 경로의 제어문자는 이스케이프해서 출력 줄을 위조할 수 없다.
- memfd 가 없으면 `/dev/shm` 임시 파일을 만들고 바로 unlink 한다(이름 없이 fd 만 남김). 남은 임시 파일은 시작할 때 지운다.
- 프로세스: `PR_SET_DUMPABLE=0`, `RLIMIT_CORE=0`(코어 덤프에 평문·키가 남지 않게). ffmpeg 자식에는 `CREDENTIALS_DIRECTORY` 를 넘기지 않는다. 오류 문구의 fd 경로는 `<입력>` 으로 가린다.
- ⚠ **ComfyUI 기본 업로드 버튼(Load Image/Load Video 의 upload)은 막지 않는다. 그 버튼은 `input/` 에 평문을 남긴다.** 암호문으로 올리려면 보관함 탭의 '암호화 업로드' 나 Upload files → Encrypt uploads 노드를 쓴다. 이미 있는 평문은 아래 마이그레이션으로 옮긴다.
- 위 호환 표의 "평문" 칸에 적힌 노드(Preview Image, Save Image, VHS Video Combine…)를 연결하면 그 노드가 평문을 쓴다.

## 키
- 워크스테이션 전용 32바이트 마스터 키(LF 키 아님). `/etc/credstore.encrypted/comfyui-lfme.key` 에 systemd-creds 로 암호화(root 전용, TPM2 또는 host 키).
- drop-in `/etc/systemd/system/comfyui.service.d/lfme-key.conf`: `ImportCredential=comfyui-lfme.key:lfme.key`(systemd ≥ 254: 키를 못 풀어도 ComfyUI 는 뜨고 LFME 노드만 오류) + LimitCORE=0·NoNewPrivileges 등 하드닝.
- 노드는 `$CREDENTIALS_DIRECTORY/lfme.key`(설치판), 없으면 첫 실행 설정이 만든 `LFME_KEY_DIR/lfme.key` 만 읽는다(약한 키·형식 오류 거부, 키 폴더가 남에게 열려 있으면 무시). **웹 UI 는 첫 실행 설정 때만 새 키의 복구 문구를 한 번 보여 주거나 복구 문구를 받는다. 노드 입력은 키·문구를 받지 않는다.** 로그에 남기지 않는다.
- key_id: `lfme-<id>.key` credential 을 더 넣으면 드롭다운에 `<id>` 가 생긴다.
- 형식: 파일 키 = HKDF-SHA256(마스터, salt="log-freely", info="log-freely-media-v1:<owner>:<asset>"), 조각 키 = HKDF(파일 키, 헤더 salt, "lfme2-chunk").

### ⚠ 키를 잃으면 모든 .lfme 를 영원히 못 연다
host 키 방식이면 OS 재설치·디스크 교체 때 credential 도 같이 사라진다. 그래서 설치 때 **복구 문구(BIP39 24단어)** 를 한 번 보여준다.
- 설치(`install-ws.sh`)가 `tools/lfme_keytool.py init` 을 부른다: 키 생성 → systemd-creds 로 저장 → **터미널(/dev/tty)에만** 24단어 표시 → 무작위 3단어 확인 → 화면 지움. 문구는 stdout·로그·파일에 남지 않는다.
- 종이에 적어 안전한 곳에 둔다(사진·클라우드 메모 금지). 이 문구 = 키 자체다.
- `sudo python3 /opt/comfyui-lfme/tools/lfme_keytool.py verify` — 키 지문(fingerprint)과 백업 확인 여부(키·문구는 안 보여줌).
- `... lfme_keytool.py phrase` — 문구를 다시 보기(터미널에만, root).
- 로컬 키(첫 실행 설정)의 문구 다시 보기: `python3 <custom_nodes>/comfyui-lfme/tools/lfme_keytool.py phrase --key-dir ~/.config/comfyui-lfme` — `/dev/tty` 에만 표시하고 끝나면 화면을 지운다.

### 로컬 키 폴더 주의
- **홈 백업에서 키 폴더를 빼세요**: `~/.config/comfyui-lfme`(또는 `LFME_KEY_DIR`). 백업에 키 파일이 같이 들어가면 백업만으로 암호 파일을 풀 수 있다. 예) `tar --exclude='.config/comfyui-lfme' …`, rsync `--exclude=.config/comfyui-lfme`, Time Machine 제외 목록.
- 키 폴더는 ComfyUI 폴더(base/input/output/temp/user) 안에 둘 수 없다(거부). 이미 있는 키 폴더가 다른 사용자에게 열려 있으면(예: 0755) 조용히 고치지 않고 거부한다 — 키가 노출됐을 수 있으니 폴더를 옮기고 복구 문구로 새 폴더(0700)에 되살리거나 새 키를 만든다.
- 로컬 키를 systemd-creds 로 옮기기(한 줄, root; systemd 254 이상): `sudo sh -c 'systemd-creds encrypt --with-key=host --name=comfyui-lfme.key - /etc/credstore.encrypted/comfyui-lfme.key < "$1/.config/comfyui-lfme/lfme.key" && install -d -m 0700 /etc/systemd/system/comfyui.service.d && printf "[Service]\nImportCredential=comfyui-lfme.key:lfme.key\n" > /etc/systemd/system/comfyui.service.d/lfme-cred.conf && systemctl daemon-reload' sh "$HOME"` → 재시작 뒤 `lfme_keytool.py verify` 지문이 같으면 로컬 키 파일을 지운다(systemd 254–256 은 `ImportCredential=comfyui-lfme.key`).
- **복구**: `sudo python3 /opt/comfyui-lfme/tools/lfme_keytool.py restore --with-key host` → 24단어를 입력(화면에 안 보임, 4글자 줄임 가능) → 체크섬 확인 → 기존 지문과 다르면 거부(`--force` 로만) → systemd-creds 로 다시 저장(이전 파일은 `.bak-시각`). 그다음 `sudo systemctl restart comfyui`.

## 비상 복호화 CLI (ComfyUI 없이)
`tools/lfme_recover.py` 는 `lfme.py`·`bip39.py`·`cryptography` 만 쓴다(torch·ComfyUI 불필요). 문구는 **stdin 으로만** 받는다(인자로 받지 않음 — 셸 기록·ps 에 남지 않게).
```
# 문구로(입력이 화면에 안 보임)
python3 tools/lfme_recover.py --src /path/to/output/encrypted --out ~/recovered
# 키 파일로
python3 tools/lfme_recover.py --src DIR --out OUT --key-file /path/lfme.key
# 보관함 '목록 내보내기' manifest 로 골라서
python3 tools/lfme_recover.py --manifest lfme-manifest.json --comfy-root /home/accel/ComfyUI --out OUT
python3 tools/lfme_recover.py --manifest list.txt --src DIR --out OUT      # 줄마다 상대 경로
```
- `--dry-run` 은 검증만. 결과는 0600, 폴더 0700, 덮어쓰지 않음. 변조 파일은 건너뛰고 조각도 남기지 않는다(종료 코드 1).

## 기존 평문 마이그레이션
```
sudo -u comfyui python3 /opt/comfyui-lfme/tools/lfme_migrate.py --root /home/accel/ComfyUI            # dry-run(기본): 목록만
sudo systemd-run --pipe --wait -p ImportCredential=comfyui-lfme.key:lfme.key -p User=comfyui \
  python3 /opt/comfyui-lfme/tools/lfme_migrate.py --root /home/accel/ComfyUI --apply                  # 암호화→복호화 검증→원본 삭제
```
- input/·output/ 아래 사진·영상(확장자+매직 둘 다 맞는 것)만. `encrypted/`, 숨김 파일, 심볼릭 링크는 건너뜀. 하위 폴더 구조는 유지(`input/pose/a.png` → `input/encrypted/image/pose/a.png.lfme`).
- 원본은 sha256 이 같고 그사이 바뀌지 않았을 때만 지운다. 삭제는 unlink 라 디스크에서 바로 덮이지는 않는다(SSD 특성 — 아래 한계).

## 설치 (워크스테이션, 선택: 강화)
```
./install-ws.sh --isolate          # 권장: 전용 사용자 comfyui, ComfyUI 코드는 root 소유 읽기 전용
./install-ws.sh --shared-user      # 지금 사용자 그대로
./install-ws.sh --isolate --no-swap   # 추천: cgroup v2 에서 ComfyUI 스왑 금지(MemorySwapMax=0). RAM 이 넉넉할 때(예: 128GB 워크스테이션)
./install-ws.sh --dry-run --shared-user --no-swap   # drop-in 내용만 출력, 쓰지는 않음
./install-ws.sh --undo [--dry-run]    # --isolate 가 바꾼 소유자를 기록에서 되돌림(--dry-run 은 계획만 출력, 아무것도 안 바꿈)
```
`--undo` 는 root 로 돌지만 **링크를 따라가지 않는다**: 폴더 fd 를 `O_NOFOLLOW` 로 한 단계씩 열어 `fchown`/`fchmod` 하고(경로를 다시 해석하지 않음), 링크·하드링크·기록 당시와 inode/종류가 다른 파일·ComfyUI 폴더 밖·시스템 경로(`/usr` `/etc` …)는 건드리지 않고 건너뛴다(C-H2). 사라진 경로(temp 등)도 건너뛰고 끝에 요약(되돌림/이미 같음/건너뜀 종류별 개수와 앞 30건)을 출력한다(C-M1). 키·credential·비밀번호 해시·drop-in 은 지우지 않는다(`lfme-user.conf` 를 지우는 명령은 안내만). 예전 형식 기록(uid:gid, 모드, 경로)도 읽지만 inode 검증은 못 하므로 링크·범위 검사만 적용한다.
**`--no-swap` 을 추천한다**(RAM 이 넉넉한 워크스테이션 기준). drop-in `lfme-noswap.conf` 에 `MemorySwapMax=0` 을 넣어 복호화한 평문·텐서가 스왑으로 가지 않게 한다. **cgroup v2** 에서만 적용한다(v1 이면 경고만 하고 쓰지 않음). 설치 마지막에 적용 여부를 출력한다. 되돌리기: `sudo rm -f /etc/systemd/system/comfyui.service.d/lfme-noswap.conf && sudo systemctl daemon-reload` 후, 큐가 빈 뒤 `sudo systemctl restart comfyui`.
**경고: RAM 이 부족하면 스왑 대신 OOM killer 가 ComfyUI 를 종료할 수 있다.** 큰 영상 디코딩·모델 로드 전에 시스템 메모리와 `LFME_MAX_DECODED_MB` 를 확인한다.
경로를 쓰는 VHS FFmpeg/Audio/Image 로더가 필요하면 drop-in 에 `Environment=LFME_PATH_MODE=shm` 한 줄을 더한다(위 path 출력 참고).
노드 코드는 `/opt/comfyui-lfme`(root 소유)에 두고 `custom_nodes/comfyui-lfme` 는 그쪽 링크. 설치 스크립트는 재시작하지 않는다 — 큐가 빈 걸 보고 직접 재시작.

## 보안 한계
- 설치·복구 때 24단어는 `/dev/tty` 에만 나오지만 **tmux, screen, `script` 녹화, SSH 세션 기록, 화면 공유에는 남는다**(B-I4). 기록되지 않는 로컬 콘솔에서 하고, 확인용 3단어 입력은 화면에 보인다(끝나면 화면 지움).
- 비상 복호화 CLI(`lfme_recover.py`)는 실패하면 임시 평문(`.lfme-recover-*`, 0600)을 지우지만 SIGKILL·전원 차단이면 출력 폴더에 남을 수 있다(B-I3). 끝난 뒤 `ls -a OUT | grep lfme-recover` 로 확인해 지운다. 평문을 내는 도구라는 점은 설계상 같다.
- **(C-H1·C-H1b, 해결 — Kaycee 결정) LFME 노드가 든 워크플로는 보관함 로그인 뒤에만 실행된다.** `POST /prompt`·`/api/prompt` 본문의 그래프(부분 그래프 정의 포함)에 LFME 노드(`NODE_CLASS_MAPPINGS` 이름 또는 `LFME` 로 시작)가 있으면 `auth.middleware` 가 피어 IP 허용 + 보관함 세션을 요구한다. 없으면 **401** 이고 응답의 `error.message` 에 "왼쪽 사이드바의 '암호화 보관함'에서 먼저 로그인한 뒤 다시 실행하세요" 가 들어 있어 ComfyUI 화면 오른쪽 위에 그대로 보인다. 이 경로는 `X-LFME` 헤더를 요구하지 않는다(ComfyUI 프런트가 안 보냄; 세션 쿠키는 SameSite=Strict). 코어 노드만 쓴 그래프는 로그인 없이 그대로 실행된다. JSON 해석 실패·중복 키(예: `"prompt"` 가 두 번)·UTF-8 이 아닌 charset 인 본문은 원문을 다시 훑지 않고 **바로 400** 으로 거부한다(D-M2; 이벤트 루프를 오래 멈추던 원문 재검사 제거). 본문이 `LFME_PROMPT_SCAN_MAX_MB`(기본 64MiB)보다 크면 **413** 으로 거부한다(닫힌 실패). `Content-Length` 가 있으면 본문을 읽기 전에 보고, 청크 전송이면 오는 대로 바이트를 세어 넘는 순간 멈춘다. 압축된 본문(gzip·deflate)도 푼 뒤의 크기를 상한과 비교하므로 작은 압축 본문으로 메모리를 부풀릴 수 없다.
- **(C-H1b) Host 허용 목록은 모든 라우트에 적용된다**(`/lfme/*` 만이 아님). 허용: `localhost`·`127.0.0.1`·`::1`, `LFME_ALLOW_HOSTS` 에 적은 이름, 그리고 Tailscale MagicDNS 이름 `*.ts.net`(기본 허용, `LFME_ALLOW_TSNET=0` 으로 끔). 그 밖의 Host(예: DNS rebinding 용 공격자 도메인)는 403.
- 코어(PyAV) 디코딩은 ComfyUI 프로세스 안에서 돈다(B-I5, 인증된 파일만 들어감). 디코딩 전 메타 기준 상한 검사가 있지만 PyAV 는 변환 중 순간 메모리가 이 값보다 더 든다(uint8 프레임 + float32 텐서, 정확히 재지 않음; `--no-swap` 에서는 OOM 종료 가능). 격리가 더 필요하면 `decoder=ffmpeg`(자식 프로세스, 프로토콜·포맷 허용 목록).
- 대량 로드의 manifest(파일 이름 목록)는 `output/` 밖 `lfme-manifests/` 에 저장해 코어 `/view` 로 안 열린다(B-I1). ShmPath 는 `/dev/shm` 폴더의 소유자(uid)·모드·링크를 확인한다(B-I2).
- 보관함 라우트(`/lfme/view`·업로드·zip·삭제)는 피어 IP 허용(기본 loopback, Tailscale 예: `LFME_ALLOW_CIDRS=100.64.0.0/10`) + Host 허용 목록(`LFME_ALLOW_HOSTS`) + 설치 때 정한 보관함 비밀번호(해시만 파일: `--isolate` 는 `root:comfyui 0640`, `--shared-user` 는 `root:서비스그룹 0640`(C-L2); 마스터 키·24단어와 무관) 세션이 필요하다. 비밀번호는 `tools/lfme_keytool.py set-password` 로 바꾼다(12자 이상, 문장형 권장, 흔한 비밀번호·단순 반복 거부; scrypt n=2^17,r=8,p=1 ≈ 128MiB 또는 argon2id — OWASP 최소; 옛 해시도 저장된 매개변수로 그대로 검증, C-I1). 세션은 유휴 30분 + 절대 12시간. 노드 실행(워크플로 load/save)은 비밀번호 없이 되고, 잠긴 미리보기·보관함은 "잠김"으로 보인다. **코어 경로(워크플로로 IMAGE/VIDEO 를 평문 Save 에 연결)로는 평문을 꺼낼 수 있다.**
- `X-Forwarded-For` 는 기본으로 신뢰하지 않는다. 리버스 프록시(tailscale serve 등) 뒤에서는 모든 접속이 프록시 주소(127.0.0.1)로 보여 **틀린 비밀번호 5번이 주인의 로그인까지 429 로 막고 피어 CIDR 검사도 무의미**해진다 → `LFME_TRUSTED_PROXIES=127.0.0.1` 로 프록시 주소를 명시하면 그 피어의 `X-Forwarded-For` 로 접속자별 잠금·허용 CIDR 검사를 하고(위조 가능한 헤더는 신뢰 프록시가 보낸 것만), `X-Forwarded-Proto: https` 이면 쿠키에 Secure 가 붙는다(C-L4/C-I4). 직접 HTTPS 이면 Secure 는 자동. 429 응답은 프록시로 보이는데 설정이 없으면 힌트를 준다. `LFME_ROUTES=0` 이면 라우트를 등록하지 않는다.
- 서버 프로세스를 장악하면 그 프로세스가 가진 키로 풀 수 있다. 이 노드가 막는 것은 "디스크·백업·다른 계정에서 파일만 가져가기"다.
- accel 계정에 비밀번호 없는 sudo 가 있으면 --isolate 도 accel 침해에는 소용없다.
- 스왑이 암호화되지 않았으면 메모리의 평문이 스왑에 갈 수 있다(설치 스크립트가 점검). `--no-swap`(cgroup v2, `MemorySwapMax=0`)으로 ComfyUI 프로세스의 스왑을 끌 수 있다. **RAM 이 부족하면 OOM 으로 종료될 수 있다.**
- (I-5) ComfyUI 결과 캐시가 복호화한 IMAGE 텐서를 다음 실행까지 메모리에 둔다. 줄이려면 ComfyUI 를 `--cache-none`(매번 다시 디코딩, 느려짐) 또는 `--cache-lru N` 으로 띄운다 — 설치 때 결정. 평문을 쓰는 코어·3rd-party 노드는 위 표 참고.
- (I-5) `/object_info`·보관함 목록이 암호문 파일 이름을 보여 준다. 파일 이름에 개인정보를 넣지 않는다(업로드 때 name_mode=random).
- 암호문 헤더에서 평문 크기를 알 수 있다. 파일 이름도 평문이다(name_mode=random 으로 숨길 수 있음).
- 삭제한 평문(마이그레이션 원본)은 파일 시스템·SSD 에 흔적이 남을 수 있다. 민감하면 전체 디스크 암호화를 쓴다.
