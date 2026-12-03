import os
import re
from PIL import Image, ImageDraw, ImageFont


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


class TextOverlayProcessor:
    def __init__(self, config, md_dir):
        self.config = config
        self.md_dir = md_dir
        self.fonts_dir = self.config.get("fonts_dir", "./fonts")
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

    def _get_setting(self, md_content, block_text, tag_name, default_val):
        val = self._extract_tag(block_text, tag_name)
        if val is not None:
            return val
        val = self._extract_tag(md_content, tag_name)
        if val is not None:
            return val
        return self.config.get(tag_name, default_val)

    def _get_float_setting(self, md_content, block_text, tag_name, default_val):
        raw_val = self._get_setting(md_content, block_text, tag_name, default_val)
        if raw_val is None:
            return default_val
        if isinstance(raw_val, str) and raw_val.strip().lower() in ("none", "null", ""):
            return None
        try:
            return float(raw_val)
        except (ValueError, TypeError):
            return default_val

    @staticmethod
    def _parse_hex_color(color_val, opacity=1.0):
        if color_val is None:
            return None
        if isinstance(color_val, str) and color_val.strip().lower() in ("none", "null", ""):
            return None

        hex_str = str(color_val).strip().lstrip("#")
        alpha = max(0, min(255, int(255 * opacity)))

        try:
            if len(hex_str) == 3:
                r, g, b = (int(c * 2, 16) for c in hex_str)
                return (r, g, b, alpha)
            elif len(hex_str) == 6:
                return (int(hex_str[0:2], 16), int(hex_str[2:4], 16), int(hex_str[4:6], 16), alpha)
            elif len(hex_str) == 8:
                a = int(int(hex_str[6:8], 16) * opacity)
                return (int(hex_str[0:2], 16), int(hex_str[2:4], 16), int(hex_str[4:6], 16), a)
        except ValueError:
            pass
        return None

    def get_font_file_path(self, font_name):
        clean_name = font_name.strip()
        direct_path = os.path.join(self.fonts_dir, clean_name)
        if os.path.exists(direct_path):
            return direct_path

        for ext in [".ttf", ".otf", ".TTF", ".OTF"]:
            path_with_ext = os.path.join(self.fonts_dir, clean_name + ext)
            if os.path.exists(path_with_ext):
                return path_with_ext

        if os.path.exists(self.fonts_dir):
            try:
                for f in os.listdir(self.fonts_dir):
                    base_f_name, _ = os.path.splitext(f)
                    if clean_name.lower() in base_f_name.lower() or base_f_name.lower() in clean_name.lower():
                        return os.path.join(self.fonts_dir, f)
            except Exception:
                pass
        return clean_name

    def _load_font(self, font_name, font_size):
        font_path = self.get_font_file_path(font_name)
        try:
            return ImageFont.truetype(font_path, font_size)
        except Exception:
            try:
                return ImageFont.truetype("arial.ttf", font_size)
            except Exception:
                return ImageFont.load_default()

    @staticmethod
    def _parse_rich_tokens(content_text):
        """تحليل النص واستخراج الكلمات مع خصائص [span ...] إن وجدت"""
        tokens = []
        pattern = re.compile(r"\[span([^\]]*)\](.*?)\[/span\]", re.IGNORECASE | re.DOTALL)
        pos = 0

        for match in pattern.finditer(content_text):
            if match.start() > pos:
                plain_part = content_text[pos:match.start()]
                for word in plain_part.split():
                    tokens.append({"text": word, "attrs": {}})

            attr_str = match.group(1)
            span_text = match.group(2)
            attrs = {}
            for attr_match in re.finditer(r'(\w+)\s*=\s*["\']([^"\']*)["\']', attr_str):
                attrs[attr_match.group(1).lower()] = attr_match.group(2).strip()

            for word in span_text.split():
                tokens.append({"text": word, "attrs": attrs})

            pos = match.end()

        if pos < len(content_text):
            for word in content_text[pos:].split():
                tokens.append({"text": word, "attrs": {}})

        return tokens

    @staticmethod
    def _detect_direction(text):
        return "rtl" if re.search(r"[\u0600-\u06FF]", text) else "ltr"

    def create_text_images(self, output_img_dir, folder_name):
        md_content = self._read_md_content(folder_name)
        if not md_content:
            return []

        # استخراج بلوكات النصوص [text_1] أو [text]...[/text]
        text_blocks = re.split(r"\[text_\d+\]", md_content)
        blocks = []
        for block in text_blocks[1:]:
            clean_block = block.split("[/texts]")[0]
            clean_block = re.split(r"\[/text_\d+\]", clean_block)[0].strip()
            if clean_block:
                blocks.append(clean_block)

        if not blocks:
            blocks = re.findall(r"\[text\](.*?)\[/text\]", md_content, re.DOTALL)

        if not blocks:
            return []

        os.makedirs(output_img_dir, exist_ok=True)
        overlay_data = []
        scale_ratio = self.target_width / 1080.0
        dummy_draw = ImageDraw.Draw(Image.new("RGBA", (1, 1), (0, 0, 0, 0)))

        for idx, block_text in enumerate(blocks):
            time_match = re.search(r"\[start_time\]\s*(.*?)\s*-->\s*(.*?)\s*\[/start_time\]", block_text)
            content_text = self._extract_tag(block_text, "content")
            if not time_match or not content_text:
                continue

            start_sec = time_string_to_seconds(time_match.group(1))
            end_sec = time_string_to_seconds(time_match.group(2))
            if end_sec <= start_sec:
                continue

            # إعدادات الجملة الأساسية (الافتراضي في الجزء العلوي 0.15)
            base_font_name = self._get_setting(md_content, block_text, "text_font", "arial.ttf")
            base_font_size_raw = self._get_float_setting(md_content, block_text, "text_font_size", 55)
            base_font_size = max(12, int(base_font_size_raw * scale_ratio))
            position_ratio = self._get_float_setting(md_content, block_text, "text_position_ratio", 0.15)

            base_color = self._parse_hex_color(
                self._get_setting(md_content, block_text, "text_font_color", "#FFFFFF")
            ) or (255, 255, 255, 255)

            bg_opacity = self._get_float_setting(md_content, block_text, "text_bg_opacity", 1.0)
            bg_opacity = 1.0 if bg_opacity is None else max(0.0, min(1.0, bg_opacity))
            base_bg_color = self._parse_hex_color(
                self._get_setting(md_content, block_text, "text_bg_color", None), opacity=bg_opacity
            )

            raw_pad = self._get_float_setting(md_content, block_text, "text_bg_padding", None)
            pad_x = int(raw_pad * scale_ratio) if raw_pad is not None else int(base_font_size * 0.4)
            pad_y = int(pad_x * 0.5)

            raw_radius = self._get_float_setting(md_content, block_text, "text_bg_radius", None)
            bg_radius = int(raw_radius * scale_ratio) if raw_radius is not None else int(base_font_size * 0.25)

            base_stroke_color = self._parse_hex_color(
                self._get_setting(md_content, block_text, "text_stroke_color", "#000000")
            )
            raw_sw = self._get_float_setting(md_content, block_text, "text_stroke_width", None)
            if base_stroke_color is None:
                base_stroke_width = 0
            elif raw_sw is not None:
                base_stroke_width = max(0, int(raw_sw * scale_ratio))
            else:
                base_stroke_width = max(1, int(base_font_size * 0.05))

            direction = self._get_setting(md_content, block_text, "text_direction", None)
            if not direction:
                direction = self._detect_direction(content_text)

            tokens = self._parse_rich_tokens(content_text)
            if not tokens:
                continue

            # قياس كل كلمة بناءً على تنسيقها الخاص
            measured_tokens = []
            for tok in tokens:
                attrs = tok["attrs"]
                t_font_name = attrs.get("font", base_font_name)
                t_size_raw = attrs.get("size") or attrs.get("font_size")
                t_size = max(12, int(float(t_size_raw) * scale_ratio)) if t_size_raw else base_font_size
                t_font = self._load_font(t_font_name, t_size)

                t_color = self._parse_hex_color(attrs.get("color")) or base_color

                t_bg = None
                if "bg" in attrs or "bg_color" in attrs:
                    t_bg_op = float(attrs.get("bg_opacity", 1.0))
                    t_bg = self._parse_hex_color(attrs.get("bg") or attrs.get("bg_color"), opacity=t_bg_op)

                if "stroke_color" in attrs:
                    t_stroke_color = self._parse_hex_color(attrs["stroke_color"])
                else:
                    t_stroke_color = base_stroke_color

                if t_stroke_color is None:
                    t_stroke_width = 0
                elif "stroke_width" in attrs:
                    t_stroke_width = max(0, int(float(attrs["stroke_width"]) * scale_ratio))
                else:
                    t_stroke_width = base_stroke_width

                try:
                    bbox = dummy_draw.textbbox((0, 0), tok["text"], font=t_font, direction=direction)
                except Exception:
                    bbox = dummy_draw.textbbox((0, 0), tok["text"], font=t_font)

                w = bbox[2] - bbox[0]
                try:
                    ascent, descent = t_font.getmetrics()
                except Exception:
                    ascent, descent = int(t_size * 0.8), int(t_size * 0.2)

                span_pad = int(t_size * 0.18) if t_bg is not None else 0
                measured_tokens.append({
                    "text": tok["text"],
                    "font": t_font,
                    "size": t_size,
                    "color": t_color,
                    "bg": t_bg,
                    "stroke_color": t_stroke_color,
                    "stroke_width": t_stroke_width,
                    "w": w,
                    "span_pad": span_pad,
                    "ascent": ascent,
                    "descent": descent,
                })

            # تقسيم الكلمات إلى أسطر
            base_font = self._load_font(base_font_name, base_font_size)
            try:
                space_bbox = dummy_draw.textbbox((0, 0), " ", font=base_font)
                space_w = max(6, space_bbox[2] - space_bbox[0])
            except Exception:
                space_w = max(6, int(base_font_size * 0.3))

            extra_margin = (pad_x * 2) if base_bg_color is not None else 0
            max_line_width = max(10, self.target_width - int(self.target_width * 0.1) - extra_margin)

            lines = []
            current_line = []
            current_w = 0

            for mtok in measured_tokens:
                tok_total_w = mtok["w"] + (mtok["span_pad"] * 2)
                added_w = tok_total_w if not current_line else (space_w + tok_total_w)

                if current_w + added_w <= max_line_width or not current_line:
                    current_line.append(mtok)
                    current_w += added_w
                else:
                    lines.append((current_line, current_w))
                    current_line = [mtok]
                    current_w = tok_total_w

            if current_line:
                lines.append((current_line, current_w))

            # حساب ارتفاع الصورة الكلي ومحاذاة الأسطر
            line_gap = int(base_font_size * 0.2)
            line_metrics = []
            total_text_h = 0
            max_line_w = 0

            for line_tokens, line_w in lines:
                max_asc = max(t["ascent"] for t in line_tokens)
                max_desc = max(t["descent"] for t in line_tokens)
                line_h = max_asc + max_desc
                line_metrics.append((line_tokens, line_w, max_asc, max_desc, line_h))
                total_text_h += line_h
                max_line_w = max(max_line_w, line_w)

            total_text_h += line_gap * max(0, len(line_metrics) - 1)
            padding_y = max(int(base_font_size * 0.8), (pad_y * 2) + 12)
            img_height = int(total_text_h + padding_y)

            img_filename = os.path.join(output_img_dir, f"text_{idx:04d}.png")
            txt_img = Image.new("RGBA", (self.target_width, img_height), (0, 0, 0, 0))
            txt_draw = ImageDraw.Draw(txt_img)

            y_start = (img_height - total_text_h) / 2

            # رسم الخلفية العامة للجملة كاملة إن وجدت
            if base_bg_color is not None and max_line_w > 0:
                box_x0 = max(0, (self.target_width - max_line_w) / 2 - pad_x)
                box_y0 = max(0, y_start - pad_y)
                box_x1 = min(self.target_width, (self.target_width + max_line_w) / 2 + pad_x)
                box_y1 = min(img_height, y_start + total_text_h + pad_y)
                txt_draw.rounded_rectangle([box_x0, box_y0, box_x1, box_y1], radius=bg_radius, fill=base_bg_color)

            # رسم الكلمات سطراً بسطر
            curr_y = y_start
            for line_tokens, line_w, max_asc, max_desc, line_h in line_metrics:
                baseline_y = curr_y + max_asc

                if direction == "rtl":
                    cursor_x = (self.target_width + line_w) / 2
                else:
                    cursor_x = (self.target_width - line_w) / 2

                for t in line_tokens:
                    tok_total_w = t["w"] + (t["span_pad"] * 2)
                    if direction == "rtl":
                        draw_x = cursor_x - tok_total_w + t["span_pad"]
                        cursor_x -= tok_total_w + space_w
                    else:
                        draw_x = cursor_x + t["span_pad"]
                        cursor_x += tok_total_w + space_w

                    draw_y = baseline_y - t["ascent"]

                    # خلفية خاصة للكلمة المميزة إن وجدت
                    if t["bg"] is not None:
                        sp = t["span_pad"]
                        txt_draw.rounded_rectangle(
                            [draw_x - sp, curr_y - int(sp * 0.3), draw_x + t["w"] + sp, curr_y + line_h + int(sp * 0.3)],
                            radius=max(4, int(t["size"] * 0.2)),
                            fill=t["bg"],
                        )

                    draw_kwargs = {"font": t["font"], "fill": t["color"]}
                    if t["stroke_width"] > 0 and t["stroke_color"] is not None:
                        draw_kwargs["stroke_width"] = t["stroke_width"]
                        draw_kwargs["stroke_fill"] = t["stroke_color"]

                    try:
                        txt_draw.text((draw_x, draw_y), t["text"], direction=direction, **draw_kwargs)
                    except Exception:
                        txt_draw.text((draw_x, draw_y), t["text"], **draw_kwargs)

                curr_y += line_h + line_gap

            txt_img.save(img_filename, "PNG")
            y_pos = (self.target_height * position_ratio) - (img_height / 2)
            overlay_data.append({"img": img_filename, "start": start_sec, "end": end_sec, "y": y_pos})

        return overlay_data

    def apply_text_overlays(self, last_video_stream, text_overlays, inputs_cmd, filter_parts):
        for idx, item in enumerate(text_overlays):
            txt_input_idx = len(inputs_cmd) // 2
            inputs_cmd.extend(["-i", item["img"]])
            next_video_stream = f"v_txt_{idx}"
            enable_cond = f"between(t,{item['start']},{item['end']})"

            filter_parts.append(
                f"[{last_video_stream}][{txt_input_idx}:v]overlay=x=(W-w)/2:y={item['y']}:enable='{enable_cond}'[{next_video_stream}]"
            )
            last_video_stream = next_video_stream

        return last_video_stream, inputs_cmd
