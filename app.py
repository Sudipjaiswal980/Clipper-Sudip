
import os
import uuid
import json
import math
import threading
import subprocess
from pathlib import Path
from urllib.parse import urlparse

from flask import (
    Flask, request, jsonify, render_template,
    send_from_directory
)
from werkzeug.utils import secure_filename

app = Flask(__name__)

# Upload limit: 250 MB
app.config["MAX_CONTENT_LENGTH"] = 250 * 1024 * 1024

ROOT = Path(os.environ.get("DATA_DIR", "/tmp/clipforge"))
ROOT.mkdir(parents=True, exist_ok=True)

jobs = {}
lock = threading.Lock()
worker = threading.Lock()

ALLOWED_EXTENSIONS = {
    ".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"
}


def run(cmd, cwd=None, timeout=1800):
    """Run a system command and return its output."""
    result = subprocess.run(
        cmd,
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        timeout=timeout
    )
    return result.stdout


def update_job(job_id, **values):
    with lock:
        if job_id in jobs:
            jobs[job_id].update(values)


def valid_youtube_url(url):
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()

        return (
            parsed.scheme == "https"
            and host in {
                "youtube.com",
                "www.youtube.com",
                "m.youtube.com",
                "youtu.be"
            }
            and (
                host == "youtu.be"
                or parsed.path == "/watch"
                or parsed.path.startswith("/shorts/")
            )
        )
    except Exception:
        return False


