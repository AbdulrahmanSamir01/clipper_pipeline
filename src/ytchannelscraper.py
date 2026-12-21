import json
import os
import subprocess
import glob


class YouTubeChannelScraper:
    VALID_MODES = ("mixed", "latest", "popular")

    def __init__(
        self,
        json_channels_path,
        blocked_urls_path,
        output_txt_path,
        cookies_dir=None,
        proxy_file=None,
        timeout_per_attempt=120,
        flat_playlist=True,          # تفعيل الوضع السريع افتراضياً
        selection_mode="mixed",      # "mixed" | "latest" | "popular"
    ):
        if selection_mode not in self.VALID_MODES:
            raise ValueError(
                f"Invalid selection_mode '{selection_mode}'. "
                f"Expected one of {self.VALID_MODES}."
            )

        self.json_channels_path = json_channels_path
        self.blocked_urls_path = blocked_urls_path
        self.output_txt_path = output_txt_path
        self.cookies_dir = cookies_dir
        self.proxy_file = proxy_file
        self.timeout_per_attempt = timeout_per_attempt
        self.flat_playlist = flat_playlist
        self.selection_mode = selection_mode

    # ------------------------------------------------------------------
    # دوال التحميل
    # ------------------------------------------------------------------
    def _load_blocked_urls(self):
        blocked = set()
        if self.blocked_urls_path and os.path.exists(self.blocked_urls_path):
            with open(self.blocked_urls_path, "r", encoding="utf-8") as f:
                for line in f:
                    url = line.strip()
                    if url and not url.startswith("#"):
                        blocked.add(url)
        return blocked

    def _load_channels(self):
        if not os.path.exists(self.json_channels_path):
            print(f"[!] Channels file not found: {self.json_channels_path}")
            return []
        try:
            with open(self.json_channels_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                return data
            if isinstance(data, dict):
                for value in data.values():
                    if isinstance(value, list):
                        return value
        except Exception as e:
            print(f"[!] Error reading JSON channels file: {e}")
        return []

    def _load_proxies(self):
        proxies = [None]
        if self.proxy_file and os.path.exists(self.proxy_file):
            with open(self.proxy_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#"):
                        proxies.append(line)
        return proxies

    def _load_cookie_files(self):
        cookie_files = []
        if self.cookies_dir:
            if os.path.isdir(self.cookies_dir):
                cookie_files = sorted(glob.glob(os.path.join(self.cookies_dir, "*.txt")))
            elif os.path.exists(self.cookies_dir):
                cookie_files = [self.cookies_dir]
        return cookie_files or [None]

    # ------------------------------------------------------------------
    # تنسيق البيانات والروابط
    # ------------------------------------------------------------------
    @staticmethod
    def _format_date(date_str):
        if date_str and len(date_str) == 8 and date_str.isdigit():
            return f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:]}"
        return date_str or "N/A"

    @staticmethod
    def _format_duration(seconds):
        if not isinstance(seconds, (int, float)) or seconds <= 0:
            return "N/A"
        seconds = int(seconds)
        h, m, s = seconds // 3600, (seconds % 3600) // 60, seconds % 60
        return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"

    @staticmethod
    def _is_channel_videos_target(url):
        if "playlist?list=" in url or "watch?v=" in url:
            return False
        return True

    @classmethod
    def _normalize_url(cls, url, sort_popular=False):
        if not cls._is_channel_videos_target(url):
            return url

        clean = url.split("?")[0].rstrip("/")
        for tab in ("/videos", "/shorts", "/streams", "/playlists"):
            if clean.endswith(tab):
                base_videos = clean if tab == "/videos" else clean[: -len(tab)] + "/videos"
                break
        else:
            base_videos = clean + "/videos"

        if sort_popular:
            return f"{base_videos}?view=0&sort=p"
        return base_videos

    # ------------------------------------------------------------------
    # تنفيذ محاولة واحدة
    # ------------------------------------------------------------------
    def _run_attempt(self, url, proxy, cookie, limit):
        fetch_limit = (limit + 5) if limit else 20
        cmd = [
            "yt-dlp",
            "--dump-json",
            "--no-warnings",
            "--ignore-errors",
            "--no-check-certificates",
            "--no-progress",
            "--socket-timeout", "20",
            "--retries", "2",
            "--fragment-retries", "2",
            "--playlist-end", str(fetch_limit),
        ]

        if self.flat_playlist:
            cmd.append("--flat-playlist")

        if cookie and os.path.exists(cookie):
            cmd.extend(["--cookies", cookie])
        if proxy:
            cmd.extend(["--proxy", proxy])
        cmd.append(url)

        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                timeout=self.timeout_per_attempt,
            )
        except subprocess.TimeoutExpired:
            print(f"    [-] Timeout after {self.timeout_per_attempt}s")
            return None
        except FileNotFoundError:
            print("    [-] yt-dlp executable not found in PATH")
            return None
        except Exception as e:
            print(f"    [-] Subprocess exception: {e}")
            return None

        if result.returncode != 0:
            err_lines = (result.stderr or "").strip().splitlines()
            reason = err_lines[0][:200] if err_lines else "unknown error"
            print(f"    [-] yt-dlp failed (code {result.returncode}): {reason}")
            return None

        if not (result.stdout or "").strip():
            print("    [-] yt-dlp returned no data")
            return None

        return result.stdout

    # ------------------------------------------------------------------
    # تحليل المخرجات وإرجاع سجلات منظمة
    # ------------------------------------------------------------------
    def _parse_entries(self, stdout, blocked_urls):
        entries = []
        for line in stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                info = json.loads(line)
            except json.JSONDecodeError:
                continue

            video_id = info.get("id")
            title = info.get("title")
            if not video_id or not title:
                continue

            video_url = f"https://www.youtube.com/watch?v={video_id}"
            if video_url in blocked_urls:
                print(f"    [-] Blocked: {video_url}")
                continue

            raw_date = info.get("upload_date") or info.get("release_date") or ""
            upload_date = self._format_date(raw_date)
            duration_sec = info.get("duration")
            duration = self._format_duration(duration_sec)
            raw_views = info.get("view_count")
            views_num = raw_views if isinstance(raw_views, (int, float)) else -1

            entries.append({
                "id": video_id,
                "url": video_url,
                "title": title,
                "upload_date": upload_date,
                "duration": duration,
                "views": raw_views if raw_views is not None else "N/A",
                "views_num": views_num,
            })
        return entries

    @staticmethod
    def _format_entry(entry, source_tag):
        return (
            f"Title: {entry['title']}\n"
            f"Source Mode: {source_tag}\n"
            f"Upload Date: {entry['upload_date']}\n"
            f"Duration: {entry['duration']}\n"
            f"Views: {entry['views']}\n"
            f"URL: {entry['url']}\n"
            f"{'-' * 50}\n"
        )

    def _fetch_bucket(
        self,
        raw_target,
        limit,
        sort_popular,
        blocked_urls,
        proxies,
        cookies,
        last_proxy_idx,
        last_cookie_idx,
        seen_ids,
        source_tag,
    ):
        if limit <= 0:
            return [], last_proxy_idx, last_cookie_idx

        target = self._normalize_url(raw_target, sort_popular=sort_popular)
        print(f"  [*] Fetching [{source_tag}] (target={limit}): {target}")

        proxy_order = [last_proxy_idx] + [i for i in range(len(proxies)) if i != last_proxy_idx]
        cookie_order = [last_cookie_idx] + [i for i in range(len(cookies)) if i != last_cookie_idx]

        total_attempts = len(proxies) * len(cookies)
        attempt = 0

        for p_idx in proxy_order:
            proxy = proxies[p_idx]
            for c_idx in cookie_order:
                attempt += 1
                cookie = cookies[c_idx]

                stdout = self._run_attempt(target, proxy, cookie, limit)
                if not stdout:
                    continue

                entries = self._parse_entries(stdout, blocked_urls)
                if sort_popular and entries and any(e["views_num"] >= 0 for e in entries):
                    entries.sort(key=lambda x: x["views_num"], reverse=True)

                picked = []
                for entry in entries:
                    if entry["id"] in seen_ids:
                        continue
                    seen_ids.add(entry["id"])
                    picked.append(self._format_entry(entry, source_tag))
                    print(f"    [+] ({source_tag}) {entry['title']} ({entry['duration']})")
                    if len(picked) >= limit:
                        break

                if picked:
                    return picked, p_idx, c_idx

        print(f"    [-] Failed [{source_tag}] for: {target}")
        return [], last_proxy_idx, last_cookie_idx

    # ------------------------------------------------------------------
    # الدالة الرئيسية
    # ------------------------------------------------------------------
    def fetch_and_save(self, limit_per_channel=10, force=False, selection_mode=None):
        mode = selection_mode or self.selection_mode
        if mode not in self.VALID_MODES:
            raise ValueError(f"Invalid selection_mode '{mode}'.")

        if (
            not force
            and os.path.exists(self.output_txt_path)
            and os.path.getsize(self.output_txt_path) > 0
        ):
            print(f"[!] Output file exists and is non-empty: {self.output_txt_path}")
            print("[*] Skipping. Use force=True to override.")
            return

        blocked_urls = self._load_blocked_urls()
        channels = self._load_channels()
        proxies = self._load_proxies()
        cookies = self._load_cookie_files()

        if not channels:
            print("[!] No channels to process.")
            return

        print(
            f"[*] Mode: {'FLAT' if self.flat_playlist else 'FULL'} | "
            f"Selection: {mode} | "
            f"Targets: {len(channels)}"
        )

        all_items = []
        last_working_proxy = 0
        last_working_cookie = 0

        for raw_target in channels:
            seen_ids = set()
            channel_items = []

            if not self._is_channel_videos_target(raw_target):
                # روابط القوائم أو الفيديوهات الفردية تُسحب كما هي
                items, last_working_proxy, last_working_cookie = self._fetch_bucket(
                    raw_target, limit_per_channel, False, blocked_urls,
                    proxies, cookies, last_working_proxy, last_working_cookie,
                    seen_ids, "direct",
                )
                channel_items.extend(items)
            elif mode == "latest":
                items, last_working_proxy, last_working_cookie = self._fetch_bucket(
                    raw_target, limit_per_channel, False, blocked_urls,
                    proxies, cookies, last_working_proxy, last_working_cookie,
                    seen_ids, "latest",
                )
                channel_items.extend(items)
            elif mode == "popular":
                items, last_working_proxy, last_working_cookie = self._fetch_bucket(
                    raw_target, limit_per_channel, True, blocked_urls,
                    proxies, cookies, last_working_proxy, last_working_cookie,
                    seen_ids, "popular",
                )
                channel_items.extend(items)
            else:  # "mixed" (الافتراضي: نصف أحدث + نصف الأكثر مشاهدة)
                popular_count = limit_per_channel // 2
                latest_count = limit_per_channel - popular_count

                latest_items, last_working_proxy, last_working_cookie = self._fetch_bucket(
                    raw_target, latest_count, False, blocked_urls,
                    proxies, cookies, last_working_proxy, last_working_cookie,
                    seen_ids, "latest",
                )
                popular_items, last_working_proxy, last_working_cookie = self._fetch_bucket(
                    raw_target, popular_count, True, blocked_urls,
                    proxies, cookies, last_working_proxy, last_working_cookie,
                    seen_ids, "popular",
                )
                channel_items.extend(latest_items)
                channel_items.extend(popular_items)

            all_items.extend(channel_items)

        if not all_items:
            print("\n[-] No data collected. Output file NOT created.")
            return

        out_dir = os.path.dirname(self.output_txt_path)
        if out_dir and not os.path.exists(out_dir):
            os.makedirs(out_dir, exist_ok=True)

        with open(self.output_txt_path, "w", encoding="utf-8") as f:
            f.writelines(all_items)

        print(f"\n[+] Done. Saved {len(all_items)} items to: {self.output_txt_path}")
