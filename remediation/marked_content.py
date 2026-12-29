"""Reading a PDF's struct tree and marked content, shared by the pipeline and the quality
report.
"""

from typing import Any

import pikepdf


def struct_kids(node: pikepdf.Object) -> list[Any]:
    """Takes: a struct element. Returns: its `/K` entries as a list, empty if it has none."""
    kids = node.get("/K")
    if kids is None:
        return []
    return list(kids) if isinstance(kids, pikepdf.Array) else [kids]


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
