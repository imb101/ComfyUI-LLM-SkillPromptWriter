# ComfyUI-LLM-SkillPromptWriter

![The nodes in this pack](nodes.jpg)

All home-grown nodes in one pack. The main one writes a prompt for a
selected ComfyUI generation model (image / video / audio). It takes its
backend from an **LLM Connection** node - either an OpenAI-compatible
server (llama.cpp, TabbyAPI, vLLM) or a local CLIP text model (same
mechanism as the native Generate Text node, for when you have no
separate LLM server).
Name the target model and describe what you want in plain words; a
per-model **skill file** teaches the
LLM that model's prompting conventions, so e.g. "anime image of Link fighting
Ganon" + `anima-base-v1.0.safetensors` comes back as a verbose Anima-style
prompt (quality prefix, natural-language scene, Danbooru character/series
tags) with the matching negative.

## Node: LLM Skill Prompt Writer (category `LLM Prompt Writer`)

Inputs:

- `connection` - wire an **LLM Connection (Server)** node (OpenAI API
  details) or an **LLM Connection (CLIP)** node (local text model) - see
  below. The writer itself carries no server settings.
- `target_model` - dropdown of installed generation models (checkpoints,
  diffusion models, unets; sam3/seedvr excluded), with an empty none-entry
  first (empty + `<auto>` falls back to the `default` skill). Drives
  `<auto>` skill resolution.
- `model` (optional) - wire a MODEL output (checkpoint/unet loader) to use
  that model's file name instead of the dropdown.
- `guidance_prompt` - what you want generated, in plain words.
- `temperature`, `max_tokens` - sampling/connection config.
- `images` (optional) - source images for image-to-image / image-to-video
  jobs, sent directly to the LLM as multimodal messages (first frame of each
  batch, downscaled JPEG). Wiring one image grows the next slot; unplugging
  shrinks it back. Needs a vision-capable LLM.
- `image_caption` (optional) - textual description of the source image for
  image-to-video / image-to-image jobs; the generated prompt preserves
  everything anchored in it. Use instead of `images` when the LLM is
  text-only. Both may be supplied together.
- `lora_vocab` (optional) - trigger words / prompt vocabulary for the target
  LoRA, injected into the system prompt. Chain a LoRA Vocab node here.
- `skill` - `<auto>` resolves the skill from the target model; pick a named
  skill to override.
- `extra_instructions` - appended to the skill as highest-priority rules.
- `seed` - cache key: same seed reuses the cached output, change it to force
  a new LLM call.

