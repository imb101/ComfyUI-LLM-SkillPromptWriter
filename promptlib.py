"""The Prompt Library node."""

from __future__ import annotations

from . import store

NEW_PROMPT = "(new prompt)"
NO_VERSION = "(none)"


class PromptLibPrompt:
    """A prompt text box that versions itself into a local library on every run."""

    @classmethod
    def INPUT_TYPES(cls):
        try:
            names = store.list_prompt_names()
        except Exception:
            names = []
        return {
            "required": {
                "saved_prompt": (
                    [NEW_PROMPT] + names,
                    {
                        "default": NEW_PROMPT,
                        "tooltip": "Pick a prompt from the library to load it "
                        "into the boxes below.",
                    },
                ),
                "version": (
                    [NO_VERSION],
                    {
                        "default": NO_VERSION,
                        "tooltip": "Which saved version of the selected prompt "
                        "to load. Editing an old version and running saves it "
                        "as a new latest version.",
                    },
                ),
                "prompt_name": (
                    "STRING",
                    {
                        "default": "",
                        "multiline": False,
                        "tooltip": "Name to file this prompt under. Leave empty "
                        "to use the node without saving.",
                    },
                ),
                "prompt_text": (
                    "STRING",
                    {
                        "default": "",
                        "multiline": True,
                        "tooltip": "The prompt. This is what the node outputs.",
                    },
                ),
            },
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("prompt",)
    FUNCTION = "run"
    CATEGORY = "utils/promptlib"
    DESCRIPTION = (
        "Outputs the prompt text and saves it to a local library on every run. "
        "Each change is stored as a new version, and saved prompts are "
        "available from the dropdown in any workflow."
    )

    @classmethod
    def VALIDATE_INPUTS(cls, **kwargs):
        # The two dropdowns are populated from the database by the frontend, so
        # their contents will not match the static lists declared above.
        # Accepting **kwargs tells ComfyUI to skip its "value not in list"
        # check for this node.
        return True

    def run(self, saved_prompt, version, prompt_name, prompt_text):
        # Note: the node's "search" box is a frontend-only widget. It filters
        # the two dropdowns against the library and is deliberately kept out of
        # the prompt sent to the backend, so changing it cannot invalidate this
        # node's cache and re-run everything downstream.
        saved = store.save_prompt(prompt_name, prompt_text)
        status = saved or {"name": "", "version": None, "created": False}
        # Sent to the frontend as an "executed" event so the widgets can pick
        # up the version that was just written.
        return {"ui": {"promptlib": [status]}, "result": (prompt_text,)}


NODE_CLASS_MAPPINGS = {"PromptLibPrompt": PromptLibPrompt}
NODE_DISPLAY_NAME_MAPPINGS = {"PromptLibPrompt": "Prompt Library"}
