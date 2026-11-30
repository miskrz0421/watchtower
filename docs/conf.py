"""Sphinx settings for the code documentation PDF (`just docs`, ADR-037)."""

from sphinx.application import Sphinx

project = "Watchtower"
author = "Bartłomiej Jucha, Artur Sojka, Michał Krzempek"

extensions = ["myst_parser", "sphinx.ext.autodoc", "sphinx.ext.napoleon", "rinoh.frontend.sphinx"]
rinoh_documents = [
    {"doc": "index", "target": "watchtower", "title": project, "subtitle": "Code documentation"}
]

# The API reference is read from the docstrings, which follow the Google style.
autodoc_default_options = {"members": True, "show-inheritance": True}
autodoc_member_order = "bysource"
autodoc_typehints = "description"
python_use_unqualified_type_names = True
napoleon_numpy_docstring = False

# Code blocks without a language, such as the diagrams, are plain text.
highlight_language = "text"


# GitHub's heading anchors, so the links in decisions.md also work in the PDF.
myst_heading_anchors = 2
myst_heading_slug_func = "mdit_py_plugins.anchors.index.slugify"


def _skip_reexported(
    app: Sphinx, what: str, name: str, obj: object, skip: bool, options: object
) -> bool | None:
    """Skip a name the root package re-exports, so it is described once, under its own package.

    Args:
        app: The running Sphinx application.
        what: Kind of the object that owns the member, e.g. "module".
        name: Name of the member.
        obj: The member itself.
        skip: Whether autodoc would skip it anyway.
        options: The options of the directive.

    Returns:
        True to skip the member, None to let autodoc decide.
    """
    defined_in = getattr(obj, "__module__", "") or ""
    subpackage = defined_in.removeprefix("watchtower.").split(".")[0]
    is_reexported = (
        what == "module"
        and app.env.temp_data.get("autodoc:module") == "watchtower"
        and defined_in.startswith("watchtower.")
        and not subpackage.startswith("_")
    )
    return True if is_reexported else None


def setup(app: Sphinx) -> None:
    """Connect the hook that skips re-exported names.

    Args:
        app: The running Sphinx application.
    """
    app.connect("autodoc-skip-member", _skip_reexported)