Outputs: `prompt` (verbose positive), `negative_prompt` (empty when the model
doesn't use one), `skill_used`.

## Node: LLM Connections (category `LLM Prompt Writer`)

Two connector nodes feed the writer's `connection` input, both outputting
the `LLM_CONNECTION` type:

- **LLM Connection (Server)** - OpenAI-compatible server details:
  `server_url` (`/v1/chat/completions` appended automatically; default
  `http://127.0.0.1:8080`, matches `llama.sh`), `api_key` (sent as
  `Authorization: Bearer <key>`; empty = no auth), and the `llm_model`
  dropdown populated by the **Connect** button (empty = server default).
  This node carries the Connect/Test buttons.
- **LLM Connection (CLIP)** - local text model, same mechanism as the
  native Generate Text node: wire **Load CLIP** (text_encoders folder —
  Gemma, Qwen-VL, ...) and the writer generates locally
  (`clip.tokenize -> clip.generate -> clip.decode`, streaming progress
  while it writes). No LLM server needed. Multimodal `images` work the
  same when the CLIP model is vision-capable; sampling uses the writer's
  `temperature` / `max_tokens` / `seed` with the Generate Text node's
  other defaults.

The result cache is backend-aware: the same request over server and CLIP
never collides.

## Node: LoRA Vocab (category `LLM Prompt Writer`)

Per-LoRA vocabulary, one markdown file per LoRA in `vocab/`, named after the
LoRA (e.g. `better-boobs.md` — symlink it from the dataset folder so edits
stay in sync). The node lists the files in a dropdown and emits the file
text; chain it into the writer's `lora_vocab` input so the LLM sees the
LoRA's trigger words and prompt vocabulary as context. Both vocab inputs are
sockets: wire a LoRA Vocab node into `lora_vocab`, and chain vocab nodes
into each other through the optional `chained_vocab` input — the chained
text is prepended, so wiring order is preserved (A → B emits A's vocab,
then B's). Right-click either input and "Convert to widget" to get a text
field for inline pasting instead. Plain markdown, not OKF: the text goes
straight into the prompt, so frontmatter would only add tokens.

## Node: Prompt Library (category `utils/promptlib`)

`PromptLibPrompt` — a prompt text box that versions itself into a local
library on every run. Type a name and prompt, run: the text is saved as
version 1; edit and run again for version 2. Behaviors worth knowing:

- History is append-only — loading v1, editing it, and running saves v6.
- Re-running unchanged text never adds a duplicate version.
- Empty `prompt_name` passes the text through without saving.
- Renaming files the text under the new name; the old prompt is left alone.
- The `search` widget is frontend-only: it narrows both dropdowns, is never
  saved, and never invalidates the node's cache.
- The ★ toggle stars the selected prompt, and the ★ starred-only toggle
  then lists only starred prompts in the saved-prompt dropdown. Both are
  view state like the search box (never saved into the workflow, never
  invalidating the cache); stars live in the same SQLite file.
- Right-click → **Refresh prompt library** pulls in prompts saved by
  another tab or node.

Storage is one SQLite file at `ComfyUI/user/promptlib/prompts.sqlite3` —
outside this folder, so pack updates never touch it. Back it up by copying
that one file.

## Node: Match Aspect Ratio (category `utils/promptlib`)

`PromptLibMatchAspectRatio` pads or crops an image to the aspect ratio of a
reference image, keeping the image's own resolution. `mode` pads or crops;
`anchor` chooses which part is kept (crop) or where the image sits (pad);
offsets nudge by pixels; `pad_mode` fills padded area with a color, edge
smear, edge pixel, or blurred pillarbox. Outputs `image`, `mask` (marks the
padded area unless a mask is supplied), `width`, `height`.

## Connect / Test buttons

The **LLM Connection (Server)** node has two frontend buttons
(web/llm_skill_prompt_writer.js):

- **Connect** - calls the server's `/v1/models`, refills the `llm_model`
  dropdown, and saves `server_url`/`api_key`/`llm_models` to
  `settings.json` in this folder. New nodes then default to the saved values.
- **Test** - sends a tiny chat-completion round-trip ("Reply with the single
  word: ok") and saves `server_url`/`api_key`/`llm_model` on success.

Both report the result as a toast. Settings live in `settings.json` next to
nodes.py; delete it to reset the defaults.

## Skills

`skills/*.md`, one per model family. Resolution: the longest skill name that
prefix-matches the target filename (hyphens ignored, quant suffixes don't
matter) - `anima.md` covers `anima-base-*` and `anima-turbo-*`, while
`anima-turbo.md` wins for the turbo file. No match falls back to
`skills/default.md`. Files are plain markdown, read fresh on every run; edit
or add freely and refresh the browser to update the `skill` dropdown.

Seeded: anima, anima-turbo, 10eros, moss-image, yue2, minimax-music3,
minimax-h3, ltx-2-3, wan2-2, big-love-pony2, sulphur-dev, qwen-rapid-aio,
qwen-image-2-1, qwen-image-2-1-edit, flux2-klein, krea2, ideogram4,
ideogram-4-6, default.

- `ideogram-4-6` emits the model's structured JSON caption as the positive
  prompt (minified, one line) and always `NEGATIVE: none` — Ideogram 4.6 has
  no classifier-free guidance. With a wired image or `image_caption` it
  switches to the instruction-caption schema (change + keep lists) instead of
  the full-image caption.

`qwen-image-2-1-edit` is not auto-selected (auto resolves to the generate
skill); pick it in the `skill` dropdown for Qwen-Image edit jobs, and pair it
with `image_caption` - the edit skill treats the caption as ground truth for
what the input image shows and writes short imperative edit instructions with
a blanket preserve clause, per the official Qwen-Image-2.1 edit enhancer.

Every skill ends with the node's output contract: the LLM returns the positive
prompt followed by a `NEGATIVE:` line, which the node splits into the two
outputs. Qwen3-family LLMs (and server-default requests) get
`chat_template_kwargs: {"enable_thinking": false}` so no reasoning text leaks
into the prompt.