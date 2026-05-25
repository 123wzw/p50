import subprocess
import os
import shutil
import uuid
import logging
import re
import threading
from typing import Optional, Callable

from config import OUTPUT_DIR, TS_SEGMENT_DURATION

logger = logging.getLogger(__name__)


class VideoTranscoder:
    def __init__(self, ffmpeg_path: str = "ffmpeg", ffprobe_path: str = "ffprobe"):
        self.ffmpeg_path = ffmpeg_path
        self.ffprobe_path = ffprobe_path
        self._processes: dict = {}

    def _check_ffmpeg(self) -> bool:
        try:
            result = subprocess.run(
                [self.ffmpeg_path, "-version"],
                capture_output=True,
                text=True,
                timeout=10
            )
            return result.returncode == 0
        except Exception:
            return False

    def get_video_info(self, video_path: str) -> Optional[dict]:
        try:
            cmd = [
                self.ffprobe_path,
                "-v", "quiet",
                "-print_format", "json",
                "-show_format",
                "-show_streams",
                video_path
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            import json
            info = json.loads(result.stdout)
            return info
        except Exception as e:
            logger.error(f"获取视频信息失败: {e}")
            return None

    def _get_video_duration(self, video_path: str) -> Optional[float]:
        try:
            cmd = [
                self.ffprobe_path,
                "-v", "quiet",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                video_path
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            duration = float(result.stdout.strip())
            return duration
        except Exception as e:
            logger.error(f"获取视频时长失败: {e}")
            return None

    def transcode_to_hls(
        self,
        video_path: str,
        output_name: Optional[str] = None,
        segment_duration: int = TS_SEGMENT_DURATION,
        progress_callback: Optional[Callable] = None
    ) -> Optional[dict]:
        if not os.path.exists(video_path):
            logger.error(f"视频文件不存在: {video_path}")
            return None

        if not self._check_ffmpeg():
            logger.error("FFmpeg 未安装或不可用")
            return None

        if output_name is None:
            output_name = str(uuid.uuid4())

        output_dir = os.path.join(OUTPUT_DIR, output_name)
        os.makedirs(output_dir, exist_ok=True)

        m3u8_path = os.path.join(output_dir, "index.m3u8")
        ts_pattern = os.path.join(output_dir, "segment_%03d.ts")

        total_duration = self._get_video_duration(video_path)

        cmd = [
            self.ffmpeg_path,
            "-i", video_path,
            "-c:v", "libx264",
            "-c:a", "aac",
            "-hls_time", str(segment_duration),
            "-hls_playlist_type", "vod",
            "-hls_segment_filename", ts_pattern,
            "-progress", "pipe:1",
            "-y",
            m3u8_path
        ]

        logger.info(f"开始转码: {' '.join(cmd)}")

        try:
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True
            )

            self._processes[output_name] = process

            if progress_callback and total_duration:
                for line in process.stdout:
                    line = line.strip()
                    if line.startswith("out_time="):
                        time_str = line.replace("out_time=", "")
                        current_time = self._parse_time(time_str)
                        if current_time and total_duration > 0:
                            progress = min(int((current_time / total_duration) * 100), 99)
                            progress_callback(progress)

            stdout, stderr = process.communicate(timeout=7200)

            if output_name in self._processes:
                del self._processes[output_name]

            if process.returncode != 0:
                logger.error(f"转码失败: {stderr}")
                return None

            if progress_callback:
                progress_callback(100)

            ts_files = sorted([
                f for f in os.listdir(output_dir)
                if f.endswith(".ts")
            ])

            return {
                "output_dir": output_dir,
                "m3u8_path": m3u8_path,
                "m3u8_url": f"/output/{output_name}/index.m3u8",
                "output_name": output_name,
                "ts_count": len(ts_files),
                "ts_files": ts_files
            }

        except subprocess.TimeoutExpired:
            logger.error("转码超时")
            process.kill()
            shutil.rmtree(output_dir, ignore_errors=True)
            return None
        except Exception as e:
            logger.error(f"转码异常: {e}")
            if output_name in self._processes:
                process = self._processes.pop(output_name)
                process.kill()
            shutil.rmtree(output_dir, ignore_errors=True)
            return None

    def transcode_to_hls_async(
        self,
        video_path: str,
        output_name: Optional[str] = None,
        segment_duration: int = TS_SEGMENT_DURATION,
        progress_callback: Optional[Callable] = None,
        complete_callback: Optional[Callable] = None,
        error_callback: Optional[Callable] = None
    ) -> threading.Thread:
        def run():
            try:
                result = self.transcode_to_hls(
                    video_path=video_path,
                    output_name=output_name,
                    segment_duration=segment_duration,
                    progress_callback=progress_callback
                )
                if result:
                    if complete_callback:
                        complete_callback(result)
                else:
                    if error_callback:
                        error_callback("转码失败")
            except Exception as e:
                logger.error(f"异步转码异常: {e}")
                if error_callback:
                    error_callback(str(e))

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread

    def cancel_transcode(self, output_name: str):
        if output_name in self._processes:
            process = self._processes.pop(output_name)
            process.kill()
            logger.info(f"已取消转码: {output_name}")

    @staticmethod
    def _parse_time(time_str: str) -> Optional[float]:
        try:
            match = re.match(r"(\d+):(\d+):(\d+\.\d+)", time_str)
            if match:
                hours = int(match.group(1))
                minutes = int(match.group(2))
                seconds = float(match.group(3))
                return hours * 3600 + minutes * 60 + seconds
        except Exception:
            pass
        return None

    def cleanup_source(self, video_path: str):
        try:
            if os.path.exists(video_path):
                os.remove(video_path)
                logger.info(f"已删除源文件: {video_path}")
        except Exception as e:
            logger.error(f"删除源文件失败: {e}")
