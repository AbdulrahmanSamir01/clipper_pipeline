"""
media_downloader.py
===================
Download media and subtitles from YouTube URLs using yt-dlp.
Each helper function handles a single responsibility with clean error handling.
Subtitle download is strictly best-effort and never blocks media completion.
"""

import glob
import json
import os
import random
import re
import shutil
import time

import yt_dlp

MEDIA_EXTENSIONS = (".mp3", ".wav", ".m4a", ".mp4", ".mkv", ".webm")
SUBTITLE_EXTENSIONS = (".srt", ".vtt")
DEFAULT_DENO_PATH = "/home/codespace/.deno/deno"
DEFAULT_MIN_SPEED_BYTES_PER_SEC = 1_000_000  # ~1 MB/s
DEFAULT_SLOW_DURATION_SEC = 30.0


class SlowProxyError(Exception):
    """Raised when download speed stays below threshold for the configured duration."""


# ======================================================================
# File & Input Helpers
# ======================================================================
def _get_url_from_md(md_file_path: str) -> str:
    """Read the YouTube URL placed between [target_url] tags in a Markdown file."""
    if not md_file_path or not os.path.exists(md_file_path):
        raise FileNotFoundError(f"Markdown file not found: {md_file_path}")

    with open(md_file_path, "r", encoding="utf-8") as f:
        content = f.read()

    match = re.search(r"\[target_url\]\s*(https?://[^\s]+)\s*\[target_url/\]", content)
    if not match:
        raise ValueError(f"Could not find a valid URL between [target_url] tags in {md_file_path}")

    return match.group(1).strip()


