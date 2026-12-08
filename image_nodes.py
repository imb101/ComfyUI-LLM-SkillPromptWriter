"""Image nodes for PromptLib."""

from __future__ import annotations

import logging

import torch
import torch.nn.functional as F
from PIL import ImageColor

from comfy.utils import common_upscale

ANCHORS = [
    "center",
    "top-left",
    "top-center",
    "top-right",
    "right-center",
    "bottom-right",
    "bottom-center",
    "bottom-left",
    "left-center",
]


def string_to_color(color_string: str) -> list[int]:
    """Parse a color as RGB 0-255, RGB 0.0-1.0, a hex code or a color name."""
    color_string = color_string.strip()

    if "," in color_string:
        try:
            values = [float(channel.strip()) for channel in color_string.split(",")]
            if all(0 <= v <= 1 for v in values):
                return [int(v * 255) for v in values]
            return [int(v) for v in values]
        except ValueError:
            logging.warning(f"Invalid color format: {color_string}. Using black.")
            return [0, 0, 0]

    stripped = color_string.lstrip("#")
    if len(stripped) in (6, 8) and all(c in "0123456789ABCDEFabcdef" for c in stripped):
        return [int(stripped[i : i + 2], 16) for i in range(0, len(stripped), 2)]

    try:
        value = float(color_string)
        if 0 <= value <= 1:
            value = int(value * 255)
        else:
            value = int(value)
        return [value, value, value]
    except ValueError:
        pass

    try:
        return list(ImageColor.getrgb(color_string))
    except ValueError:
        logging.warning(f"Invalid color name or hex code: {color_string}. Using black.")
        return [0, 0, 0]


def _anchor_offset(anchor: str, slack_w: int, slack_h: int) -> tuple[int, int]:
    """Where the image sits inside the target box, in the essentials convention."""
    x = round(slack_w / 2)
    y = round(slack_h / 2)
    if "top" in anchor:
        y = 0
    if "bottom" in anchor:
        y = slack_h
    if "left" in anchor:
        x = 0
    if "right" in anchor:
        x = slack_w
    return x, y


def _gaussian_blur_nchw(img, sigma):
    if sigma <= 0:
        return img
    radius = max(1, int(3.0 * float(sigma)))
    k = 2 * radius + 1
    x = torch.arange(-radius, radius + 1, device=img.device, dtype=img.dtype)
    k1 = torch.exp(-(x * x) / (2.0 * float(sigma) * float(sigma)))
    k1 = k1 / k1.sum()
    c = img.shape[1]
    kx = k1.view(1, 1, 1, k).repeat(c, 1, 1, 1)
    ky = k1.view(1, 1, k, 1).repeat(c, 1, 1, 1)
    img = F.conv2d(img, kx, padding=(0, radius), groups=c)
    img = F.conv2d(img, ky, padding=(radius, 0), groups=c)
    return img


