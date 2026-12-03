import os
import glob
import subprocess
import tempfile
from datetime import timedelta
from typing import Optional, List
from groq import Groq
from dotenv import load_dotenv

load_dotenv()


def format_timestamp(seconds: float) -> str:
    """Convert float seconds into standard SRT timestamp format (HH:MM:SS,mmm)."""
    td = timedelta(seconds=seconds)
    total_seconds = int(td.total_seconds())
    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60
    secs = total_seconds % 60
    milliseconds = int((seconds - int(seconds)) * 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{milliseconds:03d}"


def get_audio_duration(audio_path: str) -> float:
    """Get exact duration of an audio file in seconds using ffprobe."""
    command = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        audio_path
    ]
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        return float(result.stdout.strip())
    except ValueError:
        return 0.0


def extract_and_split_audio(media_path: str, temp_dir: str, segment_seconds: int = 600) -> List[str]:
    """
    Extract compressed MP3 audio (16kHz, mono, 64kbps) and split it into chunks.
    600 seconds = 10 minutes (~4.8 MB per chunk), well below Groq's 25MB limit.
    """
    output_pattern = os.path.join(temp_dir, "chunk_%03d.mp3")
    command = [
        "ffmpeg",
        "-y",
        "-i", media_path,
        "-vn",
        "-ar", "16000",
        "-ac", "1",
        "-b:a", "64k",          # ضغط ممتاز للكلام يقلل الحجم بنسبة ~80%
        "-f", "segment",
        "-segment_time", str(segment_seconds),
        output_pattern
    ]

    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if result.returncode != 0:
        print(f"[ERROR] FFmpeg failed: {result.stderr}")
        return []

    return sorted(glob.glob(os.path.join(temp_dir, "chunk_*.mp3")))


def generate_txt_from_srt(srt_path: str, txt_path: str) -> bool:
    """Generate TXT file from an existing SRT file without calling the API."""
    try:
        if not os.path.exists(srt_path):
            return False
        with open(srt_path, "r", encoding="utf-8") as srt_file, \
             open(txt_path, "w", encoding="utf-8") as txt_file:
            blocks = srt_file.read().strip().split("\n\n")
            for block in blocks:
                lines = block.split("\n")
                if len(lines) >= 3:
                    txt_file.write(f"[{lines[1]}]\n")
                    txt_file.write(f"{' '.join(lines[2:])}\n\n")
        return True
    except Exception as e:
        print(f"[WARNING] Could not generate TXT from SRT: {str(e)}")
        return False