def _get_dimensions_from_json(config_json_path: str) -> tuple[int, int]:
    """Load target width and height from JSON config with safe defaults."""
    if config_json_path and os.path.exists(config_json_path):
        try:
            with open(config_json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            width = int(data.get("target_width", 1080))
            height = int(data.get("target_height", 1920))
            print(f"[*] Loaded target dimensions: {width}x{height}")
            return width, height
        except (OSError, ValueError, TypeError) as exc:
            print(f"[-] Error reading config JSON: {exc}, using 1080x1920")

    return 1080, 1920


def _save_completed_url(url: str, done_urls_path: str) -> None:
    """Append a completed URL to the tracking file if it is not already recorded."""
    if not done_urls_path or not url:
        return

    try:
        parent_dir = os.path.dirname(os.path.abspath(done_urls_path))
        os.makedirs(parent_dir, exist_ok=True)

        existing = set()
        if os.path.exists(done_urls_path):
            with open(done_urls_path, "r", encoding="utf-8") as f:
                existing = {line.strip() for line in f if line.strip()}

        if url not in existing:
            with open(done_urls_path, "a", encoding="utf-8") as f:
                f.write(url + "\n")
            print(f"[*] Saved completed URL: {url}")
    except OSError as exc:
        print(f"[-] Failed to save completed URL '{url}': {exc}")


def _load_proxies(proxy_file: str | None) -> list[str | None]:
    """Build proxy candidate list starting with direct connection (None)."""
    proxies: list[str | None] = [None]
    if not proxy_file:
        return proxies

    if not os.path.exists(proxy_file):
        print(f"[!] Proxy file not found: {proxy_file}, using direct connection only.")
        return proxies

    try:
        with open(proxy_file, "r", encoding="utf-8") as pf:
            for line in pf:
                cleaned = line.strip()
                if cleaned and not cleaned.startswith("#"):
                    proxies.append(cleaned)
    except OSError as exc:
        print(f"[-] Failed to read proxy file '{proxy_file}': {exc}")

    return proxies


def _load_cookie_files(cookies_dir: str | None) -> list[str | None]:
    """Collect cookie text files from a directory or single path, falling back to [None]."""
    if not cookies_dir:
        return [None]

    try:
        if os.path.isdir(cookies_dir):
            files = sorted(glob.glob(os.path.join(cookies_dir, "*.txt")))
            return files if files else [None]
        if os.path.exists(cookies_dir):
            return [cookies_dir]
    except OSError as exc:
        print(f"[-] Failed to read cookies path '{cookies_dir}': {exc}")

    return [None]


# ======================================================================
# Skip, File Discovery & Proxy Queue Helpers
# ======================================================================
def _find_existing_output(output_dir: str) -> tuple[str | None, str | None]:
    """Find the first existing media file and text transcript inside output_dir."""
    if not os.path.isdir(output_dir):
        return None, None

    existing_media = None
    existing_txt = None

    try:
        for fname in sorted(os.listdir(output_dir)):
            full_path = os.path.join(output_dir, fname)
            if not os.path.isfile(full_path):
                continue
            low = fname.lower()
            if low.endswith(MEDIA_EXTENSIONS) and not existing_media:
                existing_media = full_path
            elif low.endswith(".txt") and not existing_txt:
                existing_txt = full_path
    except OSError as exc:
        print(f"[-] Error scanning output directory '{output_dir}': {exc}")

    return existing_media, existing_txt


def _has_matching_transcript(media_path: str, txt_path: str | None) -> bool:
    """Check whether a transcript file shares the same base name as the media file."""
    if not media_path or not txt_path:
        return False
    media_base = os.path.splitext(os.path.basename(media_path))[0]
    txt_base = os.path.splitext(os.path.basename(txt_path))[0]
    return media_base == txt_base


def _find_downloaded_subtitle(media_path: str | None, output_dir: str) -> str | None:
    """Locate a downloaded .srt or .vtt subtitle matching media_path, preferring Arabic."""
    if not media_path or not os.path.isdir(output_dir):
        return None

    base = os.path.splitext(os.path.basename(media_path))[0]
    candidates: list[str] = []

    try:
        for fname in sorted(os.listdir(output_dir)):
            if fname.startswith(base) and fname.lower().endswith(SUBTITLE_EXTENSIONS):
                candidates.append(os.path.join(output_dir, fname))
    except OSError as exc:
        print(f"[-] Error searching subtitles in '{output_dir}': {exc}")
        return None

    if not candidates:
        return None

    for candidate in candidates:
        if ".ar." in os.path.basename(candidate).lower():
            return candidate

    return candidates[0]


def _demote_proxy_to_end(proxy_queue: list[str | None], proxy: str | None, label: str) -> None:
    """Move a slow proxy to the back of the queue so faster candidates are tried next."""
    if proxy in proxy_queue and len(proxy_queue) > 1:
        proxy_queue.remove(proxy)
        proxy_queue.append(proxy)
        print(f"[*] Moved slow proxy to end of queue: {label}")


# ======================================================================
# Speed Monitor (progress_hook)
# ======================================================================
def _extract_speed_bytes(status: dict) -> float | None:
    """Extract current transfer speed in bytes/sec from yt-dlp progress status."""
    speed = status.get("speed")
    if isinstance(speed, (int, float)) and speed > 0:
        return float(speed)

    elapsed = status.get("elapsed")
    downloaded = status.get("downloaded_bytes")
    if isinstance(elapsed, (int, float)) and elapsed > 0 and isinstance(downloaded, (int, float)):
        return float(downloaded) / float(elapsed)

    return None


def _update_slow_timer(
    slow_since: float | None,
    speed_bps: float | None,
    min_speed_bps: float,
    now: float,
) -> float | None:
    """Track continuous duration where speed stays below min_speed_bps."""
    if speed_bps is None:
        return slow_since
    if speed_bps < min_speed_bps:
        return now if slow_since is None else slow_since
    return None


def _create_speed_guard_hook(
    proxy_label: str,
    min_speed_bps: float = DEFAULT_MIN_SPEED_BYTES_PER_SEC,
    slow_duration_sec: float = DEFAULT_SLOW_DURATION_SEC,
):
    """Build a yt-dlp progress_hook that raises SlowProxyError on sustained low speed."""
    state: dict[str, float | None] = {"slow_since": None, "last_log": 0.0}

    def _hook(status: dict) -> None:
        if status.get("status") != "downloading":
            return

        now = time.monotonic()
        speed_bps = _extract_speed_bytes(status)
        state["slow_since"] = _update_slow_timer(
            slow_since=state["slow_since"],
            speed_bps=speed_bps,
            min_speed_bps=min_speed_bps,
            now=now,
        )

        if state["slow_since"] is None:
            return

        elapsed_slow = now - state["slow_since"]
        if now - (state["last_log"] or 0.0) >= 5.0:
            speed_kb = (speed_bps or 0.0) / 1000.0
            print(
                f"[!] Slow speed on {proxy_label}: {speed_kb:.1f} KB/s "
                f"for {elapsed_slow:.1f}s/{slow_duration_sec:.0f}s"
            )
            state["last_log"] = now

        if elapsed_slow >= slow_duration_sec:
            raise SlowProxyError(
                f"Speed stayed below {min_speed_bps / 1_000_000:.2f} MB/s for {elapsed_slow:.1f}s"
            )

    return _hook


# ======================================================================
# yt-dlp Options & Error Classification
# ======================================================================
def _build_base_ydl_options(
    output_dir: str,
    proxy: str | None,
    cookie_file: str | None,
) -> dict:
    """Assemble shared network, retry, and client options for yt-dlp."""
    opts = {
        "skip_download": False,
        "continuedl": True,
        "outtmpl": os.path.join(output_dir, "%(title)s.%(ext)s"),
        "ignoreerrors": False,
        "socket_timeout": 15,
        "retries": 3,
        "fragment_retries": 3,
        "extractor_retries": 5,
        "sleep_requests": 1.5,
        "sleep_interval": 2,
        "max_sleep_interval": 5,
        "nocheckcertificate": True,
    }

    if os.path.exists(DEFAULT_DENO_PATH):
        opts["js_runtimes"] = {"deno": {"path": DEFAULT_DENO_PATH}}

    if cookie_file and os.path.exists(cookie_file):
        opts["cookiefile"] = cookie_file

    if proxy:
        opts["proxy"] = proxy

    return opts


def _build_media_ydl_options(
    output_dir: str,
    download_mode: str,
    target_height: int,
    proxy: str | None,
    cookie_file: str | None,
    progress_hook=None,
) -> dict:
    """Build yt-dlp options dedicated exclusively to media extraction/download."""
    opts = _build_base_ydl_options(
        output_dir=output_dir,
        proxy=proxy,
        cookie_file=cookie_file,
    )
    opts["writesubtitles"] = False
    opts["writeautomaticsub"] = False

    if download_mode == "audio":
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }
        ]
    elif download_mode == "high_quality":
        opts["format"] = (
            f"bestvideo[height<={target_height}][vcodec^=av01]+bestaudio[acodec^=opus]/"
            f"bestvideo[height<={target_height}][vcodec^=vp09]+bestaudio[acodec^=opus]/"
            f"bestvideo[height<={target_height}]+bestaudio/"
            f"best[height<={target_height}]/best"
        )
        opts["merge_output_format"] = "mp4"
    elif download_mode == "low_quality":
        opts["format"] = "worstvideo+worstaudio/worst"
        opts["merge_output_format"] = "mp4"
    else:
        raise ValueError("Invalid download_mode. Use: 'audio', 'high_quality', 'low_quality'")

    if progress_hook:
        opts["progress_hooks"] = [progress_hook]

    return opts


