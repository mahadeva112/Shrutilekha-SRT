import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest import mock

import web_run
import web_studio

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = json.loads((ROOT / "tests" / "data" / "tk_editor_golden.json").read_text(encoding="utf-8"))
PROMPT = {"items": ["Track 1: Audio 1", "Track 2: Audio 2"],
          "defaults": {"lang": "Hindi", "settings": "30,,3", "review": 0, "shadow": 0},
          "resolution": "1080x1920", "timeline": "Timeline 1", "fps": 25}


class WebStudioTest(unittest.TestCase):
    """GOLDEN holds what the retired Tkinter form did with the same prompt."""

    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.ns = runpy.run_path(str(ROOT / "loader.pyw"))
        self.ctx = dict(languages=self.ns["LANGUAGES"], language_codes=self.ns["LANGUAGE_CODES"],
                        frames=self.ns["FRAME_FORMATS"], default_frame=self.ns["DEFAULT_FRAME"],
                        caption_fonts=self.ns["CAPTION_FONTS"], font_styles=self.ns["FONT_STYLES"],
                        families=[], demo_captions={}, updater=None, frozen=False,
                        run_id=None, run_marker=None)
        patcher = mock.patch("web_studio.data_dir", return_value=self.scratch.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_initial_values_match_the_tk_form(self):
        web = web_studio.initial_values(PROMPT, self.ctx)
        for key, value in GOLDEN["initial_values"].items():
            self.assertEqual(web[key], value, key)

    def test_submit_writes_the_same_selection_as_the_tk_form(self):
        values = web_studio.initial_values(PROMPT, self.ctx)
        values.update(chosen="Track 2: Audio 2", aspect="HD", srt_posy="0.200", max_chars="22",
                      punct=1, color="#ffcc00", review=1)
        sel = web_run.build_selection("generate", values, PROMPT, self.ctx, web_studio.timeline_res)
        self.assertEqual(sel, GOLDEN["generate_selection"])
        self.assertEqual(sel["settings"], "22,1,3")
        self.assertEqual((sel["lang"], sel["lang_code"]), ("Hindi", "hin"))
        self.assertEqual(sel["srt_posy"], str(round(0.2 * 1920)))

    def test_demo_captions_cover_every_language(self):
        self.assertEqual(set(web_studio.DEMO_CAPTIONS), set(self.ns["LANGUAGES"]) - {"Auto-detect"})

    def test_pasted_script_is_saved_as_the_reference_file(self):
        api = web_studio.StudioApi(PROMPT, self.ctx)
        api._window = mock.Mock()
        values = web_studio.initial_values(PROMPT, self.ctx)
        self.assertEqual((values["script_mode"], values["ref_text"]), ("file", ""))
        values.update(script_mode="paste", ref_text="  আমি আজ তোমাকে\nএকটা গল্প বলব।  ", ref_script="C:/old.docx")
        self.assertTrue(api.submit("generate", values)["ok"])
        path = api.result["values"]["ref_script"]
        self.assertEqual(path, web_studio.pasted_script_path())
        self.assertTrue(path.startswith(self.scratch.name))
        self.assertEqual(Path(path).read_text(encoding="utf-8"), "আমি আজ তোমাকে\nএকটা গল্প বলব।\n")
        # transcribe.py reads it like any browsed .txt script
        import transcribe
        self.assertEqual(transcribe.read_reference_script(path), ["আমি", "আজ", "তোমাকে", "একটা", "গল্প", "বলব।"])
        # next launch reopens it as pasted text
        again = web_studio.initial_values(dict(PROMPT, defaults=dict(PROMPT["defaults"], ref_script=path)), self.ctx)
        self.assertEqual((again["script_mode"], again["ref_script"]), ("paste", ""))
        self.assertEqual(again["ref_text"].strip(), "আমি আজ তোমাকে\nএকটা গল্প বলব।")

    def test_script_mode_decides_which_script_is_used(self):
        empty = web_studio.resolve_script({"script_mode": "paste", "ref_text": "   ", "ref_script": "C:/a.docx"})
        self.assertEqual(empty["ref_script"], "")
        browsed = web_studio.resolve_script({"script_mode": "file", "ref_text": "ignored", "ref_script": "C:/a.docx"})
        self.assertEqual(browsed["ref_script"], "C:/a.docx")
        self.assertFalse(Path(web_studio.pasted_script_path()).exists())

    def test_presets_are_shared_with_the_tk_form(self):
        api = web_studio.StudioApi(PROMPT, self.ctx)
        values = web_studio.initial_values(PROMPT, self.ctx)
        values.update(cps="18", diarize=1, max_lines="2")
        self.assertTrue(api.save_preset("Talk", values)["ok"])
        talk = api.load_preset("Talk")["values"]
        # What the Tk form read back from this file: cps, diarize, lines.
        self.assertEqual([talk["cps"], talk["diarize"], talk["max_lines"]], GOLDEN["tk_applied_talk"])
        # A preset the Tk form saved still loads.
        presets = Path(self.scratch.name) / "presets"
        (presets / "FromTk.json").write_text(json.dumps(GOLDEN["tk_preset_file"]), encoding="utf-8")
        loaded = api.load_preset("FromTk")
        self.assertTrue(loaded["ok"])
        self.assertEqual(loaded["values"]["cps"], "21")
        self.assertEqual((loaded["values"]["max_chars"], loaded["values"]["max_lines"]), ("30", "2"))
        self.assertEqual(api.remove_preset("Talk")["presets"], ["FromTk"])

    def test_presets_leave_out_caption_style(self):
        # Resolve cannot style subtitle cues, so presets neither save nor
        # restore style, including the style fields of an older preset.
        api = web_studio.StudioApi(PROMPT, self.ctx)
        values = web_studio.initial_values(PROMPT, self.ctx)
        values.update(font_style="Bold", color="#ffcc00", outline=0, srt_posy="0.3")
        self.assertTrue(api.save_preset("Plain", values)["ok"])
        stored = json.loads((Path(self.scratch.name) / "presets" / "Plain.json").read_text(encoding="utf-8"))
        for key in ("font", "font_style", "text_size", "color", "outline", "shadow",
                    "srt_posy", "aspect", "safe_zone"):
            self.assertNotIn(key, stored)
        stored.update(font_style="Bold", color="#ffcc00", outline=0)
        (Path(self.scratch.name) / "presets" / "Plain.json").write_text(json.dumps(stored), encoding="utf-8")
        loaded = api.load_preset("Plain")["values"]
        self.assertEqual(loaded["cps"], values["cps"])
        self.assertFalse({"font_style", "color", "outline"} & set(loaded))

    def test_preset_names_cannot_leave_the_presets_folder(self):
        api = web_studio.StudioApi(PROMPT, self.ctx)
        self.assertFalse(api.save_preset("..\\evil", {})["ok"])
        self.assertFalse(api.load_preset("../evil")["ok"])

    def test_preset_update_failure_preserves_the_previous_file(self):
        api = web_studio.StudioApi(PROMPT, self.ctx)
        values = web_studio.initial_values(PROMPT, self.ctx)
        self.assertTrue(api.save_preset("বাংলা", dict(values, cps="18"))["ok"])
        path = Path(self.scratch.name) / "presets" / "বাংলা.json"
        before = path.read_bytes()
        with mock.patch("web_studio.os.replace", side_effect=OSError("file is busy")):
            self.assertFalse(api.save_preset("বাংলা", dict(values, cps="22"))["ok"])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(api.load_preset("বাংলা")["values"]["cps"], "18")
        self.assertEqual(list(path.parent.iterdir()), [path])

    def test_submit_validates_before_closing(self):
        api = web_studio.StudioApi(PROMPT, dict(self.ctx, frozen=True))
        api._window = mock.Mock()
        values = web_studio.initial_values(PROMPT, self.ctx)
        with mock.patch("credentials.get_key", return_value=""):
            self.assertTrue(api.submit("generate", values)["needKey"])
        with mock.patch("credentials.get_key", return_value="k"):
            self.assertFalse(api.submit("sync", values)["ok"])
            self.assertFalse(api.submit("generate", dict(values, chosen=""))["ok"])
            api._window.destroy.assert_not_called()
            self.assertTrue(api.submit("generate", values)["ok"])
        api._window.destroy.assert_called_once()
        self.assertEqual(api.result["action"], "generate")

    def test_save_srt_asks_where_and_writes_the_runs_captions(self):
        api = web_studio.StudioApi(dict(PROMPT, timeline="Talk: part 1"), self.ctx)
        api._window = mock.Mock()
        self.assertFalse(api.save_srt()["ok"])                   # no run yet
        fake_webview = mock.Mock(FileDialog=mock.Mock(SAVE=30))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict("sys.modules", webview=fake_webview):
            job = mock.Mock(srt_text="1\r\n00:00:01,000 --> 00:00:02,000\r\nHi\r\n\r\n")
            api._job = job
            target = str(Path(tmp) / "talk")
            api._window.create_file_dialog.return_value = target
            expected = str(Path(target + ".srt"))
            self.assertEqual(api.save_srt(), {"ok": True, "path": expected})
            job.save_srt.assert_called_once_with(expected)
            self.assertEqual(api._window.create_file_dialog.call_args.kwargs["save_filename"],
                             "Talk  part 1.srt")
            api._window.create_file_dialog.return_value = None
            self.assertEqual(api.save_srt(), {"ok": False, "cancelled": True})

    def test_superseded_run_closes_the_window(self):
        marker = Path(self.scratch.name) / "current_run.txt"
        marker.write_text("newer", encoding="utf-8")
        api = web_studio.StudioApi(PROMPT, dict(self.ctx, run_id="mine", run_marker=str(marker)))
        api._window = mock.Mock()
        closed = mock.Mock(is_set=mock.Mock(return_value=False))
        api._watch(closed)
        self.assertEqual(api.result, {"action": "superseded"})
        api._window.destroy.assert_called_once()


if __name__ == "__main__":
    unittest.main()
