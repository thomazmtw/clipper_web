import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from unittest.mock import MagicMock, patch

import gemini_client
import shorts_clipper as core
import web_app
import ffmpeg_director


class CaptionSettingsTests(unittest.TestCase):
    def test_hex_color_converts_for_ass(self):
        self.assertEqual(core.hex_to_ass_color("#123ABC"), "&H00BC3A12")

    def test_invalid_hex_color_is_rejected(self):
        with self.assertRaises(ValueError):
            core.hex_to_ass_color("green")

    def test_caption_color_override_is_written_to_ass(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "caption.ass"
            core.generate_ass(
                [{"start": 0.1, "end": 1.0, "text": "Test caption"}],
                0,
                2,
                "clean_white",
                output,
                size_override=36,
                primary_color_override="#123ABC",
            )
            content = output.read_text(encoding="utf-8")
            self.assertIn("&H00BC3A12", content)
            self.assertIn(",36,", content)

    def test_director_caption_overrides_are_written_to_ass(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "director-caption.ass"
            ffmpeg_director.generate_director_ass(
                captions=[{"start": 0.1, "end": 1.0, "text": "Test caption"}],
                clip_start=0,
                clip_end=2,
                style_key="clean_white",
                highlight_keywords=[],
                out_ass_path=output,
                size_override=38,
                karaoke=False,
                margin_v_override=180,
                primary_color_override="#123ABC",
            )
            content = output.read_text(encoding="utf-8")
            self.assertIn("&H00BC3A12", content)
            self.assertIn(",38,", content)
            self.assertIn(",180,1", content)

    def test_caption_settings_reject_out_of_range_size(self):
        with self.assertRaises(ValueError):
            web_app.parse_caption_settings({
                "captionSize": "100", "captionMargin": "300", "captionColor": "#39FF88",
            })


class YouTubeRouteTests(unittest.TestCase):
    def setUp(self):
        self.client = web_app.app.test_client()

    def test_oauth_settings_requires_both_values(self):
        response = self.client.post("/api/youtube/settings", data={"clientId": "id"})
        self.assertEqual(response.status_code, 400)

    def test_missing_youtube_token_has_actionable_status(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.object(web_app, "YOUTUBE_TOKEN_FILE", Path(temp_dir) / "missing-token.json"), \
                    patch.object(web_app, "YOUTUBE_CLIENT_FILE", Path(temp_dir) / "missing-client.json"):
                credentials, message = web_app.youtube_auth_state()
        self.assertIsNone(credentials)
        self.assertIn("OAuth is not configured", message)

    def test_disabled_youtube_data_api_returns_setup_link(self):
        error = Exception("Google API returned accessNotConfigured")
        error.resp = MagicMock(status=403)
        error.content = b'{"error":{"errors":[{"reason":"accessNotConfigured"}]}}'
        service = MagicMock()
        service.channels.return_value.list.return_value.execute.side_effect = error
        with patch.object(web_app, "youtube_credentials", return_value=object()), \
                patch.object(web_app, "youtube_service", return_value=service):
            response = self.client.get("/api/youtube/account")
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.get_json()["code"], "youtube_api_disabled")
        self.assertIn("YouTube Data API v3 is disabled", response.get_json()["error"])
        self.assertEqual(
            response.get_json()["helpUrl"],
            "https://console.cloud.google.com/apis/library/youtube.googleapis.com",
        )

    def test_publish_accepts_edited_title_and_rejects_titles_over_limit(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            job_id = "a" * 32
            clip = root / "web_clips" / job_id / "short.mp4"
            clip.parent.mkdir(parents=True)
            clip.write_bytes(b"video")
            with patch.object(web_app, "ROOT", root), \
                    patch.object(web_app, "youtube_credentials", return_value=object()), \
                    patch.object(web_app.threading, "Thread") as thread:
                response = self.client.post(
                    f"/api/jobs/{job_id}/clips/short.mp4/publish",
                    json={"title": "My edited title", "visibility": "private"},
                )
                self.assertEqual(response.status_code, 202)
                self.assertEqual(thread.call_args.kwargs["args"][3], "My edited title")
                self.assertEqual(thread.call_args.kwargs["args"][2], "private")

                invalid_response = self.client.post(
                    f"/api/jobs/{job_id}/clips/short.mp4/publish",
                    json={"title": "x" * 101},
                )
        self.assertEqual(invalid_response.status_code, 400)

    def test_publish_requires_youtube_authorization(self):
        with patch.object(web_app, "youtube_credentials", return_value=None):
            response = self.client.post(
                "/api/jobs/job/clips/short.mp4/publish",
                json={"title": "Short", "description": "Caption"},
            )
        self.assertEqual(response.status_code, 401)

    def test_upload_uses_saved_metadata_and_requested_visibility(self):
        publish_id = "publish-test"
        web_app.PUBLISH_JOBS[publish_id] = {
            "status": "running", "progress": 0, "_visibility": "unlisted",
        }
        service = MagicMock()
        upload = service.videos.return_value.insert.return_value
        upload_progress = MagicMock()
        upload_progress.progress.return_value = 0.63
        observed_progress = []

        def next_chunk():
            observed_progress.append(web_app.PUBLISH_JOBS[publish_id]["progress"])
            if len(observed_progress) == 1:
                return upload_progress, None
            return upload_progress, {"id": "youtube-video-id"}

        upload.next_chunk.side_effect = next_chunk
        service.videos.return_value.list.return_value.execute.return_value = {
            "items": [{
                "status": {"uploadStatus": "processed"},
                "processingDetails": {"processingStatus": "succeeded"},
            }],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            clip = Path(temp_dir) / "short.mp4"
            clip.write_bytes(b"test video")
            clip.with_name("short.metadata.json").write_text(json.dumps({
                "title": "Generated title",
                "description": "Generated SEO description #Shorts",
                "hashtags": ["#Shorts"],
                "tags": ["topic", "Shorts"],
            }), encoding="utf-8")
            with patch.object(web_app, "youtube_service", return_value=service), \
                    patch("googleapiclient.http.MediaFileUpload"), \
                    patch.object(web_app, "YOUTUBE_PROCESSING_MAX_POLLS", 1):
                web_app.upload_clip(publish_id, clip, "unlisted", "Edited YouTube title")
        body = service.videos.return_value.insert.call_args.kwargs["body"]
        self.assertEqual(body["status"]["privacyStatus"], "unlisted")
        self.assertEqual(body["snippet"]["title"], "Edited YouTube title")
        self.assertEqual(body["snippet"]["description"], "Generated SEO description #Shorts")
        self.assertEqual(body["snippet"]["tags"], ["topic", "Shorts"])
        self.assertNotIn("client_secret", body)
        self.assertEqual(observed_progress, [0, 63])
        self.assertEqual(web_app.PUBLISH_JOBS[publish_id]["status"], "done")

    def test_valid_oauth_settings_return_redirect_uri(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "youtube_client.json"
            with patch.object(web_app, "YOUTUBE_CLIENT_FILE", target):
                response = self.client.post(
                    "/api/youtube/settings",
                    data={"clientId": "client-id", "clientSecret": "client-secret"},
                )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.get_json()["redirectUri"],
                web_app.YOUTUBE_REDIRECT_URI,
            )
            self.assertTrue(target.is_file())

    def test_oauth_connect_redirects_to_google(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "youtube_client.json"
            target.write_text(
                '{"web":{"client_id":"test-client","client_secret":"test-secret",'
                '"auth_uri":"https://accounts.google.com/o/oauth2/auth",'
                '"token_uri":"https://oauth2.googleapis.com/token",'
                '"redirect_uris":["http://127.0.0.1:5000/oauth2callback"]}}',
                encoding="utf-8",
            )
            with patch.object(web_app, "YOUTUBE_CLIENT_FILE", target):
                response = self.client.get("/youtube/connect", base_url="http://localhost:5000")
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response.location.startswith("https://accounts.google.com/"))
            state = parse_qs(urlparse(response.location).query)["state"][0]
            self.assertEqual(web_app.OAUTH_FLOWS[state]["parent_origin"], "http://localhost:5000")
            web_app.OAUTH_FLOWS.clear()

    def test_oauth_callback_returns_to_the_origin_that_opened_login(self):
        state = "test-state"
        flow = MagicMock()
        flow.credentials.to_json.return_value = "{}"
        web_app.OAUTH_FLOWS[state] = {
            "flow": flow,
            "parent_origin": "http://localhost:5000",
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "youtube_token.json"
            with patch.object(web_app, "YOUTUBE_TOKEN_FILE", target):
                response = self.client.get(
                    f"/oauth2callback?state={state}&code=test",
                    base_url="http://127.0.0.1:5000",
                )
            self.assertTrue(target.is_file())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "http://localhost:5000/?youtube=connected")

    def test_metadata_fallback_generates_complete_publish_fields(self):
        with patch.object(gemini_client, "get_api_key", return_value=""):
            metadata = gemini_client.generate_youtube_metadata(
                "A creator explains how better lighting improves the video.",
                "Short #1",
            )
        self.assertIn("lighting", metadata["title"].lower())
        self.assertIn("#Shorts", metadata["hashtags"])
        self.assertIn("#Shorts", metadata["description"])
        self.assertIn("lighting", [tag.lower() for tag in metadata["tags"]])
        self.assertEqual(metadata["source"], "transcript")

    def test_gemini_metadata_is_sanitized_and_includes_hashtags(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps({
            "candidates": [{
                "content": {"parts": [{
                    "text": json.dumps({
                        "title": "Lighting changes everything",
                        "description": "A useful lighting tip.",
                        "hashtags": ["#Lighting", "#Video"],
                        "tags": ["lighting tips", "#Video editing"],
                        "caption": "Better lighting makes videos clearer.",
                        "caption_lines": ["Better lighting", "Clearer videos"],
                    }),
                }]},
            }],
        }).encode("utf-8")
        with patch.object(gemini_client, "get_api_key", return_value="test-key"), \
                patch.object(gemini_client.urllib.request, "urlopen", return_value=response):
            metadata = gemini_client.generate_youtube_metadata(
                "Better lighting makes videos clearer.", "Short #1",
            )
        self.assertEqual(metadata["source"], "gemini")
        self.assertEqual(metadata["title"], "Lighting changes everything")
        self.assertIn("#Shorts", metadata["hashtags"])
        self.assertIn("#Shorts", metadata["description"])
        self.assertNotIn("#", metadata["tags"][1])

    def test_clip_subtitles_are_clipped_and_saved_with_metadata(self):
        captions = [
            {"start": 2, "end": 4, "text": "first phrase"},
            {"start": 4.5, "end": 6, "text": "second phrase"},
        ]
        subtitles = web_app.clip_subtitles(captions, 3, 5)
        self.assertEqual(subtitles, [
            {"start": 0, "end": 1.0, "text": "first phrase"},
            {"start": 1.5, "end": 2, "text": "second phrase"},
        ])
        with tempfile.TemporaryDirectory() as temp_dir:
            out_dir = Path(temp_dir)
            clip = out_dir / "short.mp4"
            clip.write_bytes(b"video")
            with patch.object(web_app.subprocess, "run") as run:
                def fake_ffmpeg(*args, **kwargs):
                    self.assertTrue(kwargs["check"])
                    return Path(args[0][-1]).write_bytes(b"jpeg")

                run.side_effect = fake_ffmpeg
                thumbnail_url = web_app.save_clip_artifacts(
                    "a" * 32, out_dir, clip,
                    {"title": "Title", "description": "Description", "tags": ["video"]},
                    captions, 3, 5, True,
                )
            saved = json.loads(clip.with_name("short.metadata.json").read_text(encoding="utf-8"))
            self.assertTrue(saved["captionsEnabled"])
            self.assertEqual(saved["subtitles"], subtitles)
            self.assertTrue(clip.with_suffix(".srt").is_file())
            self.assertIn("/thumbnails/short.jpg", thumbnail_url)

    def test_missing_publish_metadata_is_generated_and_persisted(self):
        publish_id = "metadata-test"
        web_app.PUBLISH_JOBS[publish_id] = {"status": "preparing", "progress": 0}
        with tempfile.TemporaryDirectory() as temp_dir:
            clip = Path(temp_dir) / "short.mp4"
            clip.write_bytes(b"video")
            with patch.object(core, "get_captions_and_sentences", return_value=(
                    [], [{"start": 0, "end": 2, "text": "A useful cooking tip."}],
            )), patch.object(core, "duration", return_value=2), \
                    patch.object(gemini_client, "get_api_key", return_value=""):
                metadata = web_app.load_or_generate_clip_metadata(clip, publish_id)
            saved = json.loads(clip.with_name("short.metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["title"], saved["title"])
        self.assertIn("cooking", saved["description"].lower())
        self.assertIn("cooking", [tag.lower() for tag in saved["tags"]])

    def test_publish_rejects_invalid_visibility_without_metadata_inputs(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            job_id = "a" * 32
            clip_dir = root / "web_clips" / job_id
            clip_dir.mkdir(parents=True)
            (clip_dir / "short.mp4").write_bytes(b"video")
            with patch.object(web_app, "ROOT", root), \
                    patch.object(web_app, "youtube_credentials", return_value=object()):
                response = self.client.post(
                    f"/api/jobs/{job_id}/clips/short.mp4/publish",
                    json={"visibility": "friends", "title": "must be ignored"},
                )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Visibility", response.get_json()["error"])

    def test_publish_accepts_visibility_without_manual_metadata(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            job_id = "b" * 32
            clip_dir = root / "web_clips" / job_id
            clip_dir.mkdir(parents=True)
            (clip_dir / "short.mp4").write_bytes(b"video")
            with patch.object(web_app, "ROOT", root), \
                    patch.object(web_app, "youtube_credentials", return_value=object()), \
                    patch.object(web_app.threading, "Thread") as thread:
                response = self.client.post(
                    f"/api/jobs/{job_id}/clips/short.mp4/publish",
                    json={"visibility": "private", "title": "ignored", "description": "ignored"},
                )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(thread.call_args.kwargs["args"][2], "private")
        self.assertNotIn("title", web_app.PUBLISH_JOBS[response.get_json()["publishId"]])

    def test_youtube_account_returns_channel_information(self):
        service = MagicMock()
        service.channels.return_value.list.return_value.execute.return_value = {
            "items": [{
                "id": "channel-id",
                "snippet": {
                    "title": "Creator Channel",
                    "thumbnails": {"default": {"url": "https://example.test/avatar.jpg"}},
                },
            }],
        }
        with patch.object(web_app, "youtube_credentials", return_value=object()), \
                patch.object(web_app, "youtube_service", return_value=service):
            response = self.client.get("/api/youtube/account")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["channelName"], "Creator Channel")
        self.assertEqual(response.get_json()["thumbnailUrl"], "https://example.test/avatar.jpg")

    def test_old_youtube_token_without_read_scope_requires_reauthorization(self):
        credentials = MagicMock()
        credentials.has_scopes.return_value = False
        with tempfile.TemporaryDirectory() as temp_dir:
            token_path = Path(temp_dir) / "token.json"
            token_path.write_text("{}", encoding="utf-8")
            with patch.object(web_app, "YOUTUBE_TOKEN_FILE", token_path), \
                    patch("google.oauth2.credentials.Credentials.from_authorized_user_file", return_value=credentials):
                self.assertIsNone(web_app.youtube_credentials())
        credentials.has_scopes.assert_called_once_with(web_app.YOUTUBE_SCOPES)


if __name__ == "__main__":
    unittest.main()
