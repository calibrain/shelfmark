"""The entrypoint picks the nft iptables backend only when legacy is unusable (#1800)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

ENTRYPOINT_PATH = Path(__file__).resolve().parents[2] / "entrypoint.sh"

BLOCK_START = "# --- iptables backend selection ---"
BLOCK_END = "# --- end iptables backend selection ---"

# A backend answers every `-t <table> -L -n` probe with exit 0, unless FAKE_<NAME>_BAD_TABLE
# names the table it rejects the way a kernel without those tables does.
BACKEND_STUB = """#!/bin/bash
name="$(basename "$0" | tr 'a-z-' 'A-Z_')"
bad_var="FAKE_${name}_BAD_TABLE"
table=""
while [ "$#" -gt 0 ]; do
    if [ "$1" = "-t" ]; then table="$2"; fi
    shift
done
case ",${!bad_var}," in
    *",all,"*|*",${table},"*)
        echo "iptables: can't initialize iptables table '${table}': Table does not exist" >&2
        exit 3
        ;;
esac
exit 0
"""

UPDATE_ALTERNATIVES_STUB = """#!/bin/bash
echo "$*" >> "$FAKE_ALTERNATIVES_LOG"
exit "${FAKE_ALTERNATIVES_EXIT:-0}"
"""


def _backend_block() -> str:
    script = ENTRYPOINT_PATH.read_text()
    start = script.index(BLOCK_START)
    end = script.index(BLOCK_END) + len(BLOCK_END)
    return script[start:end]


def _run_selection(tmp_path: Path, **env: str):
    """Run the selection block under `set -e`, with the fake backends first on PATH.

    Returns the completed process and the update-alternatives calls it made.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, source in (
        ("iptables-legacy", BACKEND_STUB),
        ("iptables-nft", BACKEND_STUB),
        ("ip6tables-legacy", BACKEND_STUB),
        ("ip6tables-nft", BACKEND_STUB),
        ("update-alternatives", UPDATE_ALTERNATIVES_STUB),
    ):
        stub = bin_dir / name
        stub.write_text(source)
        stub.chmod(0o755)

    log = tmp_path / "alternatives.log"
    result = subprocess.run(
        ["bash", "-c", "set -e\n" + _backend_block() + "\nselect_iptables_backend"],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "FAKE_ALTERNATIVES_LOG": str(log),
            **env,
        },
    )
    calls = log.read_text().splitlines() if log.exists() else []
    return result, calls


def test_a_working_legacy_backend_is_left_alone(tmp_path):
    result, calls = _run_selection(tmp_path)

    assert result.returncode == 0
    assert calls == []
    assert "iptables-nft" not in result.stdout


ALL_LEGACY_BAD = {
    "FAKE_IPTABLES_LEGACY_BAD_TABLE": "all",
    "FAKE_IP6TABLES_LEGACY_BAD_TABLE": "all",
}


@pytest.mark.parametrize("bad_table", ["all", "filter", "nat", "filter,nat"])
def test_nft_is_used_for_iptables_when_legacy_lacks_a_table_and_nft_works(tmp_path, bad_table):
    result, calls = _run_selection(tmp_path, FAKE_IPTABLES_LEGACY_BAD_TABLE=bad_table)

    assert result.returncode == 0
    assert calls == ["--set iptables /usr/sbin/iptables-nft"]
    assert "iptables-legacy is not usable" in result.stdout


def test_both_families_switch_when_both_legacy_backends_are_unusable(tmp_path):
    result, calls = _run_selection(tmp_path, **ALL_LEGACY_BAD)

    assert result.returncode == 0
    assert calls == [
        "--set iptables /usr/sbin/iptables-nft",
        "--set ip6tables /usr/sbin/ip6tables-nft",
    ]


def test_a_working_legacy_ip6tables_is_left_alone_when_only_iptables_is_unusable(tmp_path):
    result, calls = _run_selection(tmp_path, FAKE_IPTABLES_LEGACY_BAD_TABLE="nat")

    assert result.returncode == 0
    assert calls == ["--set iptables /usr/sbin/iptables-nft"]


def test_ip6tables_stays_on_legacy_when_nft_ip6tables_is_broken(tmp_path):
    result, calls = _run_selection(tmp_path, **ALL_LEGACY_BAD, FAKE_IP6TABLES_NFT_BAD_TABLE="all")

    assert result.returncode == 0
    assert calls == ["--set iptables /usr/sbin/iptables-nft"]


def test_nothing_changes_when_neither_backend_works(tmp_path):
    result, calls = _run_selection(
        tmp_path,
        **ALL_LEGACY_BAD,
        FAKE_IPTABLES_NFT_BAD_TABLE="all",
        FAKE_IP6TABLES_NFT_BAD_TABLE="all",
    )

    assert result.returncode == 0
    assert calls == []


def test_legacy_stays_when_only_nft_is_broken(tmp_path):
    result, calls = _run_selection(
        tmp_path,
        FAKE_IPTABLES_NFT_BAD_TABLE="all",
        FAKE_IP6TABLES_NFT_BAD_TABLE="all",
    )

    assert result.returncode == 0
    assert calls == []


def test_a_failed_switch_is_reported_and_does_not_stop_the_entrypoint(tmp_path):
    result, calls = _run_selection(tmp_path, FAKE_ALTERNATIVES_EXIT="1", **ALL_LEGACY_BAD)

    assert result.returncode == 0
    assert len(calls) == 2
    assert "Could not switch iptables to the nft backend." in result.stderr
    assert "Could not switch ip6tables to the nft backend." in result.stderr


def test_the_block_is_only_run_for_tor_and_wireguard_as_root():
    script = ENTRYPOINT_PATH.read_text()
    end = script.index(BLOCK_END)
    call = script[end:].split("select_iptables_backend", 1)[0]

    assert '"$RUN_AS_NON_ROOT" != "true"' in call
    assert '"$USING_TOR" = "true"' in call
    assert '"$USING_WIREGUARD" = "true"' in call