def _build_subtitle_ydl_options(
    output_dir: str,
    proxy: str | None,
    cookie_file: str | None,
) -> dict:
    """Build yt-dlp options dedicated exclusively to optional subtitle download."""
    opts = _build_base_ydl_options(
        output_dir=output_dir,
        proxy=proxy,
        cookie_file=cookie_file,
    )
    opts.update(
        {
            "skip_download": True,
            "writesubtitles": True,
            "writeautomaticsub": True,
            "subtitleslangs": ["ar"],
            "subtitlesformat": "vtt/srt/best",
            "sleep_requests": 2,
            "sleep_subtitles": 6,
            "postprocessors": [{"key": "FFmpegSubtitlesConvertor", "format": "srt"}],
        }
    )
    return opts


def _classify_error(error_msg: str) -> str:
    """Classify yt-dlp download error into a known retry category."""
    msg = (error_msg or "").lower()
    if "429" in msg or "too many requests" in msg:
        return "rate_limit"
    if "sign in to confirm" in msg or ("bot" in msg and "confirm" in msg):
        return "bot_check"
    if "timed out" in msg or "timeout" in msg:
        return "timeout"
    if "page needs to be reloaded" in msg:
        return "page_reload"
    if "unable to download video subtitles" in msg:
        return "subtitle_error"
    return "other"


