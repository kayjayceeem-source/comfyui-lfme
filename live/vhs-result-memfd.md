| VHS 노드 | 연결 | 결과 | 비고 |
|---|---|---|---|
| VHS_LoadVideoPath (audio 출력) | LFME video.path | 안 됨 | VHS 가 오디오를 자식 ffmpeg 로 읽음 → 실패. LFME audio 출력을 쓸 것 |
| VHS_LoadVideoPath | LFME video.path (/proc/<pid>/fd/N) | 됨 | 평문 경로와 프레임 동일 |
| VHS_LoadVideoFFmpegPath | LFME video.path (/proc/<pid>/fd/N) | 안 됨 | 자식 ffmpeg 가 /proc/<ComfyUI pid>/fd 를 못 엶(PR_SET_DUMPABLE=0) |
| VHS_LoadAudio | LFME video.path | 안 됨 | 자식 ffmpeg 가 /proc/<ComfyUI pid>/fd 를 못 엶(PR_SET_DUMPABLE=0) → LFME audio 출력을 쓸 것 |
| VHS_LoadImagePath | LFME photo.path | 안 됨 | 자식 ffmpeg 가 /proc/<ComfyUI pid>/fd 를 못 엶(PR_SET_DUMPABLE=0) |
| VHS_VideoCombine | LFME images+audio+fps (image/gif) | 됨 | 됨 — 단 output/ 에 평문 파일을 씀 |
| VHS_VideoCombine | LFME images+audio+fps (image/webp) | 됨 | 됨 — 단 output/ 에 평문 파일을 씀 |
| VHS_VideoCombine | LFME images+audio+fps (video/h264-mp4) | 됨 | 됨 — 단 output/ 에 평문 파일을 씀 |
| VHS_VideoInfo | LFME video_info (VHS_VIDEOINFO) | 됨 | source_fps 를 Combine frame_rate 로 |
| VHS_SplitImages(IMAGE 처리 계열) | LFME images | 됨 | 메모리에서만 |
