import hashlib
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
import warnings
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "patch"))
sys.path.insert(0, str(REPO / "scripts"))

from batch_tts import merge_units, split_script
from make_book import split_body_with_tone
from manuscripts import discover, select_episodes
from session_config import update_session


def write_wav(path, segments=(0.24, 0.5), rate=24000):
    path.parent.mkdir(parents=True, exist_ok=True)
    samples = []
    for segment in segments:
        count = round(abs(segment) * rate)
        if segment < 0:
            samples.extend([0] * count)
        else:
            samples.extend(round(8500 * math.sin(2 * math.pi * 220 * i / rate)) for i in range(count))
    with wave.open(str(path), "wb") as file:
        file.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        file.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return path


class PipelineCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="breeze-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manuscript = self.root / "manuscript"
        self.manuscript.mkdir()
        self.audio = self.root / "audio_final"

    def text(self, relative, content="这是一份测试。"):
        path = self.manuscript / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def cli(self, relative, *args, expected=0, env=None):
        result = subprocess.run(
            [sys.executable, "-X", "utf8", str(REPO / relative), *map(str, args)],
            cwd=self.root, capture_output=True, encoding="utf-8", errors="replace",
            env=env,
        )
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, expected, output)
        return output


class ManuscriptTests(PipelineCase):
    def test_flat_numbered_unnumbered_and_chapters(self):
        self.text("01_开场.txt")
        self.text("常见问题.TXT")
        self.text("第03章_案例_20261117_v1.0/03.02_跨段.txt")
        self.text("说明.md")
        self.text("第03章_案例_20261117_v1.0/更深/04_忽略.txt")
        paths = {item["out"].as_posix() for item in discover(self.manuscript)}
        self.assertEqual(paths, {"第01章/01_开场.wav", "第01章/常见问题.wav", "第03章_案例/03.02_跨段.wav"})

    def test_only_exact_and_explicit_group(self):
        for num in ("01", "01.01", "01.02", "10"):
            self.text(f"{num}_开场.txt")
        items = discover(self.manuscript)
        self.assertEqual([i["num"] for i in select_episodes(items, "01_")], ["01"])
        self.assertEqual([i["num"] for i in select_episodes(items, "01.,10")], ["01.01", "01.02", "10"])
        with self.assertRaisesRegex(ValueError, "不存在|没有匹配"):
            select_episodes(items, "01,99")

    def test_detect_colliding_chapter_outputs(self):
        self.text("第01章_开场_v1.0/01_重复.txt")
        self.text("第01章_开场_v2.0/01_重复.txt")
        with self.assertRaisesRegex(ValueError, "文件名冲突"):
            discover(self.manuscript)

    def test_long_unpunctuated_text_is_preserved_and_bounded(self):
        content = "这是一段没有标点的长文" * 60
        raw = split_script(content, max_chars=80, sentence_only=True)
        merged = [text for para in merge_units(raw, 240) for text, _ in para]
        self.assertEqual("".join(merged), content)
        self.assertLessEqual(max(map(len, merged)), 240)

    def test_short_sentence_and_local_tone(self):
        content = "第一句话稍微长一些。第二句话也稍微长一些。"
        sentence = split_body_with_tone(content, 10, 80, True, "sent", 0, False, "", "正文")
        self.assertEqual(len(sentence[0][0]), 2)
        paragraph = split_body_with_tone(
            f"{content}\n\n【语气：慢一点】请认真听下面的一句话。\n\n接下来回到正常说明。",
            10, 80, True, "para", 240, True, "音色", "正文",
        )
        self.assertEqual([instruction for _, instruction in paragraph], ["正文", "音色，慢一点", "正文"])
        self.assertNotIn("语气", repr(paragraph))

    def test_plan_with_no_model(self):
        self.text("01_开场.txt")
        self.text("01.01_章节.txt")
        output = self.cli("patch/make_book.py", self.root / "model", "--src", self.manuscript,
                          "--out", self.audio, "--only", "01", "--dry-run")
        self.assertIn("01_开场.wav", output)
        self.assertNotIn("01.01_章节.wav", output)
        self.assertFalse(self.audio.exists())

    def test_session_values_are_shell_quoted(self):
        path = self.root / "session.env"
        path.with_suffix(".env.example").write_text('TEMP=0.6\nVOICE_DESC="before"\n', encoding="utf-8")
        update_session(path, {"VOICE_DESC": '参考 "声音" $value \u0060literal\u0060 \\check'})
        content = path.read_text(encoding="utf-8")
        self.assertIn('TEMP=0.6', content)
        self.assertIn(r'VOICE_DESC="参考 \"声音\" \$value \u0060literal\u0060 \\check"'.replace(
            r'\u0060', chr(92) + chr(96)), content)