def transcribe_media_folder_groq(
    target_directory: str,
    output_dir: Optional[str] = None,
    model_name: str = "whisper-large-v3-turbo",
    skip_existing: bool = True,
    chunk_size: Optional[int] = 5,
    api_key: Optional[str] = None,
    generate_txt: bool = True,
    segment_minutes: int = 10  # مدة كل جزء بالدقائق (10 دقائق = ~4.8 ميجابايت)
) -> None:
    key = api_key or os.getenv("GROQ_API_KEY")
    if not key:
        print("[ERROR] Groq API Key not found.")
        return

    client = Groq(api_key=key)
    output_dir = output_dir or target_directory

    if not os.path.exists(target_directory):
        print(f"[ERROR] Target directory '{target_directory}' does not exist.")
        return

    os.makedirs(output_dir, exist_ok=True)
    supported_extensions = (".mp4", ".mkv", ".avi", ".mov", ".webm", ".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac")
    media_files = [f for f in os.listdir(target_directory) if f.lower().endswith(supported_extensions)]

    if not media_files:
        print(f"[INFO] No supported media files found in '{target_directory}'.")
        return

    print(f"[INFO] Found {len(media_files)} media file(s) to process.")

    for index, file_name in enumerate(media_files, start=1):
        file_stem, _ = os.path.splitext(file_name)
        media_path = os.path.join(target_directory, file_name)
        srt_output_path = os.path.join(output_dir, f"{file_stem}.srt")
        txt_output_path = os.path.join(output_dir, f"{file_stem}.txt")
        vtt_output_path = os.path.join(output_dir, f"{file_stem}.vtt")

        # التحقق مما إذا كان أي من ملفات التفريغ موجوداً مسبقاً
        existing_transcripts = [
            p for p in (srt_output_path, txt_output_path, vtt_output_path)
            if os.path.exists(p)
        ]

        if skip_existing and existing_transcripts:
            # إذا كان generate_txt مفعلاً وملف txt غير موجود، لكن srt موجود، نولده محلياً
            if generate_txt and not os.path.exists(txt_output_path) and os.path.exists(srt_output_path):
                generate_txt_from_srt(srt_output_path, txt_output_path)
            else:
                found_exts = ", ".join(os.path.splitext(p)[1] for p in existing_transcripts)
                print(f"[SKIP] Transcript ({found_exts}) already exists for: {file_name}")
            continue

        print(f"\n[{index}/{len(media_files)}] Processing file: {file_name}")

        with tempfile.TemporaryDirectory() as temp_dir:
            print("[INFO] Extracting and splitting audio into chunks...")
            audio_chunks = extract_and_split_audio(media_path, temp_dir, segment_seconds=segment_minutes * 60)

            if not audio_chunks:
                continue

            print(f"[INFO] Split into {len(audio_chunks)} chunk(s).")
            all_words = []
            time_offset = 0.0  # لتتبع الوقت التراكمي للأجزاء

            try:
                for chunk_idx, chunk_path in enumerate(audio_chunks, start=1):
                    chunk_size_mb = os.path.getsize(chunk_path) / (1024 * 1024)
                    print(f"  -> Transcribing chunk {chunk_idx}/{len(audio_chunks)} ({chunk_size_mb:.2f} MB)...")

                    with open(chunk_path, "rb") as file_obj:
                        response = client.audio.transcriptions.create(
                            file=(os.path.basename(chunk_path), file_obj.read()),
                            model=model_name,
                            response_format="verbose_json",
                            timestamp_granularities=["word"],
                            prompt="اكتب التفريغ بالعامية بالضبط كما ينطق المتحدث دون تحويل للفصحى."
                        )

                    words = getattr(response, "words", None) or []
                    for w in words:
                        w_dict = w if isinstance(w, dict) else {
                            "word": getattr(w, "word", ""),
                            "start": getattr(w, "start", 0.0),
                            "end": getattr(w, "end", 0.0)
                        }
                        # إضافة الإزاحة الزمنية للجزء الحالي
                        w_dict["start"] = float(w_dict.get("start") or 0.0) + time_offset
                        w_dict["end"] = float(w_dict.get("end") or 0.0) + time_offset
                        all_words.append(w_dict)

                    # تحديث الإزاحة الزمنية بالمدة الفعلية للجزء الحالي
                    time_offset += get_audio_duration(chunk_path)

                if not all_words:
                    print(f"[WARNING] No words transcribed for {file_name}")
                    continue

                # تجميع الكلمات وكتابة الملفات
                word_groups = (
                    [all_words[i:i + chunk_size] for i in range(0, len(all_words), chunk_size)]
                    if chunk_size and chunk_size > 0 else [all_words]
                )

                with open(srt_output_path, "w", encoding="utf-8") as srt_file:
                    txt_file = open(txt_output_path, "w", encoding="utf-8") if generate_txt else None
                    try:
                        srt_counter = 1
                        for group in word_groups:
                            if not group:
                                continue
                            text = " ".join(w["word"].strip() for w in group if w.get("word", "").strip())
                            if not text:
                                continue

                            start_str = format_timestamp(group[0]["start"])
                            end_str = format_timestamp(group[-1]["end"])

                            srt_file.write(f"{srt_counter}\n{start_str} --> {end_str}\n{text}\n\n")
                            if txt_file:
                                txt_file.write(f"[{start_str} --> {end_str}]\n{text}\n\n")
                            srt_counter += 1
                    finally:
                        if txt_file:
                            txt_file.close()

                print(f"[SUCCESS] Saved SRT: {srt_output_path}")
                if generate_txt:
                    print(f"[SUCCESS] Saved TXT: {txt_output_path}")

            except Exception as e:
                print(f"[ERROR] Error processing '{file_name}': {str(e)}")


if __name__ == "__main__":
    transcribe_media_folder_groq(
        target_directory="./my_media_folder",
        output_dir="./output_results",
        model_name="whisper-large-v3-turbo",
        skip_existing=True,
        chunk_size=5,
        generate_txt=True,
        segment_minutes=10  # كل مرحلة 10 دقائق (~4.8 MB)
    )