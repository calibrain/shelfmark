"""Tests for {User} template variable in folder destination paths."""

from shelfmark.core.naming import KNOWN_TOKENS, parse_naming_template


class TestUserInKnownTokens:
    """User should be a recognized template token."""

    def test_user_in_known_tokens(self):
        assert "user" in KNOWN_TOKENS

    def test_user_token_parsed(self):
        result = parse_naming_template("{User}", {"User": "alice"})
        assert result == "alice"

    def test_user_token_case_insensitive(self):
        result = parse_naming_template("{user}", {"User": "alice"})
        assert result == "alice"


class TestUserTemplateSubstitution:
    """User variable should work in organize templates with path separators."""

    def test_user_in_organize_template(self):
        metadata = {"Author": "Author1", "Title": "Book1", "Year": "2024", "User": "alice"}
        result = parse_naming_template("{User}/{Author}/{Title} ({Year})", metadata)
        assert result == "alice/Author1/Book1 (2024)"

    def test_user_empty_when_not_set(self):
        metadata = {"Author": "Author1", "Title": "Book1", "User": None}
        result = parse_naming_template("{User}/{Author}/{Title}", metadata)
        # Empty user should be cleaned up, no leading slash
        assert result == "Author1/Book1"

    def test_user_with_prefix_suffix(self):
        metadata = {"Author": "Author1", "Title": "Book1", "User": "bob"}
        result = parse_naming_template("{User}/books/{Author}/{Title}", metadata)
        assert result == "bob/books/Author1/Book1"

    def test_user_sanitized(self):
        metadata = {"User": "user:with*special", "Title": "Book1"}
        result = parse_naming_template("{User}/{Title}", metadata)
        # Special chars should be replaced with underscores
        assert ":" not in result
        assert "*" not in result

    def test_user_missing_from_metadata(self):
        metadata = {"Author": "Author1", "Title": "Book1"}
        result = parse_naming_template("{User}/{Author}/{Title}", metadata)
        assert result == "Author1/Book1"


class TestBuildMetadataWithUser:
    """build_metadata_dict should include User when task has user_id."""

    def test_build_metadata_includes_user(self):
        from shelfmark.core.models import DownloadTask
        from shelfmark.download.postprocess.transfer import build_metadata_dict

        task = DownloadTask(
            task_id="test-1",
            source="direct_download",
            title="Book1",
            author="Author1",
            user_id=1,
            username="alice",
        )
        metadata = build_metadata_dict(task)
        assert metadata["User"] == "alice"

    def test_build_metadata_user_none_when_no_user_id(self):
        from shelfmark.core.models import DownloadTask
        from shelfmark.download.postprocess.transfer import build_metadata_dict

        task = DownloadTask(
            task_id="test-2",
            source="direct_download",
            title="Book1",
            author="Author1",
            user_id=None,
            username=None,
        )
        metadata = build_metadata_dict(task)
        assert metadata.get("User") is None
        assert metadata.get("Requester") == ""


class TestRequesterTemplateVariable:
    """Tests for {Requester} in naming templates and download destinations."""

    def test_requester_in_known_tokens(self):
        assert "requester" in KNOWN_TOKENS
        assert (
            parse_naming_template(
                "{Requester}/{Author}/{Title}",
                {
                    "Author": "Author1",
                    "Title": "Book1",
                    "Requester": "alice",
                },
            )
            == "alice/Author1/Book1"
        )
        assert parse_naming_template("{requester}", {"Requester": "alice"}) == "alice"

    def test_build_metadata_uses_request_owner_for_requester(self, monkeypatch, tmp_path):
        from shelfmark.core.models import DownloadTask
        from shelfmark.core.user_db import UserDB
        from shelfmark.download.postprocess.transfer import build_metadata_dict

        monkeypatch.setenv("CONFIG_DIR", str(tmp_path))
        user_db = UserDB(str(tmp_path / "users.db"))
        user_db.initialize()
        requester = user_db.create_user(username="alice")
        admin = user_db.create_user(username="admin_bob", role="admin")
        req = user_db.create_request(
            user_id=requester["id"],
            content_type="ebook",
            request_level="book",
            policy_mode="request_release",
            book_data={"title": "Book1", "author": "Author1"},
        )

        # Even if task carries the downloader's username, {Requester} resolves the requester.
        request_task = DownloadTask(
            task_id="req-1",
            source="direct_download",
            title="Book1",
            author="Author1",
            user_id=admin["id"],
            username="admin_bob",
            request_id=req["id"],
        )
        direct_task = DownloadTask(
            task_id="direct-1",
            source="direct_download",
            title="Book1",
            author="Author1",
            user_id=admin["id"],
            username="admin_bob",
            request_id=None,
        )

        request_meta = build_metadata_dict(request_task)
        direct_meta = build_metadata_dict(direct_task)

        assert request_meta["User"] == "admin_bob"
        assert request_meta["Requester"] == "alice"
        assert direct_meta["User"] == "admin_bob"
        assert direct_meta["Requester"] == ""

    def test_get_destination_and_final_destination_expand_requester(self, monkeypatch, tmp_path):
        from shelfmark.core.config import config
        from shelfmark.core.models import DownloadTask
        from shelfmark.core.user_db import UserDB
        from shelfmark.core.utils import get_destination
        from shelfmark.download.postprocess.destination import get_final_destination

        monkeypatch.setenv("CONFIG_DIR", str(tmp_path))
        user_db = UserDB(str(tmp_path / "users.db"))
        user_db.initialize()
        requester = user_db.create_user(username="alice")
        admin = user_db.create_user(username="admin_bob", role="admin")
        req = user_db.create_request(
            user_id=requester["id"],
            content_type="ebook",
            request_level="book",
            policy_mode="request_release",
            book_data={"title": "Book1"},
        )

        base_dir = tmp_path / "books"

        def fake_config_get(key, default=None, user_id=None):
            if key == "DESTINATION":
                return f"{base_dir}/{{Requester}}"
            if key == "INGEST_DIR":
                return str(base_dir)
            return default

        monkeypatch.setattr(config, "get", fake_config_get)

        assert get_destination(
            is_audiobook=False,
            user_id=admin["id"],
            username="admin_bob",
            request_id=req["id"],
        ) == (base_dir / "alice")

        assert (
            get_destination(
                is_audiobook=False,
                user_id=admin["id"],
                username="admin_bob",
                request_id=None,
            )
            == base_dir
        )

        task = DownloadTask(
            task_id="req-2",
            source="direct_download",
            title="Book1",
            user_id=admin["id"],
            username="admin_bob",
            request_id=req["id"],
        )
        assert get_final_destination(task) == (base_dir / "alice")

    def test_check_books_destination_skips_requester_placeholder(self, tmp_path):
        from shelfmark.config.download_settings_handlers import check_books_destination

        destination = tmp_path / "books"
        result = check_books_destination({"DESTINATION": f"{destination}/{{Requester}}"})

        assert result["success"] is True
        assert f"tested base path {destination}" in result["message"]
        assert not (destination / "{Requester}").exists()
