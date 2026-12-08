# LFME 벤치마크 (2026-12-05 11:58 EST, 8 CPU, reps=3, 중앙값)

워크플로 3행은 decode_frames=auto(IMAGE 연결/비연결) 적용 후 2026-12-05 12:50 ET 에 reps=3 중앙값으로 다시 잰 값. 나머지 행은 같은 날 11:58 전체 측정. 목표 = 파일당 ≤0.2 s 또는 ≤5%.

| 항목 | 평문(s) | LFME(s) | 추가(s) | 추가(%) | 평문 최대RSS(MB) | LFME 최대RSS(MB) | 목표 |
|---|---|---|---|---|---|---|---|
| 1080p-10s 복호화만 (8.5 MB) | 0.000 | 0.009 | 0.009 | — | 398.777 | 414.652 | OK |
| 1080p-10s IMAGE: LoadVideo→GetVideoComponents vs LFME(auto) | 10.821 | 10.619 | -0.202 | -1.9% | 6737.684 | 6806.203 | OK |
| 1080p-10s VIDEO: LoadVideo vs LFME VIDEO → GetVideoComponents | 9.374 | 8.665 | -0.709 | -7.6% | 6761.902 | 6752.219 | OK |
| 1080p-10s ffmpeg 경로(VHS 식): 평문 fd vs LFME(decoder=ffmpeg) | 3.194 | 3.260 | 0.066 | +2.1% | 7520.355 | 7528.699 | OK |
| 720p-30s 복호화만 (13.0 MB) | 0.000 | 0.012 | 0.012 | — | 399.051 | 419.992 | OK |
| 720p-30s IMAGE: LoadVideo→GetVideoComponents vs LFME(auto), IMAGE 240프레임 | 3.731 | 3.847 | 0.116 | +3.1% | 3531.902 | 3573.020 | OK |
| 720p-30s VIDEO: LoadVideo vs LFME VIDEO → GetVideoComponents, IMAGE 240프레임 | 4.037 | 4.044 | 0.007 | +0.2% | 3531.715 | 3548.680 | OK |
| 720p-30s ffmpeg 경로(VHS 식): 평문 fd vs LFME(decoder=ffmpeg), IMAGE 240프레임 | 1.349 | 1.283 | -0.065 | -4.9% | 3565.141 | 3568.500 | OK |
| photo-4000x3000.png IMAGE: LoadImage vs LFME Photo | 0.269 | 0.244 | -0.025 | -9.2% | 760.066 | 780.352 | OK |
| photo-4000x3000.jpg IMAGE: LoadImage vs LFME Photo | 0.173 | 0.158 | -0.015 | -8.6% | 793.539 | 802.730 | OK |
| 1080p-10s.mp4 저장 VIDEO(스트림 복사): SaveVideo vs Save Video Encrypted | 0.019 | 0.031 | 0.011 | +59.0% | 410.207 | 423.051 | OK |
| 1080p-10s.mp4 저장 IMAGE 120프레임: CreateVideo+SaveVideo vs Save Video Encrypted(images) | 3.483 | 2.817 | -0.666 | -19.1% | 3900.277 | 3900.352 | OK |
| photo-4000x3000 저장: SaveImage(PNG) vs Save Photo Encrypted(PNG) | 0.734 | 0.673 | -0.062 | -8.4% | 820.812 | 879.652 | OK |
| 1080p-10s.mp4 저장 IMAGE 120프레임: 같은 ffmpeg 인코딩 평문 파일 vs 암호화(순수 암호화 비용) | 0.618 | 0.697 | 0.079 | +12.8% | 1488.773 | 1488.961 | OK |
| 1080p-10s.mp4 워크플로(load[auto, IMAGE 비연결]→코어 Trim Video 1+2s→Create Video→preview→save): 코어 vs LFME | 5.272 | 5.352 | 0.080 | +1.5% | 2377.965 | 2381.820 | OK |
| 1080p-10s.mp4 워크플로(load[auto, IMAGE 연결]→코어 Trim Video 1+2s→Create Video→preview→save): 코어 vs LFME | 5.348 | 12.730 | 7.381 | +138.0% | 2431.230 | 8001.758 | 초과 |
| 1080p-10s.mp4 워크플로(디코딩 단계 cut 1+2s→Create Video→preview→save): 코어 vs LFME | 3.996 | 3.864 | -0.131 | -3.3% | 2361.090 | 2371.410 | OK |
| 포맷 mp4: 저장 48프레임 720p (평문 같은 인코딩 vs 암호화) | 0.810 | 0.837 | 0.027 | +3.4% | 1488.832 | 1488.742 | OK |
| 포맷 mp4: 불러오기 (LoadVideo→GetVideoComponents 평문 vs LFME) | 0.934 | 0.940 | 0.006 | +0.6% | 1494.207 | 1516.281 | OK |
| 포맷 mp4-h265: 저장 48프레임 720p (평문 같은 인코딩 vs 암호화) | 1.470 | 1.373 | -0.097 | -6.6% | 1488.887 | 1488.758 | OK |
| 포맷 mp4-h265: 불러오기 (LoadVideo→GetVideoComponents 평문 vs LFME) | 0.935 | 0.950 | 0.014 | +1.5% | 1501.145 | 1503.453 | OK |
| 포맷 webm: 저장 48프레임 720p (평문 같은 인코딩 vs 암호화) | 1.347 | 1.346 | -0.002 | -0.1% | 1488.742 | 1488.945 | OK |
| 포맷 webm: 불러오기 (LoadVideo→GetVideoComponents 평문 vs LFME) | 0.928 | 0.937 | 0.009 | +1.0% | 1483.332 | 1504.566 | OK |
| 포맷 mov: 저장 48프레임 720p (평문 같은 인코딩 vs 암호화) | 0.757 | 0.764 | 0.007 | +0.9% | 1488.828 | 1488.887 | OK |
| 포맷 mov: 불러오기 (LoadVideo→GetVideoComponents 평문 vs LFME) | 0.875 | 0.857 | -0.018 | -2.1% | 1494.574 | 1516.512 | OK |
| 포맷 gif: 저장 48프레임 720p (평문 같은 인코딩 vs 암호화) | 1.797 | 1.798 | 0.002 | +0.1% | 1488.805 | 1488.867 | OK |
| 포맷 gif: 불러오기 (PIL 평문 vs LFME) | 2.853 | 2.668 | -0.185 | -6.5% | 1928.887 | 1947.707 | OK |
| 포맷 webp: 저장 48프레임 720p (평문 같은 인코딩 vs 암호화) | 2.644 | 2.722 | 0.078 | +3.0% | 1488.871 | 1488.871 | OK |
| 포맷 webp: 불러오기 (PIL 평문 vs LFME) | 2.808 | 2.479 | -0.329 | -11.7% | 1945.473 | 1947.938 | OK |

