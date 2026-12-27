"""LiteLLM proxy hook: keep only the newest images of a request.

Magnitude rejects requests with more than 16 images. Copy this file next to
LiteLLM's config.yaml and add:

    litellm_settings:
      callbacks: litellm_image_cap.proxy_handler_instance

If `callbacks` already exists, add this entry to its list. Then restart LiteLLM.
"""
from litellm.integrations.custom_logger import CustomLogger

MAX_IMAGES = 16
MODEL_MATCH = "qwen4"
PLACEHOLDER = {"type": "text", "text": "[older image removed]"}


def cap_images(messages, limit=MAX_IMAGES):
    seen = 0
    for message in reversed(messages):
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for i in range(len(content) - 1, -1, -1):
            if isinstance(content[i], dict) and content[i].get("type") == "image_url":
                seen += 1
                if seen > limit:
                    content[i] = dict(PLACEHOLDER)
    return messages


class ImageCap(CustomLogger):
    async def async_pre_call_hook(self, user_api_key_dict, cache, data, call_type):
        if MODEL_MATCH in str(data.get("model", "")).lower() and data.get("messages"):
            cap_images(data["messages"])
        return data


proxy_handler_instance = ImageCap()
