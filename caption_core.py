"""Independent, local caption layout and video rendering.

All times are absolute seconds. Word times come from ASR or explicit manual edits;
this module never distributes a phrase duration over its words. Preview PNGs and
the exported video call the same Pillow renderer. Output sampling uses frame
midpoints, giving at most half a frame of quantization error at a transition.
"""
from __future__ import annotations

import bisect
import copy
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Callable

from PIL import Image, ImageColor, ImageDraw, ImageFilter, ImageFont


def defaults():
    """Fresh, independent default dictionaries, suitable for project JSON."""
    return {
        "style": {"font": "DejaVu Sans Bold", "size": 64, "color": "#ffffff",
                  "highlight": "#176BFF", "shadow": "#000000", "shadow_blur": 4,
                  "radius": 12, "padding": 10, "y": 0.85, "max_width": 0.9},
        "rules": {"max_words": 5, "max_duration": 3.0, "pause": 0.45,
                  "min_duration": 0.6},
        "export": {"fps": 30, "crf": 18},
    }


FONT_FILES = {"Arial Bold": "arialbd.ttf", "Segoe UI Bold": "segoeuib.ttf",
              "Arial": "arial.ttf", "DejaVu Sans Bold": "DejaVuSans-Bold.ttf",
              "DejaVu Sans": "DejaVuSans.ttf"}


def _num(value, name, lower=None, upper=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name}: требуется конечное число")
    if lower is not None and value < lower or upper is not None and value > upper:
        raise ValueError(f"{name}: значение вне диапазона {lower}…{upper}")
    return float(value)


def _style(project):
    return defaults()["style"] | project.get("style", {})


def _rules(project):
    return defaults()["rules"] | project.get("rules", {})


def _font(name, size):
    if name not in FONT_FILES:
        raise ValueError("Неизвестный шрифт. Выберите шрифт из списка.")
    win = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / FONT_FILES[name]
    fallback = 'DejaVuSans.ttf' if name in {'Arial', 'DejaVu Sans'} else 'DejaVuSans-Bold.ttf'
    font_dir = Path(__file__).resolve().parent / 'fonts'
    candidates = [font_dir / FONT_FILES[name], font_dir / fallback, win,
                  Path('/usr/share/fonts/truetype/dejavu') / fallback]
    for path in candidates:
        if path.exists():
            return ImageFont.truetype(str(path), max(1, int(size)))
    raise ValueError(f"Шрифт {name} не установлен ({win}).")


def _word_list(words, duration, label, check_ids=True):
    if not isinstance(words, list):
        raise ValueError(f"{label}: требуется список слов")
    last_end = -1.0
    ids = set()
    for i, word in enumerate(words):
        if not isinstance(word, dict):
            raise ValueError(f"{label}[{i}]: требуется объект слова")
        text = word.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > 500:
            raise ValueError(f"{label}[{i}]: пустой или слишком длинный текст")
        if re.search(r"\s", text.strip()):
            raise ValueError(f"{label}[{i}]: одно поле слова не должно содержать несколько слов")
        start = _num(word.get("start"), f"{label}[{i}].start", 0, duration)
        end = _num(word.get("end"), f"{label}[{i}].end", 0, duration)
        if end <= start:
            raise ValueError(f"{label}[{i}]: конец должен быть позже начала")
        if start < last_end - 1e-7:
            raise ValueError(f"{label}[{i}]: слова пересекаются или не упорядочены")
        last_end = end
        if check_ids:
            wid = word.get("id")
            if not isinstance(wid, (str, int)) or isinstance(wid, bool) or str(wid) in ids:
                raise ValueError(f"{label}[{i}]: id слова отсутствует или повторяется")
            ids.add(str(wid))
        if "probability" in word:
            _num(word["probability"], f"{label}[{i}].probability", 0, 1)


