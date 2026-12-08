"""git clone 으로 저장소째 custom_nodes 에 넣었을 때의 입구. 실제 노드는 comfyui-lfme/ 폴더(업데이트 zip 과 같은 내용).

custom_nodes/<저장소 폴더>/__init__.py → comfyui-lfme/ 를 하위 패키지로 불러와 그대로 내보낸다.
패키지가 아닌 모듈로 불릴 때(pytest 수집 등)는 아무것도 하지 않는다.
"""
import importlib

__all__ = []
if __package__:
    _pkg = importlib.import_module(__name__ + ".comfyui-lfme")
    NODE_CLASS_MAPPINGS = _pkg.NODE_CLASS_MAPPINGS
    NODE_DISPLAY_NAME_MAPPINGS = _pkg.NODE_DISPLAY_NAME_MAPPINGS
    WEB_DIRECTORY = "./comfyui-lfme/web"
    __all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS", "WEB_DIRECTORY"]