class AudioTests(PipelineCase):
    def test_scanner_flags_long_silence_and_corrupt_wav(self):
        write_wav(self.audio / "第01章/01_静音.wav", (0.3, -3.2, 0.3))
        (self.audio / "第01章/02_坏文件.wav").write_bytes(b"not a WAV")
        report = self.cli("scripts/04_scan_silence.py", self.audio, expected=1)
        self.assertIn("01_静音.wav", report)
        self.assertIn("02_坏文件.wav", report)

    def test_scanner_only_leaves_other_episodes_and_temporary_files_alone(self):
        self.text("01_正常.txt")
        self.text("02_静音.txt")
        write_wav(self.audio / "第01章/01_正常.wav")
        unrelated = write_wav(self.audio / "第01章/02_静音.wav", (-3.0,))
        writing = self.audio / "第01章/01_正常.tmp.wav"
        writing.write_bytes(b"in progress")
        cache = self.audio / "_cache/broken.wav"
        cache.parent.mkdir()
        cache.write_bytes(b"invalid cache")
        self.cli("scripts/04_scan_silence.py", self.audio, "--manuscript", self.manuscript,
                 "--only", "01", "--fix")
        self.assertTrue(unrelated.exists())
        self.assertTrue(writing.exists())
        self.assertTrue(cache.exists())

    def test_scanner_checks_expected_missing_episode(self):
        self.text("01_缺失.txt")
        self.audio.mkdir()
        self.cli("scripts/04_scan_silence.py", self.audio, "--manuscript", self.manuscript,
                 "--fix", expected=1)

    def test_scanner_repair_removes_corrupt_wav(self):
        bad = self.audio / "first.wav"
        self.audio.mkdir()
        bad.write_bytes(b"incomplete")
        self.cli("scripts/04_scan_silence.py", self.audio, "--fix", expected=1)
        self.assertFalse(bad.exists())

    def test_qc_flags_truncated_audio_and_ignores_orphans(self):
        self.text("01_明显截断.txt", "文字" * 100)
        write_wav(self.audio / "第01章/01_明显截断.wav")
        write_wav(self.audio / "第01章/旧.wav", (-3.0,))
        report = self.root / "qc.md"
        self.cli("scripts/12_qc_report.py", "--audio", self.audio, "--manuscript", self.manuscript,
                 "--out", report, expected=1)
        content = report.read_text(encoding="utf-8")
        self.assertIn("明显截断", content)
        self.assertNotIn("旧.wav", content)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "需要 FFmpeg 与 ffprobe")
