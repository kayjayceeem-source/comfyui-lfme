"""번갈아 재기(공유 박스의 흔들림 줄이기): 평문 코어 디코드와 LFME 를 한 프로세스에서 번갈아 4번씩. bench_lfme.py 가 만든 작업 폴더를 씀."""
import os
import sys, os, time, statistics
sys.argv=[sys.argv[0]]
sys.path.insert(0, os.environ.get('LFME_COMFY_DIR', '/workspace/comfy-lfme-demo/ComfyUI'))
W=os.environ.get('LFME_BENCH_WORK', '/workspace/comfy-lfme-work/bench')
os.environ['CREDENTIALS_DIRECTORY']=W+'/cred'
import folder_paths; folder_paths.set_input_directory(W+'/input'); folder_paths.set_output_directory(W+'/output')
import importlib.util
P=os.environ.get('LFME_PKG', '/workspace/comfy-lfme/comfyui-lfme')
spec=importlib.util.spec_from_file_location('lfmepkg',P+'/__init__.py',submodule_search_locations=[P]); m=importlib.util.module_from_spec(spec); sys.modules['lfmepkg']=m; spec.loader.exec_module(m)
N=sys.modules['lfmepkg.nodes']
from comfy_api.input_impl import VideoFromFile
case=sys.argv_case if hasattr(sys,'argv_case') else None
A,B=[],[]
for i in range(4):
    t=time.time(); VideoFromFile(W+'/plain/720p-30s.mp4', duration=10).get_components(); A.append(time.time()-t)
    t=time.time(); N._load_video_any('input','video/720p-30s.mp4.lfme','default',240,0,True); B.append(time.time()-t)
print('720p cap240 core', [round(x,2) for x in A], 'lfme', [round(x,2) for x in B], 'median diff', round(statistics.median(B)-statistics.median(A),3))
A,B=[],[]
for i in range(4):
    t=time.time(); open(W+'/plain/fmt-webp.webp','rb') and N.decode_photo(open(W+'/plain/fmt-webp.webp','rb')); A.append(time.time()-t)
    t=time.time(); N._load_video_any('input','image/fmt-webp.webp.lfme','default',0,0,True); B.append(time.time()-t)
print('webp pil', [round(x,2) for x in A], 'lfme', [round(x,2) for x in B], 'median diff', round(statistics.median(B)-statistics.median(A),3))
