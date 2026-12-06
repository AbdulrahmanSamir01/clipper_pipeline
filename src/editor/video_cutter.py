import os
import re
import random
import subprocess
from pathlib import Path


def time_string_to_seconds(time_str: str) -> float:
    """تحويل نص التوقيت إلى ثوانٍ مع دعم كامل للأجزاء العشرية والفاصلات"""
    try:
        time_str = time_str.strip()
        parts = time_str.split(":")

        if len(parts) == 3:
            hours = float(parts[0].replace(",", "."))
            minutes = float(parts[1].replace(",", "."))
            seconds = float(parts[2].replace(",", "."))
            return (hours * 3600) + (minutes * 60) + seconds

        elif len(parts) == 2:
            minutes = float(parts[0].replace(",", "."))
            seconds = float(parts[1].replace(",", "."))
            return (minutes * 60) + seconds

        elif len(parts) == 1:
            return float(parts[0].replace(",", "."))

        return 0.0
    except Exception as e:
        print(f"[!] Error parsing time string '{time_str}': {e}")
        return 0.0


def get_video_duration(video_path: str) -> float:
    """استخراج مدة الفيديو باستخدام ffprobe بدقة عالية"""
    try:
        cmd = [
            "ffprobe",
            "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            video_path,
        ]
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True)
        return float(result.stdout.strip())
    except Exception:
        return 0.0


def create_fallback_color_video(
    output_path: Path,
    duration: float,
    color: str = "#2F353B",
    width: int = 1080,
    height: int = 1920,
) -> bool:
    """إنشاء فيديو بلون ثابت كبديل عند تلف أو تعطل ملف الفيديو الأصلي"""
    temp_path = output_path.parent / f"temp_fallback_{output_path.name}"
    cmd = [
        "ffmpeg", "-y",
        "-f", "lavfi",
        "-i", f"color=c={color}:s={width}x{height}:r=30:d={duration}",
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-pix_fmt", "yuv420p",
        "-crf", "18",
        "-an",
        str(temp_path),
    ]
    try:
        subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        temp_path.replace(output_path)
        print(f"  [🎨] Generated fallback color screen ({color}, {duration}s): {output_path.parent.name}/{output_path.name}")
        return True
    except subprocess.CalledProcessError as e:
        if temp_path.exists():
            temp_path.unlink()
        print(f"  [!] Failed to generate fallback color video: {e.stderr.decode()}")
        return False


def build_timeline_from_broll(broll_clips: list, total_aroll_duration: float) -> list:
    """استخراج توقيتات مشاهد الـ A-Roll تلقائياً من الفجوات بين مشاهد الـ B-Roll"""
    sorted_brolls = sorted(broll_clips, key=lambda x: x["start"])
    timeline = []
    cursor = 0.0

    for broll in sorted_brolls:
        b_start = max(cursor, broll["start"])
        b_end = min(total_aroll_duration, broll["end"])

        if b_end <= b_start:
            continue

        if b_start - cursor > 0.001:
            timeline.append({
                "type": "A-Roll",
                "start": round(cursor, 3),
                "end": round(b_start, 3),
            })

        timeline.append({
            "type": "B-Roll",
            "start": round(b_start, 3),
            "end": round(b_end, 3),
            "keywords": broll.get("keywords", ""),
        })

        cursor = b_end

    if total_aroll_duration - cursor > 0.001:
        timeline.append({
            "type": "A-Roll",
            "start": round(cursor, 3),
            "end": round(total_aroll_duration, 3),
        })

    return timeline


