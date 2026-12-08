# LFME 벤치마크 (2026-12-05 10:40 EST, 8 CPU, reps=5, 중앙값)

| 항목 | 평문(s) | LFME(s) | 추가(s) | 추가(%) | 평문 최대RSS(MB) | LFME 최대RSS(MB) | 목표 |
|---|---|---|---|---|---|---|---|
| 1080p-10s ffmpeg 경로(VHS 식): 평문 fd vs LFME(decoder=ffmpeg) | 3.745 | 3.807 | 0.062 | +1.6% | 7519.652 | 7528.051 | OK |
| 720p-30s IMAGE: LoadVideo→GetVideoComponents vs LFME(auto), IMAGE 240프레임 | 4.523 | 4.944 | 0.420 | +9.3% | 3531.316 | 3573.516 | 초과 |
| 720p-30s ffmpeg 경로(VHS 식): 평문 fd vs LFME(decoder=ffmpeg), IMAGE 240프레임 | 1.673 | 1.576 | -0.096 | -5.8% | 3564.520 | 3568.211 | OK |
| 포맷 gif: 불러오기 (PIL 평문 vs LFME) | 2.184 | 2.058 | -0.127 | -5.8% | 1927.613 | 1937.359 | OK |
| 포맷 webp: 불러오기 (PIL 평문 vs LFME) | 2.280 | 2.517 | 0.238 | +10.4% | 1942.668 | 1947.430 | 초과 |
