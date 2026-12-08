# LFME 벤치마크 (2026-12-05 10:14 EST, 8 CPU, reps=3, 중앙값)

| 항목 | 평문(s) | LFME(s) | 추가(s) | 추가(%) | 평문 최대RSS(MB) | LFME 최대RSS(MB) | 목표 |
|---|---|---|---|---|---|---|---|
| 1080p-10s 복호화만 (8.5 MB) | 0.000 | 0.007 | 0.007 | — | 398.914 | 413.855 | OK |
| 1080p-10s IMAGE: LoadVideo→GetVideoComponents vs LFME(auto) | 12.464 | 12.165 | -0.299 | -2.4% | 6736.652 | 6764.457 | OK |
| 1080p-10s VIDEO: LoadVideo vs LFME VIDEO → GetVideoComponents | 12.308 | 11.767 | -0.541 | -4.4% | 6736.965 | 6749.414 | OK |
| 1080p-10s ffmpeg 경로(VHS 식): 평문 fd vs LFME(decoder=ffmpeg) | 3.615 | 3.621 | 0.006 | +0.2% | 7520.332 | 7535.684 | OK |
| 720p-30s 복호화만 (13.0 MB) | 0.000 | 0.011 | 0.011 | — | 399.211 | 418.336 | OK |
| 720p-30s IMAGE: LoadVideo→GetVideoComponents vs LFME(auto), IMAGE 240프레임 | 4.823 | 4.568 | -0.255 | -5.3% | 3530.805 | 3548.633 | OK |
| 720p-30s VIDEO: LoadVideo vs LFME VIDEO → GetVideoComponents, IMAGE 240프레임 | 4.336 | 4.432 | 0.097 | +2.2% | 3531.047 | 3549.766 | OK |
| 720p-30s ffmpeg 경로(VHS 식): 평문 fd vs LFME(decoder=ffmpeg), IMAGE 240프레임 | 1.507 | 1.527 | 0.020 | +1.3% | 3565.648 | 3568.004 | OK |
| photo-4000x3000.png IMAGE: LoadImage vs LFME Photo | 0.295 | 0.277 | -0.018 | -6.2% | 760.066 | 778.699 | OK |
| photo-4000x3000.jpg IMAGE: LoadImage vs LFME Photo | 0.157 | 0.212 | 0.055 | +35.2% | 792.984 | 803.633 | OK |
| 1080p-10s.mp4 저장 VIDEO(스트림 복사): SaveVideo vs Save Video Encrypted | 0.021 | 0.039 | 0.018 | +85.4% | 409.793 | 421.117 | OK |
| 1080p-10s.mp4 저장 IMAGE 120프레임: CreateVideo+SaveVideo vs Save Video Encrypted(images) | 3.804 | 4.114 | 0.310 | +8.2% | 3899.457 | 3899.434 | 초과 |
| photo-4000x3000 저장: SaveImage(PNG) vs Save Photo Encrypted(PNG) | 0.894 | 0.802 | -0.092 | -10.3% | 819.930 | 879.301 | OK |
