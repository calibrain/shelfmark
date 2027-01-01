from shelfmark.metadata_providers.hardcover import (
    HardcoverProvider,
    _series_allows_split_parts,
    _split_part_base_title,
)


def _series_row(position, title, book_id):
    return {
        "position": position,
        "book": {
            "id": book_id,
            "title": title,
            "subtitle": None,
            "slug": f"book-{book_id}",
            "release_date": "2020-01-01",
            "headline": None,
            "description": None,
            "rating": 4.0,
            "ratings_count": 10,
            "users_count": 100,
            "editions_count": 1,
            "compilation": False,
            "cached_image": {},
            "cached_contributors": [{"name": "George R. R. Martin"}],
            "contributions": [],
            "featured_book_series": {
                "position": position,
                "series": {
                    "id": 981,
                    "name": "A Song of Ice and Fire",
                    "primary_books_count": 6,
                },
            },
        },
    }


class TestHardcoverSeriesFiltering:
    def test_split_part_detection_handles_subtitles_and_punctuation(self):
        assert _split_part_base_title("A Game of Thrones, Part.1 : The Lords of Winterfell") == (
            "A Game of Thrones"
        )
        assert _split_part_base_title("A Game of Thrones, Part 2: The Ice Wall") == (
            "A Game of Thrones"
        )
        assert _split_part_base_title("A Dance With Dragons: Part 2 After The Feast") == (
            "A Dance With Dragons"
        )
        assert _split_part_base_title("A Storm of Swords, Part 1: Steel and Snow") == (
            "A Storm of Swords"
        )
        assert _split_part_base_title("A Clash of Kings") is None
        assert _split_part_base_title("The Part: A Story") is None
        assert _split_part_base_title("Counterpart") is None
        assert _split_part_base_title("A Story in Parts: A Memoir") is None

    def test_edition_variant_series_keep_their_split_parts(self):
        assert _series_allows_split_parts("A Song of Ice and Fire (1-in-2)")
        assert _series_allows_split_parts("A Song of Ice and Fire (12-Book Edition)")
        assert not _series_allows_split_parts("A Song of Ice and Fire")

    def test_series_filters_out_extras_when_numbered_primary_books_fill_the_count(
        self, monkeypatch
    ):
        provider = HardcoverProvider(api_key="test-token")
        monkeypatch.setattr(
            "shelfmark.metadata_providers.hardcover.app_config.get",
            lambda key, default=None: {
                "HARDCOVER_EXCLUDE_COMPILATIONS": False,
                "HARDCOVER_EXCLUDE_UNRELEASED": False,
            }.get(key, default),
        )
        rows = [
            _series_row(0.5, "The World of Ice and Fire", 100),
            _series_row(1, "A Game of Thrones", 101),
            _series_row(1.1, "Le trône de fer", 102),
            _series_row(1.1, "A Game of Thrones, Part.1 : The Lords of Winterfell", 103),
            _series_row(1.2, "A Game of Thrones, Part 2: The Ice Wall", 104),
            _series_row(2, "A Clash of Kings", 105),
            _series_row(3, "A Storm of Swords", 106),
            _series_row(3.5, "A Storm of Swords: Steel and Snow", 107),
            _series_row(None, "Buz ve Ateşin Dünyası", 111),
            _series_row(4, "A Feast for Crows", 108),
            _series_row(5, "A Dance with Dragons", 109),
            _series_row(6, "The Winds of Winter", 110),
        ]
        monkeypatch.setattr(
            provider,
            "_execute_query",
            lambda query, variables: {
                "series": [
                    {
                        "id": 981,
                        "name": "A Song of Ice and Fire",
                        "primary_books_count": 6,
                        "book_series": rows,
                    }
                ]
            },
        )

        result = provider._fetch_series_books_by_id(
            981,
            page=1,
            limit=20,
            exclude_compilations=False,
            exclude_unreleased=False,
        )

        assert result.total_found == 6
        assert [book.title for book in result.books] == [
            "A Game of Thrones",
            "A Clash of Kings",
            "A Storm of Swords",
            "A Feast for Crows",
            "A Dance with Dragons",
            "The Winds of Winter",
        ]
        assert [book.title for book in result.extras] == ["The World of Ice and Fire"]
        assert result.extras[0].series_position == 0.5
        assert result.extras[0].series_count == 6
        assert [book.title for book in result.editions] == [
            "A Game of Thrones, Part.1 : The Lords of Winterfell",
            "Le trône de fer",
            "A Game of Thrones, Part 2: The Ice Wall",
            "A Storm of Swords: Steel and Snow",
            "Buz ve Ateşin Dünyası",
        ]

        page_two = provider._fetch_series_books_by_id(
            981,
            page=2,
            limit=2,
            exclude_compilations=False,
            exclude_unreleased=False,
        )
        assert page_two.extras == []
        assert page_two.editions == []

    def test_series_keeps_numbered_volume_marked_as_compilation(self, monkeypatch):
        provider = HardcoverProvider(api_key="test-token")
        rows = [
            _series_row(0, "Omnibus", 501),
            _series_row(1, "Book One", 502),
            _series_row(2, "Book Two", 503),
            _series_row(3, "Book Three", 504),
        ]
        rows[0]["book"]["compilation"] = True
        rows[2]["book"]["compilation"] = True
        monkeypatch.setattr(
            provider,
            "_execute_query",
            lambda query, variables: {
                "series": [
                    {
                        "id": 988,
                        "name": "Mislabelled Series",
                        "primary_books_count": 3,
                        "book_series": rows,
                    }
                ]
            },
        )
        result = provider._fetch_series_books_by_id(
            988, page=1, limit=20, exclude_compilations=True, exclude_unreleased=False
        )
        assert [book.title for book in result.books] == [
            "Book One",
            "Book Two",
            "Book Three",
        ]
        assert result.extras == []
        assert result.editions == []

    def test_series_without_primary_count_keeps_all_positioned_rows_as_primary(self, monkeypatch):
        provider = HardcoverProvider(api_key="test-token")
        monkeypatch.setattr(
            "shelfmark.metadata_providers.hardcover.app_config.get",
            lambda key, default=None: {
                "HARDCOVER_EXCLUDE_COMPILATIONS": False,
                "HARDCOVER_EXCLUDE_UNRELEASED": False,
            }.get(key, default),
        )
        rows = [
            _series_row(1, "First Book", 201),
            _series_row(2, "Second Book", 202),
        ]
        monkeypatch.setattr(
            provider,
            "_execute_query",
            lambda query, variables: {
                "series": [
                    {
                        "id": 982,
                        "name": "No Primaries",
                        "primary_books_count": 0,
                        "book_series": rows,
                    }
                ]
            },
        )
        result = provider._fetch_series_books_by_id(
            982,
            page=1,
            limit=20,
            exclude_compilations=False,
            exclude_unreleased=False,
        )
        assert [book.title for book in result.books] == ["First Book", "Second Book"]
        assert result.extras == []
        assert result.editions == []

    def test_series_keeps_only_primary_count_numbered_books(self, monkeypatch):
        provider = HardcoverProvider(api_key="test-token")
        monkeypatch.setattr(
            "shelfmark.metadata_providers.hardcover.app_config.get",
            lambda key, default=None: {
                "HARDCOVER_EXCLUDE_COMPILATIONS": False,
                "HARDCOVER_EXCLUDE_UNRELEASED": False,
            }.get(key, default),
        )
        rows = [
            _series_row(1, "Book One", 301),
            _series_row(2, "Book Two", 302),
            _series_row(3, "Book Three", 303),
        ]
        monkeypatch.setattr(
            provider,
            "_execute_query",
            lambda query, variables: {
                "series": [
                    {
                        "id": 983,
                        "name": "Short Series",
                        "primary_books_count": 2,
                        "book_series": rows,
                    }
                ]
            },
        )
        result = provider._fetch_series_books_by_id(
            983,
            page=1,
            limit=20,
            exclude_compilations=False,
            exclude_unreleased=False,
        )
        assert result.total_found == 2
        assert [book.title for book in result.books] == ["Book One", "Book Two"]
        assert [book.title for book in result.editions] == ["Book Three"]

    def test_extras_with_colon_subtitles_are_kept_separate(self, monkeypatch):
        provider = HardcoverProvider(api_key="test-token")
        rows = [
            _series_row(1, "Main Book", 401),
            _series_row(0.5, "World: East", 402),
            _series_row(0.6, "World: West", 403),
        ]
        monkeypatch.setattr(
            provider,
            "_execute_query",
            lambda query, variables: {
                "series": [
                    {
                        "id": 984,
                        "name": "Colon Extras",
                        "primary_books_count": 1,
                        "book_series": rows,
                    }
                ]
            },
        )
        result = provider._fetch_series_books_by_id(
            984, page=1, limit=20, exclude_compilations=False, exclude_unreleased=False
        )
        assert [book.title for book in result.books] == ["Main Book"]
        assert [book.title for book in result.extras] == ["World: East", "World: West"]

    def test_colonic_primary_titles_do_not_capture_prefix_extras(self, monkeypatch):
        provider = HardcoverProvider(api_key="test-token")
        rows = [
            _series_row(1, "Mistborn: The Final Empire", 411),
            _series_row(2, "Mistborn: The Well of Ascension", 412),
            _series_row(0.5, "Mistborn: Secret History", 413),
        ]
        monkeypatch.setattr(
            provider,
            "_execute_query",
            lambda query, variables: {
                "series": [
                    {
                        "id": 985,
                        "name": "Mistborn",
                        "primary_books_count": 2,
                        "book_series": rows,
                    }
                ]
            },
        )
        result = provider._fetch_series_books_by_id(
            985, page=1, limit=20, exclude_compilations=False, exclude_unreleased=False
        )
        assert [book.title for book in result.books] == [
            "Mistborn: The Final Empire",
            "Mistborn: The Well of Ascension",
        ]
        assert [book.title for book in result.extras] == ["Mistborn: Secret History"]
        assert result.editions == []

    def test_same_position_duplicate_is_kept_as_an_edition(self, monkeypatch):
        provider = HardcoverProvider(api_key="test-token")
        rows = [
            _series_row(1, "Original Book", 421),
            _series_row(1, "Translated Book", 422),
        ]
        monkeypatch.setattr(
            provider,
            "_execute_query",
            lambda query, variables: {
                "series": [
                    {
                        "id": 986,
                        "name": "Same Position",
                        "primary_books_count": 1,
                        "book_series": rows,
                    }
                ]
            },
        )
        result = provider._fetch_series_books_by_id(
            986, page=1, limit=20, exclude_compilations=False, exclude_unreleased=False
        )
        assert [book.title for book in result.books] == ["Original Book"]
        assert [book.title for book in result.editions] == ["Translated Book"]

    def test_fractional_fallback_does_not_promote_novella_when_numbered_primary_is_filtered(
        self, monkeypatch
    ):
        provider = HardcoverProvider(api_key="test-token")
        rows = [
            _series_row(1, "Book One", 431),
            _series_row(2, "Unreleased Book Two", 432),
            _series_row(2.5, "Between Book Novella", 433),
        ]
        rows[1]["book"]["release_date"] = "2999-01-01"
        monkeypatch.setattr(
            provider,
            "_execute_query",
            lambda query, variables: {
                "series": [
                    {
                        "id": 987,
                        "name": "Filtered Primary",
                        "primary_books_count": 2,
                        "book_series": rows,
                    }
                ]
            },
        )
        result = provider._fetch_series_books_by_id(
            987, page=1, limit=20, exclude_compilations=False, exclude_unreleased=True
        )
        assert [book.title for book in result.books] == ["Book One"]
        assert [book.title for book in result.extras] == ["Between Book Novella"]
        assert result.total_found == 1

    def test_series_options_collapse_edition_variants(self, monkeypatch):
        provider = HardcoverProvider(api_key="test-token")

        def fake_execute(query: str, variables):
            if variables.get("queryType") == "Author":
                return {"search": {"results": {"hits": [], "found": 0}}}
            return {
                "search": {
                    "results": {
                        "hits": [
                            {
                                "document": {
                                    "id": 981,
                                    "name": "A Song of Ice and Fire",
                                    "author_name": "George R. R. Martin",
                                    "primary_books_count": 6,
                                }
                            },
                            {
                                "document": {
                                    "id": 6772,
                                    "name": "A Song of Ice and Fire (1-in-2)",
                                    "author_name": "George R. R. Martin",
                                    "primary_books_count": 10,
                                }
                            },
                            {
                                "document": {
                                    "id": 74068,
                                    "name": "A Song of Ice and Fire (12-Book Edition)",
                                    "author_name": "George R. R. Martin",
                                    "primary_books_count": 12,
                                }
                            },
                            {
                                "document": {
                                    "id": 315402,
                                    "name": "A Song of Ice and Fire",
                                    "author_name": "Elio M. Garcia",
                                    "primary_books_count": 1,
                                }
                            },
                            {
                                "document": {
                                    "id": 305703,
                                    "name": "A Song of Ice and Fire, #3",
                                    "author_name": "George R. R. Martin",
                                    "primary_books_count": 1,
                                }
                            },
                            {
                                "document": {
                                    "id": 43531,
                                    "name": "A Song of Ice and Fire: The Graphic Novels",
                                    "author_name": "George R. R. Martin",
                                    "primary_books_count": 8,
                                }
                            },
                        ],
                        "found": 6,
                    }
                }
            }

        monkeypatch.setattr(provider, "_execute_query", fake_execute)

        options = provider.get_search_field_options("series", query="A Song of Ice and Fire")

        assert options == [
            {
                "value": "id:981",
                "label": "A Song of Ice and Fire",
                "description": "by George R. R. Martin • 6 books",
            },
            {
                "value": "id:43531",
                "label": "A Song of Ice and Fire: The Graphic Novels",
                "description": "by George R. R. Martin • 8 books",
            },
        ]