def timestamp(seconds):
    milliseconds = max(0, int(round(seconds * 1000)))

    hours = milliseconds // 3600000
    minutes = (milliseconds // 60000) % 60
    secs = (milliseconds // 1000) % 60
    millis = milliseconds % 1000

    return (
        f"{hours:02}:{minutes:02}:"
        f"{secs:02},{millis:03}"
    )


def process_video(job_id, folder, source, count, clip_length):
    try:
        with worker:
            update_job(
                job_id,
                state="processing",
                message="Preparing video..."
            )

            # Download YouTube video or use uploaded file
            if source.startswith("https://"):
                update_job(
                    job_id,
                    message="Downloading YouTube video..."
                )

                run([
                    "yt-dlp",
                    "--no-playlist",
                    "--max-filesize", "250M",
                    "--merge-output-format", "mp4",
                    "-f", "bv*[height<=720]+ba/b[height<=720]",
                    "-o", str(folder / "source.%(ext)s"),
                    source
                ])

                downloaded = [
                    file for file in folder.glob("source.*")
                    if file.suffix not in {".part", ".ytdl"}
                ]

                if not downloaded:
                    raise ValueError("Video download failed.")

                video = downloaded[0]

            else:
                video = Path(source)

            if not video.exists():
                raise ValueError("Video file not found.")

            # Read video duration
            update_job(
                job_id,
                message="Checking video..."
            )

            info = json.loads(run([
                "ffprobe",
                "-v", "quiet",
                "-show_format",
                "-of", "json",
                str(video)
            ]))

            duration = float(info["format"]["duration"])

            if duration < 2 or duration > 3600:
                raise ValueError(
                    "Video must be between 2 seconds and 60 minutes."
                )

            # Generate automatic captions
            update_job(
                job_id,
                message="Transcribing audio with AI..."
            )

            from faster_whisper import WhisperModel

            model = WhisperModel(
                "tiny",
                device="cpu",
                compute_type="int8"
            )

            segments, _ = model.transcribe(
                str(video),
                vad_filter=True
            )

            captions = [
                (segment.start, segment.end, segment.text.strip())
                for segment in segments
                if segment.text.strip()
            ]

            # Select evenly spaced clips
            number_of_clips = min(
                count,
                max(1, math.ceil(duration / clip_length))
            )

            span = min(clip_length, duration)
            results = []

            for index in range(number_of_clips):
                start = (
                    0 if number_of_clips == 1
                    else (duration - span) * index /
                    (number_of_clips - 1)
                )

                update_job(
                    job_id,
                    message=(
                        f"Creating clip {index + 1} "
                        f"of {number_of_clips}..."
                    )
                )

                # Create subtitle file for this clip
                subtitle_file = f"captions-{index + 1}.srt"
                subtitle_path = folder / subtitle_file

                subtitle_lines = []

                for begin, end, text in captions:
                    clip_start = max(begin, start) - start
                    clip_end = min(end, start + span) - start

                    if clip_end > clip_start:
                        subtitle_lines.append(
                            f"{len(subtitle_lines) + 1}\n"
                            f"{timestamp(clip_start)} --> "
                            f"{timestamp(clip_end)}\n"
                            f"{text}\n"
                        )

                subtitle_path.write_text(
                    "\n".join(subtitle_lines),
                    encoding="utf-8"
                )

                output_name = f"clip-{index + 1}.mp4"
                output_path = folder / output_name

                # Vertical 9:16 video with captions
                video_filter = (
                    "scale=720:1280:"
                    "force_original_aspect_ratio=increase,"
                    "crop=720:1280,setsar=1"
                )

                if subtitle_lines:
                    video_filter += (
                        f",subtitles={subtitle_file}:"
                        "force_style=FontSize=28\\,"
                        "Outline=2\\,"
                        "Alignment=2\\,"
                        "MarginV=45"
                    )

                run([
                    "ffmpeg",
                    "-y",
                    "-ss", str(start),
                    "-i", str(video),
                    "-t", str(span),
                    "-vf", video_filter,
                    "-c:v", "libx264",
                    "-preset", "ultrafast",
                    "-crf", "25",
                    "-c:a", "aac",
                    "-movflags", "+faststart",
                    str(output_path)
                ], cwd=str(folder))

                if not output_path.exists():
                    raise ValueError("Clip rendering failed.")

                results.append(output_name)

                update_job(
                    job_id,
                    clips=results.copy()
                )

            update_job(
                job_id,
                state="done",
                message="All clips created successfully."
            )

    except subprocess.TimeoutExpired:
        update_job(
            job_id,
            state="error",
            message="Processing timed out. Try a shorter video."
        )

    except subprocess.CalledProcessError as error:
        details = (error.stderr or str(error))[-1000:]

        update_job(
            job_id,
            state="error",
            message="Video processing failed: " + details
        )

    except Exception as error:
        update_job(
            job_id,
            state="error",
            message=str(error)[:1000]
        )


def create_job():
    uploaded_file = request.files.get("video")
    url = request.form.get("url", "").strip()

    if uploaded_file and uploaded_file.filename and url:
        return jsonify(
            error="Use either a YouTube URL or upload a video, not both."
        ), 400

    has_upload = (
        uploaded_file is not None
        and bool(uploaded_file.filename)
    )

    if not has_upload and not url:
        return jsonify(
            error="Upload a video or enter a YouTube URL."
        ), 400

    if url and not valid_youtube_url(url):
        return jsonify(
            error="Please enter a valid HTTPS YouTube URL."
        ), 400

    try:
        count = int(
            request.form.get(
                "count",
                request.form.get("num_clips", 5)
            )
        )

        clip_length = int(
            request.form.get(
                "length",
                request.form.get("duration", 30)
            )
        )

    except (ValueError, TypeError):
        return jsonify(error="Invalid clip settings."), 400

    if count not in (5, 10):
        return jsonify(error="Choose 5 or 10 clips."), 400

    if clip_length not in (15, 30, 60):
        return jsonify(error="Choose 15, 30 or 60 seconds."), 400

    job_id = uuid.uuid4().hex
    folder = ROOT / job_id
    folder.mkdir(parents=True, exist_ok=True)

    if has_upload:
        original_name = secure_filename(uploaded_file.filename)
        extension = Path(original_name).suffix.lower()

        if extension not in ALLOWED_EXTENSIONS:
            return jsonify(
                error="Unsupported video format."
            ), 400

        video_path = folder / ("upload" + extension)
        uploaded_file.save(video_path)
        source = str(video_path)

    else:
        source = url

    with lock:
        jobs[job_id] = {
            "state": "queued",
            "message": "Waiting for processing...",
            "clips": []
        }

    thread = threading.Thread(
        target=process_video,
        args=(job_id, folder, source, count, clip_length),
        daemon=True
    )
    thread.start()

    return jsonify({
        "id": job_id,
        "message": "Video submitted successfully."
    })


@app.route("/", methods=["GET", "POST"])
def home():
    if request.method == "POST":
        return create_job()

    return render_template("index.html")


@app.post("/api/jobs")
def create():
    return create_job()


@app.get("/api/jobs/<job_id>")
def job_status(job_id):
    with lock:
        data = jobs.get(job_id)

        if data:
            data = data.copy()

    if not data:
        return jsonify({
            "state": "error",
            "message": "Job not found. The server may have restarted."
        }), 404

    return jsonify(data)


@app.get("/files/<job_id>/<name>")
def download_file(job_id, name):
    with lock:
        data = jobs.get(job_id)

        if not data or name not in data.get("clips", []):
            return "File not found", 404

    folder = ROOT / job_id

    return send_from_directory(
        folder,
        name,
        as_attachment=request.args.get("download") == "1"
    )


@app.errorhandler(413)
def file_too_large(error):
    return jsonify(
        error="Maximum upload size is 250 MB."
    ), 413


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))

    app.run(
        host="0.0.0.0",
        port=port
    )