def _pillarbox_background(image, out_w, out_h):
    """A blurred, dimmed cover-scaled copy of the image to sit behind it."""
    B, H, W, C = image.shape
    background = torch.zeros((B, out_h, out_w, C), dtype=image.dtype, device=image.device)
    scale = max(out_w / float(W), out_h / float(H))
    bg_w = max(1, int(round(W * scale)))
    bg_h = max(1, int(round(H * scale)))

    for b in range(B):
        src = image[b].movedim(-1, 0).unsqueeze(0)
        bg = common_upscale(src, bg_w, bg_h, "bilinear", crop="disabled")
        y0 = max(0, (bg_h - out_h) // 2)
        x0 = max(0, (bg_w - out_w) // 2)
        bg = bg[:, :, y0 : y0 + out_h, x0 : x0 + out_w]
        bg = _gaussian_blur_nchw(bg, sigma=max(1.0, 0.006 * float(min(out_h, out_w))))
        if C >= 3:
            r, g, bl = bg[:, 0:1], bg[:, 1:2], bg[:, 2:3]
            luma = 0.2126 * r + 0.7152 * g + 0.0722 * bl
            desat = 0.20
            bg[:, 0:3] = torch.cat([r, g, bl], dim=1) * (1.0 - desat) + torch.cat(
                [luma, luma, luma], dim=1
            ) * desat
        background[b] = torch.clamp(bg * 0.35, 0.0, 1.0).squeeze(0).movedim(0, -1)

    return background


class PromptLibMatchAspectRatio:
    """Pad or crop an image to the aspect ratio of a reference image."""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "image": (
                    "IMAGE",
                    {"tooltip": "The image that gets padded or cropped."},
                ),
                "reference_image": (
                    "IMAGE",
                    {
                        "tooltip": "Only its aspect ratio is used. The output keeps "
                        "the first image's own resolution."
                    },
                ),
                "mode": (
                    ["pad", "crop"],
                    {
                        "default": "pad",
                        "tooltip": "Pad grows the short side, crop trims the long "
                        "side. Either way the result matches the reference ratio.",
                    },
                ),
                "anchor": (
                    ANCHORS,
                    {
                        "default": "center",
                        "tooltip": "Which part of the image to keep when cropping, "
                        "or where the image sits on the canvas when padding.",
                    },
                ),
                "x_offset": (
                    "INT",
                    {
                        "default": 0,
                        "min": -99999,
                        "step": 1,
                        "tooltip": "Nudge the crop window / image placement "
                        "horizontally, in pixels.",
                    },
                ),
                "y_offset": (
                    "INT",
                    {
                        "default": 0,
                        "min": -99999,
                        "step": 1,
                        "tooltip": "Nudge the crop window / image placement "
                        "vertically, in pixels.",
                    },
                ),
                "pad_mode": (
                    ["color", "edge", "edge_pixel", "pillarbox_blur"],
                    {
                        "default": "color",
                        "tooltip": "How the padded area is filled. Ignored when "
                        "cropping.",
                    },
                ),
                "color": (
                    "STRING",
                    {
                        "default": "0, 0, 0",
                        "tooltip": "Color as RGB values in range 0-255 or 0.0-1.0, "
                        "or color name or hex code. Used by pad_mode 'color'.",
                    },
                ),
            },
            "optional": {
                "mask": (
                    "MASK",
                    {"tooltip": "Optional mask, padded or cropped alongside the image."},
                ),
            },
        }

    RETURN_TYPES = ("IMAGE", "MASK", "INT", "INT")
    RETURN_NAMES = ("image", "mask", "width", "height")
    FUNCTION = "run"
    CATEGORY = "utils/promptlib"
    DESCRIPTION = (
        "Pads or crops the first image so its aspect ratio matches the second "
        "image, keeping the first image's resolution. The mask output marks the "
        "padded area, unless a mask is supplied."
    )

    def run(
        self,
        image,
        reference_image,
        mode,
        anchor,
        x_offset,
        y_offset,
        pad_mode,
        color,
        mask=None,
    ):
        B, H, W, C = image.shape
        ref_h, ref_w = reference_image.shape[1], reference_image.shape[2]

        if mask is not None and (mask.shape[1] != H or mask.shape[2] != W):
            mask = F.interpolate(
                mask.unsqueeze(1), size=(H, W), mode="nearest-exact"
            ).squeeze(1)

        target_ratio = ref_w / float(ref_h)
        source_ratio = W / float(H)

        if mode == "pad":
            if source_ratio > target_ratio:
                out_w, out_h = W, max(H, int(round(W / target_ratio)))
            else:
                out_w, out_h = max(W, int(round(H * target_ratio))), H
        else:
            if source_ratio > target_ratio:
                out_w, out_h = max(1, int(round(H * target_ratio))), H
            else:
                out_w, out_h = W, max(1, int(round(W / target_ratio)))
            out_w, out_h = min(out_w, W), min(out_h, H)

        if (out_w, out_h) == (W, H):
            out_mask = (
                mask
                if mask is not None
                else torch.zeros((B, H, W), dtype=image.dtype, device=image.device)
            )
            return (image, out_mask, W, H)

        if mode == "crop":
            return self._crop(image, mask, out_w, out_h, anchor, x_offset, y_offset)
        return self._pad(
            image, mask, out_w, out_h, anchor, x_offset, y_offset, pad_mode, color
        )

    def _crop(self, image, mask, out_w, out_h, anchor, x_offset, y_offset):
        _, H, W, _ = image.shape
        x, y = _anchor_offset(anchor, W - out_w, H - out_h)
        x = min(max(x + x_offset, 0), W - out_w)
        y = min(max(y + y_offset, 0), H - out_h)

        out_image = image[:, y : y + out_h, x : x + out_w, :]
        if mask is not None:
            out_mask = mask[:, y : y + out_h, x : x + out_w]
        else:
            out_mask = torch.zeros(
                (image.shape[0], out_h, out_w), dtype=image.dtype, device=image.device
            )
        return (out_image, out_mask, out_w, out_h)

    def _pad(self, image, mask, out_w, out_h, anchor, x_offset, y_offset, pad_mode, color):
        B, H, W, C = image.shape
        pad_left, pad_top = _anchor_offset(anchor, out_w - W, out_h - H)
        pad_left = min(max(pad_left + x_offset, 0), out_w - W)
        pad_top = min(max(pad_top + y_offset, 0), out_h - H)
        pad_right = out_w - W - pad_left
        pad_bottom = out_h - H - pad_top

        if pad_mode == "edge_pixel":
            out_image = F.pad(
                image.movedim(-1, 1),
                (pad_left, pad_right, pad_top, pad_bottom),
                mode="replicate",
            ).movedim(1, -1)
        else:
            if pad_mode == "pillarbox_blur":
                out_image = _pillarbox_background(image, out_w, out_h)
            elif pad_mode == "edge":
                out_image = torch.zeros(
                    (B, out_h, out_w, C), dtype=image.dtype, device=image.device
                )
                for b in range(B):
                    out_image[b, :pad_top, :, :] = image[b, 0, :, :].mean(dim=0)
                    out_image[b, pad_top + H :, :, :] = image[b, H - 1, :, :].mean(dim=0)
                    out_image[b, :, :pad_left, :] = image[b, :, 0, :].mean(dim=0)
                    out_image[b, :, pad_left + W :, :] = image[b, :, W - 1, :].mean(dim=0)
            else:
                bg = string_to_color(color)
                if len(bg) == 1:
                    bg = bg * 3
                bg = (bg + [255] * C)[:C]  # any missing channel (e.g. alpha) is full
                bg_color = torch.tensor(
                    [c / 255.0 for c in bg], dtype=image.dtype, device=image.device
                )
                out_image = bg_color.expand(B, out_h, out_w, C).clone()

            out_image[:, pad_top : pad_top + H, pad_left : pad_left + W, :] = image

        if mask is not None:
            out_mask = F.pad(
                mask.unsqueeze(1),
                (pad_left, pad_right, pad_top, pad_bottom),
                mode="replicate",
            ).squeeze(1)
        else:
            out_mask = torch.ones(
                (B, out_h, out_w), dtype=image.dtype, device=image.device
            )
            out_mask[:, pad_top : pad_top + H, pad_left : pad_left + W] = 0.0

        return (out_image, out_mask, out_w, out_h)


NODE_CLASS_MAPPINGS = {"PromptLibMatchAspectRatio": PromptLibMatchAspectRatio}
NODE_DISPLAY_NAME_MAPPINGS = {"PromptLibMatchAspectRatio": "Match Aspect Ratio"}