class VideoCutter:

    @classmethod
    def process_folder(
        cls,
        md_dir: str,
        aroll_dir: str,
        broll_dir: str,
        output_dir: str = "trimmed_clips",
        extract_audio: bool = False,
        fallback_color: str = "#2F353B",
        width: int = 1080,
        height: int = 1920,
    ):
        md_path = Path(md_dir)
        if not md_path.exists():
            print(f"[!] Markdown directory not found: {md_dir}")
            return

        aroll_path = Path(aroll_dir)
        broll_path = Path(broll_dir)

        base_out_path = Path(output_dir)
        base_out_path.mkdir(parents=True, exist_ok=True)

        md_files = sorted(list(md_path.glob("*.md")))
        if not md_files:
            print(f"[!] No .md files found in directory: '{md_dir}'.")
            return

        print(f"[*] Starting Video Cutting Process with Precise Re-encoding for {len(md_files)} Markdown files...\n")

        for md_file in md_files:
            print(f"=== Processing File: {md_file.name} ===")

            try:
                content = md_file.read_text(encoding="utf-8")
            except Exception as e:
                print(f"[!] Error reading file {md_file.name}: {e}")
                continue

            stem_name = md_file.stem
            file_out_path = base_out_path / stem_name
            file_out_path.mkdir(parents=True, exist_ok=True)

            source_aroll_video = aroll_path / f"{stem_name}.mp4"
            if not source_aroll_video.exists():
                base_stem = stem_name.split("_part")[0]
                source_aroll_video = aroll_path / f"{base_stem}.mp4"

            if not source_aroll_video.exists():
                print(f"  [!] A-Roll video not found in '{aroll_dir}' for file '{md_file.name}'. Skipping.")
                continue

            if extract_audio:
                audio_output_path = file_out_path / f"{stem_name}.wav"
                if audio_output_path.exists():
                    print(f"  [✓] Audio file '{audio_output_path.name}' already exists. Skipping audio extraction.")
                else:
                    print(f"  [*] Extracting audio from '{source_aroll_video.name}' -> '{audio_output_path.name}'...")
                    cmd_audio = [
                        "ffmpeg", "-y",
                        "-i", str(source_aroll_video),
                        "-vn",
                        "-acodec", "pcm_s16le",
                        "-ar", "44100",
                        "-ac", "2",
                        str(audio_output_path),
                    ]
                    try:
                        subprocess.run(cmd_audio, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
                        print(f"  [✓] Saved Audio: {file_out_path.name}/{audio_output_path.name}")
                    except subprocess.CalledProcessError as e:
                        print(f"  [!] FFmpeg audio extraction failed: {e.stderr.decode()}")

            total_aroll_duration = get_video_duration(str(source_aroll_video))
            if total_aroll_duration <= 0:
                print(f"  [!] Could not read duration for A-Roll video: {source_aroll_video.name}")
                continue

            clip_blocks = re.split(r"\[clip_\d+\]", content)
            raw_clips = [
                block.split("[/clips]")[0].strip()
                for block in clip_blocks[1:]
                if block.split("[/clips]")[0].strip()
            ]
            if not raw_clips:
                raw_clips = re.findall(r"\[clip\](.*?)\[/clip\]", content, re.DOTALL)

            broll_clips = []
            for clip_text in raw_clips:
                type_match = re.search(r"\[type\]\s*(.*?)\s*\[/type\]", clip_text)
                clip_type = type_match.group(1).strip() if type_match else "B-Roll"
                if "B-Roll" not in clip_type:
                    continue

                time_match = re.search(
                    r"\[start_time\]\s*(.*?)\s*-->\s*(.*?)\s*\[/start_time\]",
                    clip_text,
                )
                if not time_match:
                    continue

                start_sec = time_string_to_seconds(time_match.group(1))
                end_sec = time_string_to_seconds(time_match.group(2))
                if end_sec <= start_sec:
                    continue

                keywords_match = re.search(r"\[keywords\]\s*(.*?)\s*\[/keywords\]", clip_text)
                keywords = keywords_match.group(1).strip() if keywords_match else ""

                broll_clips.append({
                    "start": start_sec,
                    "end": end_sec,
                    "keywords": keywords,
                })

            timeline = build_timeline_from_broll(broll_clips, total_aroll_duration)
            print(f"[*] Built timeline with {len(timeline)} segments ({len(broll_clips)} B-Roll) for {md_file.name}.")

            for idx, segment in enumerate(timeline, 1):
                output_clip_path = file_out_path / f"{idx}.mp4"
                temp_clip_path = file_out_path / f"temp_{idx}.mp4"

                # التحقق من أن الملف الموجود مسبقاً سليم وليس معطوباً
                if output_clip_path.exists():
                    if get_video_duration(str(output_clip_path)) > 0:
                        print(f"  [✓] Clip #{idx}: File '{output_clip_path.name}' already exists and is valid. Skipping.")
                        continue
                    else:
                        print(f"  [!] Clip #{idx}: Existing file '{output_clip_path.name}' is corrupted. Re-generating...")
                        output_clip_path.unlink()

                start_sec = segment["start"]
                end_sec = segment["end"]
                required_duration = round(end_sec - start_sec, 3)

                if required_duration <= 0:
                    continue

                if segment["type"] == "A-Roll":
                    print(
                        f"  [✂] Precise Cutting A-Roll #{idx}: [{start_sec:.3f}s -> {end_sec:.3f}s | Duration: {required_duration}s]..."
                    )
                    cmd = [
                        "ffmpeg", "-y",
                        "-ss", str(start_sec),
                        "-i", str(source_aroll_video),
                        "-t", str(required_duration),
                        "-c:v", "libx264",
                        "-preset", "ultrafast",
                        "-crf", "18",
                        "-an",
                        str(temp_clip_path),
                    ]
                    try:
                        subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
                        if get_video_duration(str(temp_clip_path)) > 0:
                            temp_clip_path.replace(output_clip_path)
                            print(f"  [✓] Saved A-Roll: {file_out_path.name}/{output_clip_path.name}")
                        else:
                            raise ValueError("Generated A-Roll clip has invalid duration.")
                    except (subprocess.CalledProcessError, ValueError) as e:
                        print(f"  [!] A-Roll #{idx} failed or corrupted ({e}). Using fallback color screen...")
                        if temp_clip_path.exists():
                            temp_clip_path.unlink()
                        create_fallback_color_video(output_clip_path, required_duration, fallback_color, width, height)

                elif segment["type"] == "B-Roll":
                    keywords = segment["keywords"]
                    source_broll_video = broll_path / f"{keywords}.mp4"

                    if not source_broll_video.exists():
                        print(f"  [!] B-Roll video not found for query '{keywords}'. Using fallback color screen...")
                        create_fallback_color_video(output_clip_path, required_duration, fallback_color, width, height)
                        continue

                    total_duration = get_video_duration(str(source_broll_video))
                    if total_duration <= 0:
                        print(f"  [!] Corrupted B-Roll video: {source_broll_video.name}. Using fallback color screen...")
                        create_fallback_color_video(output_clip_path, required_duration, fallback_color, width, height)
                        continue

                    if total_duration > required_duration:
                        max_start = total_duration - required_duration
                        random_start = round(random.uniform(0, max_start), 3)
                        print(
                            f"  [🎲] Precise Cutting B-Roll #{idx}: Random start at {random_start:.3f}s (Duration: {required_duration}s)..."
                        )
                    else:
                        print(
                            f"  [!] B-Roll total duration ({total_duration:.3f}s) <= required duration ({required_duration:.3f}s). Using full video."
                        )
                        random_start = 0
                        required_duration = total_duration

                    cmd = [
                        "ffmpeg", "-y",
                        "-ss", str(random_start),
                        "-i", str(source_broll_video),
                        "-t", str(required_duration),
                        "-c:v", "libx264",
                        "-preset", "ultrafast",
                        "-crf", "18",
                        "-an",
                        str(temp_clip_path),
                    ]
                    try:
                        subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
                        if get_video_duration(str(temp_clip_path)) > 0:
                            temp_clip_path.replace(output_clip_path)
                            print(f"  [✓] Saved B-Roll: {file_out_path.name}/{output_clip_path.name}")
                        else:
                            raise ValueError("Generated B-Roll clip has invalid duration.")
                    except (subprocess.CalledProcessError, ValueError) as e:
                        print(f"  [!] B-Roll #{idx} failed or corrupted ({e}). Using fallback color screen...")
                        if temp_clip_path.exists():
                            temp_clip_path.unlink()
                        create_fallback_color_video(output_clip_path, required_duration, fallback_color, width, height)

            print("-" * 40)