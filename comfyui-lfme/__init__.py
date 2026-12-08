from .nodes import NODE_CLASS_MAPPINGS, NODE_DISPLAY_NAME_MAPPINGS

try:
    from . import routes  # noqa: F401  (ComfyUI 안에서 /lfme/* route 등록)
except Exception as e:     # aiohttp 없음 등: 노드는 그대로 동작
    print(f"[comfyui-lfme] route 를 못 붙였어요: {type(e).__name__}")

WEB_DIRECTORY = "./web"
__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS", "WEB_DIRECTORY"]