class DeliveryTests(PipelineCase):
    def setUp(self):
        super().setUp()
        self.text("第01章_新一集/01_短句.txt", "你好。")
        self.source = write_wav(self.audio / "第01章_新一集/01_短句.wav")
        self.delivery = self.root / "audio_mp3_20261201.zip"
        config = self.root / "config"
        config.mkdir()
        (config / "book.env").write_text(
            'MP3_BITRATE=96\nALBUM="测试节目"\nARTIST="测试主播" # 行尾注释\nALBUM_ARTIST="$ARTIST"\n',
            encoding="utf-8",
        )

    def export(self, *args, expected=0):
        return self.cli("scripts/03_export_delivery.py", "--root", self.root, "--date", "20261201",
                        *args, expected=expected)

    def verify(self, *args, expected=0):
        return self.cli("scripts/09_verify_delivery.py", self.delivery, "--root", self.root,
                        *args, expected=expected)

    def test_real_ffmpeg_short_chinese_episode_and_tags(self):
        self.export("--qc", "--wav-zip")
        self.verify("--bitrate", "96")
        with zipfile.ZipFile(self.delivery) as archive:
            item, = archive.infolist()
            self.assertEqual(item.filename, "mp3/第01章_新一集/01_短句.mp3")
            self.assertTrue(item.flag_bits & 0x800)
            self.assertIsNone(archive.testzip())
            out = self.root / "test.mp3"
            out.write_bytes(archive.read(item))
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format_tags", "-of", "json", str(out)],
            capture_output=True, check=True, encoding="utf-8",
        )
        tags = json.loads(result.stdout)["format"]["tags"]
        self.assertEqual(tags["album"], "测试节目")
        self.assertEqual(tags["artist"], "测试主播")
        self.assertEqual(tags["album_artist"], "测试主播")
        self.assertTrue((self.root / "audio_wav.zip").is_file())

    def test_export_excludes_orphan_source_and_retries_denoise(self):
        write_wav(self.audio / "第01章_新一集/02_旧版.wav")
        self.export()
        clean = self.root / "wav_clean/第01章_新一集/01_短句.wav"
        clean.write_bytes(b"corrupted cached WAV")
        self.export()
        with wave.open(str(clean)) as file:
            self.assertGreater(file.getnframes(), 0)
        with zipfile.ZipFile(self.delivery) as archive:
            self.assertEqual(len(archive.namelist()), 1)

    def test_partial_export_skips_later_missing_and_silent_episodes(self):
        self.text("第01章_新一集/02_静音.txt")
        write_wav(self.audio / "第01章_新一集/02_静音.wav", (-3.2,))
        self.text("第01章_新一集/03_还在合成.txt")
        self.text("第02章_第二章/04_另一章.txt")
        write_wav(self.audio / "第02章_第二章/04_另一章.wav")
        self.export("--through-chapter", "1", "--wav-zip")
        partial = self.root / "part_1-1_mp3.zip"
        self.assertFalse(self.delivery.exists())
        with zipfile.ZipFile(partial) as archive:
            self.assertEqual(archive.namelist(), ["mp3/第01章_新一集/01_短句.mp3"])
        self.assertTrue((self.root / "partial/part_1-1/交付说明.md").is_file())
        self.cli("scripts/09_verify_delivery.py", partial, "--expect", "1")

    def test_missing_episode_blocks_export(self):
        self.text("02_另一集.txt")
        self.export(expected=2)
        self.assertFalse(self.delivery.exists())

    def test_failed_ffmpeg_does_not_replace_previous_package(self):
        self.export()
        before = hashlib.sha256(self.delivery.read_bytes()).digest()
        (self.root / "config/quality.env").write_text('DENOISE_STD="does_not_exist"\n', encoding="utf-8")
        self.export(expected=3)
        self.assertEqual(hashlib.sha256(self.delivery.read_bytes()).digest(), before)
        self.assertFalse(list(self.root.rglob("*.encoding.wav")))

    def test_empty_broken_and_duplicate_zip_rejected(self):
        with zipfile.ZipFile(self.delivery, "w"):
            pass
        self.verify(expected=1)
        self.delivery.write_bytes(b"not a zip")
        self.verify(expected=2)
        with warnings.catch_warnings(), zipfile.ZipFile(self.delivery, "w") as archive:
            warnings.simplefilter("ignore", UserWarning)
            archive.writestr("mp3/duplicate.mp3", b"invalid")
            archive.writestr("mp3/duplicate.mp3", b"invalid")
        self.assertIn("重复", self.verify(expected=1))

    def test_verification_checks_count_bitrate_duration_and_names(self):
        self.export()
        self.verify("--expect", "2", expected=1)
        self.verify("--bitrate", "64", expected=1)
        self.verify("--min-min", "1", expected=1)
        self.text("第01章_新一集/01_更名.txt")
        (self.manuscript / "第01章_新一集/01_短句.txt").unlink()
        self.verify(expected=1)


