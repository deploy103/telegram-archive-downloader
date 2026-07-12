from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from telegram_archive_downloader import RuntimeConfig, build_parser, download_one, target_directory, target_path
from telegram_archive_gui import DownloadOptions, build_cli_command


def make_config(output: Path, *, flat: bool) -> RuntimeConfig:
    return RuntimeConfig(
        api_id=123,
        api_hash="hash",
        channel="@channel",
        session="session",
        output_dir=output,
        manifest_path=output / "archive_manifest.sqlite3",
        profile="default",
        name_source="caption",
        flat_output=flat,
    )


class OutputPathTests(unittest.TestCase):
    def test_flat_output_uses_the_selected_directory_directly(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir)
            config = make_config(output, flat=True)
            record = {
                "message_id": 42,
                "message_date": "2025-08-13T15:21:33",
                "post_title": "수학 자료",
                "telegram_filename": "broken.pdf",
                "extension": ".pdf",
            }

            path = target_path(config, object(), record)

            self.assertEqual(path, output / "수학 자료.pdf")
            self.assertEqual(path.parent, output)

    def test_flat_output_preserves_duplicate_names_with_message_id(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir)
            config = make_config(output, flat=True)
            (output / "수학 자료.pdf").touch()
            record = {
                "message_id": 99,
                "message_date": None,
                "post_title": "수학 자료",
                "telegram_filename": "broken.pdf",
                "extension": ".pdf",
            }

            path = target_path(config, object(), record)

            self.assertEqual(path, output / "수학 자료 [99].pdf")

    def test_dated_output_keeps_the_existing_channel_year_month_layout(self) -> None:
        output = Path("downloads")
        config = make_config(output, flat=False)
        record = {"message_date": "2024-03-01T00:00:00"}

        with patch("telegram_archive_downloader.channel_slug", return_value="channel"):
            directory = target_directory(config, object(), record)

        self.assertEqual(directory, output / "channel" / "2024" / "03")

    def test_cli_accepts_flat_option(self) -> None:
        args = build_parser().parse_args(["pull", "--flat"])

        self.assertTrue(args.flat)

    def test_cli_defaults_to_three_safe_concurrent_downloads(self) -> None:
        args = build_parser().parse_args(["pull"])

        self.assertEqual(args.concurrency, 3)

    def test_cli_rejects_more_than_four_concurrent_downloads(self) -> None:
        with self.assertRaises(SystemExit):
            build_parser().parse_args(["pull", "--concurrency", "5"])


class ResumeTests(unittest.IsolatedAsyncioTestCase):
    async def test_download_appends_to_existing_part_file(self) -> None:
        class Message:
            id = 42
            media = object()

        class Client:
            def __init__(self) -> None:
                self.offset = None

            async def iter_download(self, _media: object, **kwargs: int):
                self.offset = kwargs["offset"]
                yield b"world"

        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "file.bin"
            target.with_name("file.bin.part").write_bytes(b"hello ")
            client = Client()

            result = await download_one(client, Message(), target, 11)  # type: ignore[arg-type]

            self.assertEqual(client.offset, 6)
            self.assertEqual(result.read_bytes(), b"hello world")
            self.assertFalse(target.with_name("file.bin.part").exists())


class GUICommandTests(unittest.TestCase):
    def test_gui_flat_download_command_has_no_limit_when_downloading_all(self) -> None:
        options = DownloadOptions(
            channel="@channel",
            session="archive_session",
            output=Path("/tmp/archive"),
            flat_output=True,
            oldest_first=True,
            name_source="caption",
            limit=None,
        )

        argv = build_cli_command("pull", options)

        self.assertIn("--flat", argv)
        self.assertIn("--oldest-first", argv)
        self.assertNotIn("--limit", argv)
        self.assertEqual(argv[argv.index("--concurrency") + 1], "3")
        self.assertEqual(argv[3], "pull")

    def test_gui_dated_limited_command_maps_options(self) -> None:
        options = DownloadOptions(
            channel="@channel",
            session="archive_session",
            output=Path("downloads"),
            flat_output=False,
            oldest_first=False,
            name_source="telegram",
            limit=10,
        )

        argv = build_cli_command("scan", options)

        self.assertNotIn("--flat", argv)
        self.assertNotIn("--oldest-first", argv)
        self.assertEqual(argv[argv.index("--name-source") + 1], "telegram")
        self.assertEqual(argv[argv.index("--limit") + 1], "10")


if __name__ == "__main__":
    unittest.main()
