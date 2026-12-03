from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlencode

# OAuth uses an HTTP loopback callback; the app server is bound to 127.0.0.1.
os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"

from flask import Flask, jsonify, redirect, render_template, request, send_file, url_for
from werkzeug.utils import secure_filename

import ai_director
import gemini_client
import ollama_client
import shorts_clipper as core
import voiceover


ROOT = Path(__file__).resolve().parent
JOBS: Dict[str, Dict[str, Any]] = {}
PUBLISH_JOBS: Dict[str, Dict[str, Any]] = {}
OAUTH_FLOWS: Dict[str, Any] = {}
APP_DATA = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "ShortsStudio"
APP_DATA.mkdir(parents=True, exist_ok=True)
YOUTUBE_CLIENT_FILE = APP_DATA / "youtube_client.json"
YOUTUBE_TOKEN_FILE = APP_DATA / "youtube_token.json"
YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]
YOUTUBE_REDIRECT_URI = "http://127.0.0.1:5000/oauth2callback"
YOUTUBE_PROCESSING_POLL_INTERVAL = 5
YOUTUBE_PROCESSING_MAX_POLLS = 60

app = Flask(__name__, template_folder=str(ROOT / "templates"), static_folder=str(ROOT / "static"))


def set_job(job_id: str, **changes: Any) -> None:
    JOBS[job_id].update(changes)


def clip_metadata(captions, clip_start, clip_end, fallback_title):
    transcript = " ".join(
        str(entry.get("text", "")).strip()
        for entry in captions or []
        if float(entry.get("end", 0)) >= clip_start
        and float(entry.get("start", 0)) <= clip_end
    )
    metadata = gemini_client.generate_youtube_metadata(transcript, fallback_title)
    if not transcript:
        metadata["warning"] = "; ".join(filter(None, [
            metadata.get("warning"),
            "No speech transcript was available for this clip.",
        ]))
    return metadata


def clip_subtitles(captions, clip_start, clip_end):
    duration = max(0, clip_end - clip_start)
    entries = []
    for caption in captions or []:
        start = max(clip_start, float(caption.get("start", 0)))
        end = min(clip_end, float(caption.get("end", start)))
        text = str(caption.get("text", "")).strip()
        if text and end > start:
            entries.append({
                "start": round(start - clip_start, 2),
                "end": round(min(duration, end - clip_start), 2),
                "text": text,
            })
    return sorted(entries, key=lambda entry: entry["start"])


def _srt_timestamp(seconds):
    milliseconds = max(0, round(seconds * 1000))
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    whole_seconds, milliseconds = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{whole_seconds:02d},{milliseconds:03d}"


