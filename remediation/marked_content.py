"""Reading a PDF's struct tree and marked content, shared by the pipeline and the quality
report.
"""

import re
from collections import defaultdict
from typing import Any

import pikepdf

# Real tag trees are far shallower; this stops a damaged one.
MAX_STRUCT_TREE_DEPTH = 30

# OpenDataLoader stamps `/Alt = "image " + counter` on every untagged `<Figure>` it
# produces (AutoTaggingProcessor.java's `setStringEntry`/`IMAGE_REPLACEMENT_TEXT`): a
# PDF/UA-compliance placeholder, not a real description (its own source comment calls it
# "a known false alternative for AT users"). A figure with it still needs alt text. Only the
# engine's exact stamp, which is safe to overwrite: `pdf_quality.PLACEHOLDER_ALT` is broader,
# for reporting.
_PLACEHOLDER_ALT = re.compile(r"^image \d+$")


def struct_kids(node: pikepdf.Object) -> list[Any]:
    """Takes: a struct element. Returns: its `/K` entries as a list, empty if it has none."""
    kids = node.get("/K")
    if kids is None:
        return []
    return list(kids) if isinstance(kids, pikepdf.Array) else [kids]


def first_visit(node: pikepdf.Object, seen: set[tuple[int, int]]) -> bool:
    """A struct element has one parent, but a damaged or hostile tree can list one many
    times over, and walking each listing can take practically forever.

    Takes: an element or list, and the object ids already walked (added to). Returns:
    whether to walk it.
    """
    # Something inline has no id of its own: it is reached only through whatever holds it.
    if not node.is_indirect:
        return True
    if node.objgen in seen:
        return False
    seen.add(node.objgen)
    return True


def kids_if_list_unwalked(node: pikepdf.Object, seen: set[tuple[int, int]]) -> list[Any] | None:
    """A walk needs this as well as `first_visit`: elements can share one list of children,
    and inline elements in it have no id to remember them by.

    Takes: a struct element, and the object ids already walked (added to). Returns: its
    `/K` entries, or None if that list has been walked before.
    """
    kids = node.get("/K")
    if isinstance(kids, pikepdf.Array) and not first_visit(kids, seen):
        return None
    return struct_kids(node)


def marked_content_properties(
    operands: Any, resources: pikepdf.Object | None
) -> pikepdf.Object | None:
    """The property list of a BMC/BDC operator, which is written inline or named in the
    resources.

    Takes: operands (the operator's operands), resources (of its page or form, or None).
    Returns: the property dictionary, or None if it has none.
    """
    if len(operands) < 2:
        return None
    properties = operands[1]
    if isinstance(properties, pikepdf.Name):
        named = resources.get("/Properties") if resources is not None else None
        properties = named.get(str(properties)) if named is not None else None
    return properties


def marked_content_mcid(operands: Any, resources: pikepdf.Object | None) -> int | None:
    """Takes: the operands of a BMC/BDC operator, and the resources of its page or form.
    Returns: the MCID of the content it opens, or None if it has none.
    """
    properties = marked_content_properties(operands, resources)
    mcid = None if properties is None else properties.get("/MCID")
    return None if mcid is None else int(mcid)


def figures_needing_alt(pdf: pikepdf.Pdf) -> dict[int | None, list[pikepdf.Object]]:
    """Takes: an open PDF. Returns: by page index, the `<Figure>` elements with no alt text
    or only the placeholder, in struct-tree order, under None where the page can't be told.
    One with `/ActualText` is an image of text that already has its text, so it is not one.
    """
    found: dict[int | None, list[pikepdf.Object]] = defaultdict(list)
    if "/StructTreeRoot" not in pdf.Root:
        return found
    pages = {page.obj.objgen[0]: index for index, page in enumerate(pdf.pages)}
    seen: set[tuple[int, int]] = set()

    def visit(node: pikepdf.Object, inherited_page: pikepdf.Object | None, depth: int) -> None:
        """Takes: a struct element, its parent's `/Pg` and its depth. Returns: nothing; it
        adds to `found` and `seen`.
        """
        if depth > MAX_STRUCT_TREE_DEPTH or not isinstance(node, pikepdf.Dictionary):
            return
        if not first_visit(node, seen):
            return
        page = node.get("/Pg", inherited_page)
        index = pages.get(page.objgen[0]) if isinstance(page, pikepdf.Dictionary) else None
        if str(node.get("/S", "")) == "/Figure":
            alt = str(node.get("/Alt", "")).strip()
            has_text = str(node.get("/ActualText", "")).strip()
            if not has_text and (not alt or _PLACEHOLDER_ALT.fullmatch(alt)):
                found[index].append(node)
        for kid in kids_if_list_unwalked(node, seen) or []:
            visit(kid, page, depth + 1)

    visit(pdf.Root.StructTreeRoot, None, 0)
    return found
