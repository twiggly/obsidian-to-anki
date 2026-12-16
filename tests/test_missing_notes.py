import copy
import errno
import os
import shlex
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from obsidian_to_anki import missing_notes as service
from obsidian_to_anki.anki.connect_client import AnkiConnectError
from obsidian_to_anki.anki.managed_notes import collection_identity, fetch_managed_notes
from obsidian_to_anki.missing_notes import (
    delete_missing_notes,
    link_existing_notes,
    locate_source,
    review_existing_notes,
    review_missing_notes,
    update_suggested_sources,
)
from obsidian_to_anki.models import ExportError, ExportOptions
from obsidian_to_anki.scanner import scan_cards
from obsidian_to_anki.sync_record import (
    SyncOperationBusy,
    SyncRecord,
    SyncRecordError,
    SyncRecordStore,
    confirmed_now,
    content_fingerprint,
)


class FakeAnki:
    def __init__(self):
        self.profile = "User"
        self.media = "/Anki/User/collection.media"
        self.notes = {}
        self.decks = {}
        self.calls = []
        self.delete_error = None
        self.partial_delete = False

    def add(self, note_id, front="term", back="meaning", note_type="Basic", cards=None):
        cards = cards if cards is not None else [note_id * 10, note_id * 10 + 1]
        self.notes[note_id] = {
            "noteId": note_id,
            "modelName": note_type,
            "fields": {"Front": {"value": front}, "Back": {"value": back}},
            "tags": ["definition"],
            "cards": cards,
        }
        self.decks.update({card: "Default" for card in cards})

    def __call__(self, url, action, params=None):
        self.calls.append((action, copy.deepcopy(params)))
        if action == "getActiveProfile":
            return self.profile
        if action == "getMediaDirPath":
            return self.media
        if action == "modelFieldNames":
            return ["Front", "Back"]
        if action == "notesInfo":
            return [copy.deepcopy(self.notes.get(note_id, {})) for note_id in params["notes"]]
        if action == "cardsInfo":
            return [{"cardId": card, "deckName": self.decks[card]} for card in params["cards"]]
        if action == "findNotes":
            # The app issues a deck and a note-type clause. Anki deck searches
            # include child decks, so consumers must still check exact membership.
            deck_clause, type_clause = shlex.split(params["query"])
            if not deck_clause.startswith("deck:") or not type_clause.startswith("note:"):
                raise AssertionError(params["query"])
            deck = deck_clause.removeprefix("deck:")
            note_type = type_clause.removeprefix("note:")
            return [
                note_id
                for note_id, note in self.notes.items()
                if note["modelName"] == note_type
                and any(
                    self.decks[card] == deck or self.decks[card].startswith(deck + "::")
                    for card in note["cards"]
                )
            ]
        if action == "deleteNotes":
            if self.delete_error and not self.partial_delete:
                raise self.delete_error
            ids = params["notes"][:1] if self.partial_delete else params["notes"]
            for note_id in ids:
                self.notes.pop(note_id, None)
            if self.delete_error:
                raise self.delete_error
            return None
        raise AssertionError(f"Unexpected action: {action}")

    @property
    def deletes(self):
        return [params["notes"] for action, params in self.calls if action == "deleteNotes"]


class MissingNoteTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.store = SyncRecordStore(self.root / "sync.json")
        self.anki = FakeAnki()
        self.options = ExportOptions(vault_path=self.vault, sync_to_anki=True)
        self.anki.add(1)
        self.record = SyncRecord(
            collection_identity(self.options.anki_connect_url, self.anki),
            1,
            str(self.vault),
            "term.md",
            "term",
            "Basic",
            "Front",
            "Back",
            content_fingerprint("Basic", {"Front": "term", "Back": "meaning"}),
            confirmed_now(),
        )
        self.save([self.record])

    def save(self, records):
        with self.store.operation():
            self.store.save(records)

    def review(self, **overrides):
        return review_missing_notes(
            replace(self.options, **overrides), store=self.store, invoke=self.anki
        )

    def delete(self, review, ids=(1,), **kwargs):
        return delete_missing_notes(
            review,
            ids,
            store=self.store,
            invoke=self.anki,
            **{"confirmed": True, "all_missing_confirmation": "DELETE", **kwargs},
        )

    def candidate(self, relative="moved/term.md", content=b"changed contents"):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def bulk_review(self):
        self.anki.add(2, front="other")
        other = replace(
            self.record,
            note_id=2,
            front="other",
            source="old/other.md",
            conflict=True,
            fingerprint=content_fingerprint("Basic", {"Front": "other", "Back": "meaning"}),
        )
        self.anki.add(3, front="unselected")
        unselected = replace(self.record, note_id=3, source="unselected.md", front="unselected")
        self.save([self.record, other, unselected])
        self.candidate()
        self.candidate("moved/other.md")
        return self.review(), other, unselected

    def update_sources(self, review, ids=(1, 2), **kwargs):
        return update_suggested_sources(
            review,
            ids,
            store=self.store,
            invoke=self.anki,
            **{"confirmed": True, **kwargs},
        )

    def test_bulk_update_uses_one_lock_review_and_atomic_save(self):
        review, other, unselected = self.bulk_review()
        anki_before = copy.deepcopy(self.anki.notes)
        with (
            mock.patch.object(self.store, "operation", wraps=self.store.operation) as operation,
            mock.patch.object(self.store, "save", wraps=self.store.save) as save,
            mock.patch.object(service, "_build_review", wraps=service._build_review) as build,
        ):
            self.assertEqual(self.update_sources(review), 2)
        operation.assert_called_once()
        build.assert_called_once()
        save.assert_called_once()
        self.assertEqual(save.call_args.kwargs["expected_revision"], review.revision)
        self.assertEqual(
            self.store.load().records,
            (
                replace(self.record, source="moved/term.md"),
                replace(other, source="moved/other.md", conflict=False),
                unselected,
            ),
        )
        self.assertEqual(self.anki.notes, anki_before)
        self.assertFalse(self.store.lock_path.exists())
        self.assertTrue(
            all(
                action in ("getActiveProfile", "getMediaDirPath", "notesInfo", "cardsInfo")
                for action, _ in self.anki.calls
            )
        )

    def test_suggested_update_supports_one_note_and_preserves_anki_protection(self):
        review, _, _ = self.bulk_review()
        self.anki.notes[1]["fields"]["Back"]["value"] = "personal edit"
        review = self.review()
        self.assertEqual(self.update_sources(review, (1,)), 1)
        entry = next(entry for entry in self.review().entries if entry.record.note_id == 1)
        self.assertIn("Changed in Anki", entry.reason)
        self.assertEqual(entry.record.fingerprint, self.record.fingerprint)
        self.assertFalse(entry.eligible)

    def test_suggested_update_requires_confirmation_and_valid_ids(self):
        review, _, _ = self.bulk_review()
        before = self.store.path.read_bytes()
        for ids, kwargs in (
            ((1, 2), {"confirmed": False}),
            ((), {}),
            ((1, 1), {}),
            ((True,), {}),
            ((999,), {}),
            ((-1,), {}),
        ):
            with self.subTest(ids=ids, kwargs=kwargs):
                with self.assertRaises(ExportError):
                    self.update_sources(review, ids, **kwargs)
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(self.anki.deletes, [])

    def test_bulk_update_rejects_mixed_shared_or_absent_destinations(self):
        for mode in ("unmatched", "ambiguous", "shared", "absent"):
            with self.subTest(mode=mode):
                _, other, unselected = self.bulk_review()
                extra = self.vault / "extra/other.md"
                extra.unlink(missing_ok=True)
                if mode == "unmatched":
                    (self.vault / "moved/other.md").unlink()
                elif mode == "ambiguous":
                    self.candidate("extra/other.md")
                elif mode == "shared":
                    self.save([self.record, replace(other, source="old/term.md"), unselected])
                else:
                    self.anki.notes.pop(2)
                review = self.review()
                before = self.store.path.read_bytes()
                with mock.patch.object(self.store, "save", wraps=self.store.save) as save:
                    with self.assertRaises(SyncRecordError):
                        self.update_sources(review)
                save.assert_not_called()
                self.assertEqual(self.store.path.read_bytes(), before)

    def test_bulk_update_failures_never_save_a_partial_mapping(self):
        for mode in (
            "invalid_utf8",
            "unreadable",
            "missing",
            "changed_suggestions",
            "profile",
            "record",
            "cancelled",
            "save_failure",
        ):
            with self.subTest(mode=mode):
                self.anki.profile = "User"
                extra = self.vault / "extra/other.md"
                extra.unlink(missing_ok=True)
                review, _, _ = self.bulk_review()
                second = self.vault / "moved/other.md"
                if mode == "invalid_utf8":
                    second.write_bytes(b"\xff")
                elif mode == "missing":
                    second.unlink()
                elif mode == "changed_suggestions":
                    self.candidate("extra/other.md")
                elif mode == "profile":
                    self.anki.profile = "Other"
                elif mode == "record":
                    self.save([self.record])
                before = self.store.path.read_bytes()
                anki_before = copy.deepcopy(self.anki.notes)
                original_open = Path.open

                def open_file(
                    path, *args, case=mode, second=second, original_open=original_open, **kwargs
                ):
                    if case == "unreadable" and path == second:
                        raise PermissionError("denied")
                    return original_open(path, *args, **kwargs)

                original_replace = os.replace

                def replace_file(*args, case=mode, original_replace=original_replace):
                    if case == "save_failure":
                        raise OSError("disk full")
                    return original_replace(*args)

                with (
                    mock.patch.object(Path, "open", open_file),
                    mock.patch("obsidian_to_anki.sync_record.os.replace", side_effect=replace_file),
                ):
                    with self.assertRaises(ExportError):
                        self.update_sources(review, cancelled=lambda case=mode: case == "cancelled")
                self.assertEqual(self.store.path.read_bytes(), before)
                self.assertEqual(self.anki.notes, anki_before)
                self.assertFalse(self.store.lock_path.exists())

    def test_bulk_update_rechecks_destinations_after_validation(self):
        review, _, _ = self.bulk_review()
        before = self.store.path.read_bytes()
        original_read = service.readable_source

        def read_then_remove(root, path):
            relative = original_read(root, path)
            if path.name == "other.md":
                (self.vault / "moved/term.md").unlink()
            return relative

        with mock.patch.object(service, "readable_source", side_effect=read_then_remove):
            with self.assertRaisesRegex(SyncRecordError, "no longer available"):
                self.update_sources(review)
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_bulk_update_rechecks_cancellation_identity_and_revision_before_save(self):
        for change in ("cancelled", "profile", "record"):
            with self.subTest(change=change):
                self.anki.profile = "User"
                review, _, _ = self.bulk_review()
                before = self.store.path.read_bytes()
                original_read = service.readable_source
                original_load = self.store.load
                validated = []

                def read_then_change(
                    root, path, original_read=original_read, change=change, validated=validated
                ):
                    relative = original_read(root, path)
                    validated.append(relative)
                    if len(validated) == 2 and change == "profile":
                        self.anki.profile = "Other"
                    return relative

                def load_changed(original_load=original_load, change=change, validated=validated):
                    book = original_load()
                    if len(validated) == 2 and change == "record":
                        return replace(book, revision="changed")
                    return book

                with (
                    mock.patch.object(service, "readable_source", side_effect=read_then_change),
                    mock.patch.object(self.store, "load", side_effect=load_changed),
                    mock.patch.object(self.store, "save", wraps=self.store.save) as save,
                ):
                    with self.assertRaises(SyncRecordError):
                        self.update_sources(
                            review,
                            cancelled=lambda change=change, validated=validated: (
                                change == "cancelled" and len(validated) == 2
                            ),
                        )
                    save.assert_not_called()
                self.assertEqual(len(validated), 2)
                self.assertEqual(self.store.path.read_bytes(), before)
                self.assertFalse(self.store.lock_path.exists())

    def test_bulk_update_respects_existing_operation_lock(self):
        review, _, _ = self.bulk_review()
        before = self.store.path.read_bytes()
        with self.store.operation():
            with self.assertRaises(SyncOperationBusy):
                self.update_sources(review)
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_filename_hints_are_sorted_unfiltered_and_do_not_read_contents(self):
        paths = [
            self.candidate("z/term.md", b"\xff"),
            self.candidate("B/term.md", b""),
            self.candidate("a/term.md", b"different\n#unrelated"),
        ]
        original = Path.open

        def no_candidate_reads(path, *args, **kwargs):
            if path in paths:
                self.fail("Filename discovery read a candidate's contents")
            return original(path, *args, **kwargs)

        before = self.store.path.read_bytes()
        with mock.patch.object(Path, "open", no_candidate_reads):
            review = self.review(target_tag="missing", include_folders=("excluded",))
        entry = review.entries[0]
        self.assertEqual(entry.source_candidates, ("a/term.md", "B/term.md", "z/term.md"))
        self.assertEqual(entry.display_reason, "Possible moved sources (3 matches)")
        self.assertEqual(entry.reason, "Source file not found")
        self.assertTrue(entry.eligible)
        self.assertTrue(review.all_missing)
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(self.anki.deletes, [])

    def test_filename_matching_is_exact_and_excludes_recorded_path(self):
        entry = self.review().entries[0]
        self.assertEqual(entry.source_candidates, ())
        self.assertEqual(entry.display_reason, "Source file not found")
        for name in ("Term.md", "term.MD", "renamed.md", "term.md.txt"):
            self.candidate("other/" + name)
        self.assertEqual(self.review().entries[0].source_candidates, ())
        self.candidate()
        entry = self.review().entries[0]
        self.assertEqual(entry.source_candidates, ("moved/term.md",))
        self.assertEqual(entry.display_reason, "Possible moved source (1 match)")
        self.candidate("term.md")
        entry = self.review().entries[0]
        self.assertEqual(entry.source_candidates, ("moved/term.md",))
        self.assertEqual(entry.display_reason, "Source file exists")
        self.assertFalse(entry.eligible)

    def test_hints_exclude_hidden_symlink_nonregular_and_outside_paths(self):
        self.candidate(".trash/term.md")
        self.candidate("visible/.hidden/term.md")
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "term.md").write_text("outside")
        (self.vault / "linked").symlink_to(outside, target_is_directory=True)
        linked = self.vault / "files"
        linked.mkdir()
        (linked / "term.md").symlink_to(outside / "term.md")
        fifo = self.vault / "fifo"
        fifo.mkdir()
        os.mkfifo(fifo / "term.md")
        self.assertEqual(self.review().entries[0].source_candidates, ())
        with mock.patch(
            "obsidian_to_anki.missing_notes.iter_markdown_note_paths",
            return_value=iter([outside / "term.md", self.vault / "linked/term.md"]),
        ):
            self.assertEqual(self.review().entries[0].source_candidates, ())

    def test_failed_inventory_discards_partial_hints_without_record_changes(self):
        candidate = self.candidate()
        before = self.store.path.read_bytes()

        def partial(*args):
            yield candidate
            raise ExportError("nested folder denied")

        with mock.patch(
            "obsidian_to_anki.missing_notes.iter_markdown_note_paths", side_effect=partial
        ):
            with self.assertRaisesRegex(ExportError, "nested folder denied"):
                self.review()
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(self.anki.deletes, [])

    def test_candidate_stat_failure_aborts_inventory(self):
        candidate = self.candidate()
        original = Path.lstat
        for error in (PermissionError("denied"), FileNotFoundError("disappeared")):
            with self.subTest(error=error):

                def fail(path, *args, error=error, **kwargs):
                    if path == candidate:
                        raise error
                    return original(path, *args, **kwargs)

                with mock.patch.object(Path, "lstat", fail):
                    with self.assertRaisesRegex(SyncRecordError, "Cannot inspect vault source"):
                        self.review()
        self.assertEqual(self.store.load().records, (self.record,))

    def test_hints_never_override_protection_messages(self):
        self.candidate()
        for mode in ("conflict", "changed", "absent", "unsupported"):
            with self.subTest(mode=mode):
                self.anki.add(1)
                self.save([replace(self.record, conflict=mode == "conflict")])
                (self.vault / "term.md").unlink(missing_ok=True)
                if mode == "changed":
                    self.anki.notes[1]["fields"]["Back"]["value"] = "changed in Anki"
                elif mode == "absent":
                    self.anki.notes.clear()
                elif mode == "unsupported":
                    (self.vault / "term.md").symlink_to(self.root / "absent.md")
                review = self.review()
                entry = review.entries[0]
                self.assertEqual(entry.source_candidates, ("moved/term.md",))
                self.assertFalse(entry.eligible)
                self.assertEqual(entry.display_reason, entry.reason)
                with self.assertRaises(SyncRecordError):
                    self.delete(review, possible_moves_confirmed=True)
        self.assertEqual(self.anki.deletes, [])

    def test_possible_moves_require_explicit_acknowledgement_and_typed_confirmation(self):
        self.candidate()
        review = self.review()
        before = self.store.path.read_bytes()
        for acknowledged in (False, 1, "true", None):
            with self.subTest(acknowledged=acknowledged):
                with self.assertRaisesRegex(SyncRecordError, "acknowledge"):
                    self.delete(review, possible_moves_confirmed=acknowledged)
        with self.assertRaisesRegex(SyncRecordError, "Type DELETE"):
            self.delete(review, possible_moves_confirmed=True, all_missing_confirmation="")
        with self.assertRaisesRegex(SyncRecordError, "closed or changed"):
            self.delete(review, possible_moves_confirmed=True, cancelled=lambda: True)
        self.assertEqual(self.anki.deletes, [])
        self.assertEqual(self.store.path.read_bytes(), before)
        result = self.delete(review, possible_moves_confirmed=True)
        self.assertEqual(result.deleted_ids, (1,))
        self.assertTrue((self.vault / "moved/term.md").exists())

    def test_acknowledgement_only_applies_to_selected_notes(self):
        self.candidate()
        self.anki.add(2, front="other")
        other = replace(
            self.record,
            note_id=2,
            source="other.md",
            front="other",
            fingerprint=content_fingerprint("Basic", {"Front": "other", "Back": "meaning"}),
        )
        self.save([self.record, other])
        result = self.delete(self.review(), (2,))
        self.assertEqual(result.deleted_ids, (2,))
        self.assertEqual(self.anki.deletes, [[2]])
        self.assertEqual(self.store.load().records, (self.record,))

    def test_candidate_changes_invalidate_deletion_snapshot(self):
        for change in ("appeared", "disappeared", "renamed", "additional"):
            with self.subTest(change=change):
                candidate = self.vault / "moved/term.md"
                extra = self.vault / "extra/term.md"
                candidate.unlink(missing_ok=True)
                extra.unlink(missing_ok=True)
                if change != "appeared":
                    self.candidate()
                review = self.review()
                if change == "appeared":
                    self.candidate()
                elif change == "disappeared":
                    candidate.unlink()
                elif change == "renamed":
                    candidate.rename(candidate.with_name("renamed.md"))
                else:
                    self.candidate("extra/term.md")
                with self.assertRaisesRegex(SyncRecordError, "review changed"):
                    self.delete(review, possible_moves_confirmed=True)
                self.assertEqual(self.anki.deletes, [])
                self.assertEqual(self.store.load().records, (self.record,))

    def test_suggested_location_updates_only_confirmed_binding(self):
        candidate = self.candidate()
        review = self.review()
        before = copy.deepcopy(self.anki.notes)
        with self.assertRaises(SyncRecordError):
            locate_source(review, 1, candidate, store=self.store, invoke=self.anki)
        with self.assertRaisesRegex(SyncRecordError, "closed or changed"):
            locate_source(
                review,
                1,
                candidate,
                confirmed=True,
                store=self.store,
                invoke=self.anki,
                cancelled=lambda: True,
            )
        self.assertEqual(self.store.load().records, (self.record,))
        locate_source(review, 1, candidate, confirmed=True, store=self.store, invoke=self.anki)
        self.assertEqual(self.store.load().records, (replace(self.record, source="moved/term.md"),))
        self.assertEqual(self.anki.notes, before)

    def test_suggested_location_revalidates_file_and_review(self):
        candidate = self.candidate()
        original_open = Path.open
        for change in ("missing", "invalid", "unreadable", "profile", "record"):
            with self.subTest(change=change):
                self.candidate()
                self.anki.profile = "User"
                self.save([self.record])
                review = self.review()
                if change == "missing":
                    candidate.unlink()
                elif change == "invalid":
                    candidate.write_bytes(b"\xff")
                elif change == "profile":
                    self.anki.profile = "Other"
                elif change == "record":
                    self.save([replace(self.record, confirmed_at=confirmed_now())])
                before = self.store.path.read_bytes()

                def open_file(path, *args, change=change, **kwargs):
                    if path == candidate and change == "unreadable":
                        raise PermissionError("denied")
                    return original_open(path, *args, **kwargs)

                with mock.patch.object(Path, "open", open_file):
                    with self.assertRaises(SyncRecordError):
                        locate_source(
                            review,
                            1,
                            candidate,
                            confirmed=True,
                            store=self.store,
                            invoke=self.anki,
                        )
                self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(self.anki.deletes, [])

    def test_missing_note_review_includes_all_cards_and_decks(self):
        self.anki.decks[11] = "Other"
        review = self.review()
        self.assertTrue(review.all_missing)
        self.assertTrue(review.entries[0].eligible)
        self.assertEqual(review.entries[0].note.decks, ((10, "Default"), (11, "Other")))
        self.assertEqual(self.anki.deletes, [])
        self.assertEqual(self.review(anki_deck="Elsewhere").entries, ())

    def test_filters_tags_empty_and_invalid_utf8_do_not_make_existing_sources_missing(self):
        for content in (b"", b"#unrelated", b"\xff"):
            with self.subTest(content=content):
                (self.vault / "term.md").write_bytes(content)
                review = self.review(target_tag="different", include_folders=("elsewhere",))
                self.assertFalse(review.all_missing)
                self.assertFalse(review.entries[0].eligible)
                self.assertEqual(review.entries[0].source_status, "present")
        self.assertEqual(self.anki.deletes, [])

    def test_directory_failure_aborts_review_even_with_missing_source(self):
        def denied(*args, **kwargs):
            kwargs["onerror"](PermissionError(errno.EACCES, "denied", str(self.vault)))
            yield

        with mock.patch("obsidian_to_anki.scan_filters.os.walk", side_effect=denied):
            with self.assertRaises(ExportError):
                self.review()
        self.assertEqual(self.anki.deletes, [])

    def test_source_access_errors_block_review(self):
        original = Path.lstat

        def denied(path, *args, **kwargs):
            if path.name == "term.md":
                raise PermissionError("denied")
            return original(path, *args, **kwargs)

        with mock.patch.object(Path, "lstat", denied):
            with self.assertRaisesRegex(SyncRecordError, "Cannot check source"):
                self.review()

    def test_symlink_sources_are_protected_and_hidden_folders_not_walked(self):
        (self.vault / "term.md").symlink_to(self.root / "missing.md")
        trash = self.vault / ".trash"
        trash.mkdir()
        (trash / "other.md").write_bytes(b"\xff")
        review = self.review()
        self.assertFalse(review.entries[0].eligible)
        self.assertEqual(review.entries[0].source_status, "unsupported")
        with self.assertRaises(SyncRecordError):
            self.delete(review)
        self.assertEqual(self.anki.deletes, [])

    def test_changed_fields_type_and_conflicts_are_protected(self):
        for mode in ("fields", "type", "conflict"):
            with self.subTest(mode=mode):
                self.anki.add(1)
                self.save([replace(self.record, conflict=mode == "conflict")])
                if mode == "fields":
                    self.anki.notes[1]["fields"]["Extra"] = {"value": "personal work"}
                if mode == "type":
                    self.anki.notes[1]["modelName"] = "Other"
                review = self.review()
                self.assertFalse(review.entries[0].eligible)
                with self.assertRaises(SyncRecordError):
                    self.delete(review)
        self.assertEqual(self.anki.deletes, [])

    def test_collection_and_vault_isolation(self):
        self.anki.profile = "Other"
        self.assertEqual(self.review().entries, ())
        self.anki.profile = "User"
        self.anki.media = "/Other/User/collection.media"
        self.assertEqual(self.review().entries, ())
        self.anki.media = "/Anki/User/collection.media"
        self.assertEqual(self.review(anki_connect_url="http://other").entries, ())
        other = self.root / "other"
        other.mkdir()
        self.assertEqual(self.review(vault_path=other).entries, ())

    def test_confirmation_selection_and_all_missing_guards(self):
        review = self.review()
        for ids, overrides in (
            ((1,), {"confirmed": False}),
            ((1,), {"all_missing_confirmation": ""}),
            ((1,), {"all_missing_confirmation": "delete"}),
            ((99,), {}),
            ((), {}),
            ((True,), {}),
            ((1, 1), {}),
        ):
            with self.subTest(ids=ids, overrides=overrides):
                with self.assertRaises(ExportError):
                    self.delete(review, ids, **overrides)
        self.assertEqual(self.anki.deletes, [])

    def test_deletion_rechecks_restored_source_content_cards_decks_identity_record(self):
        for change in ("source", "content", "tags", "cards", "deck", "profile", "media", "record"):
            with self.subTest(change=change):
                (self.vault / "term.md").unlink(missing_ok=True)
                self.anki = FakeAnki()
                self.anki.add(1)
                self.save([self.record])
                review = self.review()
                if change == "source":
                    (self.vault / "term.md").write_text("restored")
                elif change == "content":
                    self.anki.notes[1]["fields"]["Back"]["value"] = "changed"
                elif change == "tags":
                    self.anki.notes[1]["tags"].append("manual")
                elif change == "cards":
                    self.anki.notes[1]["cards"].append(12)
                    self.anki.decks[12] = "Default"
                elif change == "deck":
                    self.anki.decks[11] = "Elsewhere"
                elif change == "profile":
                    self.anki.profile = "Other"
                elif change == "media":
                    self.anki.media = "/Other"
                else:
                    self.save([replace(self.record, confirmed_at=confirmed_now())])
                with self.assertRaisesRegex(SyncRecordError, "review changed"):
                    self.delete(review)
                self.assertEqual(self.anki.deletes, [])

    def test_sparse_and_full_bulk_selection_preserves_acknowledgement_and_transport_order(self):
        records = [replace(self.record, note_id=i, source=f"term{i}.md") for i in range(1, 9)]
        for record in records:
            self.anki.add(record.note_id)
        self.save(records)
        self.candidate("moved/term3.md")
        sparse = (8, 1, 5)
        result = self.delete(self.review(), sparse)
        self.assertEqual(result.deleted_ids, sparse)
        self.assertEqual(self.anki.deletes, [list(sparse)])
        remaining = (7, 6, 4, 3, 2)
        review = self.review()
        with self.assertRaisesRegex(SyncRecordError, "acknowledge"):
            self.delete(review, remaining)
        result = self.delete(review, remaining, possible_moves_confirmed=True)
        self.assertEqual(self.anki.deletes, [list(sparse), list(remaining)])
        self.assertEqual(result.deleted_ids, remaining)
        self.assertEqual(self.store.load().records, ())

    def large_deletion(self):
        ids = tuple(range(251, 0, -1))
        for i in ids:
            self.anki.add(i)
        self.save([replace(self.record, note_id=i, source=f"term{i}.md") for i in ids])
        return self.review(), ids

    def test_bounded_deletion_preserves_review_order(self):
        review, ids = self.large_deletion()
        result = self.delete(review, ids)
        self.assertEqual(self.anki.deletes, [list(ids[:250]), [1]])
        self.assertEqual(result.deleted_ids, ids)
        self.assertEqual(self.store.load().records, ())

    def test_deletion_stops_if_a_later_source_returns(self):
        review, ids = self.large_deletion()

        def invoke(url, action, params=None):
            value = self.anki(url, action, params)
            if action == "deleteNotes":
                self.candidate("term1.md")
            return value

        result = delete_missing_notes(
            review,
            ids,
            confirmed=True,
            all_missing_confirmation="DELETE",
            store=self.store,
            invoke=invoke,
        )
        self.assertEqual(self.anki.deletes, [list(ids[:250])])
        self.assertEqual(result.deleted_ids, ids[:250])
        self.assertEqual(result.not_attempted_ids, (1,))
        self.assertEqual([r.note_id for r in self.store.load().records], [1])

    def test_uncertain_deletion_is_verified_and_stops_later_batches(self):
        review, ids = self.large_deletion()
        self.anki.partial_delete = True
        self.anki.delete_error = AnkiConnectError("timeout")
        result = self.delete(review, ids)
        self.assertEqual(self.anki.deletes, [list(ids[:250])])
        self.assertEqual(result.deleted_ids, ids[:1])
        self.assertEqual(result.unresolved_ids, ids[1:250])
        self.assertEqual(result.not_attempted_ids, (1,))
        self.assertEqual(len(self.store.load().records), 250)

    def test_changed_display_labels_cannot_authorize_or_prevent_deletion(self):
        present = self.vault / self.record.source
        present.write_text("meaning")
        protected = self.review()
        with mock.patch.dict(
            service._REVIEW_MESSAGES,
            {status: "Source file not found" for status in service.ReviewStatus},
        ):
            self.assertFalse(protected.entries[0].eligible)
            with self.assertRaisesRegex(SyncRecordError, "Only eligible"):
                self.delete(protected)
        self.assertFalse(self.anki.deletes)
        present.unlink()
        eligible = self.review()
        with mock.patch.dict(service._REVIEW_MESSAGES, {service.ReviewStatus.MISSING: "Renamed"}):
            self.assertEqual(eligible.entries[0].reason, "Renamed")
            self.assertEqual(self.delete(eligible).deleted_ids, (1,))

    def test_deleted_notes_are_verified_before_records_are_removed(self):
        self.anki.add(2, front="keep")
        other = replace(self.record, note_id=2, source="keep.md", front="keep")
        self.save([self.record, other])
        result = self.delete(self.review())
        self.assertEqual(result.deleted_ids, (1,))
        self.assertEqual(result.unresolved_ids, ())
        self.assertEqual(self.anki.deletes, [[1]])
        self.assertIn(2, self.anki.notes)
        self.assertEqual(self.store.load().records, (other,))

    def test_partial_timeout_reconciles_ids_without_retry(self):
        self.anki.add(2)
        other = replace(self.record, note_id=2, source="other.md")
        self.save([self.record, other])
        self.anki.partial_delete = True
        self.anki.delete_error = AnkiConnectError("timeout")
        result = self.delete(self.review(), (1, 2))
        self.assertEqual(result.deleted_ids, (1,))
        self.assertEqual(result.unresolved_ids, (2,))
        self.assertEqual(self.anki.deletes, [[1, 2]])
        self.assertEqual(self.store.load().records, (other,))
        self.assertTrue(result.warnings)

    def test_unverifiable_delete_retains_records(self):
        review = self.review()
        original = self.anki

        def invoke(url, action, params=None):
            if action == "notesInfo" and original.deletes:
                raise AnkiConnectError("offline")
            return original(url, action, params)

        result = delete_missing_notes(
            review,
            (1,),
            confirmed=True,
            all_missing_confirmation="DELETE",
            store=self.store,
            invoke=invoke,
        )
        self.assertEqual(result.deleted_ids, ())
        self.assertEqual(result.unresolved_ids, (1,))
        self.assertEqual(self.store.load().records, (self.record,))
        self.assertEqual(self.anki.deletes, [[1]])

    def test_record_save_failure_after_delete_reports_actual_outcome(self):
        review = self.review()
        with mock.patch.object(self.store, "save", side_effect=SyncRecordError("disk full")):
            result = self.delete(review)
        self.assertEqual(result.deleted_ids, (1,))
        self.assertIn("record could not be saved", result.warnings[0])
        self.assertEqual(self.store.load().records, (self.record,))

    def test_already_absent_note_is_not_deletable(self):
        self.anki.notes.clear()
        review = self.review()
        self.assertEqual(review.entries[0].reason, "Already absent in Anki")
        with self.assertRaises(SyncRecordError):
            self.delete(review)
        self.assertEqual(self.anki.deletes, [])

    def test_lock_and_cancellation_prevent_writes(self):
        review = self.review()
        with self.store.operation():
            with self.assertRaises(SyncOperationBusy):
                self.delete(review)
        with self.assertRaisesRegex(SyncRecordError, "closed or changed"):
            self.delete(review, cancelled=lambda: True)
        self.assertEqual(self.anki.deletes, [])

    def test_linking_requires_unique_exact_matches_and_confirmation(self):
        self.save([])
        source = self.vault / "term.md"
        source.write_text("meaning\n#definition")
        card = scan_cards(self.options).cards[0]
        self.anki.add(1, front=card.front, back=card.back)
        review = review_existing_notes(self.options, store=self.store, invoke=self.anki)
        self.assertEqual(len(review.candidates), 1)
        with self.assertRaises(SyncRecordError):
            link_existing_notes(review, (1,), store=self.store, invoke=self.anki)
        before = copy.deepcopy(self.anki.notes)
        count = link_existing_notes(
            review, (1,), confirmed=True, store=self.store, invoke=self.anki
        )
        self.assertEqual(count, 1)
        self.assertEqual(self.store.load().records[0].source, "term.md")
        self.assertEqual(self.anki.notes, before)
        self.assertEqual(
            review_existing_notes(self.options, store=self.store, invoke=self.anki).candidates, ()
        )

    def test_linking_limits_deck_lookup_to_all_possible_matching_fronts(self):
        self.save([])
        (self.vault / "term.md").write_text("meaning\n#definition")
        for i in range(2, 251):
            self.anki.add(i, front=f"other{i}")
        self.anki.add(251, back="different")
        review = review_existing_notes(self.options, store=self.store, invoke=self.anki)
        self.assertEqual(review.candidates, ())
        self.assertEqual(
            [p["cards"] for a, p in self.anki.calls if a == "cardsInfo"], [[10, 11, 2510, 2511]]
        )

    def test_ambiguous_different_and_cross_vault_owned_notes_are_not_linked(self):
        source = self.vault / "term.md"
        source.write_text("meaning\n#definition")
        card = scan_cards(self.options).cards[0]
        for mode in ("different", "ambiguous", "owned"):
            with self.subTest(mode=mode):
                self.anki.notes.clear()
                self.anki.add(1, back="different" if mode == "different" else card.back)
                self.save([replace(self.record, vault=str(self.root))] if mode == "owned" else [])
                if mode == "ambiguous":
                    self.anki.add(2, back=card.back)
                review = review_existing_notes(self.options, store=self.store, invoke=self.anki)
                self.assertEqual(review.candidates, ())

    def test_link_revalidates_source_and_cancellation(self):
        self.save([])
        source = self.vault / "term.md"
        source.write_text("meaning\n#definition")
        card = scan_cards(self.options).cards[0]
        self.anki.add(1, back=card.back)
        review = review_existing_notes(self.options, store=self.store, invoke=self.anki)
        with self.assertRaises(SyncRecordError):
            link_existing_notes(
                review,
                (1,),
                confirmed=True,
                store=self.store,
                invoke=self.anki,
                cancelled=lambda: True,
            )
        source.write_text("changed\n#definition")
        with self.assertRaisesRegex(SyncRecordError, "review changed"):
            link_existing_notes(review, (1,), confirmed=True, store=self.store, invoke=self.anki)
        self.assertEqual(self.store.load().records, ())

    def test_duplicate_source_skip_is_not_an_unambiguous_existing_link(self):
        self.save([])
        for folder in ("one", "two"):
            target = self.vault / folder
            target.mkdir()
            (target / "term.md").write_text("meaning\n#definition")
        options = replace(self.options, duplicate_handling="skip")
        self.anki.add(1, back=scan_cards(options).cards[0].back)
        review = review_existing_notes(options, store=self.store, invoke=self.anki)
        self.assertEqual(review.candidates, ())

    def test_relink_updates_only_local_path(self):
        review = self.review()
        path = self.vault / "renamed.md"
        path.write_text("meaning")
        before = copy.deepcopy(self.anki.notes)
        with self.assertRaises(SyncRecordError):
            locate_source(review, 1, path, store=self.store, invoke=self.anki)
        locate_source(review, 1, path, confirmed=True, store=self.store, invoke=self.anki)
        self.assertEqual(self.store.load().records, (replace(self.record, source="renamed.md"),))
        self.assertEqual(self.anki.notes, before)
        self.assertFalse(self.review().entries[0].eligible)

    def test_relink_rejects_outside_hidden_and_invalid_sources(self):
        review = self.review()
        for path, data in (
            (self.root / "outside.md", b"meaning"),
            (self.vault / ".hidden.md", b"meaning"),
            (self.vault / "invalid.md", b"\xff"),
        ):
            with self.subTest(path=path):
                path.write_bytes(data)
                with self.assertRaises(SyncRecordError):
                    locate_source(
                        review, 1, path, confirmed=True, store=self.store, invoke=self.anki
                    )
        self.assertEqual(self.store.load().records, (self.record,))

    def test_malformed_anki_responses_never_authorize_deletion(self):
        for response in (None, [], [None], [{"noteId": True}], [{}, {}]):
            with self.subTest(response=response):

                def invoke(url, action, params=None, response=response):
                    if action == "notesInfo":
                        return response
                    return self.anki(url, action, params)

                with self.assertRaises(AnkiConnectError):
                    review_missing_notes(self.options, store=self.store, invoke=invoke)
        self.assertEqual(self.anki.deletes, [])

    def test_snapshot_validation_rejects_bad_cards_and_ids(self):
        for action, response in (
            ("notesInfo", [{**self.anki.notes[1], "cards": [True]}]),
            ("notesInfo", [{**self.anki.notes[1], "cards": [10, 10]}]),
            ("notesInfo", [{**self.anki.notes[1], "noteId": 2}]),
            ("cardsInfo", []),
            ("cardsInfo", [{"cardId": 10, "deckName": ""}, {"cardId": 11, "deckName": "Default"}]),
        ):
            with self.subTest(action=action):

                def invoke(url, name, params=None, response=response, action=action):
                    return response if name == action else self.anki(url, name, params)

                with self.assertRaises(AnkiConnectError):
                    fetch_managed_notes(self.options.anki_connect_url, [1], invoke, with_decks=True)
