import os
import re


def time_string_to_seconds(time_str: str) -> float:
    try:
        time_str = time_str.strip()
        parts = time_str.split(":")
        if len(parts) == 3:
            return (
                float(parts[0].replace(",", ".")) * 3600
                + float(parts[1].replace(",", ".")) * 60
                + float(parts[2].replace(",", "."))
            )
        elif len(parts) == 2:
            return float(parts[0].replace(",", ".")) * 60 + float(parts[1].replace(",", "."))
        elif len(parts) == 1:
            return float(parts[0].replace(",", "."))
    except Exception:
        pass
    return 0.0


class ImageOverlayProcessor:
    def __init__(self, config, md_dir):
        self.config = config
        self.md_dir = md_dir
        self.images_dir = self.config.get("images_dir", "")
        self.target_width = self.config.get("target_width", 1080)
        self.target_height = self.config.get("target_height", 1920)

    def _read_md_content(self, folder_name):
        if not self.md_dir or not folder_name:
            return None
        md_path = os.path.join(self.md_dir, f"{folder_name}.md")
        if not os.path.exists(md_path):
            return None
        try:
            with open(md_path, "r", encoding="utf-8") as f:
                return f.read()
        except Exception as e:
            print(f"[-] خطأ أثناء قراءة ملف الـ MD: {e}")
            return None

    @staticmethod
    def _extract_tag(text, tag_name):
        if not text:
            return None
        match = re.search(
            rf"\[{tag_name}\]\s*(.*?)\s*\[/{tag_name}\]",
            text,
            re.IGNORECASE | re.DOTALL,
        )
        if match:
            val = match.group(1).strip()
            return val if val else None
        return None

    def _get_float_setting(self, md_content, block_text, tag_name, default_val):
        raw_val = self._extract_tag(block_text, tag_name)
        if raw_val is None:
            raw_val = self._extract_tag(md_content, tag_name)
        if raw_val is None:
            raw_val = self.config.get(tag_name, default_val)

        if raw_val is None:
            return default_val
        if isinstance(raw_val, str) and raw_val.strip().lower() in ("none", "null", ""):
            return 0.0
        try:
            return float(raw_val)
        except (ValueError, TypeError):
            return default_val

    def _resolve_image_path(self, raw_path):
        if os.path.exists(raw_path):
            return raw_path
        if self.images_dir:
            joined = os.path.join(self.images_dir, raw_path)
            if os.path.exists(joined):
                return joined
        return None

    def parse_image_overlays(self, folder_name):
        md_content = self._read_md_content(folder_name)
        if not md_content:
            return []

        image_blocks = re.split(r"\[image_\d+\]", md_content)
        blocks = []
        for block in image_blocks[1:]:
            clean_block = block.split("[/images]")[0]
            clean_block = re.split(r"\[/image_\d+\]", clean_block)[0].strip()
            if clean_block:
                blocks.append(clean_block)

        if not blocks:
            blocks = re.findall(r"\[image\](.*?)\[/image\]", md_content, re.DOTALL)

        if not blocks:
            return []

        overlays = []
        for block_text in blocks:
            time_match = re.search(r"\[start_time\]\s*(.*?)\s*-->\s*(.*?)\s*\[/start_time\]", block_text)
            raw_path = self._extract_tag(block_text, "path")
            if not time_match or not raw_path:
                continue

            img_path = self._resolve_image_path(raw_path)
            if not img_path:
                print(f"[-] تحذير: لم يتم العثور على الصورة '{raw_path}'، سيتم تخطيها.")
                continue

            start_sec = time_string_to_seconds(time_match.group(1))
            end_sec = time_string_to_seconds(time_match.group(2))
            if end_sec <= start_sec:
                continue

            width_ratio = max(0.05, min(1.0, self._get_float_setting(md_content, block_text, "img_width_ratio", 0.7)))
            position_ratio = max(0.0, min(1.0, self._get_float_setting(md_content, block_text, "img_position_ratio", 0.5)))
            opacity = max(0.0, min(1.0, self._get_float_setting(md_content, block_text, "img_opacity", 1.0)))
            fade_in = max(0.0, self._get_float_setting(md_content, block_text, "img_fade_in", 0.4))
            fade_out = max(0.0, self._get_float_setting(md_content, block_text, "img_fade_out", 0.4))
            bg_blur = max(0.0, self._get_float_setting(md_content, block_text, "img_bg_blur", 0.0))

            overlays.append({
                "path": img_path,
                "start": start_sec,
                "end": end_sec,
                "duration": round(end_sec - start_sec, 3),
                "width_px": int(self.target_width * width_ratio),
                "position_ratio": position_ratio,
                "opacity": opacity,
                "fade_in": fade_in,
                "fade_out": fade_out,
                "bg_blur": bg_blur,
            })

        return overlays

    def apply_image_overlays(self, last_video_stream, image_overlays, inputs_cmd, filter_parts):
        for idx, item in enumerate(image_overlays):
            start = item["start"]
            end = item["end"]
            duration = item["duration"]

            # 1. تطبيق Blur على الخلفية أثناء مدة عرض الصورة فقط
            if item["bg_blur"] > 0:
                blurred_stream = f"v_blur_{idx}"
                filter_parts.append(
                    f"[{last_video_stream}]gblur=sigma={item['bg_blur']}:enable='between(t,{start},{end})'[{blurred_stream}]"
                )
                last_video_stream = blurred_stream

            # 2. إضافة الصورة كمدخل متكرر طوال مدة عرضها فقط
            img_input_idx = len(inputs_cmd) // 2
            inputs_cmd.extend(["-loop", "1", "-t", str(duration), "-i", item["path"]])

            # 3. تجهيز فلاتر الصورة: التحجيم + الشفافية + Fade In/Out + ضبط التوقيت
            img_filters = [
                "format=rgba",
                f"scale={item['width_px']}:-1",
            ]

            if item["opacity"] < 1.0:
                img_filters.append(f"colorchannelmixer=aa={item['opacity']}")

            if item["fade_in"] > 0:
                d_in = min(item["fade_in"], duration / 2)
                img_filters.append(f"fade=t=in:st=0:d={d_in}:alpha=1")

            if item["fade_out"] > 0:
                d_out = min(item["fade_out"], duration / 2)
                st_out = max(0.0, duration - d_out)
                img_filters.append(f"fade=t=out:st={st_out}:d={d_out}:alpha=1")

            img_filters.append(f"setpts=PTS-STARTPTS+{start}/TB")

            img_stream = f"img_fx_{idx}"
            filter_parts.append(f"[{img_input_idx}:v]{','.join(img_filters)}[{img_stream}]")

            # 4. دمج الصورة فوق الفيديو في الموضع المحدد
            next_video_stream = f"v_img_{idx}"
            y_expr = f"(H*{item['position_ratio']})-(h/2)"
            filter_parts.append(
                f"[{last_video_stream}][{img_stream}]overlay=x=(W-w)/2:y={y_expr}:enable='between(t,{start},{end})':eof_action=pass[{next_video_stream}]"
            )
            last_video_stream = next_video_stream

        return last_video_stream, inputs_cmd
