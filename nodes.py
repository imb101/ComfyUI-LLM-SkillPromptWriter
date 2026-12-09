import base64
import hashlib
import json
import os
import re
from io import BytesIO

import requests
from PIL import Image

from aiohttp import web
from comfy_api.latest import io
from comfy_extras.nodes_textgen import _generate_text
from server import PromptServer

import folder_paths

SETTINGS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.json")
SKILLS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "skills")
VOCAB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vocab")

_TARGET_FOLDERS = ("checkpoints", "diffusion_models", "unet")
_SKIP_SUBSTR = ("sam3", "seedvr")

# Appended to every skill so the node can split the reply.
OUTPUT_CONTRACT = (
    "\n\nOUTPUT CONTRACT (exact):\n"
    "1. The verbose positive prompt for the target model, following the "
    "model rules above.\n"
    "2. Then a final line that starts with 'NEGATIVE: ' followed by the "
    "negative prompt for that model, or 'none' if the model does not use "
    "one.\n"
    "No other text: no preamble, no code fences, no headings, no commentary."
)

# Handle produced by the connector nodes and consumed by the prompt writer:
# {"kind": "server", server_url, api_key, llm_model} or {"kind": "clip", clip}.
@io.comfytype(io_type="LLM_CONNECTION")
class LLMConnection(io.ComfyTypeIO):
    Type = dict


def _sanitize_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _load_settings():
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_settings(new):
    """Merge into settings.json so new nodes default to the last saved values."""
    settings = _load_settings()
    settings.update(new)
    with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2)


