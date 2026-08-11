from __future__ import annotations

import csv
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

from notion_fish_tts import (  # noqa: E402
    DEFAULT_CONFIG,
    Chapter,
    MockFishAudioClient,
    ValidationError,
    enhance_sleep_book,
    load_config,
    merge_wav_files,
    parse_chapters,
    produce_project,
    split_semantic,
    validate_content,
    validate_wav,
)


SAMPLE = """# 《活过》

# 配音方向
温柔，但不要播音腔。

# 开场｜00:00-01:50
这是开场。回头看，我们真正记住的是什么？
- [ ] 这里补一张图

# 第一章｜活过，不等于从未害怕
她说：“没有，但我活过。”

剪辑说明：这里放旧照片。

# 第二章｜方向从反复喜欢的事开始
不过，方向常常从反复喜欢的事情开始。

# 结尾
也许，答案一直都在生活里。
"""


def test_config(max_chars: int = 1800):
    config = load_config(SKILL_ROOT / "config.example.yaml")
    config["voice"]["reference_id"] = "voice-test"
    config["internal_chunking"]["max_chars_per_request"] = max_chars
    return config


class ParsingTests(unittest.TestCase):
    def test_notion_markdown_parsing_and_cleaning(self):
        chapters = parse_chapters(SAMPLE)
        self.assertEqual([item.number for item in chapters], ["00", "01", "02", "99"])
        self.assertEqual(chapters[1].title, "活过，不等于从未害怕")
        combined = "\n".join(item.text for item in chapters)
        self.assertNotIn("配音方向", combined)
        self.assertNotIn("00:00", combined)
        self.assertNotIn("补一张图", combined)
        self.assertNotIn("剪辑说明", combined)

    def test_duplicate_chapter_rejected(self):
        with self.assertRaises(ValueError):
            parse_chapters("# 第一章｜甲\n甲。\n# 第一章｜乙\n乙。")


class EnhancementTests(unittest.TestCase):
    def test_enhancement_preserves_content(self):
        source = "多年以后，我们回头看。不过，真正重要的是活过。"
        enhanced = enhance_sleep_book(source, 0.75)
        self.assertIn("[soft]", enhanced)
        self.assertIn("[short pause]", enhanced)
        validate_content(source, enhanced)

    def test_substantive_rewrite_is_rejected(self):
        with self.assertRaises(ValidationError):
            validate_content("我活过。", "[soft] 我认真活过。")

    def test_unknown_cue_is_rejected(self):
        with self.assertRaises(ValidationError):
            validate_content("我活过。", "[dramatic] 我活过。")


class ChunkAndWavTests(unittest.TestCase):
    def test_semantic_chunks_end_at_sentence_boundaries(self):
        text = "第一句话很完整。第二句话也很完整。第三句话仍然完整。"
        chunks = split_semantic(text, 16)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(chunk[-1] in "。！？!?；;" for chunk in chunks[:-1]))
        self.assertEqual("".join(chunks).replace("\n", ""), text)

    def test_does_not_split_long_direct_quote(self):
        with self.assertRaises(ValidationError):
            split_semantic("她说：“这是一段不能从中间切开的非常非常长的直接引用。”", 10)

    def test_wav_merge_is_container_aware(self):
        client = MockFishAudioClient(44100)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            parts = []
            for index, text in enumerate(["甲。", "乙。"], 1):
                data, _ = client.synthesize(text)
                path = root / f"part-{index}.wav"
                path.write_bytes(data)
                parts.append(path)
            destination = root / "chapter.wav"
            info = merge_wav_files(parts, destination, 44100)
            self.assertGreater(info.duration_seconds, 0.1)
            validate_wav(destination, 44100)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.chapters = parse_chapters(SAMPLE)

    def tearDown(self):
        self.temp.cleanup()

    def test_dry_run_writes_enhanced_text_without_wav(self):
        summary = produce_project(self.chapters, "活过", self.root, test_config(), dry_run=True)
        output = Path(summary["output_directory"])
        self.assertEqual(summary["failure_count"], 0)
        self.assertEqual(len(list((output / "enhanced_text").glob("*.md"))), 4)
        self.assertEqual(list(output.glob("*.wav")), [])

    def test_mock_end_to_end_one_wav_per_chapter_and_manifest(self):
        summary = produce_project(self.chapters, "活过", self.root, test_config(), mock=True)
        output = Path(summary["output_directory"])
        wavs = sorted(output.glob("*.wav"))
        self.assertEqual(len(wavs), 4)
        self.assertTrue(all(not path.stem.endswith(("-01", "-02")) for path in wavs))
        with (output / "manifest.csv").open("r", encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(row["status"] == "success" for row in rows))

    def test_internal_chunking_stays_hidden(self):
        config = test_config(max_chars=24)
        chapter = [Chapter("03", "长章节", "第一句话足够完整。第二句话也足够完整。第三句话仍然足够完整。")]
        client = MockFishAudioClient(44100)
        summary = produce_project(chapter, "长文", self.root, config, client=client)
        output = Path(summary["output_directory"])
        self.assertGreater(len(client.calls), 1)
        self.assertEqual([path.name for path in output.glob("*.wav")], ["03_长章节.wav"])
        self.assertFalse((output / ".tmp").exists())

    def test_resume_skips_verified_success(self):
        first = MockFishAudioClient(44100)
        produce_project(self.chapters, "活过", self.root, test_config(), client=first)
        second = MockFishAudioClient(44100)
        summary = produce_project(self.chapters, "活过", self.root, test_config(), resume=True, client=second)
        self.assertEqual(len(second.calls), 0)
        self.assertEqual(summary["skipped_chapters"], ["00", "01", "02", "99"])

    def test_chapter_regenerate_only_calls_selected_chapter(self):
        produce_project(self.chapters, "活过", self.root, test_config(), mock=True)
        client = MockFishAudioClient(44100)
        summary = produce_project(self.chapters, "活过", self.root, test_config(), chapter="01", client=client)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(summary["successful_chapters"], ["01"])

    def test_test_mode_defaults_to_opening(self):
        client = MockFishAudioClient(44100)
        summary = produce_project(self.chapters, "活过", self.root, test_config(), test_mode=True, client=client)
        self.assertEqual(summary["successful_chapters"], ["00"])
        self.assertEqual(len(client.calls), 1)

    def test_reviewed_enhancement_change_is_blocked(self):
        enhanced_dir = self.root / "reviewed"
        enhanced_dir.mkdir()
        (enhanced_dir / "01_活过.md").write_text("[soft] 她说：“没有，但我认真活过。”", encoding="utf-8")
        summary = produce_project(self.chapters, "活过", self.root, test_config(), chapter="01", dry_run=True, enhanced_dir=enhanced_dir)
        self.assertEqual(summary["failure_count"], 1)
        self.assertIn("substantive text changed", summary["failed_chapters"][0]["reason"])


if __name__ == "__main__":
    unittest.main()