# ======================================================================
# Single Attempt & Retry Execution
# ======================================================================
def _resolve_media_output_path(prepared_path: str, download_mode: str) -> str:
    """Resolve final expected media output path based on download mode."""
    if download_mode == "audio":
        return os.path.splitext(prepared_path)[0] + ".mp3"
    return prepared_path


def _attempt_media_download(
    url: str,
    download_mode: str,
    ydl_opts: dict,
) -> str:
    """Run one yt-dlp media download pass and return the media file path."""
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info_dict = ydl.extract_info(url, download=True)
        if not info_dict:
            raise RuntimeError("yt-dlp returned empty metadata.")
        prepared_path = ydl.prepare_filename(info_dict)

    return _resolve_media_output_path(prepared_path=prepared_path, download_mode=download_mode)


def _download_subtitles_safely(
    url: str,
    media_path: str,
    output_dir: str,
    proxy: str | None,
    cookie_file: str | None,
    fallback_proxies: list[str | None] | None = None,
    fallback_cookies: list[str | None] | None = None,
    max_sub_retries: int = 2,
    max_total_sub_attempts: int = 4,
) -> str | None:
    """
    Attempt subtitle download independently without ever failing or blocking media.
    Returns the subtitle path if downloaded, otherwise None.
    """
    try:
        time.sleep(3)

        proxy_candidates = [proxy] + [p for p in (fallback_proxies or []) if p != proxy]
        cookie_candidates = [cookie_file] + [c for c in (fallback_cookies or []) if c != cookie_file]
        attempts_used = 0

        for cand_proxy in proxy_candidates:
            for cand_cookie in cookie_candidates:
                sub_opts = _build_subtitle_ydl_options(
                    output_dir=output_dir,
                    proxy=cand_proxy,
                    cookie_file=cand_cookie,
                )
                for retry_idx in range(max_sub_retries):
                    if attempts_used >= max_total_sub_attempts:
                        print("[!] Subtitle attempt budget reached; continuing with media.")
                        return _find_downloaded_subtitle(media_path, output_dir)

                    attempts_used += 1
                    try:
                        with yt_dlp.YoutubeDL(sub_opts) as ydl:
                            ydl.extract_info(url, download=True)

                        subtitle_path = _find_downloaded_subtitle(media_path, output_dir)
                        if subtitle_path:
                            print(f"[+] Subtitle: {os.path.basename(subtitle_path)}")
                            return subtitle_path

                        print("[!] No subtitle available for this video; continuing with media.")
                        return None
                    except Exception as exc:
                        err_type = _classify_error(str(exc))
                        print(
                            f"[!] Subtitle fetch failed "
                            f"(attempt {attempts_used}/{max_total_sub_attempts}) [{err_type}]: {exc}"
                        )
                        if err_type == "rate_limit" and retry_idx < max_sub_retries - 1:
                            wait = (retry_idx + 1) * 6 + random.uniform(1, 3)
                            print(f"[*] Subtitle 429 rate limit -> waiting {wait:.1f}s...")
                            time.sleep(wait)
                        else:
                            break
    except Exception as exc:
        print(f"[!] Unexpected subtitle error ignored; continuing with media: {exc}")

    subtitle_path = _find_downloaded_subtitle(media_path, output_dir)
    if subtitle_path:
        print(f"[+] Subtitle recovered: {os.path.basename(subtitle_path)}")
        return subtitle_path

    print("[!] Subtitle download failed or unavailable; continuing with media.")
    return None