def validate_project(project):
    """Validate without modifying a project. Returns the same object on success."""
    if not isinstance(project, dict) or project.get("version") != 1:
        raise ValueError("Неподдерживаемая версия проекта (нужна version: 1)")
    media = project.get("media", {})
    width = _num(media.get("width"), "media.width", 16, 7680)
    height = _num(media.get("height"), "media.height", 16, 7680)
    if width != int(width) or height != int(height):
        raise ValueError("Размеры видео должны быть целыми")
    duration = _num(media.get("duration"), "media.duration", 0.001, 24 * 3600)
    _num(media.get("fps", 30), "media.fps", 1, 240)
    style = _style(project)
    if style["font"] not in FONT_FILES:
        raise ValueError("Неизвестный шрифт")
    _num(style["size"], "style.size", 8, 240)
    for key in ["color", "highlight", "shadow"]:
        if not isinstance(style[key], str) or not re.fullmatch(r"#[a-fA-F0-9]{6}", style[key]):
            raise ValueError(f"style.{key}: нужен цвет #RRGGBB")
    _num(style["shadow_blur"], "style.shadow_blur", 0, 30)
    _num(style["radius"], "style.radius", 0, 100)
    _num(style["padding"], "style.padding", 0, 50)
    _num(style["y"], "style.y", 0, 1)
    _num(style["max_width"], "style.max_width", 0.1, 0.98)
    rules = _rules(project)
    max_words = _num(rules["max_words"], "rules.max_words", 1, 30)
    if max_words != int(max_words):
        raise ValueError("rules.max_words: требуется целое число")
    _num(rules["max_duration"], "rules.max_duration", 0.2, 30)
    _num(rules["pause"], "rules.pause", 0.05, 5)
    _num(rules["min_duration"], "rules.min_duration", 0, rules["max_duration"])
    export = defaults()["export"] | project.get("export", {})
    _num(export["fps"], "export.fps", 1, 60)
    _num(export["crf"], "export.crf", 0, 40)
    _word_list(project.get("source_words", []), duration, "source_words")
    phrases = project.get("phrases", [])
    if not isinstance(phrases, list):
        raise ValueError("phrases: требуется список")
    last_end = -1
    pids, word_ids = set(), set()
    for i, phrase in enumerate(phrases):
        if not isinstance(phrase, dict):
            raise ValueError(f"phrases[{i}]: требуется объект")
        pid = phrase.get("id")
        if not isinstance(pid, (int, str)) or isinstance(pid, bool) or str(pid) in pids:
            raise ValueError(f"phrases[{i}]: id отсутствует или повторяется")
        pids.add(str(pid))
        start = _num(phrase.get("start"), f"phrases[{i}].start", 0, duration)
        end = _num(phrase.get("end"), f"phrases[{i}].end", 0, duration)
        if end <= start or start < last_end - 1e-7:
            raise ValueError(f"phrases[{i}]: неверный диапазон или пересечение фраз")
        last_end = end
        words = phrase.get("words", [])
        if not words:
            raise ValueError(f"phrases[{i}]: нужна хотя бы одна запись слова")
        _word_list(words, duration, f"phrases[{i}].words")
        if words[0]["start"] < start - 1e-7 or words[-1]["end"] > end + 1e-7:
            raise ValueError(f"phrases[{i}]: границы фразы должны включать тайминги всех её слов")
        for word in words:
            if str(word["id"]) in word_ids:
                raise ValueError("Одно слово используется в нескольких фразах")
            word_ids.add(str(word["id"]))
    return project


def _width(words, font, padding, shadow):
    space = float(font.getlength(" "))
    return sum(float(font.getlength(w["text"].strip())) for w in words) + space * max(0, len(words)-1) + 2 * (padding + shadow)