def _headers(api_key):
    headers = {"Content-Type": "application/json"}
    key = (api_key or "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


def scan_target_models():
    models = set()
    for folder in _TARGET_FOLDERS:
        try:
            names = folder_paths.get_filename_list(folder)
        except KeyError:
            continue
        for name in names:
            if not any(s in name.lower() for s in _SKIP_SUBSTR):
                models.add(name)
    return sorted(models)


def list_skills():
    if not os.path.isdir(SKILLS_DIR):
        return []
    return sorted(f[:-3] for f in os.listdir(SKILLS_DIR) if f.endswith(".md"))


def list_vocab():
    if not os.path.isdir(VOCAB_DIR):
        return []
    return sorted(f[:-3] for f in os.listdir(VOCAB_DIR) if f.endswith(".md"))


def match_skill(model: str) -> str:
    """Longest skill key that prefixes the sanitized model filename (hyphens
    ignored), so anima.md covers anima-base-* and anima-turbo-*."""
    mk = _sanitize_key(os.path.basename(model)).replace("-", "")
    best = None
    for sk in list_skills():
        if sk == "default":
            continue
        s = sk.replace("-", "")
        if mk == s or mk.startswith(s):
            if best is None or len(sk) > len(best):
                best = sk
    return best or "default"


def pick_skill(model: str, skill_choice: str):
    if skill_choice and skill_choice != "<auto>":
        path = os.path.join(SKILLS_DIR, skill_choice + ".md")
        if not os.path.isfile(path):
            raise ValueError(f"Skill file not found: {skill_choice}.md")
        used = skill_choice
    else:
        used = match_skill(model)
        path = os.path.join(SKILLS_DIR, used + ".md")
    with open(path, "r", encoding="utf-8") as f:
        return f.read().strip(), used


def split_negative(text: str):
    m = re.search(r"(?im)^NEGATIVE:\s*", text)
    if not m:
        return text, ""
    positive = text[: m.start()].strip()
    negative = text[m.end():].strip()
    if negative.lower() in ("none", "n/a", "-"):
        negative = ""
    return positive, negative


def _normalize_base_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if not url:
        raise ValueError("LLM server URL is empty.")
    for suffix in ("/chat/completions", "/v1/chat/completions"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
    if url.endswith("/v1"):
        url = url[: -len("/v1")]
    if not url.startswith(("http://", "https://")):
        url = "http://" + url
    return url


def _sanitize_output(text: str) -> str:
    text = text.strip()
    text = re.sub(r"^```[a-zA-Z]*\s*\n?", "", text)
    text = re.sub(r"\n?```\s*$", "", text)
    text = re.sub(r"^(Here(?:'s| is)[^\n:]*:\s*)", "", text.strip())
    return text.strip()


def _encode_image(image) -> str:
    """First frame of a ComfyUI IMAGE batch -> base64 JPEG data-url payload.
    Downscaled to 1024 max side: vision backends downsample anyway and it
    keeps the request payload small."""
    img = Image.fromarray(
        (image[0] * 255).clamp(0, 255).byte().cpu().numpy(), "RGB")
    if max(img.size) > 1024:
        img.thumbnail((1024, 1024))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return base64.b64encode(buf.getvalue()).decode()


# {cache_key: (prompt, negative, skill_used)}
_RESULT_CACHE = {}


def _cache_key(unique_id, seed, messages, backend=""):
    digest = hashlib.sha256(
        json.dumps(messages, ensure_ascii=False).encode()).hexdigest()
    try:
        seed = int(seed)
    except (TypeError, ValueError):
        seed = 0
    return (str(unique_id), seed, digest, backend)


class LLMSkillPromptWriter(io.ComfyNode):
    """Writes a prompt for a selected ComfyUI generation model (image/video/
    audio) through an LLM Connection node - either an OpenAI-compatible
    server (LLM Connection (Server)) or a local CLIP text model
    (LLM Connection (CLIP))). Each target model has a skill file
    (skills/<name>.md, prefix-matched) that teaches the writer that model's
    prompting conventions and output structure."""

    @classmethod
    def define_schema(cls):
        skills = ["<auto>"] + list_skills()
        return io.Schema(
            node_id="LLMSkillPromptWriter",
            display_name="LLM Skill Prompt Writer",
            category="LLM Prompt Writer",
            description="Write a prompt for a target ComfyUI generation "
                        "model through an LLM Connection node (OpenAI "
                        "server or local CLIP text model), following that "
                        "model's skill file conventions.",
            inputs=[
                LLMConnection.Input("connection",
                    tooltip="Wire an LLM Connection (Server) node for an "
                           "OpenAI-compatible LLM server, or an LLM "
                           "Connection (CLIP) node for a local text model."),
                io.Combo.Input("target_model", options=[""] + scan_target_models(),
                    tooltip="The ComfyUI generation model this prompt is "
                           "written for. Its name drives the <auto> skill "
                           "match; the skill file from the skills/ folder "
                           "drives structure and output format."),
                io.Model.Input("model", optional=True,
                    tooltip="Wire a generation model (checkpoint / unet "
                           "loader) to use that model's file name instead of "
                           "the target_model dropdown."),
                io.String.Input("guidance_prompt", default="", multiline=True,
                    tooltip="What you want generated, in plain words "
                           "(e.g. 'anime image of Link fighting Ganon')."),
                io.Float.Input("temperature", default=0.7, min=0.0, max=2.0, step=0.05),
                io.Int.Input("max_tokens", default=1500, min=128, max=8192, step=128),
                io.Autogrow.Input("images", optional=True,
                    template=io.Autogrow.TemplatePrefix(
                        io.Image.Input("image",
                            tooltip="Source image for image-to-image or "
                                   "image-to-video jobs, sent directly to a "
                                   "multimodal LLM (first frame of a batch, "
                                   "downscaled JPEG). Wire one and the next "
                                   "slot appears; unplug and it shrinks "
                                   "back."),
                        prefix="image_", min=0, max=8)),
                io.String.Input("image_caption", default="", multiline=True, optional=True,
                    tooltip="Description of the source image for image-to-"
                           "video or image-to-image jobs (what is visibly in "
                           "the first frame). The skill anchors the generated "
                           "prompt to it."),
                io.String.Input("lora_vocab", optional=True, force_input=True,
                    tooltip="Output of a LoRA Vocab node: chains into the "
                           "writer. Chain several vocab nodes together via "
                           "the vocab node's chained_vocab input. Right-click "
                           "this input and 'Convert to widget' to paste text "
                           "inline."),
                io.Combo.Input("skill", options=skills, default="<auto>",
                    tooltip="<auto> resolves the skill by matching the "
                           "target model name to skills/*.md. Pick a named "
                           "skill to override."),
                io.String.Input("extra_instructions", default="", multiline=True, optional=True,
                    tooltip="Appended to the skill as highest-priority rules."),
                io.Int.Input("seed", default=0, min=0, max=0xFFFFFFFFFFFFFFFF,
                    control_after_generate=False,
                    tooltip="Cache key: same seed reuses the cached output; "
                           "change the seed to force a new LLM call."),
            ],
            outputs=[
                io.String.Output(display_name="prompt"),
                io.String.Output(display_name="negative_prompt"),
                io.String.Output(display_name="skill_used"),
            ],
            hidden=[io.Hidden.unique_id],
        )

    @classmethod
    def execute(cls, connection, target_model,
                guidance_prompt, temperature, max_tokens,
                model=None, images=None, image_caption="", lora_vocab="",
                skill="<auto>", extra_instructions="", seed=0):
        unique_id = cls.hidden.unique_id if cls.hidden else None

        kind = (connection or {}).get("kind")
        if kind == "server":
            backend = _normalize_base_url(connection.get("server_url", ""))
        elif kind == "clip":
            clip_obj = connection["clip"]
            # Model identity in the cache key: class name covers the encoder
            # type, id() covers the loaded file (ComfyUI's model pool hands
            # out a distinct CLIP object per text-encoder file) — switching
            # the Load CLIP model forces regeneration.
            backend = f"clip:{type(clip_obj).__name__}:{id(clip_obj)}"
        else:
            raise ValueError("Wire an LLM Connection (Server) or LLM "
                             "Connection (CLIP) node into the connection "
                             "input.")

        target = target_model
        if model is not None and model.cached_patcher_init is not None:
            target = os.path.basename(model.cached_patcher_init[1][0])

        if not (guidance_prompt or "").strip():
            raise ValueError("guidance_prompt is empty - say what to generate.")

        system, skill_used = pick_skill(target, skill)
        if (lora_vocab or "").strip():
            system += ("\n\nLORA VOCABULARY (trigger words and prompt "
                       "vocabulary for the target LoRA; prefer these tokens "
                       "where they fit):\n" + lora_vocab.strip())
        system += OUTPUT_CONTRACT
        if (extra_instructions or "").strip():
            system += "\n\nADDITIONAL USER RULES (highest priority):\n" + extra_instructions.strip()

        user = "Target model: " + target + "\nRequest: " + guidance_prompt.strip()
        if (image_caption or "").strip():
            user = ("Caption of source image (the finished prompt must "
                    "preserve everything anchored in it): " + image_caption.strip() +
                    "\n" + user)

        image_parts = [
            {"type": "image_url",
             "image_url": {"url": "data:image/jpeg;base64," + _encode_image(batch)}}
            for batch in (images or {}).values() if batch is not None
        ]
        if image_parts:
            user_content = [
                {"type": "text",
                 "text": "The source images are attached. The finished "
                         "prompt must preserve everything anchored in them."
                         "\n" + user},
                *image_parts,
            ]
        else:
            user_content = user

        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user_content},
        ]

        key = _cache_key(unique_id, seed, messages, backend)
        if key in _RESULT_CACHE:
            return io.NodeOutput(*_RESULT_CACHE[key])

        if kind == "clip":
            clip = connection["clip"]
            # Local generation: the same messages through the Generate Text
            # mechanism (clip.tokenize -> clip.generate -> clip.decode),
            # streaming progress like the native node does.
            image_tensors = [batch[0:1] for batch in (images or {}).values()
                             if batch is not None]
            clip_user = user
            if image_tensors:
                clip_user = ("The source images are attached. The finished "
                             "prompt must preserve everything anchored in "
                             "them.\n" + user)
            # The per-backend tokenizers crash on images=None (qwen35,
            # minimax), so pass only what is wired and let their []
            # defaults cover the rest.
            token_kwargs: dict = {"system_prompt": system}
            if image_tensors:
                token_kwargs["image"] = image_tensors[0]
                if len(image_tensors) > 1:
                    token_kwargs["images"] = image_tensors[1:]
            tokens = clip.tokenize(clip_user, **token_kwargs)
            text = _generate_text(
                clip, tokens, unique_id,
                do_sample=True, max_length=int(max_tokens),
                temperature=float(temperature), seed=int(seed))
            # Strip reasoning exactly like the native Generate Text node:
            # The close tag ends reasoning; with no close tag and no
            # opened think block at the start, the whole output is the answer.
            # Our prompt never opens a thinking block (chat template
            # pre-closes it), so the native node's prompt-tail fallback
            # can't apply here.
            generated = text
            reasoning, sep, text = text.partition("</think>")
            if not sep and not reasoning.lstrip().startswith("<think>"):
                reasoning, text = "", generated
            text = text.strip()
        else:
            payload = {
                "messages": messages,
                "temperature": float(temperature),
                "max_tokens": int(max_tokens),
                "stream": False,
            }
            llm_id = connection.get("llm_model", "")
            if llm_id:
                payload["model"] = llm_id
            if not llm_id or "qwen3" in llm_id.lower():
                payload["chat_template_kwargs"] = {"enable_thinking": False}

            headers = _headers(connection.get("api_key", ""))

            url = backend + "/v1/chat/completions"
            resp = requests.post(url, json=payload, headers=headers, timeout=300)
            if resp.status_code != 200:
                raise RuntimeError(
                    f"LLM server returned HTTP {resp.status_code} from {url}: "
                    f"{resp.text[:500]}")

            data = resp.json()
            try:
                text = data["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError):
                raise RuntimeError("Unexpected LLM response shape: " + json.dumps(data)[:500])

        result = split_negative(_sanitize_output(text)) + (skill_used,)
        _RESULT_CACHE[key] = result
        return io.NodeOutput(*result)


class LLMLoraVocab(io.ComfyNode):
    """Emits the trigger words / prompt vocabulary of one LoRA (a
    vocab/<name>.md file) so the prompt writer can inject it into the LLM
    request."""

    @classmethod
    def define_schema(cls):
        return io.Schema(
            node_id="LLMLoraVocab",
            display_name="LoRA Vocab",
            category="LLM Prompt Writer",
            description="Emit the trigger words / prompt vocabulary of one "
                        "LoRA (vocab/<name>.md) for the prompt writer.",
            inputs=[
                io.Combo.Input("vocab_file", options=list_vocab(),
                    tooltip="A vocab/*.md file: the trigger words and prompt "
                           "vocabulary of one LoRA. Name files after the LoRA "
                           "(better-boobs.md); symlink from the dataset "
                           "folder to keep them in sync."),
                io.String.Input("chained_vocab", optional=True, force_input=True,
                    tooltip="Output of another LoRA Vocab node: chain vocab "
                           "files together. The chained text is prepended, "
                           "so wiring order is preserved (A -> B emits A's "
                           "vocab, then B's)."),
            ],
            outputs=[io.String.Output(display_name="vocab")],
        )

    @classmethod
    def execute(cls, vocab_file, chained_vocab=None):
        with open(os.path.join(VOCAB_DIR, vocab_file + ".md"), "r", encoding="utf-8") as f:
            text = f.read().strip()
        if chained_vocab and chained_vocab.strip():
            text = chained_vocab.strip() + "\n\n" + text
        return io.NodeOutput(text)


class LLMConnectionServer(io.ComfyNode):
    """OpenAI-compatible LLM server connection details for the skill prompt
    writer. The Connect/Test buttons live on this node."""

    @classmethod
    def define_schema(cls):
        settings = _load_settings()
        models = [""] + settings.get("llm_models", [])
        default_model = settings.get("llm_model", "")
        if default_model not in models:
            default_model = ""
        return io.Schema(
            node_id="LLMConnectionServer",
            display_name="LLM Connection (Server)",
            category="LLM Prompt Writer",
            description="OpenAI-compatible LLM server connection (llama.cpp, "
                        "TabbyAPI, vLLM...) for the LLM Skill Prompt Writer.",
            inputs=[
                io.String.Input("server_url",
                    default=settings.get("server_url", "http://127.0.0.1:8080"),
                    tooltip="Base URL of the OpenAI-compatible LLM server "
                           "(llama.cpp, TabbyAPI, vLLM...). "
                           "/v1/chat/completions is appended automatically."),
                io.String.Input("api_key",
                    default=settings.get("api_key", ""),
                    tooltip="Bearer token sent as Authorization: Bearer <key>. "
                           "Empty if the server has no auth."),
                io.Combo.Input("llm_model", options=models, default=default_model,
                    tooltip="Model id served by the LLM server. Empty = let "
                           "the server use its default. The Connect button "
                           "fills this list from the server's /v1/models."),
            ],
            outputs=[LLMConnection.Output()],
            search_aliases=["LLM server", "OpenAI", "vllm", "tabby"],
        )

    @classmethod
    def execute(cls, server_url, api_key, llm_model):
        return io.NodeOutput({
            "kind": "server",
            "server_url": server_url,
            "api_key": api_key,
            "llm_model": (llm_model or "").strip(),
        })


class LLMConnectionClip(io.ComfyNode):
    """Local text-model connection for the skill prompt writer: wraps a
    Load CLIP output, the same mechanism as the native Generate Text node."""

    @classmethod
    def define_schema(cls):
        return io.Schema(
            node_id="LLMConnectionClip",
            display_name="LLM Connection (CLIP)",
            category="LLM Prompt Writer",
            description="Local text model (Load CLIP) connection for the LLM "
                        "Skill Prompt Writer - no LLM server needed.",
            inputs=[
                io.Clip.Input("clip",
                    tooltip="A local text model, same as the Generate Text "
                           "node: wire Load CLIP (text_encoders folder)."),
            ],
            outputs=[LLMConnection.Output()],
            search_aliases=["local LLM", "gemma", "text model"],
        )

    @classmethod
    def execute(cls, clip):
        return io.NodeOutput({"kind": "clip", "clip": clip})


NODE_CLASS_MAPPINGS = {
    "LLMSkillPromptWriter": LLMSkillPromptWriter,
    "LLMLoraVocab": LLMLoraVocab,
    "LLMConnectionServer": LLMConnectionServer,
    "LLMConnectionClip": LLMConnectionClip,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "LLMSkillPromptWriter": "LLM Skill Prompt Writer",
    "LLMLoraVocab": "LoRA Vocab",
    "LLMConnectionServer": "LLM Connection (Server)",
    "LLMConnectionClip": "LLM Connection (CLIP)",
}


def _llm_request(body, path) -> tuple:
    """One OpenAI-compatible call from the Connect/Test buttons. Returns
    (status, payload dict)."""
    url = _normalize_base_url(body.get("server_url", "")) + path
    try:
        resp = requests.get(url, headers=_headers(body.get("api_key", "")),
                            timeout=15)
    except requests.RequestException as error:
        return 502, {"error": f"{url}: {error}"}
    if resp.status_code != 200:
        return resp.status_code, {"error": f"HTTP {resp.status_code}: {resp.text[:300]}"}
    return 200, resp.json()


@PromptServer.instance.routes.post("/llm_skill_prompt_writer/connect")
async def llm_connect(request):
    body = await request.json()
    status, data = _llm_request(body, "/v1/models")
    if status == 200:
        models = sorted(m["id"] for m in data.get("data", []))
        _save_settings({
            "server_url": body.get("server_url", ""),
            "api_key": body.get("api_key", ""),
            "llm_models": models,
        })
        return web.json_response({"models": models})
    return web.json_response(data, status=status)


@PromptServer.instance.routes.post("/llm_skill_prompt_writer/test")
async def llm_test(request):
    body = await request.json()
    payload = {
        "messages": [{"role": "user", "content": "Reply with the single word: ok"}],
        "max_tokens": 16,
        "stream": False,
    }
    llm_id = (body.get("llm_model") or "").strip()
    if llm_id:
        payload["model"] = llm_id
    url = _normalize_base_url(body.get("server_url", "")) + "/v1/chat/completions"
    try:
        resp = requests.post(url, json=payload,
                             headers=_headers(body.get("api_key", "")),
                             timeout=60)
    except requests.RequestException as error:
        return web.json_response({"error": f"{url}: {error}"}, status=502)
    if resp.status_code != 200:
        return web.json_response(
            {"error": f"HTTP {resp.status_code}: {resp.text[:300]}"},
            status=resp.status_code)
    _save_settings({
        "server_url": body.get("server_url", ""),
        "api_key": body.get("api_key", ""),
        "llm_model": llm_id,
    })
    return web.json_response({"ok": True, "reply": resp.json()["choices"][0]["message"]["content"].strip()})