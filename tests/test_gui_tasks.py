import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from obsidian_to_anki.anki import sync
from obsidian_to_anki.common import unexpected_error_message
from obsidian_to_anki.gui import tasks
from obsidian_to_anki.gui.tasks import (
    run_anki_catalog_callbacks,
    run_anki_connection_check_callbacks,
    run_anki_deck_settings_callbacks,
    run_anki_field_catalog_callbacks,
    run_anki_note_type_install_callbacks,
    run_delivery_callbacks,
    run_preview_scan_callbacks,
    run_tag_catalog_callbacks,
)
from obsidian_to_anki.models import (
    AnkiCatalog,
    AnkiDeckSettingsResult,
    AnkiFieldCatalog,
    AnkiNoteTypeInstallResult,
    AnkiPreflightResult,
    AnkiPreflightSummary,
    DeliveryResult,
    ExportError,
    ExportOptions,
    NoteCard,
    ScanResult,
)
from tests.test_anki_tracking import SyncAnki


def build_scan_result() -> ScanResult:
    card = NoteCard(
        front="Definition",
        back="Body",
        tags=["definition"],
        source_path=Path("/tmp/Definition.md"),
    )
    return ScanResult(
        cards=[card],
        preview_cards=[card],
        total_matches=1,
        duplicate_fronts={"Definition": (Path("/tmp/A.md"), Path("/tmp/B.md"))},
    )