def group_words(words, media, style=None, rules=None):
    """Greedy phrase grouping using measured glyph widths, pauses and punctuation.

    min_duration is a soft grouping preference, never an invented word duration.
    Hard pauses, max_words and max_width take precedence. A long single word is
    retained and fitted by the renderer. Original word timestamps remain exact.
    """
    style = defaults()["style"] | (style or {})
    rules = defaults()["rules"] | (rules or {})
    _word_list(words, media["duration"], "words", check_ids=False)
    if not words:
        return []
    scale = media["width"] / 1080
    font = _font(style["font"], round(style["size"] * scale))
    pad = style["padding"] * scale
    shadow = (style["shadow_blur"] * 3 + 2) * scale
    maximum = media["width"] * style["max_width"]
    groups, current = [], []
    for i, original in enumerate(words):
        word = copy.deepcopy(original)
        word.setdefault("id", f"w{i}")
        word.setdefault("timing_source", "asr")
        if current:
            gap = word["start"] - current[-1]["end"]
            punct = bool(re.search(r"[.!?…]$", current[-1]["text"]))
            soft_break = punct and len(current) >= 2 and current[-1]["end"] - current[0]["start"] >= rules["min_duration"]
            if gap >= rules["pause"] or soft_break or len(current) >= rules["max_words"] or word["end"] - current[0]["start"] > rules["max_duration"] or _width(current + [word], font, pad, shadow) > maximum:
                groups.append(current)
                current = []
        current.append(word)
    if current:
        groups.append(current)
    # Avoid a leftover singleton when moving the last preceding word is legal.
    for i in range(1, len(groups)):
        prev, cur = groups[i-1], groups[i]
        if len(cur) == 1 and len(prev) >= 3 and rules["max_words"] >= 2:
            candidate = [prev[-1]] + cur
            if cur[0]["start"] - prev[-1]["end"] < rules["pause"] and not re.search(r"[.!?…]$", prev[-1]["text"]) and candidate[-1]["end"] - candidate[0]["start"] <= rules["max_duration"] and _width(candidate, font, pad, shadow) <= maximum:
                groups[i] = candidate
                groups[i-1] = prev[:-1]
    return [{"id": f"p{i}", "start": g[0]["start"], "end": g[-1]["end"], "words": g}
            for i, g in enumerate(groups)]


def layout_schedule(project):
    """Visible, non-overlapping intervals; word_index -1 means no active word."""
    validate_project(project)
    result = []
    pause = _rules(project)["pause"]
    for phrase in project["phrases"]:
        words = phrase["words"]
        boundaries = sorted(set([phrase["start"], phrase["end"]] +
                                [w[k] for w in words for k in ("start", "end")]))
        for start, end in zip(boundaries, boundaries[1:]):
            if end - start < 1e-9:
                continue
            mid = (start + end) / 2
            active = next((j for j, w in enumerate(words) if w["start"] <= mid < w["end"]), -1)
            if active < 0:
                prev_end = max([phrase["start"]] + [w["end"] for w in words if w["end"] <= mid])
                next_start = min([phrase["end"]] + [w["start"] for w in words if w["start"] > mid])
                if next_start - prev_end >= pause:
                    continue
            item = {"start": start, "end": end, "phrase_id": phrase["id"], "word_index": active}
            if result and result[-1]["phrase_id"] == item["phrase_id"] and result[-1]["word_index"] == active and abs(result[-1]["end"] - start) < 1e-9:
                result[-1]["end"] = end
            else:
                result.append(item)
    return result


