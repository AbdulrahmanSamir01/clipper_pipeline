import os
import re


class VideoEffectsProcessor:
    def __init__(self, config, md_dir=None):
        self.config = config
        self.md_dir = md_dir
        self.target_width = self.config.get("target_width", None)
        self.target_height = self.config.get("target_height", None)

    @staticmethod
    def _parse_effect_value(value):
        if value is None:
            return None
        if isinstance(value, str) and value.strip().lower() in ("none", "null", ""):
            return None
        return value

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
                return match.group(1).strip()
        except Exception as e:
            print(f"[-] خطأ أثناء قراءة الوسم [{tag_name}] من ملف الـ MD: {e}")
        return None

    def _get_effect_for_folder(self, folder_name, tag_name):
        md_val = self._extract_md_tag(folder_name, tag_name)
        if md_val is not None:
            return self._parse_effect_value(md_val)
        return self._parse_effect_value(self.config.get(tag_name, None))

    def apply_video_filters(self, video_files, input_width=1080, input_height=1920, folder_name=None):
        """تجهيز أوامر الإدخال وتطبيق الفلاتر من ملف الـ MD أو config.json"""
        w = self.target_width if self.target_width else input_width
        h = self.target_height if self.target_height else input_height

        contrast_val = self._get_effect_for_folder(folder_name, "contrast")
        saturation_val = self._get_effect_for_folder(folder_name, "saturation")
        brightness_val = self._get_effect_for_folder(folder_name, "brightness")

        inputs_cmd = []
        filter_parts = []

        eq_params = []
        if contrast_val is not None:
            eq_params.append(f"contrast={contrast_val}")
        if saturation_val is not None:
            eq_params.append(f"saturation={saturation_val}")
        if brightness_val is not None:
            eq_params.append(f"brightness={brightness_val}")

        eq_filter = f"eq={':'.join(eq_params)}," if eq_params else ""

        for idx, vfile in enumerate(video_files):
            inputs_cmd.extend(["-i", vfile])
            filter_parts.append(
                f"[{idx}:v]fps=30,"
                f"scale=w='if(gt(iw/ih,{w}/{h}),-2,{w})':"
                f"h='if(gt(iw/ih,{w}/{h}),{h},-2)',"
                f"crop={w}:{h}:(in_w-{w})/2:(in_h-{h})/2,"
                f"{eq_filter}setsar=1[v{idx}]"
            )
        return inputs_cmd, filter_parts
