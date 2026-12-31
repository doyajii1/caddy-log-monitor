import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import caddy_patch  # noqa: E402

HA = "ha.example.duckdns.org"
JELLY = "jelly.example.duckdns.org"

BASE = """\
{
\temail admin@example.org
}

ha.example.duckdns.org {
\treverse_proxy 192.168.1.20:9100
}

jelly.example.duckdns.org {
\treverse_proxy 192.168.0.46:8096
\tlog {
\t\toutput file /var/log/caddy/jelly-old.log
\t}
}
"""

STOCK = """\
(logging) {
\tlog {
\t\toutput file /var/log/caddy/{args[0]}.log
\t\tformat json
\t}
}

stock.example.duckdns.org {
\timport logging stock
\treverse_proxy 192.168.0.98:80
}
"""


def both(text=BASE):
    return caddy_patch.patch(text, {HA, JELLY})


def test_adds_import_snippet_and_log_blocks():
    out = both()
    assert out.startswith("import /etc/caddy/blocklist/blocked.caddy # clm-managed\n\n")
    assert out.count("import blocklist # clm-managed") == 2
    # ha had no log block: one is added with JSON format and the agreed path.
    assert "/var/log/caddy/ha.log" in out
    assert "roll_uncompressed" in out
    # jelly already had a log block: it is kept, not duplicated.
    assert out.count("/var/log/caddy/jelly") == 1
    assert "jelly.log" not in out


def test_existing_lines_are_kept_in_order():
    out_lines = both().splitlines()
    pos = 0
    for original in BASE.splitlines():
        if not original.strip():
            continue
        pos = out_lines.index(original, pos) + 1


def test_snippet_import_is_first_directive_in_site():
    out = both()
    ha = out.split(HA + " {\n", 1)[1]
    assert ha.splitlines()[0].startswith("\timport blocklist")


def test_idempotent():
    once = both()
    assert caddy_patch.patch(once, {HA, JELLY}) == once


def test_only_selected_site_is_touched():
    out = caddy_patch.patch(BASE, {HA})
    ha = out.split(HA + " {\n", 1)[1].split("\n}\n", 1)[0]
    jelly = out.split(JELLY + " {\n", 1)[1]
    assert "import blocklist" in ha
    assert "import blocklist" not in jelly
    assert "clm-managed" not in jelly


def test_deselecting_removes_only_what_was_added():
    out = caddy_patch.patch(both(), {HA})
    assert out.count("import blocklist") == 1
    assert "clm-managed" in out
    jelly = out.split(JELLY + " {\n", 1)[1]
    assert "log {" in jelly  # jelly's own log block stays
    assert "jelly-old.log" in jelly
    assert "jelly.log" not in out


def test_deselecting_all_restores_original_text():
    out = caddy_patch.patch(both(), set())
    assert out == BASE


def test_no_selection_on_original_is_unchanged():
    assert caddy_patch.patch(BASE, set()) == BASE


def test_unknown_site_fails_closed():
    with pytest.raises(caddy_patch.PatchError, match="other.example.org"):
        caddy_patch.patch(BASE, {"other.example.org"})


def test_brace_on_next_line_is_refused():
    text = BASE.replace(HA + " {", HA + "\n{")
    with pytest.raises(caddy_patch.PatchError):
        caddy_patch.patch(text, {HA})


def test_braces_in_placeholders_do_not_confuse_depth():
    text = BASE.replace("reverse_proxy 192.168.1.20:9100",
                        "header X-Host {host}\n\treverse_proxy 192.168.1.20:9100")
    out = both(text)
    assert out.count("import blocklist") == 2


def test_comments_and_quoted_braces_ignored():
    text = BASE.replace("\treverse_proxy 192.168.1.20:9100",
                        '\t# { not a block\n\trespond "}" 200\n\treverse_proxy 192.168.1.20:9100')
    out = both(text)
    assert out.count("import blocklist") == 2


def test_existing_logging_snippet_is_respected():
    out = caddy_patch.patch(STOCK, {"stock.example.duckdns.org"})
    assert "import blocklist" in out
    # The site already logs through the snippet: no second log block is added.
    assert out.count("log {") == 1
    assert "stock.log" not in out


def test_snippet_defined_elsewhere_is_assumed_to_log():
    # The snippet lives in another file, so it cannot be inspected: no log block is added.
    text = BASE.replace("\treverse_proxy 192.168.1.20:9100",
                        "\timport logging stock\n\treverse_proxy 192.168.1.20:9100")
    out = caddy_patch.patch(text, {HA})
    assert "import blocklist" in out
    assert "ha.log" not in out
    assert caddy_patch.list_sites(text)[0] == (HA, False, True)


def test_list_reports_selection_and_own_logging():
    rows = caddy_patch.list_sites(both())
    assert rows == [(HA, True, False), (JELLY, True, True)]
    rows = caddy_patch.list_sites(BASE)
    assert rows == [(HA, False, False), (JELLY, False, True)]
    rows = caddy_patch.list_sites(STOCK)
    assert rows == [("stock.example.duckdns.org", False, True)]
