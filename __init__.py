from . import api, image_nodes, nodes, promptlib

NODE_CLASS_MAPPINGS = {
    **nodes.NODE_CLASS_MAPPINGS,
    **promptlib.NODE_CLASS_MAPPINGS,
    **image_nodes.NODE_CLASS_MAPPINGS,
}
NODE_DISPLAY_NAME_MAPPINGS = {
    **nodes.NODE_DISPLAY_NAME_MAPPINGS,
    **promptlib.NODE_DISPLAY_NAME_MAPPINGS,
    **image_nodes.NODE_DISPLAY_NAME_MAPPINGS,
}

WEB_DIRECTORY = "./web"

api.register_routes()

__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS", "WEB_DIRECTORY"]