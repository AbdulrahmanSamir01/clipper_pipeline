import os
import re
import random
import subprocess
from pathlib import Path


def time_string_to_seconds(time_str: str) -> float:
    """Convert time string (HH:MM:SS.ms or MM:SS.ms) to seconds."""
    try:
        parts = time_str.strip().replace(",", ".").split(":")
        if len(parts) == 3:
            return float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2])
        elif len(parts) == 2:
            return float(parts[0]) * 60 + float(parts[1])
        elif len(parts) == 1:
            return float(parts[0])
        return 0.0
    except Exception as e:
        print(f"[!] Error parsing time string '{time_str}': {e}")
        return 0.0


def get_video_duration(video_path: str) -> float:
    """Retrieve exact video stream duration in seconds using ffprobe."""
    try:
        cmd = [
            "ffprobe",
            "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            video_path,
        ]
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True)
        val = result.stdout.strip()
        if val and val != "N/A":
            return float(val)

        cmd_fmt = [
            "ffprobe",
            "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            video_path,
        ]
        res_fmt = subprocess.run(cmd_fmt, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True)
        return float(res_fmt.stdout.strip())
    except Exception:
        return 0.0


def _build_cut_command(
    source: str,
    start_sec: float,
    duration: float,
    output: str,
    loop_input: bool = False,
    target_fps: int = 30,
) -> list:
    """
    Build a frame-accurate FFmpeg cut command using single input seek + trim filter
    and PTS reset to guarantee zero offset in clip 1.mp4 and subsequent clips.
    """
    cmd = ["ffmpeg", "-y"]

    if loop_input:
        cmd.extend(["-stream_loop", "-1"])

    # Use single accurate seek after -i for short files, or safe buffer before -i
    # combined with trim + setpts=PTS-STARTPTS so frame 0 starts at exact 0.000s
    vf_filter = (
        f"fps={target_fps},"
        f"trim=start={start_sec:.6f}:duration={duration:.6f},"
        f"setpts=PTS-STARTPTS"
    )

    cmd.extend([
        "-i", source,
        "-vf", vf_filter,
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-crf", "18",
        "-pix_fmt", "yuv420p",
        "-video_track_timescale", "30000",
        "-an",
        output,
    ])
    return cmd


def create_fallback_color_video(
    output_path: Path,
    duration: float,
    color: str = "#2F353B",
    width: int = 1080,
    height: int = 1920,
    target_fps: int = 30,
) -> bool:
    """Generate a solid color video clip as fallback when source video is missing or broken."""
    temp_path = output_path.parent / f"temp_fallback_{output_path.name}"
    cmd = [
        "ffmpeg", "-y",
        "-f", "lavfi",
        "-i", f"color=c={color}:s={width}x{height}:r={target_fps}:d={duration:.6f}",
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-pix_fmt", "yuv420p",
        "-video_track_timescale", "30000",
        "-crf", "18",
        "-an",
        str(temp_path),
    ]
    try:
        subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        temp_path.replace(output_path)
        print(f"  [🎨] Generated fallback color screen ({color}, {duration:.3f}s): {output_path.name}")
        return True
    except subprocess.CalledProcessError as e:
        if temp_path.exists():
            temp_path.unlink()
        stderr = e.stderr.decode() if isinstance(e.stderr, bytes) else str(e.stderr)
        print(f"  [!] Failed to generate fallback color video: {stderr}")
        return False


def build_timeline_from_broll(broll_clips: list, total_aroll_duration: float) -> list:
    """Derive A-Roll segments from gaps between B-Roll intervals without overlaps."""
    sorted_brolls = sorted(broll_clips, key=lambda x: x["start"])
    timeline = []
    cursor = 0.0

    for broll in sorted_brolls:
        raw_start = float(broll["start"])
        raw_end = float(broll["end"])

        if raw_end <= cursor or raw_start >= total_aroll_duration:
            continue

        b_start = max(cursor, raw_start)
        b_end = min(total_aroll_duration, raw_end)

        if (b_start - cursor) > 0.01:
            timeline.append({
                "type": "A-Roll",
                "start": round(cursor, 6),
                "end": round(b_start, 6),
            })
        else:
            b_start = cursor

        timeline.append({
            "type": "B-Roll",
            "start": round(b_start, 6),
            "end": round(b_end, 6),
            "keywords": broll.get("keywords", ""),
        })

        cursor = b_end

    if (total_aroll_duration - cursor) > 0.01:
        timeline.append({
            "type": "A-Roll",
            "start": round(cursor, 6),
            "end": round(total_aroll_duration, 6),
        })

    return timeline


