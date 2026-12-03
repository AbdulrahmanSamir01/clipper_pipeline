import os
import re
import pysrt
from PIL import Image, ImageDraw, ImageFont


class SubtitleProcessor:
    def __init__(self, config, md_dir):
        self.config = config
        self.md_dir = md_dir
        self.fonts_dir = self.config.get("fonts_dir", "./fonts")
        self.target_width = self.config.get("target_width", 1080)
        self.target_height = self.config.get("target_height", 1920)

    def _extract_md_tag(self, folder_name, tag_name):
        if not self.md_dir or not folder_name:
            return None
        md_path = os.path.join(self.md_dir, f"{folder_name}.md")
        if not os.path.exists(md_path):
            return None
        try:
            with open(md_path, "r", encoding="utf-8") as f:
                content = f.read()
            match = re.search(
                rf"\[{tag_name}\]\s*(.*?)\s*\[/{tag_name}\]",
                content,
                re.IGNORECASE | re.DOTALL,
            )
            if match:
                val = match.group(1).strip()
                return val if val else None
        except Exception as e:
            print(f"[-] خطأ أثناء قراءة الوسم [{tag_name}] من ملف الـ MD: {e}")
        return None

    def _get_setting(self, folder_name, tag_name, default_val, config_fallback_keys=None):
        md_val = self._extract_md_tag(folder_name, tag_name)
        if md_val is not None:
            return md_val
        if tag_name in self.config:
            return self.config[tag_name]
        if config_fallback_keys:
            for key in config_fallback_keys:
                if key in self.config:
                    return self.config[key]
        return default_val

    def _get_float_setting(self, folder_name, tag_name, default_val, config_fallback_keys=None):
        raw_val = self._get_setting(folder_name, tag_name, default_val, config_fallback_keys)
        if raw_val is None:
            return default_val
        if isinstance(raw_val, str) and raw_val.strip().lower() in ("none", "null", ""):
            return None
        try:
            return float(raw_val)
        except (ValueError, TypeError):
            print(f"[-] قيمة رقمية غير صالحة للوسم [{tag_name}]: '{raw_val}'، سيتم استخدام الافتراضي.")
            return default_val

    @staticmethod
    def _parse_hex_color(color_val, opacity=1.0):
        """تحويل كود اللون مثل #F7F9F8 أو #RGB أو #RRGGBBAA إلى صيغة RGBA"""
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
                r = int(hex_str[0:2], 16)
                g = int(hex_str[2:4], 16)
                b = int(hex_str[4:6], 16)
                return (r, g, b, alpha)
            elif len(hex_str) == 8:
                r = int(hex_str[0:2], 16)
                g = int(hex_str[2:4], 16)
                b = int(hex_str[4:6], 16)
                a = int(int(hex_str[6:8], 16) * opacity)
                return (r, g, b, a)
        except ValueError:
            pass

        print(f"[-] تنسيق لون غير صالح: '{color_val}'، سيتم تجاهله.")
        return None

    def extract_font_from_md(self, folder_name):
        return self._get_setting(
            folder_name, "subtitle_font", "arial.ttf", config_fallback_keys=["font_name"]
        )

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

    def create_subtitle_images(self, srt_path, output_img_dir, folder_name):
        os.makedirs(output_img_dir, exist_ok=True)
        subs = pysrt.open(srt_path, encoding="utf-8")

        subtitle_data = []
        base_reference_width = 1080
        base_config_font_size = self._get_float_setting(
            folder_name, "subtitle_font_size", 45, config_fallback_keys=["font_size"]
        )
        vertical_position_ratio = self._get_float_setting(
            folder_name, "subtitle_position_ratio", 0.85
        )

        scale_ratio = self.target_width / base_reference_width
        font_size = max(12, int(base_config_font_size * scale_ratio))

        # إعدادات الألوان والحدود والخلفية الخاصة بالترجمة
        raw_font_color = self._get_setting(folder_name, "subtitle_font_color", "#FFFFFF")
        font_color = self._parse_hex_color(raw_font_color) or (255, 255, 255, 255)

        raw_bg_color = self._get_setting(folder_name, "subtitle_bg_color", None)
        bg_opacity = self._get_float_setting(folder_name, "subtitle_bg_opacity", 1.0)
        bg_opacity = 1.0 if bg_opacity is None else max(0.0, min(1.0, bg_opacity))
        bg_color = self._parse_hex_color(raw_bg_color, opacity=bg_opacity)

        raw_bg_padding = self._get_float_setting(folder_name, "subtitle_bg_padding", None)
        pad_x = int(raw_bg_padding * scale_ratio) if raw_bg_padding is not None else int(font_size * 0.4)
        pad_y = int(pad_x * 0.5)

        raw_bg_radius = self._get_float_setting(folder_name, "subtitle_bg_radius", None)
        bg_radius = int(raw_bg_radius * scale_ratio) if raw_bg_radius is not None else int(font_size * 0.25)

        raw_stroke_color = self._get_setting(folder_name, "subtitle_stroke_color", "#000000")
        stroke_color = self._parse_hex_color(raw_stroke_color)
        raw_stroke_width = self._get_float_setting(folder_name, "subtitle_stroke_width", None)
        if stroke_color is None:
            stroke_width = 0
        elif raw_stroke_width is not None:
            stroke_width = max(0, int(raw_stroke_width * scale_ratio))
        else:
            stroke_width = max(1, int(font_size * 0.05))

        target_font_name = self.extract_font_from_md(folder_name)
        font_path = self.get_font_file_path(target_font_name)

        try:
            font = ImageFont.truetype(font_path, font_size)
        except Exception:
            try:
                font = ImageFont.truetype("arial.ttf", font_size)
            except Exception:
                font = ImageFont.load_default()

        try:
            ascent, descent = font.getmetrics()
        except Exception:
            ascent, descent = font_size * 0.8, font_size * 0.2

        line_height = ascent + descent
        extra_margin = (pad_x * 2) if bg_color is not None else 0
        max_text_width = max(10, self.target_width - int(self.target_width * 0.1) - extra_margin)

        for i, sub in enumerate(subs):
            raw_text = sub.text.replace("\n", " ")
            words = raw_text.split()
            lines, current_line = [], []

            dummy_img = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
            draw = ImageDraw.Draw(dummy_img)

            for word in words:
                test_line = " ".join(current_line + [word])
                try:
                    bbox = draw.textbbox((0, 0), test_line, font=font, direction="rtl")
                except Exception:
                    bbox = draw.textbbox((0, 0), test_line, font=font)

                if (bbox[2] - bbox[0]) <= max_text_width or not current_line:
                    current_line.append(word)
                else:
                    lines.append(" ".join(current_line))
                    current_line = [word]
            if current_line:
                lines.append(" ".join(current_line))

            final_text = "\n".join(lines)

            try:
                bbox = draw.multiline_textbbox((0, 0), final_text, font=font, align="center", direction="rtl")
            except Exception:
                bbox = draw.multiline_textbbox((0, 0), final_text, font=font, align="center")

            text_w = bbox[2] - bbox[0]
            total_text_h = len(lines) * line_height
            padding_y = max(int(font_size * 0.8), (pad_y * 2) + 8)
            img_height = int(total_text_h + padding_y)

            start_sec, end_sec = sub.start.ordinal / 1000.0, sub.end.ordinal / 1000.0
            img_filename = os.path.join(output_img_dir, f"sub_{i:04d}.png")

            sub_img = Image.new("RGBA", (self.target_width, img_height), (0, 0, 0, 0))
            sub_draw = ImageDraw.Draw(sub_img)
            x_pos = (self.target_width - text_w) / 2
            y_pos_text = (img_height - total_text_h) / 2

            if bg_color is not None and text_w > 0:
                box_x0 = max(0, x_pos - pad_x)
                box_y0 = max(0, y_pos_text - pad_y)
                box_x1 = min(self.target_width, x_pos + text_w + pad_x)
                box_y1 = min(img_height, y_pos_text + total_text_h + pad_y)
                sub_draw.rounded_rectangle(
                    [box_x0, box_y0, box_x1, box_y1],
                    radius=bg_radius,
                    fill=bg_color,
                )

            draw_kwargs = {
                "font": font,
                "fill": font_color,
                "align": "center",
            }
            if stroke_width > 0 and stroke_color is not None:
                draw_kwargs["stroke_width"] = stroke_width
                draw_kwargs["stroke_fill"] = stroke_color

            try:
                sub_draw.multiline_text((x_pos, y_pos_text), final_text, direction="rtl", **draw_kwargs)
            except Exception:
                sub_draw.multiline_text((x_pos, y_pos_text), final_text, **draw_kwargs)

            sub_img.save(img_filename, "PNG")

            base_y_pos = self.target_height * vertical_position_ratio
            y_pos = base_y_pos - (img_height / 2)

            subtitle_data.append({"img": img_filename, "start": start_sec, "end": end_sec, "y": y_pos})

        return subtitle_data

    def apply_subtitles_overlay(self, last_video_stream, subtitles, inputs_cmd, filter_parts):
        for idx, sub in enumerate(subtitles):
            sub_input_idx = len(inputs_cmd) // 2
            inputs_cmd.extend(["-i", sub["img"]])
            next_video_stream = f"v_sub_{idx}"
            enable_cond = f"between(t,{sub['start']},{sub['end']})"

            filter_parts.append(
                f"[{last_video_stream}][{sub_input_idx}:v]overlay=x=(W-w)/2:y={sub['y']}:enable='{enable_cond}'[{next_video_stream}]"
            )
            last_video_stream = next_video_stream

        return last_video_stream, inputs_cmd
