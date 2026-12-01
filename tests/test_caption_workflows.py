import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4
import wave

import audio_to_srt as workflow
import transcribe


FPS = 24
ANCHOR = 86400


def audio_clip(path, start, end, offset, speed):
    return SimpleNamespace(
        GetStart=lambda: ANCHOR + start * FPS,
        GetEnd=lambda: ANCHOR + end * FPS,
        GetLeftOffset=lambda: offset * FPS,
        GetSpeed=lambda: {"Percentage": speed * 100},
        GetMediaPoolItem=lambda: SimpleNamespace(GetClipProperty=lambda: {"File Path": str(path)}),
    )


def subtitle(text, start, end):
    uid = uuid4().hex
    return SimpleNamespace(GetUniqueId=lambda: uid, GetName=lambda: text,
                           GetStart=lambda: start, GetEnd=lambda: end,
                           SetProperty=lambda *_: True)


class TimelineFixture:
    def __init__(self, clips):
        self.clips = clips
        self.tracks = [SimpleNamespace(name="Original", enabled=True,
                                       items=[subtitle("Original caption", ANCHOR, ANCHOR + 12)])]
        self.marks = {"audio": {"in": 30, "out": 173}, "video": {"in": 0, "out": 240}}
        self.playhead = "01:00:00:06"

    def GetUniqueId(self):
        return "test-timeline"

    def GetName(self):
        return "Caption workflow test"

    def GetStartFrame(self):
        return ANCHOR

    def GetSetting(self, key):
        return {"timelineFrameRate": str(FPS), "timelineResolutionWidth": "1920",
                "timelineResolutionHeight": "1080"}.get(key)

    def GetMarkInOut(self):
        return self.marks

    def GetTrackCount(self, kind):
        return len(self.tracks) if kind == "subtitle" else 1

    def GetTrackName(self, kind, index):
        return self.tracks[index - 1].name if kind == "subtitle" else "Test voice"

    def SetTrackName(self, kind, index, name):
        self.tracks[index - 1].name = name
        return True

    def GetTrackEnable(self, kind, index):
        return self.tracks[index - 1].enabled

    def SetTrackEnable(self, kind, index, value):
        self.tracks[index - 1].enabled = value
        return True

    def GetItemListInTrack(self, kind, index):
        return self.tracks[index - 1].items if kind == "subtitle" else self.clips

    def GetCurrentTimecode(self):
        return self.playhead

    def SetCurrentTimecode(self, timecode):
        self.playhead = timecode
        return True

    def AddTrack(self, kind):
        self.tracks.append(SimpleNamespace(name="Subtitles", enabled=True, items=[]))
        return True

    def DeleteTrack(self, kind, index):
        self.tracks.pop(index - 1)
        return True

    def ImportMedia(self, paths):
        return [transcribe.parse_srt(path) for path in paths]

    def AppendToTimeline(self, clips):
        info, = clips
        items = [subtitle(text, info["recordFrame"] + int(start * FPS),
                          info["recordFrame"] + int(end * FPS))
                 for start, end, text in info["mediaPoolItem"]]
        self.tracks[info["trackIndex"] - 1].items.extend(items)
        return items