def _render_state(project, phrase, word_index):
    width, height = int(project["media"]["width"]), int(project["media"]["height"])
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    if phrase is None:
        return overlay
    style = _style(project)
    scale = width / 1080
    font_size = max(1, round(style["size"] * scale))
    font = _font(style["font"], font_size)
    pad = style["padding"] * scale
    blur = style["shadow_blur"] * scale
    shadow_offset = max(0, 2 * scale)
    radius = style["radius"] * scale
    words = phrase["words"]
    max_width = width * style["max_width"]
    reserve = blur * 3 + shadow_offset + 2
    # Scale every geometric component together when an edited phrase is too wide.
    measured = _width(words, font, pad, reserve)
    fit = min(1.0, max_width / max(1, measured), (height * 0.8) / max(1, font_size + 2 * (pad + reserve)))
    if fit < 1:
        font = _font(style["font"], max(1, math.floor(font_size * fit)))
        pad, blur, radius, shadow_offset, reserve = [v * fit for v in (pad, blur, radius, shadow_offset, reserve)]
    sizes = [float(font.getlength(w["text"].strip())) for w in words]
    space = float(font.getlength(" "))
    row_width = sum(sizes) + space * max(0, len(words)-1)
    # Shared font baseline: words with descenders and capitals align correctly.
    metric = font.getbbox("АБВГДЁЙФруфЦЩдgj", anchor="ls")
    glyph_top, glyph_bottom = metric[1], metric[3]
    text_height = max(1, glyph_bottom - glyph_top)
    margin = math.ceil(pad + reserve + 2)
    layer_width = max(1, math.ceil(row_width + 2 * margin))
    layer_height = max(1, math.ceil(text_height + 2 * margin))
    layer = Image.new("RGBA", (layer_width, layer_height), (0, 0, 0, 0))
    left, top = float(margin), float(margin)
    baseline = top - glyph_top
    box_height = text_height + 2 * pad
    if 0 <= word_index < len(words):
        x = left + sum(sizes[:word_index]) + space * word_index
        ImageDraw.Draw(layer).rounded_rectangle(
            (x-pad, top-pad, x+sizes[word_index]+pad, top+text_height+pad),
            radius=min(radius, box_height/2, (sizes[word_index]+2*pad)/2),
            fill=ImageColor.getrgb(style["highlight"]) + (255,))
    shadow = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    x = left
    for word, size in zip(words, sizes):
        sd.text((x+shadow_offset, baseline+shadow_offset), word["text"].strip(), font=font,
                fill=ImageColor.getrgb(style["shadow"]) + (220,), anchor="ls", stroke_width=0)
        x += size + space
    if blur:
        shadow = shadow.filter(ImageFilter.GaussianBlur(blur))
    layer = Image.alpha_composite(layer, shadow)
    draw = ImageDraw.Draw(layer)
    x = left
    for word, size in zip(words, sizes):
        draw.text((x, baseline), word["text"].strip(), font=font,
                  fill=ImageColor.getrgb(style["color"]) + (255,), anchor="ls")
        x += size + space
    # Even an exceptionally long word at the minimum font size fits the canvas.
    final_fit = min(1, max_width / layer.width, height * .95 / layer.height)
    if final_fit < 1:
        layer = layer.resize((max(1, math.floor(layer.width * final_fit)),
                              max(1, math.floor(layer.height * final_fit))), Image.Resampling.LANCZOS)
    dest_x = round((width - layer.width) / 2)
    dest_y = round(min(max(height * style["y"] - layer.height / 2, 0), height - layer.height))
    overlay.alpha_composite(layer, (dest_x, dest_y))
    return overlay


def render_overlay(project, t):
    """RGBA frame at absolute time t. Negative/end-of-video times are transparent."""
    _num(t, "time")
    schedule = layout_schedule(project)
    state = next((s for s in schedule if s["start"] <= t < s["end"]), None)
    phrase = next((p for p in project["phrases"] if state and p["id"] == state["phrase_id"]), None)
    return _render_state(project, phrase, state["word_index"] if state else -1)