def _handle_slow_proxy(
    exc: SlowProxyError,
    proxy_queue: list[str | None],
    current_proxy: str | None,
    proxy_label: str,
) -> None:
    """Handle sustained low speed by aborting current attempt and rotating proxy."""
    print(f"[!] Slow proxy detected on {proxy_label}: {exc}")
    print("[*] Stopping current attempt and switching proxy to resume partial download...")
    _demote_proxy_to_end(proxy_queue=proxy_queue, proxy=current_proxy, label=proxy_label)


def _handle_download_error(
    exc: Exception,
    retry_round: int,
    max_retries_per_combo: int,
    delay_between_attempts: int,
) -> tuple[bool, bool]:
    """Handle a DownloadError and return (hard_fail_combo, stop_combo_loop)."""
    error_type = _classify_error(str(exc))
    print(f"[-] DownloadError [{error_type}]: {exc}")

    if error_type == "bot_check":
        print("[*] Bot check -> hard-fail combo, switching proxy.")
        return True, True

    if error_type == "rate_limit":
        wait = delay_between_attempts * (retry_round + 2) + random.uniform(0, 2)
        print(f"[*] Rate limit -> wait {wait:.1f}s...")
        time.sleep(wait)
        if retry_round >= max_retries_per_combo - 1:
            print("[*] Hard-fail combo (rate limit exhausted).")
            return True, True
        return False, False

    if error_type in ("timeout", "page_reload"):
        wait = delay_between_attempts + random.uniform(0, 2)
        print(f"[*] {error_type} -> wait {wait:.1f}s...")
        time.sleep(wait)
        return False, False

    time.sleep(delay_between_attempts)
    return False, False


def _run_proxy_cookie_attempts(
    url: str,
    output_dir: str,
    download_mode: str,
    target_height: int,
    current_proxy: str | None,
    proxy_label: str,
    current_cookie: str | None,
    cookie_label: str,
    max_retries_per_combo: int,
    delay_between_attempts: int,
    min_speed_bps: float,
    slow_duration_sec: float,
    attempt_counter: list[int],
    max_total_attempts: int,
    fallback_proxies: list[str | None] | None = None,
    fallback_cookies: list[str | None] | None = None,
) -> tuple[dict | None, bool, bool]:
    """Run retry rounds for one proxy/cookie pair. Returns (result, hard_fail, switched_proxy)."""
    for retry_round in range(max_retries_per_combo):
        if attempt_counter[0] >= max_total_attempts:
            raise RuntimeError(f"Max total attempts reached ({max_total_attempts}).")

        attempt_counter[0] += 1
        print(
            f"\n--- Attempt {attempt_counter[0]} | "
            f"Proxy={proxy_label} | Cookie={cookie_label} | "
            f"Retry={retry_round + 1}/{max_retries_per_combo} ---"
        )

        speed_hook = _create_speed_guard_hook(
            proxy_label=proxy_label,
            min_speed_bps=min_speed_bps,
            slow_duration_sec=slow_duration_sec,
        )
        media_opts = _build_media_ydl_options(
            output_dir=output_dir,
            download_mode=download_mode,
            target_height=target_height,
            proxy=current_proxy,
            cookie_file=current_cookie,
            progress_hook=speed_hook,
        )

        try:
            media_path = _attempt_media_download(
                url=url,
                download_mode=download_mode,
                ydl_opts=media_opts,
            )
        except SlowProxyError:
            return None, False, True
        except yt_dlp.utils.DownloadError as exc:
            hard_fail, stop_combo = _handle_download_error(
                exc=exc,
                retry_round=retry_round,
                max_retries_per_combo=max_retries_per_combo,
                delay_between_attempts=delay_between_attempts,
            )
            if hard_fail or stop_combo:
                return None, hard_fail, False
            continue
        except Exception as exc:
            print(f"[-] Unexpected exception: {exc}")
            time.sleep(delay_between_attempts)
            continue

        subtitle_path = _download_subtitles_safely(
            url=url,
            media_path=media_path,
            output_dir=output_dir,
            proxy=current_proxy,
            cookie_file=current_cookie,
            fallback_proxies=fallback_proxies,
            fallback_cookies=fallback_cookies,
        )
        print(f"[+] SUCCESS! Proxy={proxy_label} | Cookie={cookie_label}")
        return {"media": media_path, "subtitle": subtitle_path}, False, False

    return None, False, False


