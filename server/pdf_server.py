"""The tool surface: what the assistant calls, and the only place the modules meet.

Every tool returns JSON text (``_ok``); a tool that shows a page returns one
image per page shown before it. A refusal from a module (``Refused``,
``DeliveryFailed``, ``ValueError``) is raised as a ``ValueError`` whose message
is the reason sentence; anything else propagates. The stores are built from
``CLAUDE_PLUGIN_DATA`` at each call, so nothing is held between calls.

Several server processes of one install share the data folder. A tool that touches a
document does so inside the store's lock (``Store.locked``), from its first read to its
last write, so what it reports and what it uses or stores belong to one state of the
document. Rendering pages and computing a preview happen after the lock is released, on
the bytes read under it. ``send_pdf_to_chat`` keeps the lock through its delivery to Casa
(at most the broker's timeout): the version recorded as last sent is then the last one
delivered, and ``sign_pdf`` signs no other.

``send_pdf_to_chat`` and ``preview_signature`` are capability tools in Casa's
result contract: their result is JSON only (Casa's parser rejects images), with
the broker reference under ``file``; Casa replaces it with a receipt.
"""
from __future__ import annotations

import functools
import json
import os
import time

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.utilities.types import Image
from pydantic import BaseModel

import casa_handoff
import delivery
import marks as marks_mod
import page_facts
import signature
from documents import Refused, Store

PREVIEW_NAME = "signature-preview.png"
PREVIEW_CAPTION = "Signature preview: is it upright and clean?"
LOOKS = ("handwritten", "stamp")

mcp = FastMCP("pdf-editor")


def _data_root() -> str:
    root = os.environ.get("CLAUDE_PLUGIN_DATA")
    if not root:
        raise ValueError("CLAUDE_PLUGIN_DATA is not set; the plugin has nowhere to keep its data.")
    return root


def _docs() -> Store:
    return Store(_data_root())


def _signatures() -> signature.SignatureStore:
    return signature.SignatureStore(_data_root())


def _ok(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False)


def _image(png: bytes) -> Image:
    return Image(data=png, format="png")