class SynthesisControlTests(PipelineCase):
    def setUp(self):
        super().setUp()
        self.stubs = self.root / "stubs"
        pkg = self.stubs / "breeze_infer"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").touch()
        (self.stubs / "torch.py").write_text(
            "class cuda:\n    class OutOfMemoryError(Exception): pass\n    def empty_cache(): pass\n",
            encoding="utf-8",
        )
        (pkg / "templates.py").write_text(
            "def select_template_name(request): return 'test'\n"
            "def get_template(name): return name\n"
            "def prepare_inputs(tok, audio, model, requests, template, **kwargs):\n"
            "    return {'requests': requests}\n", encoding="utf-8"
        )
        (pkg / "runtime.py").write_text(
            "import os, numpy as np\n"
            "from pathlib import Path\n"
            "from types import SimpleNamespace as NS\n"
            "class Model:\n"
            "    config = NS(codec_config=NS(sampling_rate=24000))\n"
            "    def generate(self, requests, **kwargs):\n"
            "        with Path(os.environ['CALLS']).open('a', encoding='utf-8') as f:\n"
            "            f.write(str(len(requests))+'\\n')\n"
            "        if os.environ.get('FAIL') == '1': raise ValueError('test failure')\n"
            "        return [0.2*np.sin(np.arange(15000)*0.1) for _ in requests]\n"
            "def load_runtime(*args, **kwargs): return None, Model(), None\n"
            "def set_all_seeds(seed): pass\n"
            "def update_generation_config_for_breeze(model): pass\n", encoding="utf-8"
        )
        self.calls = self.root / "calls.txt"
        self.env = {**os.environ, "PYTHONPATH": str(self.stubs), "CALLS": str(self.calls)}
        self.episode = self.text("01_重试.txt", "短句合成控制测试。")

    def make(self, *args, expected=0, fail=False):
        return self.cli("patch/make_book.py", self.root / "model", "--src", self.manuscript,
                        "--out", self.audio, "--no-ref", "--device", "cpu", *args, expected=expected,
                        env={**self.env, "FAIL": "1" if fail else "0"})

    def test_short_episode_resume_and_changed_text(self):
        self.make()
        self.assertEqual(self.calls.read_text(), "1\n")
        self.make()
        self.assertEqual(self.calls.read_text(), "1\n")
        self.episode.write_text("已经修改了这一篇的正文。", encoding="utf-8")
        self.make()
        self.assertEqual(self.calls.read_text(), "1\n1\n")

    def test_recovery_seed_regenerates_only_missing_output(self):
        self.text("02_完好.txt", "另外一份可正常合成的文稿。")
        self.make()
        self.assertEqual(self.calls.read_text(), "1\n1\n")
        (self.audio / "第01章/01_重试.wav").unlink()
        self.env["RECOVERY_SEED_OFFSET"] = "7919"
        self.make()
        self.assertEqual(self.calls.read_text(), "1\n1\n1\n")
        self.env.pop("RECOVERY_SEED_OFFSET")
        self.make()
        self.assertEqual(self.calls.read_text(), "1\n1\n1\n")

    def test_corrupt_unit_cache_is_regenerated(self):
        self.make()
        cached, = (self.audio / "_cache").glob("*.wav")
        cached.write_bytes(b"corrupted")
        self.make("--force")
        self.assertEqual(self.calls.read_text(), "1\n1\n")

    def test_failure_propagates_and_previous_audio_survives(self):
        self.make()
        wav, = (self.audio / "第01章").glob("*.wav")
        old = wav.read_bytes()
        self.episode.write_text("现在这是全新的正文内容。", encoding="utf-8")
        self.make(expected=1, fail=True)
        self.assertEqual(wav.read_bytes(), old)
        self.make()
        self.assertEqual(self.calls.read_text(), "1\n1\n1\n")

    def test_empty_manuscript_cannot_succeed(self):
        self.episode.write_text("# 只有注释", encoding="utf-8")
        self.make(expected=1)
        self.assertFalse(list(self.audio.glob("第*/*.wav")))


if __name__ == "__main__":
    unittest.main()