class VideoCutter:
    TARGET_FPS = 30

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

        print(f"[*] Starting Frame-Accurate Video Cutting for {len(md_files)} Markdown files...\n")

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
                print(f"  [!] A-Roll video not found in '{aroll_dir}' for '{md_file.name}'. Skipping.")
                continue

            # Clean stale files from previous runs
            for old_file in file_out_path.glob("*"):
                if old_file.is_file():
                    old_file.unlink()

            # Extract audio with exact 0.000s timestamp alignment
            if extract_audio:
                audio_output_path = file_out_path / f"{stem_name}.wav"
                cmd_audio = [
                    "ffmpeg", "-y",
                    "-i", str(source_aroll_video),
                    "-vn",
                    "-af", "aresample=async=1:first_pts=0",
                    "-acodec", "pcm_s16le",
                    "-ar", "44100",
                    "-ac", "2",
                    str(audio_output_path),
                ]
                try:
                    subprocess.run(cmd_audio, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
                    print(f"  [✓] Saved Audio: {file_out_path.name}/{audio_output_path.name}")
                except subprocess.CalledProcessError as e:
                    stderr = e.stderr.decode() if isinstance(e.stderr, bytes) else str(e.stderr)
                    print(f"  [!] FFmpeg audio extraction failed: {stderr}")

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

                time_match = re.search(r"\[start_time\]\s*(.*?)\s*-->\s*(.*?)\s*\[/start_time\]", clip_text)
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

                start_sec = segment["start"]
                end_sec = segment["end"]
                required_duration = round(end_sec - start_sec, 6)

                if required_duration <= 0:
                    continue

                if segment["type"] == "A-Roll":
                    print(f"  [✂] Precise Cutting A-Roll #{idx}: [{start_sec:.3f}s -> {end_sec:.3f}s | {required_duration:.3f}s]...")
                    cmd = _build_cut_command(
                        source=str(source_aroll_video),
                        start_sec=start_sec,
                        duration=required_duration,
                        output=str(temp_clip_path),
                        loop_input=False,
                        target_fps=cls.TARGET_FPS,
                    )
                    try:
                        subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
                        if get_video_duration(str(temp_clip_path)) > 0:
                            temp_clip_path.replace(output_clip_path)
                            print(f"  [✓] Saved A-Roll: {file_out_path.name}/{output_clip_path.name}")
                        else:
                            raise ValueError("Generated A-Roll clip has invalid duration.")
                    except (subprocess.CalledProcessError, ValueError) as e:
                        print(f"  [!] A-Roll #{idx} failed ({e}). Using fallback color screen...")
                        if temp_clip_path.exists():
                            temp_clip_path.unlink()
                        create_fallback_color_video(output_clip_path, required_duration, fallback_color, width, height, cls.TARGET_FPS)

                elif segment["type"] == "B-Roll":
                    keywords = segment["keywords"]
                    source_broll_video = broll_path / f"{keywords}.mp4"

                    if not source_broll_video.exists():
                        print(f"  [!] B-Roll video not found for '{keywords}'. Using fallback...")
                        create_fallback_color_video(output_clip_path, required_duration, fallback_color, width, height, cls.TARGET_FPS)
                        continue

                    total_duration = get_video_duration(str(source_broll_video))
                    if total_duration <= 0:
                        print(f"  [!] Corrupted B-Roll video: {source_broll_video.name}. Using fallback...")
                        create_fallback_color_video(output_clip_path, required_duration, fallback_color, width, height, cls.TARGET_FPS)
                        continue

                    if total_duration > required_duration:
                        max_start = total_duration - required_duration
                        random_start = round(random.uniform(0, max_start), 6)
                        loop_needed = False
                    else:
                        # Loop short B-Roll so required_duration never shrinks
                        random_start = 0.0
                        loop_needed = True

                    print(f"  [🎲] Precise Cutting B-Roll #{idx}: '{keywords}' (Duration: {required_duration:.3f}s, loop={loop_needed})...")
                    cmd = _build_cut_command(
                        source=str(source_broll_video),
                        start_sec=random_start,
                        duration=required_duration,
                        output=str(temp_clip_path),
                        loop_input=loop_needed,
                        target_fps=cls.TARGET_FPS,
                    )
                    try:
                        subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
                        if get_video_duration(str(temp_clip_path)) > 0:
                            temp_clip_path.replace(output_clip_path)
                            print(f"  [✓] Saved B-Roll: {file_out_path.name}/{output_clip_path.name}")
                        else:
                            raise ValueError("Generated B-Roll clip has invalid duration.")
                    except (subprocess.CalledProcessError, ValueError) as e:
                        print(f"  [!] B-Roll #{idx} failed ({e}). Using fallback...")
                        if temp_clip_path.exists():
                            temp_clip_path.unlink()
                        create_fallback_color_video(output_clip_path, required_duration, fallback_color, width, height, cls.TARGET_FPS)

            print("-" * 40)