class CaptionWorkflowTest(unittest.TestCase):
    def test_generate_sync_and_undo_on_one_edited_timeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            source_one = directory / "First source.wav"
            source_two = directory / "Second source.wav"
            source_one.touch()
            source_two.touch()
            srt_input = directory / "existing.srt"
            srt_input.write_text(
                "1\n00:00:01,000 --> 00:00:02,000\nAlpha\n\n"
                "2\n00:00:02,100 --> 00:00:03,000\nBeta\n\n"
                "3\n00:00:03,100 --> 00:00:04,000\nOutside\n\n", encoding="utf-8")
            timeline = TimelineFixture([audio_clip(source_one, 1, 3, 30, 2),
                                        audio_clip(source_two, 6, 10, 4, 0.5)])
            original, = timeline.tracks
            project = SimpleNamespace(GetCurrentTimeline=lambda: timeline, GetMediaPool=lambda: timeline)
            manager = SimpleNamespace(GetCurrentProject=lambda: project, SaveProject=lambda: True)
            resolve = SimpleNamespace(GetProjectManager=lambda: manager)
            requests, reports = [], []
            raw = transcribe._RawW
            replies = {
                str(source_one): [raw("Cut", 30.1, 30.2, None), raw("Alpha", 31, 31.2, None)],
                str(source_two): [raw("Beta", 4.5, 4.7, None), raw("Outside", 5, 5.2, None)],
            }
            action = "generate"

            def submit(run):
                workflow.write_text(run.selection, json.dumps({
                    "action": action, "chosen": "Track 1: Test voice", "settings": "30,1,3",
                    "lang_code": "eng", "min_secs": "2", "srt_input_path": str(srt_input),
                }))
                return True

            def transcribe_in_process(run):
                with patch.object(sys, "argv", ["transcribe.py", "--args-file", run.args]):
                    transcribe.main()
                return 0, None

            def speech_to_text(path, windows, *_args, strict_slice=False):
                requests.append((path, windows, strict_slice))
                return replies[path]

            def verify_track(expected):
                track = timeline.tracks[-1]
                self.assertTrue(track.name.startswith("Srutilekha "))
                self.assertEqual([(item.GetName(), item.GetStart() - ANCHOR) for item in track.items], expected)
                return track

            with (patch.object(workflow, "LOGS_DIR", tmp),
                  patch.object(workflow, "PACKAGED", False),
                  patch.object(workflow, "LOADER_PY", str(Path(workflow.__file__).with_name("loader.pyw"))),
                  patch.object(workflow, "get_resolve", return_value=resolve),
                  patch.object(workflow, "alert_error", side_effect=lambda title, message: self.fail(f"{title}: {message}")),
                  patch.object(workflow, "load_style", return_value={}),
                  patch.object(workflow, "log"),
                  patch.object(workflow.Run, "launch_loader", new=submit),
                  patch.object(workflow.Run, "wait_for_done", new=transcribe_in_process),
                  patch.object(workflow.Run, "report", new=lambda _run, msg: reports.append(msg)),
                  patch.dict(os.environ, {"ELEVENLABS_API_KEY": "test-key", "ELEVENLABS_LANGUAGE": ""}),
                  patch.object(transcribe, "load_dotenv"),
                  patch.object(transcribe, "fetch_words_ranged", side_effect=speech_to_text),
                  patch.object(transcribe, "apply_sync_correction", side_effect=lambda cues, *_: cues)):
                workflow.main()
                generated = verify_track([("Alpha", 36), ("Beta", 168)])
                self.assertEqual(generated.items[-1].GetEnd() - ANCHOR, 174)
                self.assertEqual(requests, [(str(source_one), [(30.5, 34.0)], True),
                                            (str(source_two), [(4.0, 4.625)], True)])
                self.assertFalse(original.enabled)

                action = "sync"
                workflow.main()
                synced = verify_track([("Alpha", 36), ("Beta", 168), ("Outside", 192)])
                self.assertEqual(len(requests), 4)
                self.assertFalse(generated.enabled)
                self.assertIn("3 subtitle cues re-timed", reports[-1])

                timeline.tracks[:] = [synced, original, generated]
                action = "undo"
                workflow.main()
                self.assertEqual(timeline.tracks, [original, generated])
                self.assertTrue(generated.enabled)
                self.assertFalse(original.enabled)
                self.assertIn("Removed the last generated caption track", reports[-1])
                self.assertEqual(timeline.GetCurrentTimecode(), "01:00:00:06")

    def test_reversed_clip_is_rejected_only_if_in_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = SimpleNamespace(ranges=str(Path(tmp) / "ranges"))
            reverse = audio_clip("Reverse.wav", 0, 2, 10, -1)
            with self.assertRaisesRegex(RuntimeError, "reversed or frozen"):
                workflow.collect_clip_ranges(run, None, [reverse], FPS, ANCHOR)
            self.assertEqual(workflow.collect_clip_ranges(
                run, None, [reverse], FPS, ANCHOR, bounds=(ANCHOR + 48, ANCHOR + 72)), (0, ""))

    def test_marked_slice_failure_never_uploads_the_full_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            with (patch.object(transcribe, "_cache_dir", return_value=tmp),
                  patch.object(transcribe, "_slice_audio", return_value=False),
                  patch.object(transcribe, "fetch_words") as full,
                  patch.object(transcribe, "_transcribe_upload") as upload):
                with self.assertRaises(transcribe.MarkedAudioSliceFailed):
                    transcribe.fetch_words_ranged("take.wav", [(1, 2)], "eng", False, None,
                                                   strict_slice=True)
                full.assert_not_called()
                upload.assert_not_called()

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is not on PATH")
    def test_ffmpeg_can_slice_one_high_frame_rate_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, dest = [str(Path(tmp) / f"{name}.wav") for name in ("source", "dest")]
            with wave.open(source, "wb") as f:
                f.setparams((1, 2, 16000, 0, "NONE", ""))
                f.writeframes(b"\x00" * 32000)
            self.assertTrue(transcribe._slice_audio(source, 0.5, 0.5 + 1 / 60, dest))
            with wave.open(dest) as f:
                self.assertAlmostEqual(f.getnframes() / f.getframerate(), 1 / 60, delta=1 / 16000)
