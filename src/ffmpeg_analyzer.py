import os
import re
import subprocess
import sys


def log_info(message):
    """Print an informational message immediately to stdout."""
    print(f"[INFO] {message}", flush=True)


def log_warn(message):
    """Print a warning message immediately to stdout."""
    print(f"[WARN] {message}", flush=True)


def log_error(message):
    """Print an error message immediately to stderr."""
    print(f"[ERROR] {message}", file=sys.stderr, flush=True)


def run_command(cmd, timeout_sec=180):
    """Execute an external CLI command safely and return (combined_output, return_code)."""
    if not isinstance(cmd, (list, tuple)) or not cmd:
        log_error("Invalid command passed to run_command: command must be a non-empty list.")
        return "Invalid command", 2

    try:
        # Step 1: Run the external binary with a strict timeout so hanging processes do not block CI.
        result = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            check=False,
        )
        # Step 2: Combine stderr and stdout because tools like ffmpeg write diagnostics to stderr.
        combined_output = (result.stderr or "") + (result.stdout or "")
        return combined_output, result.returncode
    except subprocess.TimeoutExpired as exc:
        msg = f"Command timed out after {timeout_sec}s: {' '.join(str(x) for x in cmd)}"
        log_error(msg)
        partial = (exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or ""))
        return partial + "\n" + msg, 124
    except FileNotFoundError as exc:
        msg = f"Executable not found for command '{cmd[0]}': {exc}"
        log_error(msg)
        return msg, 127
    except OSError as exc:
        msg = f"OS error running command '{cmd[0]}': {exc}"
        log_error(msg)
        return msg, 1


def get_audio_duration(audio_path):
    """Return audio duration in seconds using ffprobe, or 0.0 on failure."""
    if not os.path.isfile(audio_path):
        log_error(f"Audio file does not exist for duration check: {audio_path}")
        return 0.0

    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        audio_path,
    ]
    output, code = run_command(cmd, timeout_sec=60)
    if code != 0:
        log_error(f"ffprobe failed (code={code}) on '{audio_path}': {output.strip()}")
        return 0.0

    try:
        duration = float(output.strip())
        if duration <= 0.0:
            log_warn(f"ffprobe returned non-positive duration ({duration}) for '{audio_path}'.")
            return 0.0
        return duration
    except ValueError as exc:
        log_error(f"Could not parse ffprobe duration '{output.strip()}': {exc}")
        return 0.0


def parse_silence_durations(ffmpeg_output):
    """Extract and sum all silence_duration values from ffmpeg silencedetect output."""
    total_silence = 0.0
    for match in re.findall(r"silence_duration:\s*([-\d\.]+)", ffmpeg_output):
        try:
            val = float(match)
            if val >= 0.0:
                total_silence += val
        except ValueError:
            log_warn(f"Skipping unparseable silence_duration value: '{match}'")
    return round(total_silence, 2)


def analyze_audio_window(audio_path, global_mean_db, start_sec=None, end_sec=None):
    """Analyze full audio or a [start_sec, end_sec] window for mean volume and silence."""
    fallback = {
        "mean_db": -50.0,
        "silence_sec": 0.0,
        "status": "Unknown",
        "score": 1.0,
        "error": True,
    }

    if not os.path.isfile(audio_path):
        log_error(f"Audio file missing during analysis: {audio_path}")
        return fallback

    # Step 1: Build ffmpeg command with optional seek/end window before input for faster seeking.
    cmd = ["ffmpeg"]
    if start_sec is not None:
        cmd.extend(["-ss", f"{max(0.0, float(start_sec)):.3f}"])
    if end_sec is not None:
        cmd.extend(["-to", f"{max(0.0, float(end_sec)):.3f}"])
    cmd.extend([
        "-i",
        audio_path,
        "-af",
        "volumedetect,silencedetect=n=-45dB:d=0.3",
        "-f",
        "null",
        "-",
    ])

    # Step 2: Execute ffmpeg and capture both volume and silence metrics.
    output, code = run_command(cmd, timeout_sec=180)
    if code != 0:
        log_error(
            f"ffmpeg audio analysis failed (code={code}, window={start_sec}..{end_sec}): "
            f"{output.strip()[-400:]}"
        )
        return fallback

    # Step 3: Parse mean_volume and compute relative status and score.
    vol_match = re.search(r"mean_volume:\s*([-\d\.]+)\s*dB", output)
    if not vol_match:
        log_warn(f"mean_volume not found in ffmpeg output (window={start_sec}..{end_sec}); using -50.0 dB.")
        mean_db = -50.0
    else:
        try:
            mean_db = float(vol_match.group(1))
        except ValueError:
            log_warn(f"Invalid mean_volume value '{vol_match.group(1)}'; using -50.0 dB.")
            mean_db = -50.0

    silence_sec = parse_silence_durations(output)
    status = "Above Average" if mean_db > global_mean_db else "Below Average"
    score = round(max(1.0, min(10.0, (mean_db + 50.0) / 5.0)), 1)

    return {
        "mean_db": mean_db,
        "silence_sec": silence_sec,
        "status": status,
        "score": score,
        "error": False,
    }


