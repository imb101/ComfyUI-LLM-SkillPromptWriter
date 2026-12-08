# Constitution — ComfyUI-LLM-SkillPromptWriter

Rules for working on this pack. Follow them without being told; they encode
decisions already made here. The ComfyUI root AGENTS.md still applies on top
(module-scope imports, no defensive branches, minimal nodes, etc.).

## What this pack is

All home-grown nodes live here, registered via `NODE_CLASS_MAPPINGS` in
`__init__.py`:

- `nodes.py` — `LLMSkillPromptWriter`, `LLMLoraVocab`, `LLMConnectionServer`
  and `LLMConnectionClip`, all V3 (`io.ComfyNode`). The writer is
  backend-agnostic: its required `connection` input (custom `LLM_CONNECTION`
  type via `io.comfytype`) comes from a connector node. Keep backend widgets
  off the writer — that split is deliberate. V3 (not classic) is required
  for the `images` Autogrow input.
- `LLMConnectionServer` carries the OpenAI API details (server_url, api_key,
  llm_model) and the Connect/Test buttons; `LLMConnectionClip` wraps a Load
  CLIP output. Both emit the connection handle: `{"kind": "server", ...}` /
  `{"kind": "clip", clip}`.
- The clip connection generates locally: `clip.tokenize -> clip.generate ->
  clip.decode`, reusing `_generate_text` from `comfy_extras.nodes_textgen`
  so progress streams like the native Generate Text node. The cache key
  carries the backend ("clip" vs the server URL), so HTTP and CLIP results
  never collide.
- `clip.tokenize` must receive ONLY the image kwargs actually wired —
  never `image=None`/`images=None`. The per-backend tokenizers (qwen35,
  minimax) default `images=[]` and crash on `len(None)` when None is
  passed explicitly.
- `promptlib.py` — `PromptLibPrompt`, the versioned prompt library node.
  Classic V1 (`{"ui": ..., "result": ...}` return, `VALIDATE_INPUTS`); keep
  it V1. Star/unstar and the starred-only filter are `serialize:false` JS
  toggles backed by the `prompts.starred` column and `POST /promptlib/star`
  — view state, never graph state.
- `store.py` — its SQLite storage lives under the user directory
  (`user/promptlib/prompts.sqlite3`), never inside the pack folder, so pack
  moves and updates never touch saved prompts.
- `image_nodes.py` — `PromptLibMatchAspectRatio`, classic V1.
- `api.py` + `web/promptlib.js` — the library's routes and its
  dropdown/search frontend. `web/llm_skill_prompt_writer.js` — the
  Connect/Test buttons (on LLMConnectionServer). Each extension guards on
  its own node type; keep
  frontend additions minimal.

## Target model input

`target_model` is a dropdown scanned from checkpoints/diffusion_models/unet
(`scan_target_models`; sam3/seedvr excluded) with an empty none-entry first —
empty + `<auto>` falls back to the `default` skill. The optional `model` MODEL
input overrides it: the loader's file name (`cached_patcher_init`) wins when
wired; a patcher without `cached_patcher_init` falls back to the dropdown.
The resolved name drives `<auto>` skill resolution and appears verbatim in
the user message ("Target model: ..."). No match falls back to `default.md`.

## LoRA vocab

- `vocab/*.md`, one file per LoRA, named after it (`better-boobs.md`);
  symlink from the dataset folder so edits stay in sync. Read fresh every
  run, like skills.
- `LLMLoraVocab` emits the file text; chain it into the writer's
  `lora_vocab` input, which injects it into the system prompt after the
  skill and before the OUTPUT CONTRACT.
- `LLMLoraVocab` also takes an optional `chained_vocab` input (another
  vocab node's output) and prepends it, so wiring order is preserved when
  chaining vocab files.
- Both vocab inputs (`lora_vocab` on the writer, `chained_vocab` on the
  vocab node) are `force_input` sockets, not text widgets — they exist to be
  wired. The frontend's right-click "Convert to widget" restores a text
  field for inline pasting. Don't drop `force_input` from either.
- Storage is plain markdown, not OKF: the text goes straight into the prompt,
  so frontmatter would only add tokens.

## Skills

- `skills/*.md`, one per model family, plain markdown, read fresh on every
  run (no caching of file contents).
- Resolution (`match_skill`): longest skill name that prefixes the sanitized
  target filename, hyphens stripped — `anima.md` covers `anima-base-*` and
  `anima-turbo-*`; `anima-turbo.md` wins for turbo files. No match →
  `default.md`.
- Adding a skill = adding a markdown file. Nothing else changes; the
  `skill` dropdown picks it up after a browser refresh.

## Output contract

Every skill gets `OUTPUT_CONTRACT` appended: the LLM returns the positive
prompt, then a final line starting `NEGATIVE: ` (or `NEGATIVE: none`).
`split_negative` splits it; `none`/`n/a`/`-` become an empty negative.
Outputs are `prompt`, `negative_prompt`, `skill_used`. Don't change the
contract without updating every skill file that assumes it.

## LLM request rules

- URL: `_normalize_base_url` strips a trailing `/v1/chat/completions` or
  `/v1`, defaults a missing scheme to `http://`, then `/v1/chat/completions`
  is appended. Never store a full completions URL in the widget.
- `llm_model` empty = omit `model` from the payload (server default).
- Qwen3-family LLMs and empty-`llm_model` requests get
  `chat_template_kwargs: {"enable_thinking": False}` so reasoning text never
  leaks into the prompt. Keep this when touching payload construction.
- `api_key` empty = no Authorization header.

## Image anchoring

- Optional `images` Autogrow input (min 0, max 8): each wired image is the
  first frame of its batch, downscaled to 1024 max side, JPEG q90, sent as a
  multimodal `image_url` data-url. Needs a vision-capable LLM server.
- Optional `image_caption` input: the text-only alternative for
  text-only servers; prepended to the user message. Both may be supplied
  together. The finished prompt must preserve everything anchored in either.

## Caching

`_RESULT_CACHE` is keyed by `(unique_id, seed, sha256(messages))` and lives
for the server's lifetime. `seed` is the user-facing cache-bust knob —
changing it forces a new LLM call. Any change to message construction
automatically busts stale entries via the digest; don't add separate cache
invalidation.

## Testing offline

Load nodes.py directly with importlib (ComfyUI root on `sys.path`), stub
`PromptServer.instance.routes` with a no-op decorator, and monkey-patch
`requests.post` with a fake response (`status_code`, `.json()`), then assert
on the captured payload (message shape, headers, URL) and on `skill_used`.
Don't require the LLM server to be up. Live end-to-end runs go against the
server at `http://127.0.0.1:8080` (llama.sh).

## Deploy

Node file changes need `systemctl restart comfyui.service` (queue must be
empty first), then confirm each node with
`curl http://127.0.0.1:8188/object_info/<node_id>`. Widget changes
additionally need a browser refresh.
