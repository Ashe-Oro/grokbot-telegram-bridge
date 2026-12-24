#!/usr/bin/env python3
"""Offline tests for outgoing media in the outbox (Telegram mocked; nothing is sent).
Run: python3 test_outbox_media.py"""
import email.parser, email.policy, json, os, time, unittest, urllib.error
from unittest.mock import patch

from test_media import Base, FakeResp, FAKE_TOKEN, OWNER, MEMBER, relay

GROUP = -1001234567890

class TestOutboxMedia(Base):
    def setUp(self):
        super().setUp()
        with relay.state() as s:
            s["admin_groups"][str(OWNER)] = [GROUP]
        os.mkdir(relay.upload_dir())
        self.uploads, self.text_calls = [], []
        self.upload_error = None
        self.mid = 100
        def urlopen(req, timeout=None):
            self.uploads.append(req)
            if self.upload_error:
                raise self.upload_error
            self.mid += 1
            return FakeResp(json.dumps({"ok": True, "result": {"message_id": self.mid}}).encode())
        self._p = patch("urllib.request.urlopen", urlopen); self._p.start()
        orig = relay.tg
        def tg(method, params=None, timeout=35):
            if method == "sendMessage":
                self.text_calls.append(params)
                self.mid += 1
                return {"message_id": self.mid}
            return orig(method, params, timeout)
        relay.tg = tg

    def tearDown(self):
        self._p.stop()
        super().tearDown()

    def write(self, name, obj):
        p = os.path.join(relay.OUTBOX, name)
        with open(p, "w") as f:
            json.dump(obj, f)
        old = time.time() - 5
        os.utime(p, (old, old))
        return p

    def media(self, name, data):
        p = os.path.join(relay.upload_dir(), name)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def failed(self):
        return sorted(os.listdir(relay.FAILED))

    def pending(self):
        return sorted(n for d in (relay.OUTBOX, relay.outbox_work_dir())
                      for n in os.listdir(d) if n.endswith((".json", ".work")))

    def parts(self, req):
        ctype = req.get_header("Content-type")
        msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
            b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + b"".join(req.data))
        out = {}
        for part in msg.iter_parts():
            out[part.get_param("name", header="content-disposition")] = (
                part.get_payload(decode=True), part.get_filename())
        return out

    def method(self, req):
        return req.full_url.rsplit("/", 1)[1]

    def test_text_only_still_sendmessage(self):
        self.write("1.json", {"chat_id": GROUP, "text": "hello", "reply_to_message_id": 3})
        relay.drain_outbox_once()
        self.assertEqual(self.uploads, [])
        self.assertEqual(self.text_calls, [{"chat_id": GROUP, "text": "hello",
                                           "reply_to_message_id": 3, "allow_sending_without_reply": True}])
        self.assertEqual(self.pending(), [])
        self.assertIn("sent reply '1.json'", self.out.getvalue())
        self.assertNotIn("media=", self.out.getvalue())

    def test_outbox_filenames_are_escaped_in_logs(self):
        sent, rejected, deferred = [f"{n}é\r\n\x1b[31m.json" for n in range(3)]
        self.write(sent, {"chat_id": OWNER, "text": "ok"})
        self.write(rejected, {"chat_id": OWNER, "text": None})
        self.write(deferred, {"chat_id": OWNER, "media_path": self.media("clip", b"x")})
        self.upload_error = urllib.error.URLError("down")
        relay.drain_outbox_once()
        log = self.out.getvalue()
        self.assertIn(f"sent reply {sent!a} ", log)
        self.assertIn(f"outbox rejected {rejected!a}:", log)
        self.assertIn(f"reply {deferred!a} deferred:", log)
        self.assertNotRegex(log, r"[\r\x1b]")
        self.assertEqual(len(log.splitlines()), 3)
        self.assertEqual(self.failed(), [rejected])
        self.assertEqual(self.pending(), [deferred])

    def test_text_reply_reference_only_on_first_chunk(self):
        for n, bad in enumerate(({"text": 3}, {"text": "hi", "reply_to_message_id": "3"},
                                 {"text": "hi", "reply_to_message_id": True})):
            self.write(f"{n}.json", {"chat_id": OWNER, **bad})
        self.write("3.json", {"chat_id": OWNER, "text": "a" * 4097, "reply_to_message_id": 3})
        relay.drain_outbox_once()
        self.assertEqual(self.failed(), ["0.json", "1.json", "2.json"])
        self.assertEqual(self.text_calls, [
            {"chat_id": OWNER, "text": "a" * 4096, "reply_to_message_id": 3,
             "allow_sending_without_reply": True},
            {"chat_id": OWNER, "text": "a"}])
        self.assertFalse(self.uploads)

    def test_video_calls_sendvideo_with_bytes(self):
        data = b"\x00\x00\x00\x18ftypmp42" + os.urandom(2000)
        v = self.media("clip.mp4", data)
        self.write("2.json", {"chat_id": GROUP, "text": "Here is the clip", "media_path": v})
        relay.drain_outbox_once()
        self.assertEqual(len(self.uploads), 1)
        req = self.uploads[0]
        self.assertEqual(self.method(req), "sendVideo")
        self.assertTrue(req.get_header("Content-type").startswith("multipart/form-data; boundary="))
        parts = self.parts(req)
        self.assertEqual(parts["video"][0], data)
        self.assertEqual(parts["video"][1], "clip.mp4")
        self.assertEqual(parts["chat_id"][0], str(GROUP).encode())
        self.assertEqual(parts["caption"][0], b"Here is the clip")
        self.assertEqual(self.text_calls, [])
        self.assertEqual(self.pending(), [])
        log = self.out.getvalue()
        self.assertIn("media=video", log)
        self.assertNotIn("Here is the clip", log)
        self.assertNotIn(v, log)

    def test_upload_larger_than_download_limit_allowed(self):
        size = relay.MAX_FILE + 1024
        self.assertLessEqual(size, relay.MAX_UPLOAD)
        v = self.media("bigclip.mp4", b"x")
        os.truncate(v, size)
        m = relay.outbox_media({"media_path": v})
        self.assertEqual((m["type"], m["size"]), ("video", size))
        self.write("3.json", {"chat_id": GROUP, "media_path": v})
        relay.drain_outbox_once()
        self.assertEqual(self.method(self.uploads[0]), "sendVideo")
        self.assertEqual(len(self.parts(self.uploads[0])["video"][0]), size)
        self.assertNotIn("caption", self.parts(self.uploads[0]))

    def test_photo_calls_sendphoto(self):
        p = self.media("pic.PNG", b"\x89PNG fake")
        self.write("4.json", {"chat_id": OWNER, "text": "", "media_path": p, "reply_to_message_id": 9})
        relay.drain_outbox_once()
        req = self.uploads[0]
        self.assertEqual(self.method(req), "sendPhoto")
        parts = self.parts(req)
        self.assertEqual(parts["photo"][0], b"\x89PNG fake")
        self.assertEqual(parts["reply_to_message_id"][0], b"9")

    def test_type_inference_and_override(self):
        cases = {"a.jpg": "photo", "a.jpeg": "photo", "a.webp": "photo", "a.mov": "video", "a.mp3": "audio",
                 "a.m4a": "audio", "a.ogg": "audio", "a.pdf": "document", "a.bin": "document"}
        for name, want in cases.items():
            self.assertEqual(relay.outbox_media({"media_path": self.media(name, b"x")})["type"], want, name)
        self.assertEqual(relay.outbox_media({"media_path": self.media("b.mp4", b"x"), "media_type": "document"})["type"], "document")
        big = self.media("big.png", b"x")
        os.truncate(big, relay.MAX_PHOTO_UPLOAD + 1)
        self.assertEqual(relay.outbox_media({"media_path": big})["type"], "document")
        d = self.media("doc.pdf", b"%PDF")
        self.write("5.json", {"chat_id": GROUP, "media_path": d})
        relay.drain_outbox_once()
        self.assertEqual(self.method(self.uploads[-1]), "sendDocument")
        self.assertIn("document", self.parts(self.uploads[-1]))
        audio = self.media("note.mp3", b"ID3")
        self.write("5b.json", {"chat_id": GROUP, "media_path": audio, "media_type": "audio"})
        relay.drain_outbox_once()
        self.assertEqual(self.method(self.uploads[-1]), "sendAudio")
        self.assertIn("audio", self.parts(self.uploads[-1]))

    def test_upload_root_traversal_and_links(self):
        good = self.media("ok.txt", b"ok")
        link = os.path.join(relay.upload_dir(), "parent")
        os.symlink(self.tmp, link)
        hard = os.path.join(relay.upload_dir(), "hard")
        os.link(relay.STATE, hard)
        for n, path in enumerate((relay.STATE, os.path.relpath(good), "uploads/ok.txt",
                                  os.path.join(relay.upload_dir(), "..", "state.json"),
                                  os.path.join(link, "state.json"), hard)):
            self.write(f"{n}.json", {"chat_id": OWNER, "media_path": path})
        relay.drain_outbox_once()
        self.assertEqual(len(self.failed()), 6)
        self.assertFalse(self.uploads)
        self.assertNotIn(relay.STATE, self.out.getvalue())

    def test_configured_upload_root_and_parent_swap(self):
        root = os.path.join(self.tmp, "staging")
        sub = os.path.join(root, "sub")
        os.makedirs(sub)
        path = os.path.join(sub, "state.json")
        with open(path, "wb") as f:
            f.write(b"example")
        other = self.media("other.txt", b"example")
        with patch.dict(os.environ, GROKBOT_UPLOAD_DIR=root):
            media = relay.outbox_media({"media_path": path})
            self.assertEqual(relay.read_media_bytes(media), b"example")
            os.rename(sub, sub + ".old")
            os.symlink(self.tmp, sub)
            with self.assertRaises(relay.OutboxReject):
                relay.send_media(OWNER, media, "")
            with self.assertRaises(relay.OutboxReject):
                relay.outbox_media({"media_path": other})
        self.assertFalse(self.uploads)

    def test_upload_tree_cannot_include_credentials(self):
        root = relay.upload_dir()
        other = self.media("other", b"example")
        staged = relay.outbox_media({"media_path": other})
        os.mkdir(os.path.join(root, "config"))
        path = self.media("config/example.env", b"example")
        with patch.dict(os.environ, GROKBOT_SECRETS_FILE=""):
            for settings in (patch.object(relay.bridge_config, "DEFAULT_SECRETS", path),
                             patch.object(relay.bridge_config, "DOTENV_PATH", path),
                             patch.dict(os.environ, GROKBOT_SECRETS_FILE=root + "/./config//example.env")):
                with settings, patch.object(relay, "open_nofollow") as opener:
                    with self.assertRaises(relay.OutboxReject):
                        relay.outbox_media({"media_path": path})
                    with self.assertRaises(relay.OutboxReject):
                        relay.read_media_bytes(staged)
                    opener.assert_not_called()
        with patch.dict(os.environ, GROKBOT_SECRETS_FILE=root + "-other/example.env"):
            self.assertEqual(relay.read_media_bytes(staged), b"example")

    def test_real_data_directory_protected_through_parent_alias(self):
        root = relay.upload_dir()
        alias = os.path.join(self.tmp, "alias")
        os.symlink(root, alias)
        os.mkdir(os.path.join(root, "data"))
        path = self.media("data/state.json", b"example")
        with patch.object(relay, "HOME", os.path.join(alias, "data")), \
             patch.dict(os.environ, GROKBOT_UPLOAD_DIR=root):
            with self.assertRaises(relay.OutboxReject):
                relay.outbox_media({"media_path": path})

    def test_invalid_timeout_does_not_stall_direct_drain(self):
        self.assertEqual(relay.upload_timeout(), 300)
        self.write("1.json", {"chat_id": OWNER, "media_path": self.media("clip", b"x")})
        self.write("2.json", {"chat_id": OWNER, "text": "ok"})
        with patch.dict(os.environ, GROKBOT_UPLOAD_TIMEOUT="300s"):
            relay.drain_outbox_once()
        self.assertEqual(self.failed(), ["1.json"])
        self.assertFalse(self.pending() or self.uploads)
        self.assertEqual([p["text"] for p in self.text_calls], ["ok"])
        self.assertIn("GROKBOT_UPLOAD_TIMEOUT", self.out.getvalue())

    def test_missing_failed_directory_recreated(self):
        os.rmdir(relay.FAILED)
        self.write("bad.json", {"chat_id": OWNER, "text": None})
        relay.drain_outbox_once()
        self.assertEqual(self.failed(), ["bad.json"])
        self.assertEqual(os.stat(relay.FAILED).st_mode & 0o777, 0o700)

    def test_failed_symlink_retains_input_and_limits_warnings(self):
        os.rmdir(relay.FAILED)
        os.symlink(relay.MEDIA, relay.FAILED)
        self.write("1.json", {"chat_id": OWNER, "text": None})
        self.write("2.json", {"chat_id": OWNER, "text": "ok"})
        with patch.object(relay, "_next_failed_warning", 0), \
             patch.object(time, "monotonic", side_effect=[1, 2, 61]):
            for _ in range(3):
                relay.drain_outbox_once()
        self.assertEqual(self.out.getvalue().count("could not move"), 2)
        self.assertEqual(os.listdir(relay.MEDIA), [])
        self.assertEqual(self.pending(), ["1.json"])
        self.assertEqual([p["text"] for p in self.text_calls], ["ok"])
        os.unlink(relay.FAILED)
        relay.drain_outbox_once()
        self.assertEqual(self.failed(), ["1.json"])

    def test_private_failure_fallback_prevents_resend(self):
        os.rmdir(relay.FAILED)
        os.symlink(relay.MEDIA, relay.FAILED)
        self.write("1.json", {"chat_id": OWNER, "text": "invalid"})
        with patch.object(relay, "send_text", side_effect=relay.TgError(400, "bad")) as send:
            relay.drain_outbox_once()
            relay.drain_outbox_once()
            send.assert_called_once()
        self.assertFalse(self.pending() or os.listdir(relay.MEDIA))
        self.assertEqual(os.listdir(os.path.join(relay.outbox_work_dir(), "failed")), ["1.json"])

    def test_recheck_photo_size_on_read(self):
        p = self.media("image.png", b"x")
        with patch.object(relay, "MAX_PHOTO_UPLOAD", 2), patch.object(relay, "read_media_bytes", return_value=b"abc"):
            relay.send_media(OWNER, relay.outbox_media({"media_path": p}), "")
        self.assertEqual(self.method(self.uploads[0]), "sendDocument")
        self.assertEqual(self.parts(self.uploads[0])["document"][0], b"abc")

    def test_untrusted_progress_and_null_text(self):
        p = self.media("clip.mp4", b"video")
        for i, progress in enumerate(({"media_sent": True}, {"media_sent": False},
                                      {"media_sent": "false"}, {"sent_chars": 1}, {"next_attempt": 0})):
            self.write(f"{i}.json", {"chat_id": OWNER, "media_path": p, **progress})
        self.write("5.json.work", {"chat_id": OWNER, "media_path": p, "media_sent": True})
        self.write("6.json", {"chat_id": OWNER, "text": None})
        relay.drain_outbox_once()
        self.assertFalse(self.uploads or self.text_calls)
        self.assertEqual(len(self.failed()), 7)
        self.assertNotIn("sent reply", self.out.getvalue())

    def test_recovery_requires_boolean_progress(self):
        relay.drain_outbox_once()
        for i, invalid in enumerate((1, 0, None, "false", {}, [])):
            relay.atomic_json(os.path.join(relay.outbox_work_dir(), f"{i}.json"),
                              {"chat_id": OWNER, "media_path": self.media("pic.jpg", b"x"),
                               "media_sent": invalid, "text": "x"*1200})
        relay.drain_outbox_once()
        self.assertEqual(len(self.failed()), 6)
        self.assertFalse(self.uploads or self.text_calls)

    def test_surrogate_does_not_block_next_reply(self):
        path = self.media("clip.mp4", b"x")
        self.write("1.json", {"chat_id": OWNER, "media_path": path, "text": "\ud800"})
        self.write("2.json", {"chat_id": OWNER, "media_path": path, "extra": "\udfff"})
        self.write("3.json", {"chat_id": OWNER, "text": "ok"})
        relay.drain_outbox_once()
        self.assertEqual(self.failed(), ["1.json", "2.json"])
        self.assertEqual([p["text"] for p in self.text_calls], ["ok"])
        self.assertFalse(self.uploads)

    def test_unicode_filename_and_multipart_buffer(self):
        data = b"unique media bytes"
        name = '東京_é"\r\n.mp4'
        media = relay.outbox_media({"media_path": self.media(name, data)})
        with patch.dict(os.environ, GROKBOT_UPLOAD_TIMEOUT="42"), \
             patch.object(relay, "read_media_bytes", return_value=data), \
             patch.object(urllib.request, "urlopen", wraps=urllib.request.urlopen) as post:
            relay.send_media(OWNER, media, "")
        req = self.uploads[0]
        self.assertEqual(post.call_args.kwargs["timeout"], 42)
        self.assertIs(req.data[-2], data)
        self.assertEqual(int(req.get_header("Content-length")), len(b"".join(req.data)))
        self.assertIn('filename="東京_é___.mp4"'.encode(), req.data[-3])

    def test_lost_upload_ack_retries(self):
        self.upload_error = TimeoutError()
        self.write("ack.json", {"chat_id": OWNER, "media_path": self.media("clip.mp4", b"x")})
        relay.drain_outbox_once()
        self.upload_error = None
        with patch.object(time, "time", return_value=time.time() + 10):
            relay.drain_outbox_once()
        self.assertEqual(len(self.uploads), 2)
        self.assertFalse(self.pending())

    def test_legacy_seen_chat_rejected_for_media(self):
        with relay.state() as s:
            s["seen_chats"] = [MEMBER]
        self.write("seen.json", {"chat_id": MEMBER, "media_path": self.media("clip.mp4", b"x")})
        relay.drain_outbox_once()
        self.assertEqual(self.failed(), ["seen.json"])
        self.assertFalse(self.uploads)

    def test_progress_does_not_follow_tmp_or_lock_symlinks(self):
        target = self.media("target", b"unchanged")
        relay.drain_outbox_once()
        for directory in (relay.OUTBOX, relay.outbox_work_dir()):
            for suffix in (".tmp", ".work.tmp"):
                os.symlink(target, os.path.join(directory, "entry.json" + suffix))
        os.chmod(target, 0o400)
        os.symlink(target, os.path.join(relay.OUTBOX, ".drain.lock"))
        self.write("entry.json", {"chat_id": OWNER, "media_path": self.media("clip.mp4", b"video"),
                                  "text": "x" * 1200})
        relay.drain_outbox_once()
        self.assertEqual(len(self.uploads), 1)
        self.assertEqual(len(self.text_calls), 1)
        with open(target, "rb") as f:
            self.assertEqual(f.read(), b"unchanged")
        self.assertEqual(os.stat(target).st_mode & 0o777, 0o400)

    def test_missing_media_goes_to_failed(self):
        self.write("6.json", {"chat_id": GROUP, "text": "x", "media_path": os.path.join(relay.upload_dir(), "nope.mp4")})
        relay.drain_outbox_once()
        self.assertEqual(self.uploads, [])
        self.assertEqual(self.failed(), ["6.json"])
        self.assertIn("media_path does not exist", self.out.getvalue())

    def test_directory_and_symlink_rejected(self):
        d = os.path.join(relay.upload_dir(), "adir.mp4"); os.mkdir(d)
        real = self.media("real.mp4", b"x")
        link = os.path.join(relay.upload_dir(), "link.mp4"); os.symlink(real, link)
        self.write("7.json", {"chat_id": GROUP, "media_path": d})
        self.write("8.json", {"chat_id": GROUP, "media_path": link})
        relay.drain_outbox_once()
        self.assertEqual(self.uploads, [])
        self.assertEqual(self.failed(), ["7.json", "8.json"])
        log = self.out.getvalue()
        self.assertIn("not a regular file", log); self.assertIn("is a symlink", log)

    def test_empty_file_rejected(self):
        empty = self.media("empty.mp4", b"")
        self.write("8b.json", {"chat_id": GROUP, "media_path": empty})
        relay.drain_outbox_once()
        self.assertEqual(self.uploads, [])
        self.assertEqual(self.failed(), ["8b.json"])
        self.assertIn("media file is empty", self.out.getvalue())

    def test_oversized_rejected(self):
        big = self.media("huge.mp4", b"x")
        os.truncate(big, relay.MAX_UPLOAD + 1)
        self.write("9.json", {"chat_id": GROUP, "media_path": big})
        relay.drain_outbox_once()
        self.assertEqual(self.uploads, [])
        self.assertEqual(self.failed(), ["9.json"])
        self.assertIn("over Telegram's 50 MB upload limit", self.out.getvalue())

    def test_exactly_50mb_allowed(self):
        f = self.media("edge.mp4", b"x")
        os.truncate(f, relay.MAX_UPLOAD)
        self.assertEqual(relay.outbox_media({"media_path": f})["size"], relay.MAX_UPLOAD)

    def test_invalid_media_type_rejected(self):
        self.write("10.json", {"chat_id": GROUP, "media_path": self.media("c.mp4", b"x"), "media_type": "sticker"})
        relay.drain_outbox_once()
        self.assertEqual(self.failed(), ["10.json"])

    def test_long_caption_sent_as_followup(self):
        v = self.media("long.mp4", b"vid")
        text = "y" * 1500
        self.write("11.json", {"chat_id": GROUP, "text": text, "media_path": v, "reply_to_message_id": 4})
        relay.drain_outbox_once()
        parts = self.parts(self.uploads[0])
        self.assertNotIn("caption", parts)
        self.assertEqual(parts["reply_to_message_id"][0], b"4")
        self.assertEqual([c["text"] for c in self.text_calls], [text])
        self.assertNotIn("reply_to_message_id", self.text_calls[0])
        self.assertNotIn(text, self.out.getvalue())

    def test_caption_exactly_1024_is_caption(self):
        v = self.media("c1024.mp4", b"vid")
        self.write("12.json", {"chat_id": GROUP, "text": "z" * 1024, "media_path": v})
        relay.drain_outbox_once()
        self.assertEqual(self.parts(self.uploads[0])["caption"][0], b"z" * 1024)
        self.assertEqual(self.text_calls, [])

    def test_retry_on_429_does_not_resend_media(self):
        v = self.media("retry.mp4", b"vid")
        text = "w" * 1100
        self.write("13.json", {"chat_id": GROUP, "text": text, "media_path": v})
        orig = relay.tg
        errs = [relay.TgError(429, "slow", 1)]
        def tg(method, params=None, timeout=35):
            if method == "sendMessage" and errs:
                raise errs.pop()
            return orig(method, params, timeout)
        relay.tg = tg
        relay.drain_outbox_once()
        self.assertEqual(len(self.uploads), 1)
        work = os.path.join(relay.outbox_work_dir(), "13.json")
        with open(work) as f:
            rec = json.load(f)
        self.assertTrue(rec["media_sent"])
        os.unlink(v)
        rec["next_attempt"] = 0
        with open(work, "w") as f:
            json.dump(rec, f)
        old = time.time() - 5; os.utime(work, (old, old))
        relay.drain_outbox_once()
        self.assertEqual(len(self.uploads), 1)
        self.assertEqual(self.pending(), [])
        self.assertEqual([c["text"] for c in self.text_calls], [text])

    def test_upload_network_error_deferred(self):
        v = self.media("net.mp4", b"vid")
        self.write("14.json", {"chat_id": GROUP, "media_path": v})
        self.upload_error = urllib.error.URLError("down")
        relay.drain_outbox_once()
        work = os.path.join(relay.outbox_work_dir(), "14.json")
        self.assertTrue(os.path.exists(work))
        self.assertIn("deferred", self.out.getvalue())
        self.assertNotIn(FAKE_TOKEN, self.out.getvalue())

    def test_unknown_chat_rejected_for_media(self):
        v = self.media("u.mp4", b"vid")
        self.write("15.json", {"chat_id": -424242, "media_path": v})
        relay.drain_outbox_once()
        self.assertEqual(self.uploads, [])
        self.assertEqual(self.failed(), ["15.json"])

    def test_incoming_regular_video_saved_as_document(self):
        self._p.stop()   # incoming uses the mocked tg/getFile from Base
        try:
            self.files = {"vid": b"\x00\x00\x00\x18ftypmp42video"}
            self.upd(40, {"date": int(time.time()), "video": {"file_id": "vid", "mime_type": "video/mp4", "file_name": "holiday.mp4",
                                    "file_size": len(self.files["vid"])}, "caption": "look"})
            self.assertEqual(len(self.forwarded), 1, self.out.getvalue())
            ev = self.forwarded[0]
            self.assertEqual((ev["kind"], ev["text"]), ("document", "look"))
            self.assertTrue(ev["media_path"].endswith("/40/media.mp4"), ev["media_path"])
            with open(ev["media_path"], "rb") as f:
                self.assertEqual(f.read(), self.files["vid"])
            self.assertEqual(ev["file_name"], "holiday.mp4")
            self.assertNotIn("look", self.out.getvalue())
            self.assertNotIn("unsupported message", self.out.getvalue())
        finally:
            self._p.start()

    def test_video_extension_allowlist(self):
        for name, mime, want in (("a.exe", "video/mp4", ".mp4"), ("a.sh", "video/webm", ".webm"),
                                 ("a.MOV", None, ".mov"), ("a.cmd", None, ".mp4")):
            info = relay.extract_media({"video": {"file_id": "v", "file_name": name, "mime_type": mime}})
            self.assertEqual(info["ext"], want)
            self.assertEqual(info["file_name"], name)

    def test_member_video_not_downloaded(self):
        self._p.stop()
        try:
            with relay.state() as s:
                s["roles"][str(MEMBER)] = "member"
                if MEMBER not in s["allowlist"]:
                    s["allowlist"].append(MEMBER)
            self.files = {"vid": b"video-bytes"}
            self.upd(41, {"video": {"file_id": "vid", "mime_type": "video/mp4", "file_name": "clip.mp4",
                                    "file_size": 11}, "caption": "watch this"}, user=MEMBER)
            self.assertFalse(self.forwarded)
            self.assertFalse(self.llm)
            self.assertFalse(self.urls)
            self.assertIn("only open videos from admins", self.text_calls[0]["text"])
        finally:
            self._p.start()

if __name__ == "__main__":
    unittest.main(verbosity=2)
