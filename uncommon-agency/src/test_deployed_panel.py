"""The DEPLOYED panel must match the tree it was built from.

This is a check on the OPERATOR'S machine, not on the package: it
compares the panel the gateway is actually serving
(``~/.hermes/mesh/ui/``) with the source it was generated from. A
reader who pip-installs Uncommon Agency has no deployed panel, and the
package's own suite must not fail on their machine because of
something this project did - so this suite is TREE-ONLY and never
ships in the wheel.

Why it is a test at all: the panel is served as a single generated
HTML file whose CSS and JS are inlined into it. Copying that file
without re-inlining it ships a panel whose behaviour does not match
its own styles - and that happened, twice, silently: once with a
deployed panel a week older than the tree, and once with inlined
blocks older than the CSS and JS they were generated from.

The sibling check in ``test_panel_auth.py`` - that index.html's inlined
blocks match the source files - ships in the wheel, because that one
is about the package's own consistency and every reader can run it.
"""

from pathlib import Path

import pytest

UI = Path(__file__).resolve().parent / "ui"


def test_the_deployed_panel_matches_the_tree():
    """Deployed panel files must match the tree's ui/ copies.

    SKIP cleanly if the deployed directory does not exist — portable to
    machines without a running gateway.

    Also checks the deployed index.html inlined blocks match the deployed
    CSS/JS, catching the same stale-inlined trap but for the deployed copy.
    """
    deploy_dir = Path.home() / ".hermes/mesh/ui"
    if not deploy_dir.is_dir():
        pytest.skip("deployed panel directory %s does not exist" % deploy_dir)

    tree = UI
    diffs = []

    for fname in ("index.html", "mesh-dashboard.css", "mesh-dashboard.js"):
        deployed = (deploy_dir / fname).read_bytes()
        tree_file = tree / fname
        tree_bytes = tree_file.read_bytes()
        if deployed != tree_bytes:
            diffs.append(
                "%s: deployed %d bytes vs tree %d bytes — "
                "re-run python3 ui/inline.py and copy all three files "
                "to %s" % (fname, len(deployed), len(tree_bytes), deploy_dir)
            )

    if diffs:
        pytest.fail(
            "The deployed panel is out of step with the source:\n"
            + "\n".join("  " + d for d in diffs)
        )

    # Also validate deployed HTML inlined blocks against deployed source files.
    dhtml = (deploy_dir / "index.html").read_text()
    for name, src_name in (("MESH_CSS", "mesh-dashboard.css"),
                           ("MESH_JS", "mesh-dashboard.js")):
        # The WHOLE marker line, for the same reason as the tree check
        # above: slicing from just "/* == MESH_CSS" leaves the rest of
        # the marker inside the block and the comparison is then off by
        # the length of the marker remainder.
        start = "/* == %s (generated from %s) == */" % (name, src_name)
        end = "/* == end %s == */" % name
        si = dhtml.find(start)
        ei = dhtml.find(end)
        if si == -1 or ei == -1:
            pytest.fail("deployed %s: markers not in deployed index.html" % name)
        deployed_body = dhtml[si + len(start):ei].lstrip("\n").rstrip("\n")
        expected = (deploy_dir / src_name).read_text().rstrip("\n")
        if deployed_body != expected:
            pytest.fail(
                "deployed %s: inlined %d chars vs deployed %s %d chars — "
                "regenerate index.html from the deployed sources"
                % (name, len(deployed_body), src_name, len(expected))
            )