def parse_srt_time_to_sec(timestamp_str):
    """Convert HH:MM:SS[,mmm] timestamp to seconds; raise ValueError on invalid format."""
    if not isinstance(timestamp_str, str) or not timestamp_str.strip():
        raise ValueError("Empty timestamp")

    cleaned = timestamp_str.strip().replace(".", ",")
    parts = cleaned.split(":")
    if len(parts) != 3:
        raise ValueError(f"Expected HH:MM:SS[,mmm] format, got '{timestamp_str}'")

    hours_str, minutes_str, sec_millis_str = parts
    if "," in sec_millis_str:
        seconds_str, millis_str = sec_millis_str.split(",", 1)
    else:
        seconds_str, millis_str = sec_millis_str, "0"

    hours = int(hours_str)
    minutes = int(minutes_str)
    seconds = int(seconds_str)
    millis = int(millis_str.ljust(3, "0")[:3])

    if minutes < 0 or minutes >= 60 or seconds < 0 or seconds >= 60 or hours < 0:
        raise ValueError(f"Out-of-range time components in '{timestamp_str}'")

    return hours * 3600.0 + minutes * 60.0 + seconds + millis / 1000.0


def format_sec_to_srt_time(total_seconds):
    """Convert non-negative seconds into HH:MM:SS,mmm SRT timestamp format."""
    clamped = max(0.0, float(total_seconds))
    hours = int(clamped // 3600)
    minutes = int((clamped % 3600) // 60)
    seconds = int(clamped % 60)
    millis = int(round((clamped - int(clamped)) * 1000))
    if millis >= 1000:
        seconds += 1
        millis = 0
    if seconds >= 60:
        minutes += 1
        seconds = 0
    if minutes >= 60:
        hours += 1
        minutes = 0
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def extract_srt_entries(srt_text):
    """Parse SRT/TXT timestamp blocks into (start_sec, end_sec, text) tuples."""
    if not srt_text or not srt_text.strip():
        log_warn("Subtitle content is empty; no entries extracted.")
        return []

    pattern = re.compile(
        r"(?:\d+\s*\n)?(\d{1,2}:\d{2}:\d{2}(?:[,\.]\d{1,3})?)\s*-->\s*(\d{1,2}:\d{2}:\d{2}(?:[,\.]\d{1,3})?)\s*\n(.*?)(?=\n\s*\n|\Z)",
        re.DOTALL,
    )
    entries = []
    skipped_count = 0

    for start_str, end_str, body in pattern.findall(srt_text):
        try:
            start_sec = parse_srt_time_to_sec(start_str)
            end_sec = parse_srt_time_to_sec(end_str)
            if end_sec < start_sec:
                log_warn(f"Subtitle end time ({end_str}) earlier than start time ({start_str}); skipping.")
                skipped_count += 1
                continue
            entries.append((start_sec, end_sec, body.strip()))
        except ValueError as exc:
            log_warn(f"Skipping malformed subtitle timestamp '{start_str} --> {end_str}': {exc}")
            skipped_count += 1

    if skipped_count > 0:
        log_warn(f"Skipped {skipped_count} malformed subtitle block(s).")
    log_info(f"Extracted {len(entries)} valid subtitle entry/entries.")
    return entries


def deduplicate_rolling_lines(lines):
    """Remove punctuation-only lines and rolling duplicate prefixes."""
    cleaned = []
    for line in lines:
        text = line.strip()
        if not text or re.fullmatch(r"[\W_]+", text):
            continue
        if cleaned and text in cleaned[-1]:
            continue
        if cleaned and text.startswith(cleaned[-1]):
            cleaned[-1] = text
            continue
        cleaned.append(text)
    return cleaned


def build_inline_chunk_srt(entries, total_duration, audio_path, global_mean_db, chunk_duration):
    """Build annotated SRT blocks per time window with progress and error tracking."""
    blocks = []
    block_index = 1
    start_time = 0.0
    chunk_number = 1
    error_chunks = 0

    estimated_chunks = max(1, int((total_duration + chunk_duration - 1) // chunk_duration))
    log_info(f"Total duration: {total_duration:.2f}s | Estimated chunks: {estimated_chunks}")

    while start_time < total_duration:
        end_time = min(start_time + chunk_duration, total_duration)
        log_info(
            f"Processing chunk {chunk_number}/{estimated_chunks} "
            f"[{start_time:.1f}s -> {end_time:.1f}s]..."
        )

        metrics = analyze_audio_window(audio_path, global_mean_db, start_time, end_time)
        if metrics.get("error"):
            error_chunks += 1
            log_warn(f"Chunk {chunk_number} encountered an audio analysis error; fallback metrics applied.")

        matching_lines = deduplicate_rolling_lines(
            [text for s_sec, _, text in entries if start_time <= s_sec < end_time and text]
        )
        spoken_preview = (
            " / ".join(matching_lines) if matching_lines else "[No subtitle lines in this window]"
        )

        start_srt = format_sec_to_srt_time(start_time)
        end_srt = format_sec_to_srt_time(end_time)

        analysis_note = (
            f"[Chunk {chunk_number} | {metrics['mean_db']} dB | {metrics['status']} "
            f"| Score {metrics['score']}/10 | Silence {metrics['silence_sec']}s]\n"
            f"{spoken_preview}"
        )

        blocks.append(f"{block_index}\n{start_srt} --> {end_srt}\n{analysis_note}\n")
        block_index += 1
        chunk_number += 1
        start_time = end_time

    if error_chunks > 0:
        log_warn(f"Completed chunk loop with {error_chunks} errored chunk(s).")
    return "\n".join(blocks).strip() + "\n"


def find_media_and_subtitle(input_folder):
    """Locate first supported media file and prioritize .txt over .srt inside input_folder."""
    if not os.path.isdir(input_folder):
        log_error(f"Input folder does not exist or is not a directory: '{input_folder}'")
        return None, None

    try:
        files = sorted(os.listdir(input_folder))
    except OSError as exc:
        log_error(f"Cannot list input folder '{input_folder}': {exc}")
        return None, None

    media_exts = (".mp4", ".mkv", ".avi", ".mov", ".mp3", ".wav", ".m4a", ".aac")

    media_file = next(
        (
            os.path.join(input_folder, f)
            for f in files
            if f.lower().endswith(media_exts) and os.path.isfile(os.path.join(input_folder, f))
        ),
        None,
    )

    txt_files = [
        os.path.join(input_folder, f)
        for f in files
        if f.lower().endswith(".txt") and os.path.isfile(os.path.join(input_folder, f))
    ]
    srt_files = [
        os.path.join(input_folder, f)
        for f in files
        if f.lower().endswith(".srt") and os.path.isfile(os.path.join(input_folder, f))
    ]
    sub_file = txt_files[0] if txt_files else (srt_files[0] if srt_files else None)

    if not media_file:
        log_error(f"No supported media file found in '{input_folder}'.")
    if not sub_file:
        log_error(f"No supported subtitle file (.txt/.srt) found in '{input_folder}'.")

    return media_file, sub_file


def cleanup_temp_file(file_path):
    """Safely remove temporary file if it exists."""
    if not file_path or not os.path.exists(file_path):
        return
    try:
        os.remove(file_path)
        log_info(f"Removed temporary file: {file_path}")
    except OSError as exc:
        log_warn(f"Could not remove temporary file '{file_path}': {exc}")


def process_clipper_data(input_folder, output_file_path, mode="chunk", chunk_duration=60):
    """Validate inputs, extract normalized audio, analyze chunks, and write output SRT."""
    # Step 1: Check if a valid non-empty output already exists to avoid redundant work.
    if os.path.exists(output_file_path):
        if os.path.isdir(output_file_path):
            log_error(f"Output path points to a directory, not a file: '{output_file_path}'")
            return
        if os.path.getsize(output_file_path) > 0:
            log_info(f"Output file '{output_file_path}' already exists and is non-empty. Skipping.")
            return

    if not isinstance(chunk_duration, (int, float)) or chunk_duration <= 0:
        log_error(f"Invalid chunk_duration '{chunk_duration}': must be greater than 0.")
        return

    # Step 2: Locate input media and subtitle files before creating any temporary files.
    media_file, sub_file = find_media_and_subtitle(input_folder)
    if not media_file or not sub_file:
        return

    log_info(f"Selected media file: {media_file}")
    log_info(f"Selected subtitle file: {sub_file}")

    temp_audio = os.path.join(input_folder, "temp_extracted_audio.wav")
    cleanup_temp_file(temp_audio)

    try:
        # Step 3: Extract normalized mono 16kHz PCM WAV audio for consistent analysis.
        log_info("Extracting normalized WAV audio track...")
        extract_out, extract_code = run_command(
            [
                "ffmpeg",
                "-y",
                "-i",
                media_file,
                "-vn",
                "-acodec",
                "pcm_s16le",
                "-ar",
                "16000",
                "-ac",
                "1",
                temp_audio,
            ],
            timeout_sec=300,
        )
        if extract_code != 0 or not os.path.isfile(temp_audio) or os.path.getsize(temp_audio) == 0:
            log_error(
                f"Failed to extract valid audio track (code={extract_code}): "
                f"{extract_out.strip()[-500:]}"
            )
            return

        # Step 4: Measure global mean volume as the baseline for chunk comparisons.
        global_metrics = analyze_audio_window(temp_audio, -20.0)
        if global_metrics.get("error"):
            log_warn("Global audio analysis failed; proceeding with default baseline -20.0 dB.")
        global_mean_db = global_metrics["mean_db"]
        log_info(f"Global audio mean volume: {global_mean_db} dB")

        # Step 5: Read subtitle file safely with explicit encoding/IO error handling.
        try:
            with open(sub_file, "r", encoding="utf-8", errors="replace") as f:
                content = f.read().replace("\r\n", "\n")
        except OSError as exc:
            log_error(f"Failed reading subtitle file '{sub_file}': {exc}")
            return

        # Step 6: Build final output according to requested mode.
        if mode == "chunk":
            total_duration = get_audio_duration(temp_audio)
            if total_duration <= 0.0:
                log_error("Could not determine valid audio duration; aborting chunk processing.")
                return

            entries = extract_srt_entries(content)
            final_output = build_inline_chunk_srt(
                entries, total_duration, temp_audio, global_mean_db, chunk_duration
            )
        else:
            log_warn(f"Unsupported mode '{mode}'; writing raw subtitle content without chunk analysis.")
            final_output = content

        # Step 7: Ensure output directory exists and write final result atomically-safe.
        out_dir = os.path.dirname(os.path.abspath(output_file_path))
        try:
            os.makedirs(out_dir, exist_ok=True)
            with open(output_file_path, "w", encoding="utf-8") as f:
                f.write(final_output)
        except OSError as exc:
            log_error(f"Failed writing output file '{output_file_path}': {exc}")
            return

        log_info(f"Successfully generated output file: {output_file_path}")
    finally:
        # Step 8: Always clean up temporary WAV audio to free runner disk space.
        cleanup_temp_file(temp_audio)


if __name__ == "__main__":
    input_directory = "./my_media_folder"
    output_srt = "./output_results/analyzed_subtitles.srt"
    process_clipper_data(input_directory, output_srt, mode="chunk", chunk_duration=120)