class GuiTaskTests(unittest.TestCase):
    def test_background_tasks_defer_callbacks_until_tk_dispatch(self) -> None:
        options = ExportOptions(vault_path=Path("/tmp/vault"))
        scan_result = build_scan_result()
        catalog = AnkiCatalog(("Default",), ("Basic",))
        cases = (
            (
                tasks.start_preview_scan,
                "run_preview_scan_callbacks",
                (options,),
                (options, scan_result, None, "Anki unavailable", None),
            ),
            (
                tasks.start_tag_catalog_scan,
                "run_tag_catalog_callbacks",
                (Path("/tmp/vault"), ()),
                (("definition",),),
            ),
            (
                tasks.start_anki_catalog_refresh,
                "run_anki_catalog_callbacks",
                ("http://anki",),
                (catalog,),
            ),
            (
                tasks.start_anki_connection_check,
                "run_anki_connection_check_callbacks",
                ("http://anki",),
                (),
            ),
            (
                tasks.start_anki_field_catalog_refresh,
                "run_anki_field_catalog_callbacks",
                ("http://anki", "Basic"),
                (AnkiFieldCatalog("Basic", ("Front", "Back")),),
            ),
            (
                tasks.start_anki_note_type_install,
                "run_anki_note_type_install_callbacks",
                ("http://anki",),
                (AnkiNoteTypeInstallResult("Term & Definition", True),),
            ),
            (
                tasks.start_anki_deck_settings_update,
                "run_anki_deck_settings_callbacks",
                ("http://anki", "Default"),
                (AnkiDeckSettingsResult("Default", "Recommended", True),),
            ),
            (
                tasks.start_delivery,
                "run_delivery_callbacks",
                (options, scan_result),
                (options, scan_result, DeliveryResult()),
            ),
        )
        for starter, runner_name, inputs, result_args in cases:
            for outcome in ("success", "error"):
                with self.subTest(task=starter.__name__, outcome=outcome):
                    root = mock.Mock()
                    on_success = mock.Mock()
                    on_error = mock.Mock()
                    with (
                        mock.patch.object(tasks.threading, "Thread") as thread,
                        mock.patch.object(tasks, runner_name) as runner,
                    ):
                        starter(root, *inputs, on_success, on_error)
                        runner.assert_not_called()
                        thread.return_value.start.assert_called_once_with()
                        protected = starter in (
                            tasks.start_delivery,
                            tasks.start_anki_note_type_install,
                            tasks.start_anki_deck_settings_update,
                        )
                        self.assertEqual(thread.call_args.kwargs["daemon"], not protected)
                        thread.call_args.kwargs["target"]()
                        self.assertEqual(runner.call_args.args[:-2], inputs)
                        if outcome == "success":
                            runner.call_args.args[-2](*result_args)
                            expected_args = result_args
                            completion = on_success
                        else:
                            runner.call_args.args[-1]("failure", "traceback")
                            expected_args = ("failure", "traceback")
                            completion = on_error

                    on_success.assert_not_called()
                    on_error.assert_not_called()
                    root.after.assert_called_once()
                    self.assertEqual(root.after.call_args.args[0], 0)
                    root.after.call_args.args[1]()
                    completion.assert_called_once_with(*expected_args)

    def test_delivery_callback_failure_is_not_reported_as_failed_write(self) -> None:
        for failure in (ExportError("callback"), OSError("callback"), RuntimeError("callback")):
            with self.subTest(error=type(failure)):
                on_error = mock.Mock()
                deliver = mock.Mock(return_value=DeliveryResult(export_count=1))
                with self.assertRaises(type(failure)) as raised:
                    run_delivery_callbacks(
                        ExportOptions(vault_path=Path("/tmp/vault")),
                        build_scan_result(),
                        mock.Mock(side_effect=failure),
                        on_error,
                        deliver_fn=deliver,
                    )
                self.assertIs(raised.exception, failure)
                deliver.assert_called_once()
                on_error.assert_not_called()

    def test_error_callback_failure_is_not_recursively_reported(self) -> None:
        on_error = mock.Mock(side_effect=RuntimeError("callback"))
        with self.assertRaisesRegex(RuntimeError, "callback"):
            run_anki_connection_check_callbacks(
                "http://anki",
                mock.Mock(),
                on_error,
                check_fn=mock.Mock(side_effect=OSError("connection")),
            )
        on_error.assert_called_once_with("connection", None)

    def test_unexpected_preflight_failure_preserves_preview(self) -> None:
        self.enterContext(mock.patch.object(tasks, "perf_counter", side_effect=[10, 10.25]))
        options = ExportOptions(vault_path=Path("/tmp/vault"), sync_to_anki=True)
        scan_result = replace(build_scan_result(), duplicate_fronts={})
        on_success = mock.Mock()
        on_error = mock.Mock()
        run_preview_scan_callbacks(
            options,
            on_success,
            on_error,
            scan_fn=mock.Mock(return_value=scan_result),
            preflight_fn=mock.Mock(side_effect=RuntimeError("preflight")),
        )
        on_success.assert_called_once_with(
            options,
            replace(scan_result, preview_preflight_seconds=0.25),
            None,
            unexpected_error_message("Anki preflight"),
            None,
        )
        on_error.assert_not_called()

    def test_delivery_receives_cached_preflight_and_attaches_report(self) -> None:
        options = ExportOptions(vault_path=Path("/tmp/vault"), sync_to_anki=True)
        scan_result = build_scan_result()
        cached = AnkiPreflightResult(AnkiPreflightSummary(1, 0, 0, "Default", "Basic"), (), ())
        deliver = mock.Mock(return_value=DeliveryResult(export_count=1))
        on_success = mock.Mock()
        run_delivery_callbacks(
            options,
            scan_result,
            on_success,
            mock.Mock(),
            deliver_fn=deliver,
            anki_preflight_result=cached,
        )
        deliver.assert_called_once_with(options, scan_result.cards, cached)
        self.assertIn("Duplicate fronts detected", on_success.call_args.args[2].report_text)

    def test_default_delivery_exports_and_reuses_cached_preflight(self) -> None:
        for sync_to_anki in (False, True):
            with self.subTest(sync_to_anki=sync_to_anki), TemporaryDirectory() as temp_dir:
                output_path = Path(temp_dir) / "cards.tsv"
                options = ExportOptions(
                    vault_path=Path(temp_dir),
                    output_path=output_path,
                    sync_to_anki=sync_to_anki,
                )
                scan_result = build_scan_result()
                source = options.vault_path / "Definition.md"
                source.write_text("Body")
                scan_result.cards[0] = replace(scan_result.cards[0], source_path=source)
                notes = sync.build_anki_notes(options, scan_result.cards)
                on_success = mock.Mock()
                on_error = mock.Mock()
                with (
                    mock.patch.object(
                        sync, "invoke_anki_connect", side_effect=SyncAnki()
                    ) as invoke,
                    mock.patch(
                        "obsidian_to_anki.sync_record.DEFAULT_SYNC_RECORD_PATH",
                        Path(temp_dir) / "sync.json",
                    ),
                ):
                    cached = (
                        sync.build_anki_preflight_result(
                            replace(options, duplicate_handling="warn"), scan_result.cards
                        )
                        if sync_to_anki
                        else None
                    )
                    invoke.reset_mock()
                    run_delivery_callbacks(
                        options,
                        scan_result,
                        on_success,
                        on_error,
                        anki_preflight_result=cached,
                    )

                on_error.assert_not_called()
                on_success.assert_called_once()
                self.assertEqual(on_success.call_args.args[:2], (options, scan_result))
                result = on_success.call_args.args[2]
                self.assertEqual(result.export_count, 1)
                self.assertEqual(result.output_path, output_path)
                self.assertIn("Duplicate fronts detected", result.report_text)
                self.assertEqual(
                    output_path.read_text(encoding="utf-8-sig"),
                    "Definition\tBody\tdefinition\n",
                )
                if sync_to_anki:
                    self.assertEqual(result.sync_result.added_count, 1)
                    actions = [call.args[1] for call in invoke.call_args_list]
                    self.assertEqual(actions.count("addNotes"), 1)
                    self.assertLess(actions.index("canAddNotes"), actions.index("addNotes"))
                    invoke.assert_any_call(options.anki_connect_url, "addNotes", {"notes": notes})
                else:
                    self.assertIsNone(result.sync_result)
                    invoke.assert_not_called()

    def test_run_tag_catalog_callbacks_routes_success(self) -> None:
        calls: list[tuple[str, object, object | None]] = []

        run_tag_catalog_callbacks(
            Path("/tmp/vault"),
            ("Study",),
            lambda tag_names: calls.append(("success", tag_names, None)),
            lambda error_message, details=None: calls.append(("error", error_message, details)),
            scan_fn=lambda vault_path, include_folders: ("biology", "definition"),
        )

        self.assertEqual(calls, [("success", ("biology", "definition"), None)])

    def test_run_tag_catalog_callbacks_routes_export_errors(self) -> None:
        calls: list[tuple[str, str, str | None]] = []

        def fail_scan(_: Path, __: tuple[str, ...]) -> tuple[str, ...]:
            raise ExportError("Invalid vault")

        run_tag_catalog_callbacks(
            Path("/tmp/vault"),
            (),
            lambda tag_names: calls.append(("success", str(tag_names), None)),
            lambda error_message, details=None: calls.append(("error", error_message, details)),
            scan_fn=fail_scan,
        )

        self.assertEqual(calls, [("error", "Invalid vault", None)])

    def test_run_anki_catalog_callbacks_routes_success(self) -> None:
        expected_catalog = AnkiCatalog(
            deck_names=("Default", "Obsidian"), note_type_names=("Basic", "Cloze")
        )
        calls: list[tuple[str, object, object | None]] = []

        run_anki_catalog_callbacks(
            "http://127.0.0.1:8765",
            lambda catalog: calls.append(("success", catalog, None)),
            lambda error_message, details=None: calls.append(("error", error_message, details)),
            fetch_fn=lambda url: expected_catalog,
        )

        self.assertEqual(calls, [("success", expected_catalog, None)])

    def test_run_anki_connection_check_callbacks_routes_success(self) -> None:
        calls: list[tuple[str, object, object | None]] = []

        run_anki_connection_check_callbacks(
            "http://127.0.0.1:8765",
            lambda: calls.append(("success", None, None)),
            lambda error_message, details=None: calls.append(("error", error_message, details)),
            check_fn=lambda url: None,
        )

        self.assertEqual(calls, [("success", None, None)])

    def test_run_anki_catalog_callbacks_routes_export_errors(self) -> None:
        calls: list[tuple[str, str, str | None]] = []

        def fail_fetch(_: str) -> AnkiCatalog:
            raise ExportError("Anki unavailable")

        run_anki_catalog_callbacks(
            "http://127.0.0.1:8765",
            lambda catalog: calls.append(("success", str(catalog), None)),
            lambda error_message, details=None: calls.append(("error", error_message, details)),
            fetch_fn=fail_fetch,
        )

        self.assertEqual(calls, [("error", "Anki unavailable", None)])

    def test_run_anki_field_catalog_callbacks_routes_success(self) -> None:
        expected_catalog = AnkiFieldCatalog(note_type_name="Basic", field_names=("Front", "Back"))
        calls: list[tuple[str, object, object | None]] = []

        run_anki_field_catalog_callbacks(
            "http://127.0.0.1:8765",
            "Basic",
            lambda catalog: calls.append(("success", catalog, None)),
            lambda error_message, details=None: calls.append(("error", error_message, details)),
            fetch_fn=lambda url, note_type: expected_catalog,
        )

        self.assertEqual(calls, [("success", expected_catalog, None)])

    def test_run_anki_note_type_install_callbacks_routes_success(self) -> None:
        expected_result = AnkiNoteTypeInstallResult(
            note_type_name="Term & Definition (Obsidian)",
            created=True,
        )
        calls: list[tuple[str, object, object | None]] = []

        run_anki_note_type_install_callbacks(
            "http://127.0.0.1:8765",
            lambda result: calls.append(("success", result, None)),
            lambda error_message, details=None: calls.append(("error", error_message, details)),
            install_fn=lambda url: expected_result,
        )

        self.assertEqual(calls, [("success", expected_result, None)])

    def test_run_anki_note_type_install_callbacks_routes_export_errors(self) -> None:
        calls: list[tuple[str, str, str | None]] = []

        def fail_install(_: str) -> AnkiNoteTypeInstallResult:
            raise ExportError("Install failed")

        run_anki_note_type_install_callbacks(
            "http://127.0.0.1:8765",
            lambda result: calls.append(("success", str(result), None)),
            lambda error_message, details=None: calls.append(("error", error_message, details)),
            install_fn=fail_install,
        )

        self.assertEqual(calls, [("error", "Install failed", None)])

    def test_run_anki_deck_settings_callbacks_routes_success(self) -> None:
        expected_result = AnkiDeckSettingsResult(
            deck_name="Obsidian",
            preset_name="Term & Definition (Obsidian) - Obsidian",
            created=True,
        )
        calls: list[tuple[str, object, object | None]] = []

        run_anki_deck_settings_callbacks(
            "http://127.0.0.1:8765",
            "Obsidian",
            lambda result: calls.append(("success", result, None)),
            lambda error_message, details=None: calls.append(("error", error_message, details)),
            apply_fn=lambda url, deck_name: expected_result,
        )

        self.assertEqual(calls, [("success", expected_result, None)])

    def test_run_anki_deck_settings_callbacks_routes_export_errors(self) -> None:
        calls: list[tuple[str, str, str | None]] = []

        def fail_apply(_: str, __: str) -> AnkiDeckSettingsResult:
            raise ExportError("Deck settings failed")

        run_anki_deck_settings_callbacks(
            "http://127.0.0.1:8765",
            "Obsidian",
            lambda result: calls.append(("success", str(result), None)),
            lambda error_message, details=None: calls.append(("error", error_message, details)),
            apply_fn=fail_apply,
        )

        self.assertEqual(calls, [("error", "Deck settings failed", None)])

    def test_run_preview_scan_callbacks_routes_success(self) -> None:
        self.enterContext(mock.patch.object(tasks, "perf_counter", side_effect=[10, 10.50]))
        options = ExportOptions(
            vault_path=Path("/tmp/vault"),
            output_path=Path("/tmp/out.tsv"),
            sync_to_anki=True,
            anki_deck="Lexicon",
            anki_note_type="Basic",
        )
        expected_result = replace(build_scan_result(), duplicate_fronts={})
        expected_preflight = AnkiPreflightSummary(
            new_count=1,
            update_count=0,
            skip_count=0,
            deck_name="Lexicon",
            note_type="Basic",
        )
        expected_preflight_result = AnkiPreflightResult(
            summary=expected_preflight,
            notes=(),
            can_add=(),
        )
        calls: list[tuple[str, object, object | None, object | None]] = []

        run_preview_scan_callbacks(
            options,
            lambda completed_options, scan_result, preflight_summary, preflight_error, preflight_result: (
                calls.append(
                    (
                        "success",
                        completed_options,
                        scan_result,
                        preflight_summary or preflight_error,
                        preflight_result,
                    )
                )
            ),
            lambda error_message, details=None: calls.append(("error", error_message, details)),
            scan_fn=lambda received_options, preview_limit: expected_result,
            preflight_fn=lambda received_options, cards: expected_preflight_result,
        )

        self.assertEqual(
            calls,
            [
                (
                    "success",
                    options,
                    replace(expected_result, preview_preflight_seconds=0.50),
                    expected_preflight,
                    expected_preflight_result,
                )
            ],
        )

    def test_run_preview_scan_callbacks_preserves_preview_when_anki_preflight_fails(self) -> None:
        options = ExportOptions(
            vault_path=Path("/tmp/vault"),
            output_path=Path("/tmp/out.tsv"),
            sync_to_anki=True,
        )
        expected_result = replace(build_scan_result(), duplicate_fronts={})
        calls: list[tuple[str, object, object | None, object | None]] = []

        run_preview_scan_callbacks(
            options,
            lambda completed_options, scan_result, preflight_summary, preflight_error, preflight_result: (
                calls.append(
                    (
                        "success",
                        completed_options,
                        preflight_summary,
                        preflight_error,
                        preflight_result,
                    )
                )
            ),
            lambda error_message, details=None: calls.append(("error", error_message, details)),
            scan_fn=lambda received_options, preview_limit: expected_result,
            preflight_fn=lambda received_options, cards: (_ for _ in ()).throw(
                ExportError("Anki unavailable")
            ),
        )

        self.assertEqual(calls, [("success", options, None, "Anki unavailable", None)])

    def test_run_preview_scan_callbacks_routes_export_errors(self) -> None:
        options = ExportOptions(vault_path=Path("/tmp/vault"), output_path=Path("/tmp/out.tsv"))
        calls: list[tuple[str, str, str | None]] = []

        def fail_scan(_: ExportOptions, __: int) -> ScanResult:
            raise ExportError("Invalid vault")

        run_preview_scan_callbacks(
            options,
            lambda completed_options, scan_result, preflight_summary, preflight_error, preflight_result: (
                calls.append(
                    (
                        "success",
                        str(completed_options),
                        str(scan_result),
                        str(preflight_summary),
                        str(preflight_result),
                    )
                )
            ),
            lambda error_message, details=None: calls.append(("error", error_message, details)),
            scan_fn=fail_scan,
        )

        self.assertEqual(calls, [("error", "Invalid vault", None)])

    def test_run_preview_scan_callbacks_routes_unexpected_errors_with_traceback(self) -> None:
        options = ExportOptions(vault_path=Path("/tmp/vault"), output_path=Path("/tmp/out.tsv"))
        calls: list[tuple[str, str, str | None]] = []

        def fail_scan(_: ExportOptions, __: int) -> ScanResult:
            raise RuntimeError("boom")

        run_preview_scan_callbacks(
            options,
            lambda completed_options, scan_result, preflight_summary, preflight_error, preflight_result: (
                calls.append(
                    (
                        "success",
                        str(completed_options),
                        str(scan_result),
                        str(preflight_summary),
                        str(preflight_result),
                    )
                )
            ),
            lambda error_message, details=None: calls.append(("error", error_message, details)),
            scan_fn=fail_scan,
        )

        self.assertEqual(calls[0][0], "error")
        self.assertEqual(calls[0][1], unexpected_error_message("preview"))
        details = calls[0][2]
        self.assertIsNotNone(details)
        self.assertIn("RuntimeError: boom", details or "")

    def test_run_delivery_callbacks_routes_success(self) -> None:
        options = ExportOptions(vault_path=Path("/tmp/vault"), output_path=Path("/tmp/out.tsv"))
        scan_result = build_scan_result()
        expected_result = DeliveryResult(export_count=3, output_path=options.output_path)
        calls: list[tuple[str, object, object, object]] = []

        run_delivery_callbacks(
            options,
            scan_result,
            lambda completed_options, completed_scan_result, delivery_result: calls.append(
                ("success", completed_options, completed_scan_result, delivery_result)
            ),
            lambda error_message, details=None: calls.append(("error", error_message, details, "")),
            deliver_fn=lambda received_options, cards, anki_preflight_result=None: expected_result,
        )

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "success")
        self.assertEqual(calls[0][1], options)
        self.assertEqual(calls[0][2], scan_result)
        returned_result = calls[0][3]
        self.assertEqual(returned_result.export_count, expected_result.export_count)
        self.assertEqual(returned_result.output_path, expected_result.output_path)
        self.assertIsNotNone(returned_result.report_text)

    def test_run_delivery_callbacks_routes_export_errors(self) -> None:
        options = ExportOptions(vault_path=Path("/tmp/vault"), output_path=Path("/tmp/out.tsv"))
        scan_result = build_scan_result()
        calls: list[tuple[str, str, str | None]] = []

        def fail_delivery(
            _: ExportOptions, __: list[NoteCard], ___: AnkiPreflightResult | None = None
        ) -> DeliveryResult:
            raise ExportError("Disk full")

        run_delivery_callbacks(
            options,
            scan_result,
            lambda completed_options, completed_scan_result, delivery_result: calls.append(
                ("success", str(completed_options), str(completed_scan_result))
            ),
            lambda error_message, details=None: calls.append(("error", error_message, details)),
            deliver_fn=fail_delivery,
        )

        self.assertEqual(calls, [("error", "Disk full", None)])

    def test_run_delivery_callbacks_routes_unexpected_errors_with_traceback(self) -> None:
        options = ExportOptions(vault_path=Path("/tmp/vault"), output_path=Path("/tmp/out.tsv"))
        scan_result = build_scan_result()
        calls: list[tuple[str, str, str | None]] = []

        def fail_delivery(
            _: ExportOptions, __: list[NoteCard], ___: AnkiPreflightResult | None = None
        ) -> DeliveryResult:
            raise RuntimeError("write failed")

        run_delivery_callbacks(
            options,
            scan_result,
            lambda completed_options, completed_scan_result, delivery_result: calls.append(
                ("success", str(completed_options), str(completed_scan_result))
            ),
            lambda error_message, details=None: calls.append(("error", error_message, details)),
            deliver_fn=fail_delivery,
        )

        self.assertEqual(calls[0][0], "error")
        self.assertEqual(calls[0][1], unexpected_error_message("delivery"))
        details = calls[0][2]
        self.assertIsNotNone(details)
        self.assertIn("RuntimeError: write failed", details or "")