def _download_with_retries(
    url: str,
    output_dir: str,
    download_mode: str,
    target_height: int,
    proxies: list[str | None],
    cookie_files: list[str | None],
    max_retries_per_combo: int,
    delay_between_attempts: int,
    max_total_attempts: int,
    min_speed_bps: float = DEFAULT_MIN_SPEED_BYTES_PER_SEC,
    slow_duration_sec: float = DEFAULT_SLOW_DURATION_SEC,
) -> dict:
    """Iterate across proxy and cookie combinations until media download succeeds."""
    proxy_queue = list(proxies)
    failed_proxies: set[str | None] = set()
    attempt_counter = [0]

    while proxy_queue:
        current_proxy = proxy_queue[0]
        proxy_label = current_proxy if current_proxy else "Local IP (Direct)"

        if current_proxy in failed_proxies:
            print(f"[*] Skipping hard-failed proxy: {proxy_label}")
            proxy_queue.pop(0)
            continue

        proxy_switched_due_to_speed = False

        for current_cookie in cookie_files:
            cookie_label = os.path.basename(current_cookie) if current_cookie else "No Cookies"
            result, hard_fail, switched_proxy = _run_proxy_cookie_attempts(
                url=url,
                output_dir=output_dir,
                download_mode=download_mode,
                target_height=target_height,
                current_proxy=current_proxy,
                proxy_label=proxy_label,
                current_cookie=current_cookie,
                cookie_label=cookie_label,
                max_retries_per_combo=max_retries_per_combo,
                delay_between_attempts=delay_between_attempts,
                min_speed_bps=min_speed_bps,
                slow_duration_sec=slow_duration_sec,
                attempt_counter=attempt_counter,
                max_total_attempts=max_total_attempts,
                fallback_proxies=proxies,
                fallback_cookies=cookie_files,
            )
            if result is not None:
                return result
            if switched_proxy:
                _handle_slow_proxy(
                    exc=SlowProxyError("Sustained low download speed"),
                    proxy_queue=proxy_queue,
                    current_proxy=current_proxy,
                    proxy_label=proxy_label,
                )
                proxy_switched_due_to_speed = True
                break
            if hard_fail:
                failed_proxies.add(current_proxy)
                break

        if not proxy_switched_due_to_speed and proxy_queue and proxy_queue[0] == current_proxy:
            proxy_queue.pop(0)

    raise RuntimeError("[-] All proxy/cookie combos failed.")


# ======================================================================
# Public Download & Runner Functions
# ======================================================================
def download_media_from_md(
    md_file_path: str,
    download_mode: str = "audio",
    output_dir: str = "output",
    cookies_dir: str = "input/media/yt/cookies",
    proxy_file: str | None = None,
    done_urls_path: str = "done_urls.txt",
    config_json_path: str = "config.json",
    max_retries_per_combo: int = 2,
    delay_between_attempts: int = 5,
    max_total_attempts: int = 60,
    min_speed_bps: float = DEFAULT_MIN_SPEED_BYTES_PER_SEC,
    slow_duration_sec: float = DEFAULT_SLOW_DURATION_SEC,
) -> dict:
    """
    Download media and optional subtitles for the URL inside md_file_path.
    Returns {"media": "...", "subtitle": "..." | None}.
    """
    os.makedirs(output_dir, exist_ok=True)
    url = _get_url_from_md(md_file_path)

    existing_media, existing_txt = _find_existing_output(output_dir)
    if existing_media and _has_matching_transcript(existing_media, existing_txt):
        print(f"[!] Media + matching TXT exist in '{output_dir}'. Skipping.")
        _save_completed_url(url, done_urls_path)
        return {
            "media": existing_media,
            "subtitle": _find_downloaded_subtitle(existing_media, output_dir),
        }

    print(f"[*] Processing URL: {url}")
    _, target_height = _get_dimensions_from_json(config_json_path)

    proxies = _load_proxies(proxy_file)
    cookie_files = _load_cookie_files(cookies_dir)
    print(
        f"[*] Proxies: {len(proxies)} | Cookies: {len(cookie_files)} | "
        f"Retries/combo: {max_retries_per_combo}"
    )

    downloaded_files = _download_with_retries(
        url=url,
        output_dir=output_dir,
        download_mode=download_mode,
        target_height=target_height,
        proxies=proxies,
        cookie_files=cookie_files,
        max_retries_per_combo=max_retries_per_combo,
        delay_between_attempts=delay_between_attempts,
        max_total_attempts=max_total_attempts,
        min_speed_bps=min_speed_bps,
        slow_duration_sec=slow_duration_sec,
    )

    _save_completed_url(url, done_urls_path)
    print(f"[+] Done. Mode: {download_mode} | Saved to: {output_dir}")
    return downloaded_files