def _plain(fn):
    """Turn a module's refusal into a ValueError carrying only its reason sentence."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (Refused, delivery.DeliveryFailed) as exc:
            raise ValueError(exc.reason) from None
    return wrapper


@mcp.tool()
@_plain
def open_pdf(path: str) -> list:
    """Open a PDF the operator sent (its handoff path) to fill in or sign. Returns doc_id, the
    page count, the current version, page 1's image (with a ruler in PDF points) and page 1's
    facts: text, lines, boxes and form fields with their positions. Coordinates everywhere are
    PDF points from the top-left of the page as displayed, x right, y down. Next: look at the
    other pages with look_at_page, then write_on_pdf. A 'warning' means the file carries a
    digital signature that any change invalidates; tell the operator."""
    docs = _docs()
    with docs.locked():
        doc = docs.open(path)
        data = docs.latest_bytes(doc.id)
    info = {"doc_id": doc.id, "filename": doc.filename, "pages": doc.pages,
            "version": doc.version, "signed": doc.signed}
    if doc.has_digital_signature:
        info["warning"] = ("This PDF carries a digital signature; any change made here "
                           "invalidates it.")
    return [_image(page_facts.render(data, 1)),
            _ok({**info, "facts": page_facts.facts(data, 1)})]


@mcp.tool()
@_plain
def look_at_page(doc_id: str, page: int = 1, region: list[float] | None = None) -> list:
    """Look at one page (1-based) of the current version: its image with a ruler in PDF points,
    and its facts (text, lines, boxes, form fields, with positions in points from the top-left
    of the page as displayed). region [x0, y0, x1, y1] in points zooms the image in on that
    area at double resolution; the facts are always the whole page's. Use it to find where to
    write and to check marks closely."""
    docs = _docs()
    with docs.locked():
        doc = docs.get(doc_id)
        data = docs.latest_bytes(doc_id)
    if region is not None and len(region) != 4:
        raise ValueError("region must be four numbers [x0, y0, x1, y1] in points.")
    png = page_facts.render(data, page, region=None if region is None else tuple(region))
    return [_image(png), _ok({"version": doc.version, **page_facts.facts(data, page)})]


@mcp.tool()
@_plain
def write_on_pdf(doc_id: str, marks: list[dict] | None = None, fields: dict | None = None,
                 preview_only: bool = False) -> list:
    """Write on the document, making a new version. marks, each with page and points
    from the top-left as displayed: text {x, y (baseline start), text, size?, max_width?}; tick
    and cross {x, y (centre), size?}; strike {x0, y0, x1, y1}; placeholder {x, y (bottom-left,
    as a signing place), width, height}, preview_only only. fields: {name: value} (string,
    true/false for checkboxes, an option for radio and choice). Returns a report per item and images of the
    pages touched. Check the image and fix anything misplaced before showing the operator; a
    mark over a field may be hidden by it. Look at each field you set (zoom with look_at_page's
    region, using the report's rect): a small field can clip a value the report accepted.
    preview_only draws without storing. Writing on a signed document starts from its last
    unsigned version."""
    docs = _docs()
    with docs.locked():
        doc = docs.get(doc_id)
        if not preview_only and any(isinstance(m, dict) and m.get("kind") == "placeholder"
                                    for m in (marks if isinstance(marks, list) else [marks or {}])):
            raise ValueError("A placeholder mark is only for trying a position: call write_on_pdf "
                             "with preview_only true, or leave the placeholder out.")
        base = docs.latest_unsigned_bytes(doc_id) if doc.signed else docs.latest_bytes(doc_id)
        version = doc.version
        if not preview_only:
            # A write computes inside the lock: nothing can move its base before its version is stored.
            new, report, touched = marks_mod.apply(base, marks, fields)
            if touched:
                version = docs.add_version(doc_id, new)
    if preview_only:
        # A preview stores nothing, so it computes on what it read, with the lock released.
        new, report, touched = marks_mod.apply(base, marks, fields)
    out = {"report": report, "version": version, "preview_only": preview_only}
    if not touched:
        return [_ok({**out, "note": "Nothing was applied; the document is unchanged."})]
    if doc.signed:
        out["signature_removed"] = True   # a preview of a signed document is unsigned too
    out["pages_shown"] = touched
    return [*(_image(page_facts.render(new, p)) for p in touched), _ok(out)]


@mcp.tool()
@_plain
def undo_last_write(doc_id: str) -> list:
    """Drop the current version and go back to the one before (a signing is undone too).
    Returns the version now current and page 1's image. The dropped version's number is never
    reused."""
    docs = _docs()
    with docs.locked():
        docs.undo(doc_id)
        doc = docs.get(doc_id)
        data = docs.latest_bytes(doc_id)
    return [_image(page_facts.render(data, 1)),
            _ok({"version": doc.version, "signed": doc.signed})]



@mcp.tool()
@_plain
def send_pdf_to_chat(doc_id: str, caption: str = "", version: int | None = None) -> str:
    """Send the current version to the operator's chat, named '<file> (draft).pdf' or
    '<file> (signed).pdf', with an optional one-line caption. Use it to show a draft before
    asking to sign (sign_pdf signs only the version sent last), and to deliver the signed
    result. version, if given, must be the current one (pass the version sign_pdf returned
    when delivering the signed result). Returns the version sent (sign that version) and
    handoff_path, the same PDF for another plugin (for example to attach to an email)."""
    docs = _docs()
    with docs.locked():     # read, deliver and record as one step: no other send, write or signing between
        doc = docs.get(doc_id)
        if version is not None and version != doc.version:
            raise ValueError(f"The document is now at version {doc.version}, not {version}; "
                             "nothing was sent. Look at it again before sending.")
        data = docs.latest_bytes(doc_id)
        docs.mark_sent(doc_id, None)    # forget the draft sent before: whatever fails below, it is not signed
        sent = delivery.send_pdf(data, doc.filename, signed=doc.signed, caption=caption)
        try:
            docs.mark_sent(doc_id, doc.version)
        except OSError:
            pass    # the file is sent, and the call says so; with no record, signing asks for it again
    return _ok({**sent, "version": doc.version})


class Place(BaseModel):
    """One place to sign: bottom-left (x, y) in points from the top-left of the page as
    displayed, width in points."""
    page: int
    x: float
    y: float
    width: float


@mcp.tool()
@_plain
def sign_pdf(doc_id: str, filename: str, version: int, look: str, places: list[Place],
             signer_name: str = "") -> list:
    """Sign the current version; needs the operator's approval. It must be the draft last sent
    to their chat: send_pdf_to_chat first and pass the version it returned. Any other version
    is refused, and by then their approval is spent. Before calling, try every place with a
    placeholder of the same size in write_on_pdf preview_only and check it clears the text
    and lines around it: a signing that has to be redone costs the operator another approval.
    filename and version must be the document's current ones.
    places lists every place to sign in this document, each {page, x, y, width}: (x, y) is
    the bottom-left corner in points from the top-left of the page as displayed, width in
    points (height follows: the signature's aspect, or width / 3 for the stamp). One call,
    so one approval, signs them all; a place missed can be signed later on the signed
    version. look 'handwritten' places the stored signature; 'stamp' draws a framed
    electronic-signature stamp with signer_name and the time. Then check the returned
    images and send_pdf_to_chat."""
    if look not in LOOKS:
        raise ValueError(f"look must be 'handwritten' or 'stamp', not {look!r}.")
    if not places:
        raise ValueError("places must list at least one place to sign; nothing was signed.")
    if look == "handwritten":
        sig = _signatures().get()
        if sig is None:
            raise ValueError("no signature is stored; use look 'stamp' or register one")
        draw = functools.partial(signature.draw_handwritten, sig_png=sig)
    else:
        if not signer_name.strip():
            raise ValueError("look 'stamp' needs signer_name, the name written in the stamp.")
        draw = functools.partial(signature.draw_stamp, signer_name=signer_name,
                                 when=time.strftime("%Y-%m-%d %H:%M"))
    docs = _docs()
    with docs.locked():     # check, read, draw and store as one step
        doc = docs.get(doc_id)
        if filename != doc.filename:
            raise ValueError(f"The document is {doc.filename!r}, not {filename!r}; "
                             "nothing was signed.")
        if version != doc.version:
            raise ValueError(f"the document changed since version {version}; show the current "
                             "draft and ask again")
        if not doc.sent:
            raise ValueError(f"Version {version} is not recorded as the draft last sent to the operator's chat; "
                             "nothing was signed. Call send_pdf_to_chat so they see it, then sign_pdf "
                             "again with the version it returns (the operator is asked to approve again).")
        signed = docs.version_bytes(doc_id, version)   # the approved version's own bytes
        for p in places:   # every place is drawn before anything is stored: one refusal signs nothing
            signed = draw(signed, page=p.page, x=p.x, y=p.y, width=p.width)
        new_version = docs.add_version(doc_id, signed, signed=True)
    pages = sorted({p.page for p in places})
    return [*(_image(page_facts.render(signed, n)) for n in pages),
            _ok({"version": new_version, "signed": True, "pages": pages})]


@mcp.tool()
@_plain
def preview_signature(path: str, rotate: int = 0) -> str:
    """Register a signature, step 1: clean the photo of a handwritten signature (its handoff
    path) and show the cleaned result to the operator in chat. You do not see the preview; the
    operator does. If they say it is sideways or upside down, call again with rotate 90, 180 or
    270 (degrees clockwise). When they are happy, call store_signature with the returned
    preview_id."""
    try:
        _, photo = casa_handoff.capture(path)
    except casa_handoff.HandoffError as exc:
        raise ValueError(f"That path is not a file in the handoff folder ({exc}).") from None
    cleaned = signature.clean(photo, rotate=rotate)
    png = signature.preview(cleaned)
    sigs = _signatures()
    preview_id = sigs.set_pending(cleaned)   # held first: the delivery is last, it cannot be taken back
    try:
        sent = delivery.send_image(png, PREVIEW_NAME, PREVIEW_CAPTION)
    except BaseException as exc:
        sigs.clear_pending()                 # no pending preview the operator never saw
        if isinstance(exc, delivery.DeliveryFailed):
            raise ValueError(f"{exc.reason} The preview could not be sent; nothing is pending, "
                             "send the photo again.") from None
        raise
    return _ok({**sent, "preview_id": preview_id})


@mcp.tool()
@_plain
def store_signature(preview_id: str) -> str:
    """Register a signature, step 2: store the signature last previewed with preview_signature
    as the one used for signing, replacing any earlier one; needs the operator's approval.
    preview_id must be the one preview_signature returned last."""
    if not _signatures().commit(preview_id):
        raise ValueError("that preview is no longer the pending one; preview again")
    return _ok(_signatures().status())


@mcp.tool()
def signature_status() -> str:
    """Whether a signature is stored (and its height / width as 'aspect', to size it), and
    whether a preview is pending. Use it before choosing sign_pdf's look."""
    return _ok(_signatures().status())


@mcp.tool()
def remove_signature() -> str:
    """Delete the stored signature and any pending preview; needs the operator's approval."""
    sigs = _signatures()
    sigs.remove()
    return _ok(sigs.status())


_LEFT_NOTE = (
    "Not the plugin's to remove: files already sent to your chat stay there, and draft and "
    "signed PDFs already released to Casa's handoff folder (signed ones include the signature) "
    "are removed by Casa after its 7-day retention. Home Assistant backups taken earlier still "
    "hold this data.")


def _erase_result(lines: list[str], left: list[str], **counts) -> str:
    """Casa's erase contract: ``erasure`` complete only when nothing is left, and a report."""
    if left:
        lines.append("Could not delete: " + ", ".join(left) + "; run the erase again.")
    lines.append(_LEFT_NOTE)
    return _ok({"erasure": "incomplete" if left else "complete", "report": " ".join(lines),
                **counts})


def _documents_line(removed: int, left: int) -> str:
    if removed == 1:
        return "Deleted 1 working document and all its versions."
    if removed:
        return f"Deleted {removed} working documents and all their versions."
    return "No working document was deleted." if left else "There were no working documents."


@mcp.tool()
def erase_pdf_editor() -> str:
    """Delete every working document and the stored signature (and any pending preview).
    Returns Casa's erase result: erasure complete or incomplete, and a report."""
    removed, docs_left = _docs().erase_documents()
    signature_removed, sig_left = _signatures().erase()
    lines = [_documents_line(removed, len(docs_left)),
             "Deleted the stored signature." if signature_removed else "No signature was stored."]
    left = [f"documents/{n}" for n in docs_left] + [f"signature/{n}" for n in sig_left]
    return _erase_result(lines, left, documents_removed=removed,
                         signature_removed=signature_removed)


@mcp.tool()
def erase_pdf_documents() -> str:
    """Delete every working document; the stored signature is kept. Returns Casa's erase
    result: erasure complete or incomplete, and a report."""
    removed, left = _docs().erase_documents()
    lines = [_documents_line(removed, len(left)), "The stored signature is kept."]
    return _erase_result(lines, [f"documents/{n}" for n in left], documents_removed=removed)


if __name__ == "__main__":
    mcp.run()