def _srt_time(value):
    ms = max(0, round(value * 1000))
    hours, ms = divmod(ms, 3600000)
    minutes, ms = divmod(ms, 60000)
    seconds, ms = divmod(ms, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{ms:03d}"


def srt(project):
    validate_project(project)
    # Split display spans around long pauses; SRT carries phrase text, not animation.
    spans = []
    by_id = {p["id"]: p for p in project["phrases"]}
    for state in layout_schedule(project):
        if spans and spans[-1]["phrase_id"] == state["phrase_id"] and abs(spans[-1]["end"] - state["start"]) < 1e-8:
            spans[-1]["end"] = state["end"]
        else:
            spans.append(dict(state))
    return "\n".join(f"{i}\n{_srt_time(s['start'])} --> {_srt_time(s['end'])}\n" +
                     " ".join(w["text"].strip() for w in by_id[s["phrase_id"]]["words"]) + "\n"
                     for i, s in enumerate(spans, 1))


def export_video(project, input_path, output_path, ffmpeg="ffmpeg", progress: Callable | None = None):
    """Burn shared RGBA frames using FFmpeg; no shell interpolation or private API.

    Fixed frame rate is explicit in export.fps. Original display aspect is kept;
    any differing canvas is letterboxed. Even frames use yuv420p for compatibility;
    odd dimensions use yuv444p rather than silently cropping or stretching.
    Audio is AAC encoded, mapped when present, and bounded to source duration.
    """
    validate_project(project)
    input_path, output_path = Path(input_path).resolve(), Path(output_path).resolve()
    if input_path == output_path:
        raise ValueError("Нельзя перезаписывать исходное видео")
    width, height = int(project["media"]["width"]), int(project["media"]["height"])
    duration = project["media"]["duration"]
    settings = defaults()["export"] | project.get("export", {})
    fps, crf = settings["fps"], int(settings["crf"])
    frames = math.ceil(duration * fps)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    schedule = layout_schedule(project)
    starts = [s["start"] for s in schedule]
    by_id = {p["id"]: p for p in project["phrases"]}
    pixel_format = "yuv420p" if width % 2 == 0 and height % 2 == 0 else "yuv444p"
    filter_graph = (f"[0:v]setpts=PTS-STARTPTS,scale={width}:{height}:force_original_aspect_ratio=decrease,"
                    f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps}[base];"
                    "[base][1:v]overlay=0:0:shortest=1:format=auto[v]")
    command = [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y", "-i", str(input_path),
               "-f", "rawvideo", "-pixel_format", "rgba", "-video_size", f"{width}x{height}",
               "-framerate", str(fps), "-i", "pipe:0", "-filter_complex", filter_graph,
               "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-preset", "veryfast",
               "-crf", str(crf), "-pix_fmt", pixel_format, "-c:a", "aac", "-b:a", "192k",
               "-af", "asetpts=PTS-STARTPTS", "-t", str(duration), "-movflags", "+faststart",
               str(output_path)]
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    with tempfile.TemporaryFile() as errors:
        proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                stderr=errors, creationflags=creationflags)
        last_key = object()
        frame = None
        failure = None
        try:
            for frame_number in range(frames):
                t = (frame_number + 0.5) / fps
                index = bisect.bisect_right(starts, t) - 1
                state = schedule[index] if index >= 0 and t < schedule[index]["end"] else None
                key = (state["phrase_id"], state["word_index"]) if state else None
                if key != last_key:
                    frame = _render_state(project, by_id[key[0]] if key else None, key[1] if key else -1).tobytes()
                    last_key = key
                proc.stdin.write(frame)
                if progress and (frame_number % max(1, int(fps)) == 0):
                    progress(frame_number / frames)
        except BaseException as exc:
            failure = exc
        finally:
            try:
                proc.stdin.close()
            except BrokenPipeError:
                pass
        try:
            returncode = proc.wait(timeout=120)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise RuntimeError("FFmpeg не завершил экспорт за допустимое время")
        errors.seek(0)
        error_text = errors.read().decode("utf-8", errors="replace")[-5000:]
        if returncode:
            raise RuntimeError(f"FFmpeg: {error_text or returncode}") from failure
        if failure:
            raise failure
    if progress:
        progress(1.0)
    return str(output_path)