def save_clip_artifacts(job_id, out_dir, clip_path, metadata, captions, clip_start, clip_end, captions_enabled):
    metadata_path = clip_path.with_name(f"{clip_path.stem}.metadata.json")
    subtitle_entries = clip_subtitles(captions, clip_start, clip_end) if captions_enabled else []
    metadata["captionsEnabled"] = captions_enabled
    metadata["subtitles"] = subtitle_entries
    if captions_enabled and not subtitle_entries:
        metadata["warning"] = "; ".join(filter(None, [
            metadata.get("warning"),
            "Captions were enabled, but no speech was detected to subtitle.",
        ]))
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")

    if subtitle_entries:
        srt_path = clip_path.with_suffix(".srt")
        srt_content = []
        for index, entry in enumerate(subtitle_entries, 1):
            srt_content.append(
                f"{index}\n{_srt_timestamp(entry['start'])} --> "
                f"{_srt_timestamp(entry['end'])}\n{entry['text']}\n"
            )
        srt_path.write_text("\n".join(srt_content), encoding="utf-8")

    thumbnail_dir = out_dir / "thumbnails"
    thumbnail_dir.mkdir(parents=True, exist_ok=True)
    thumbnail_path = thumbnail_dir / f"{clip_path.stem}.jpg"
    subprocess.run(
        [
            "ffmpeg", "-y", "-ss", "0.5", "-i", str(clip_path),
            "-frames:v", "1", "-vf", "scale=360:-2", str(thumbnail_path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    if not thumbnail_path.is_file():
        raise RuntimeError("FFmpeg completed without creating the clip thumbnail.")
    return f"/api/jobs/{job_id}/thumbnails/{thumbnail_path.name}"


def load_or_generate_clip_metadata(clip_path, publish_id):
    metadata_path = clip_path.with_name(f"{clip_path.stem}.metadata.json")
    saved_metadata_warning = None
    if metadata_path.is_file():
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            metadata = None
        if (
            isinstance(metadata, dict)
            and metadata.get("title")
            and metadata.get("description")
            and isinstance(metadata.get("tags"), list)
            and isinstance(metadata.get("hashtags"), list)
        ):
            return metadata
        saved_metadata_warning = "Saved metadata was incomplete and has been regenerated."

    PUBLISH_JOBS[publish_id].update(
        status="preparing",
        stage="captions",
        progress=0,
        message="Generating AI captions and YouTube metadata...",
    )
    subtitle_path = clip_path.with_suffix(".srt")
    if subtitle_path.is_file():
        transcript_entries = core.parse_subtitles_file(subtitle_path)
    else:
        captions, sentences = core.get_captions_and_sentences(
            clip_path,
            clip_path.parent,
            log_fn=lambda message: PUBLISH_JOBS[publish_id].update(message=message),
        )
        transcript_entries = sentences or captions
    duration = core.duration(clip_path)
    metadata = clip_metadata(transcript_entries, 0, duration, clip_path.stem)
    if saved_metadata_warning:
        metadata["warning"] = "; ".join(filter(None, [metadata.get("warning"), saved_metadata_warning]))
    metadata["captionsEnabled"] = subtitle_path.is_file()
    metadata["subtitles"] = clip_subtitles(transcript_entries, 0, duration) if subtitle_path.is_file() else []
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    return metadata


def parse_caption_settings(form):
    size = int(form.get("captionSize", 42))
    margin = int(form.get("captionMargin", 300))
    color = form.get("captionColor", "#39ff88").strip()
    if not 24 <= size <= 64:
        raise ValueError("Caption size must be between 24 and 64.")
    if not 100 <= margin <= 600:
        raise ValueError("Caption position must be between 100 and 600.")
    core.hex_to_ass_color(color)
    return size, margin, color


def apply_voiceover(job_id, clip_path, transcript_entries, clip_start, clip_end, target_language):
    if not target_language:
        return
    entries = clip_subtitles(transcript_entries, clip_start, clip_end)
    if not entries:
        raise RuntimeError("Voiceover was selected, but no speech transcript overlaps this clip.")
    set_job(job_id, message=f"Translating and generating {voiceover.LANGUAGES[target_language]['name']} voiceover...")
    voiceover.dub_clip(
        clip_path=clip_path,
        entries=entries,
        target_language=target_language,
        clip_duration=core.duration(clip_path),
        log_fn=lambda message: set_job(job_id, message=message),
    )


def youtube_auth_state():
    if not YOUTUBE_TOKEN_FILE.is_file():
        if not YOUTUBE_CLIENT_FILE.is_file():
            return None, "YouTube OAuth is not configured. Add an OAuth Client ID and secret in OAuth app setup."
        return None, "No saved YouTube sign-in was found. Connect your channel with Google."
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials

        credentials = Credentials.from_authorized_user_file(str(YOUTUBE_TOKEN_FILE))
        if not credentials.has_scopes(YOUTUBE_SCOPES):
            return None, "The saved Google sign-in is missing YouTube permissions. Reconnect your channel."
        if credentials.expired and credentials.refresh_token:
            credentials.refresh(Request())
            YOUTUBE_TOKEN_FILE.write_text(credentials.to_json(), encoding="utf-8")
        if not credentials.valid:
            return None, "The saved Google sign-in has expired. Reconnect your channel."
        return credentials, None
    except Exception as exc:
        return None, f"Could not validate the saved Google sign-in ({type(exc).__name__}: {exc}). Reconnect your channel."


def youtube_credentials():
    return youtube_auth_state()[0]


def youtube_service():
    credentials = youtube_credentials()
    if credentials is None:
        raise RuntimeError("Connect a YouTube channel in settings before uploading.")
    from googleapiclient.discovery import build

    return build("youtube", "v3", credentials=credentials, cache_discovery=False)


def oauth_parent_origin():
    host = request.host.lower()
    if host in {"localhost:5000", "127.0.0.1:5000"}:
        return f"http://{host}"
    return YOUTUBE_REDIRECT_URI.rsplit("/oauth2callback", 1)[0]


def youtube_api_error(exc):
    response = getattr(exc, "resp", None)
    content = getattr(exc, "content", b"")
    if isinstance(content, bytes):
        content = content.decode("utf-8", errors="replace")
    try:
        payload = json.loads(content) if content else {}
    except (TypeError, ValueError):
        payload = {}
    error_payload = payload.get("error", {}) if isinstance(payload, dict) else {}
    api_errors = error_payload.get("errors", []) if isinstance(error_payload, dict) else []
    if not isinstance(api_errors, list):
        api_errors = []
    reasons = {
        str(item.get("reason", "")).lower()
        for item in api_errors
        if isinstance(item, dict)
    }
    error_text = str(exc).lower()
    if (
        getattr(response, "status", None) == 403
        and ({"accessnotconfigured", "servicedisabled"} & reasons
             or "accessnotconfigured" in error_text
             or "service_disabled" in error_text)
    ):
        return (
            "youtube_api_disabled",
            "YouTube Data API v3 is disabled for the Google Cloud project used by this OAuth client. "
            "Enable it in that same project, then wait a few minutes and retry.",
            "https://console.cloud.google.com/apis/library/youtube.googleapis.com",
        )
    return None, f"Could not load YouTube channel: {type(exc).__name__}: {exc}", None


def check_youtube_processing(publish_id, service, video_id):
    for attempt in range(YOUTUBE_PROCESSING_MAX_POLLS):
        response = service.videos().list(
            part="status,processingDetails",
            id=video_id,
        ).execute()
        items = response.get("items", [])
        if items:
            video = items[0]
            upload_status = video.get("status", {}).get("uploadStatus")
            processing_status = video.get("processingDetails", {}).get("processingStatus")
            if upload_status in {"failed", "rejected", "deleted"} or processing_status in {"failed", "terminated"}:
                raise RuntimeError("YouTube could not process this video.")
            if upload_status == "processed" or processing_status == "succeeded":
                PUBLISH_JOBS[publish_id].update(
                    status="done",
                    stage="done",
                    progress=100,
                    message="Publishing completed.",
                )
                return

        PUBLISH_JOBS[publish_id].update(
            status="processing",
            stage="processing",
            progress=100,
            message="Processing video on YouTube...",
        )
        if attempt + 1 < YOUTUBE_PROCESSING_MAX_POLLS:
            time.sleep(YOUTUBE_PROCESSING_POLL_INTERVAL)

    PUBLISH_JOBS[publish_id].update(
        status="processing_timeout",
        stage="processing",
        progress=100,
        message="YouTube is still processing the video. Check again to update its status.",
    )


def upload_clip(publish_id, clip_path, visibility, title_override=None):
    try:
        from googleapiclient.http import MediaFileUpload

        clip_path = Path(clip_path)
        PUBLISH_JOBS[publish_id].update(
            status="preparing",
            stage="preparing",
            progress=0,
            message="Preparing video...",
        )
        if not clip_path.is_file():
            raise FileNotFoundError("The exported clip is no longer available.")
        metadata = load_or_generate_clip_metadata(clip_path, publish_id)
        if title_override is not None:
            metadata["title"] = title_override
        if metadata.get("warning"):
            PUBLISH_JOBS[publish_id]["warning"] = metadata["warning"]
        service = youtube_service()
        PUBLISH_JOBS[publish_id].update(
            status="uploading",
            stage="uploading",
            progress=0,
            message="Uploading video to YouTube...",
        )
        upload = service.videos().insert(
            part="snippet,status",
            body={
                "snippet": {
                    "title": metadata["title"][:100],
                    "description": metadata["description"][:5000],
                    "categoryId": "22",
                    "tags": metadata.get("tags", [])[:15],
                },
                "status": {"privacyStatus": visibility},
            },
            media_body=MediaFileUpload(str(clip_path), mimetype="video/mp4",
                                       chunksize=8 * 1024 * 1024, resumable=True),
        )
        response = None
        while response is None:
            status_update, response = upload.next_chunk()
            if status_update:
                PUBLISH_JOBS[publish_id].update(
                    progress=int(status_update.progress() * 100),
                    message="Uploading video to YouTube...",
                )
        video_id = response.get("id")
        if not video_id:
            raise RuntimeError("YouTube did not return a video ID after upload.")
        video_url = f"https://www.youtube.com/shorts/{video_id}"
        PUBLISH_JOBS[publish_id].update(
            status="processing",
            stage="processing",
            progress=100,
            message="Processing video on YouTube...",
            videoId=video_id,
            url=video_url,
        )
        check_youtube_processing(publish_id, service, video_id)
    except Exception as exc:
        PUBLISH_JOBS[publish_id].update(
            status="error",
            stage=PUBLISH_JOBS.get(publish_id, {}).get("stage", "preparing"),
            message=f"{type(exc).__name__}: {exc}",
        )


def run_job(
    job_id: str,
    source: str,
    uploaded_path: Optional[Path],
    length: float,
    max_clips: int,
    mode: str,
    fit: str,
    subtitle_style: str,
    ai_mode: str,
    editing_style: str,
    language: str,
    caption_size: int,
    caption_margin: int,
    caption_color: str,
    voiceover_language: Optional[str] = None,
) -> None:
    try:
        set_job(job_id, status="running", progress=5, message="Preparing workspace...")
        out_dir = ROOT / "web_clips" / job_id
        out_dir.mkdir(parents=True, exist_ok=True)

        core.ensure_tools_in_path()
        src = uploaded_path
        if src is None:
            set_job(job_id, progress=10, message="Downloading YouTube video...")
            src = core.download(source, out_dir)

        set_job(job_id, progress=25, message="Transcribing speech...")
        total = core.duration(src)
        captions, sentences = core.get_captions_and_sentences(
            src, out_dir, language=language, log_fn=lambda msg: set_job(job_id, message=msg)
        )

        set_job(job_id, progress=40, message="Finding engaging moments...")
        silences = [] if mode == "even" else core.find_silences(src, dur=0.6 if mode == "podcast" else 0.4)

        generated = []
        if ai_mode != "rule_based":
            set_job(job_id, message="AI Director is planning clips...")
            plans = ai_director.generate_shorts_plans(
                video_duration=total,
                transcript_entries=sentences or captions,
                visual_scenes=None,
                silence_intervals=silences,
                style_key=editing_style,
                max_clips=max_clips,
                target_duration=length,
                ai_mode=ai_mode,
                ollama_model="llama3.2",
                log_fn=lambda msg: set_job(job_id, message=msg),
            )
            for index, plan in enumerate(plans[:max_clips], 1):
                set_job(job_id, progress=55 + int(40 * (index - 1) / max(1, len(plans[:max_clips]))),
                        message=f"Rendering {index}/{len(plans[:max_clips])}: {plan.title}")
                out_clip = out_dir / f"short_{index:02d}_{plan.editing_style}_score{plan.virality_score}.mp4"
                import ffmpeg_director
                ffmpeg_director.execute_director_clip(
                    src_video=src,
                    plan=plan,
                    out_clip=out_clip,
                    captions=captions,
                    caption_style=subtitle_style,
                    caption_size=caption_size,
                    karaoke=False,
                    caption_margin_v=caption_margin,
                    caption_color=caption_color,
                    fit=fit,
                    work_dir=out_dir,
                    log_fn=lambda msg: set_job(job_id, message=msg),
                )
                apply_voiceover(
                    job_id, out_clip, sentences or captions,
                    plan.start_time, plan.end_time, voiceover_language,
                )
                set_job(job_id, message=f"Generating AI captions and metadata for clip {index}...")
                metadata = clip_metadata(sentences or captions, plan.start_time, plan.end_time, plan.title)
                thumbnail_url = save_clip_artifacts(
                    job_id, out_dir, out_clip, metadata, sentences or captions,
                    plan.start_time, plan.end_time, subtitle_style != "none",
                )
                generated.append({"name": out_clip.name, "title": metadata["title"],
                                  "caption": metadata["caption"],
                                  "captionLines": metadata["caption_lines"],
                                  "metadataWarning": metadata.get("warning"),
                                  "score": plan.virality_score, "duration": round(plan.duration, 1),
                                  "url": f"/api/jobs/{job_id}/clips/{out_clip.name}",
                                  "thumbnailUrl": thumbnail_url})
        else:
            segments = core.plan_cuts(total, length, snap=6, silences=silences, mode=mode)
            scored = [(core.calculate_virality_score(src, start, end, total, silences, captions)["score"],
                       start, end) for start, end in segments]
            selected = sorted(scored, key=lambda item: item[0], reverse=True)[:max_clips]
            selected.sort(key=lambda item: item[1])
            for index, (score, start, end) in enumerate(selected, 1):
                set_job(job_id, progress=55 + int(40 * (index - 1) / max(1, len(selected))),
                        message=f"Rendering clip {index}/{len(selected)}...")
                out_clip = out_dir / f"short_{index:02d}_viral{score}.mp4"
                ass_file = None
                if subtitle_style != "none" and captions:
                    ass_file = core.generate_ass(
                        captions, start, end, subtitle_style,
                        out_dir / f"temp_{index}.ass",
                        size_override=caption_size,
                        karaoke=False,
                        margin_v_override=caption_margin,
                        primary_color_override=caption_color,
                    )
                core.export(src, start, end - start, out_clip, fit=fit, ass_file=ass_file)
                apply_voiceover(
                    job_id, out_clip, sentences or captions,
                    start, end, voiceover_language,
                )
                set_job(job_id, message=f"Generating AI captions and metadata for clip {index}...")
                metadata = clip_metadata(sentences or captions, start, end, f"Short #{index}")
                thumbnail_url = save_clip_artifacts(
                    job_id, out_dir, out_clip, metadata, sentences or captions,
                    start, end, subtitle_style != "none",
                )
                generated.append({"name": out_clip.name, "title": metadata["title"],
                                  "caption": metadata["caption"],
                                  "captionLines": metadata["caption_lines"],
                                  "metadataWarning": metadata.get("warning"),
                                  "score": score, "duration": round(end - start, 1),
                                  "url": f"/api/jobs/{job_id}/clips/{out_clip.name}",
                                  "thumbnailUrl": thumbnail_url})

        if not generated:
            raise RuntimeError("No clips could be generated from this source.")
        set_job(job_id, status="done", progress=100, message="Clipping complete",
                clips=generated)
    except Exception as exc:
        message = str(exc)
        if "video is unavailable" in message.lower() or "video is not available" in message.lower():
            message = ("YouTube reports that this video is unavailable. "
                       "It may be private, deleted, region-restricted, age-restricted, or removed.")
        set_job(job_id, status="error", progress=100,
                message=f"{type(exc).__name__}: {message}")


@app.get("/")
def index():
    return render_template("index.html", voiceover_languages=voiceover.LANGUAGES)


@app.post("/api/jobs")
def create_job():
    source = request.form.get("source", "").strip()
    uploaded = request.files.get("video")
    if not (uploaded and uploaded.filename) and not source:
        return jsonify({"error": "Choose a video file or paste a YouTube link."}), 400

    try:
        values = {
            "length": float(request.form.get("length", 35)),
            "max_clips": int(request.form.get("maxClips", 5)),
            "mode": request.form.get("mode", "smart"),
            "fit": request.form.get("fit", "crop"),
            "subtitle_style": request.form.get("subtitleStyle", "tiktok_yellow"),
            "ai_mode": request.form.get("aiMode", "hybrid"),
            "editing_style": request.form.get("editingStyle", "viral_podcast"),
            "language": request.form.get("language", "auto"),
            "voiceover_language": voiceover.validate_language(
                request.form.get("voiceoverLanguage", "off")
            ),
        }
        values["caption_size"], values["caption_margin"], values["caption_color"] = parse_caption_settings(request.form)
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400

    job_id = uuid.uuid4().hex
    JOBS[job_id] = {
        "status": "queued", "progress": 0, "message": "Queued",
        "clips": [],
    }
    uploaded_path = None
    if uploaded and uploaded.filename:
        upload_dir = ROOT / "web_uploads"
        upload_dir.mkdir(parents=True, exist_ok=True)
        uploaded_path = upload_dir / f"{job_id}_{secure_filename(uploaded.filename)}"
        uploaded.save(uploaded_path)

    threading.Thread(
        target=run_job,
        args=(job_id, source, uploaded_path),
        kwargs=values,
        daemon=True,
    ).start()
    return jsonify({"jobId": job_id}), 202


@app.get("/api/jobs/<job_id>")
def job_status(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404
    return jsonify(job)


@app.get("/api/jobs/<job_id>/clips/<path:filename>")
def download_clip(job_id: str, filename: str):
    if len(job_id) != 32 or any(ch not in "0123456789abcdef" for ch in job_id):
        return jsonify({"error": "Clip not found."}), 404
    clip = ROOT / "web_clips" / job_id / secure_filename(filename)
    if not clip.is_file():
        return jsonify({"error": "Clip not found"}), 404
    return send_file(
        clip,
        mimetype="video/mp4",
        as_attachment=request.args.get("download") == "1",
        conditional=True,
    )


@app.get("/api/jobs/<job_id>/thumbnails/<path:filename>")
def clip_thumbnail(job_id: str, filename: str):
    if len(job_id) != 32 or any(ch not in "0123456789abcdef" for ch in job_id):
        return jsonify({"error": "Thumbnail not found."}), 404
    thumbnail = ROOT / "web_clips" / job_id / "thumbnails" / secure_filename(filename)
    if not thumbnail.is_file():
        return jsonify({"error": "Thumbnail not found."}), 404
    return send_file(thumbnail, mimetype="image/jpeg", conditional=True)


@app.post("/api/youtube/settings")
def save_youtube_settings():
    client_id = request.form.get("clientId", "").strip()
    client_secret = request.form.get("clientSecret", "").strip()
    if not client_id or not client_secret:
        return jsonify({"error": "Enter both OAuth Client ID and Client secret."}), 400
    config = {
        "web": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [YOUTUBE_REDIRECT_URI],
        }
    }
    try:
        YOUTUBE_CLIENT_FILE.write_text(json.dumps(config), encoding="utf-8")
    except OSError as exc:
        return jsonify({"error": f"Could not save OAuth configuration: {exc}"}), 500
    return jsonify({"saved": True, "redirectUri": config["web"]["redirect_uris"][0]})


@app.get("/youtube/connect")
def youtube_connect():
    if not YOUTUBE_CLIENT_FILE.is_file():
        return redirect(url_for("index", youtube="missing-client"))
    try:
        from google_auth_oauthlib.flow import Flow

        flow = Flow.from_client_secrets_file(str(YOUTUBE_CLIENT_FILE), scopes=YOUTUBE_SCOPES)
        flow.redirect_uri = YOUTUBE_REDIRECT_URI
        authorization_url, state = flow.authorization_url(
            access_type="offline", include_granted_scopes="true",
            prompt="consent select_account",
        )
        OAUTH_FLOWS[state] = {
            "flow": flow,
            "parent_origin": oauth_parent_origin(),
        }
        return redirect(authorization_url)
    except Exception as exc:
        message = f"oauth-error:{type(exc).__name__}: {exc}"
        return redirect(url_for("index", youtube=message))


@app.get("/oauth2callback")
def youtube_callback():
    state = request.args.get("state", "")
    oauth_state = OAUTH_FLOWS.pop(state, None)
    if not oauth_state:
        return "OAuth state validation failed. Return to Shorts Studio and try connecting again.", 400
    flow = oauth_state["flow"]
    parent_origin = oauth_state["parent_origin"]
    if request.args.get("error"):
        message = request.args.get("error_description") or request.args["error"]
        return redirect(f"{parent_origin}/?{urlencode({'youtube': f'oauth-error:{message}'})}")
    try:
        flow.fetch_token(authorization_response=request.url)
        YOUTUBE_TOKEN_FILE.write_text(flow.credentials.to_json(), encoding="utf-8")
        return redirect(f"{parent_origin}/?youtube=connected")
    except Exception as exc:
        message = f"oauth-error:{type(exc).__name__}: {exc}"
        return redirect(f"{parent_origin}/?{urlencode({'youtube': message})}")


@app.get("/api/youtube/account")
def youtube_account():
    if youtube_credentials() is None:
        return jsonify({"error": "Connect YouTube to view the channel."}), 401
    try:
        response = youtube_service().channels().list(part="snippet", mine=True).execute()
        channels = response.get("items", [])
        if not channels:
            return jsonify({"error": "No YouTube channel was found for this Google account."}), 404
        snippet = channels[0].get("snippet", {})
        thumbnails = snippet.get("thumbnails", {})
        thumbnail = thumbnails.get("high") or thumbnails.get("medium") or thumbnails.get("default") or {}
        return jsonify({
            "channelId": channels[0].get("id"),
            "channelName": snippet.get("title", "YouTube channel"),
            "thumbnailUrl": thumbnail.get("url"),
        })
    except Exception as exc:
        error_code, error, help_url = youtube_api_error(exc)
        response = {"error": error}
        if error_code:
            response["code"] = error_code
        if help_url:
            response["helpUrl"] = help_url
        return jsonify(response), 502


@app.post("/api/jobs/<job_id>/clips/<path:filename>/publish")
def publish_clip(job_id: str, filename: str):
    if youtube_credentials() is None:
        return jsonify({"error": "Connect YouTube in settings before uploading."}), 401
    if len(job_id) != 32 or any(ch not in "0123456789abcdef" for ch in job_id):
        return jsonify({"error": "Clip not found."}), 404
    clip_path = ROOT / "web_clips" / job_id / secure_filename(filename)
    if not clip_path.is_file():
        return jsonify({"error": "Clip not found."}), 404
    body = request.get_json(silent=True) or {}
    title = body.get("title")
    if title is not None:
        if not isinstance(title, str) or not title.strip():
            return jsonify({"error": "Enter a title before publishing."}), 400
        title = title.strip()
        if len(title) > 100:
            return jsonify({"error": "YouTube titles must be 100 characters or fewer."}), 400
    visibility = str(body.get("visibility", "public")).strip().lower()
    if visibility not in {"public", "unlisted", "private"}:
        return jsonify({"error": "Visibility must be public, unlisted, or private."}), 400
    publish_id = uuid.uuid4().hex
    PUBLISH_JOBS[publish_id] = {
        "status": "queued",
        "stage": "preparing",
        "progress": 0,
        "message": "Preparing video...",
        "_clip_path": str(clip_path),
        "_visibility": visibility,
        "_title": title,
    }
    threading.Thread(
        target=upload_clip,
        args=(publish_id, clip_path, visibility, title),
        daemon=True,
    ).start()
    return jsonify({"publishId": publish_id}), 202


@app.get("/api/youtube/publish/<publish_id>")
def youtube_publish_status(publish_id: str):
    publish = PUBLISH_JOBS.get(publish_id)
    if publish is None:
        return jsonify({"error": "Upload not found."}), 404
    public_fields = {"status", "stage", "progress", "message", "videoId", "url", "warning"}
    return jsonify({key: value for key, value in publish.items() if key in public_fields})


def retry_youtube_processing(publish_id, video_id):
    try:
        check_youtube_processing(publish_id, youtube_service(), video_id)
    except Exception as exc:
        PUBLISH_JOBS[publish_id].update(
            status="error",
            stage="processing",
            message=f"{type(exc).__name__}: {exc}",
        )


@app.post("/api/youtube/publish/<publish_id>/retry")
def retry_youtube_publish(publish_id: str):
    publish = PUBLISH_JOBS.get(publish_id)
    if publish is None:
        return jsonify({"error": "Upload not found."}), 404
    if youtube_credentials() is None:
        return jsonify({"error": "Connect YouTube before retrying."}), 401
    if publish.get("status") not in {"error", "processing_timeout"}:
        return jsonify({"error": "This upload is not ready to retry."}), 409
    body = request.get_json(silent=True) or {}
    title = body.get("title")
    if title is not None:
        if not isinstance(title, str) or not title.strip():
            return jsonify({"error": "Enter a title before publishing."}), 400
        title = title.strip()
        if len(title) > 100:
            return jsonify({"error": "YouTube titles must be 100 characters or fewer."}), 400
        publish["_title"] = title
    video_id = publish.get("videoId")
    if video_id:
        publish.update(status="processing", stage="processing", message="Checking YouTube processing...")
        threading.Thread(
            target=retry_youtube_processing,
            args=(publish_id, video_id),
            daemon=True,
        ).start()
    else:
        clip_path = publish.get("_clip_path")
        visibility = publish.get("_visibility")
        if not clip_path or not visibility:
            return jsonify({"error": "The original clip is no longer available for retry."}), 410
        publish.update(status="queued", stage="preparing", progress=0, message="Preparing video...")
        threading.Thread(
            target=upload_clip,
            args=(publish_id, clip_path, visibility, publish.get("_title")),
            daemon=True,
        ).start()
    return jsonify({"publishId": publish_id}), 202


@app.get("/api/status")
def status():
    youtube_auth, youtube_error = youtube_auth_state()
    return jsonify({
        "ollama": ollama_client.is_ollama_running(),
        "ffmpeg": bool(core.shutil.which("ffmpeg")),
        "gemini": bool(gemini_client.get_api_key()),
        "youtube": youtube_auth is not None,
        "youtubeError": youtube_error,
        "youtubeClientConfigured": YOUTUBE_CLIENT_FILE.is_file(),
    })


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