def _normalize_subtitle_filename(media_path: str | None, subtitle_path: str | None, output_dir: str) -> str | None:
    """Copy subtitle to <media_base><ext> so downstream tools match it by base name."""
    if not media_path or not subtitle_path or not os.path.exists(subtitle_path):
        return subtitle_path

    media_base = os.path.splitext(os.path.basename(media_path))[0]
    sub_ext = os.path.splitext(subtitle_path)[1].lower()
    normalized_path = os.path.join(output_dir, media_base + sub_ext)

    if os.path.abspath(subtitle_path) == os.path.abspath(normalized_path):
        return normalized_path

    try:
        if not os.path.exists(normalized_path):
            shutil.copy2(subtitle_path, normalized_path)
            print(
                f"[*] Normalized subtitle: "
                f"{os.path.basename(subtitle_path)} -> {media_base}{sub_ext}"
            )
        else:
            print(f"[*] Normalized subtitle already exists: {media_base}{sub_ext}")
        return normalized_path
    except OSError as exc:
        print(f"[-] Failed to normalize subtitle '{subtitle_path}': {exc}")
        return subtitle_path


def run_download(
    md_file_path: str,
    download_mode: str = "high_quality",
    output_dir: str = "output",
    cookies_dir: str = "input/media/yt/cookies",
    proxy_file: str | None = None,
    done_urls_path: str = "done_urls.txt",
    config_json_path: str = "config.json",
    min_speed_bps: float = DEFAULT_MIN_SPEED_BYTES_PER_SEC,
    slow_duration_sec: float = DEFAULT_SLOW_DURATION_SEC,
) -> dict:
    """
    Operational wrapper around download_media_from_md with safe internal error handling.
    """
    result = {
        "ok": False,
        "media": None,
        "subtitle": None,
        "normalized": None,
        "error": None,
    }

    try:
        dl = download_media_from_md(
            md_file_path=md_file_path,
            download_mode=download_mode,
            output_dir=output_dir,
            cookies_dir=cookies_dir,
            proxy_file=proxy_file,
            done_urls_path=done_urls_path,
            config_json_path=config_json_path,
            min_speed_bps=min_speed_bps,
            slow_duration_sec=slow_duration_sec,
        )
        result["media"] = dl.get("media")
        result["subtitle"] = dl.get("subtitle")

        normalized = _normalize_subtitle_filename(
            media_path=result["media"],
            subtitle_path=result["subtitle"],
            output_dir=output_dir,
        )
        result["normalized"] = normalized
        result["subtitle"] = normalized
        result["ok"] = True

        print("\n--- Download Summary ---")
        print(f"Media File:    {result['media']}")
        print(f"Subtitle File: {result['subtitle']}")
    except Exception as exc:
        result["error"] = str(exc)
        print(f"[-] Download workflow failed: {exc}")
        print("[*] Continuing with remaining steps (transcribe / convert)...")

    return result