import os
import time

import pymupdf
import pytest

from fixtures import (annotated_form, appearance_name_taken_form, appearance_on_layer_form, covered_place_form, cropped_form,
                      field_form, flat_form, hidden_link_form, highlighted_form, indirect_flags_form, ink_in,
                      landmark_signature, note_over_field_form, notes_form, photo, repeated_page_form,
                      rotated_form, shared_contents_form, shared_resources_name_taken_form, sideways,
                      white_field_form, with_orientation)
from signature import SignatureStore, aspect, clean, draw_handwritten, draw_stamp, preview


def test_clean_keeps_ink_drops_paper_and_crops():
    pix = pymupdf.Pixmap(clean(photo(1200, 900)))
    assert pix.alpha and pix.width < 700 and pix.height < 500          # cropped to the scribble
    corners = [pix.pixel(0, 0)[3], pix.pixel(pix.width - 1, pix.height - 1)[3]]
    assert max(corners) == 0                                            # paper is transparent
    opaque = [pix.pixel(x, pix.height // 2) for x in range(pix.width) if pix.pixel(x, pix.height // 2)[3] > 200]
    assert opaque and all(p[2] > p[0] for p in opaque)                  # ink kept, still blue

def test_clean_handles_a_phone_sized_photo_quickly():
    t = time.time(); out = clean(photo(4000, 3000))
    assert time.time() - t < 5 and max(pymupdf.Pixmap(out).width, pymupdf.Pixmap(out).height) <= 1200

def test_clean_refuses_a_blank_sheet():
    with pytest.raises(ValueError): clean(photo(800, 600, scribble=False))

def test_preview_shows_the_signature_and_nothing_else():
    cleaned = clean(photo(900, 1200)); a = aspect(cleaned)              # tall enough to leave side margins
    pix = pymupdf.Pixmap(preview(cleaned)); w = pix.height * 180 / 260 / a
    left, right = int((pix.width - w) / 2) - 3, int((pix.width + w) / 2) + 3
    assert left > 40                                                    # the check below looks at something
    outside = [pix.pixel(x, y) for y in range(pix.height) for x in list(range(left)) + list(range(right, pix.width))]
    assert all(min(p[:3]) > 245 for p in outside)                       # no guide line, no frame
    assert any(min(pix.pixel(x, pix.height // 2)[:3]) < 200 for x in range(left, right))

def test_pending_is_not_stored_until_commit(tmp_path):
    s = SignatureStore(str(tmp_path)); cleaned = clean(photo(800, 600)); pid = s.set_pending(cleaned)
    assert len(pid) == 16 and s.get() is None and s.status() == {"stored": False, "pending": True, "aspect": None}
    assert s.commit(pid) is True and s.get() == cleaned
    assert s.status() == {"stored": True, "pending": False, "aspect": round(aspect(cleaned), 2)}
    assert s.commit(pid) is False and s.remove() is True and s.get() is None

def test_commit_refuses_a_preview_other_than_the_pending_one(tmp_path):
    s = SignatureStore(str(tmp_path)); first = s.set_pending(clean(photo(800, 600)))
    second = s.set_pending(clean(photo(900, 500)))
    assert first != second and s.commit(first) is False and s.get() is None
    assert s.commit(second) is True

@pytest.mark.parametrize("make", [flat_form, rotated_form, cropped_form])
def test_signature_is_where_displayed_and_upright(make):
    # landmark_signature(): 150x50 transparent PNG, black block over the left 20 px, black bar over the top 8 px
    out = draw_handwritten(make(), landmark_signature(), page=1, x=100, y=350, width=150)
    shot = pymupdf.open(stream=out, filetype="pdf")[0].get_pixmap(clip=pymupdf.Rect(100, 300, 250, 350))   # displayed convention
    dark = lambda pts: sum(1 for x, y in pts if shot.pixel(x, y)[0] < 128)
    w, h = shot.width, shot.height
    assert dark((3, y) for y in range(h)) > 0.9 * h and dark((x, 2) for x in range(w)) > 0.9 * w      # block on the left, bar on top
    assert dark((w - 4, y) for y in range(h)) < 0.3 * h and dark((x, h - 3) for x in range(w)) < 0.3 * w  # not mirrored, not turned

def test_handwritten_rests_on_the_point_and_flattens_fields():
    sig = clean(photo(800, 600))
    out = draw_handwritten(field_form(), sig, page=1, x=72, y=720, width=150)
    page = pymupdf.open(stream=out, filetype="pdf")[0]
    rect = page.get_image_rects(page.get_images()[0][0])[0]
    assert abs(rect.x0 - 72) < 1 and abs(rect.y1 - 720) < 1 and abs(rect.width - 150) < 1
    assert abs(rect.height - 150 * aspect(sig)) < 1 and list(page.widgets()) == []

def test_stamp_carries_caption_name_and_time():
    out = draw_stamp(flat_form(), page=1, x=72, y=720, width=180, signer_name="A. Example", when="2026-11-19 14:35")
    text = pymupdf.open(stream=out, filetype="pdf")[0].get_text()
    assert "SIGNED ELECTRONICALLY" in text and text.count("A. Example") == 2 and "2026-11-19 14:35" in text

def test_stamp_name_is_dark_blue_ink():
    out = draw_stamp(flat_form(), page=1, x=72, y=720, width=180, signer_name="A. Example", when="x")
    spans = [s for b in pymupdf.open(stream=out, filetype="pdf")[0].get_text("dict")["blocks"] for l in b.get("lines", ()) for s in l["spans"]]
    big = max((s for s in spans if s["text"] == "A. Example"), key=lambda s: s["size"])
    assert all(abs(a - b) <= 2 for a, b in zip(pymupdf.sRGB_to_rgb(big["color"]), (26, 41, 107)))

def test_off_page_signature_is_refused():
    with pytest.raises(ValueError): draw_stamp(flat_form(), page=1, x=560, y=720, width=180, signer_name="A", when="x")


def _ink_grid(png, cols=24, rows=18):
    """Which cells of a coarse grid over the image hold ink (alpha over 64)."""
    pix = pymupdf.Pixmap(pymupdf.Pixmap(png), cols, rows)
    return [pix.pixel(x, y)[3] > 64 for y in range(rows) for x in range(cols)]

def _same_signature(a, b):
    pa, pb = pymupdf.Pixmap(a), pymupdf.Pixmap(b)
    assert abs(pa.width - pb.width) <= 4 and abs(pa.height - pb.height) <= 4
    ga, gb = _ink_grid(a), _ink_grid(b)
    assert sum(x == y for x, y in zip(ga, gb)) >= 0.95 * len(ga)

def test_clean_follows_the_exif_orientation():
    p = photo(1200, 900)
    _same_signature(clean(with_orientation(sideways(p), 6)), clean(p))

def test_clean_turns_a_sideways_photo_on_request():
    p = photo(1200, 900)
    a, b = pymupdf.Pixmap(clean(p)), pymupdf.Pixmap(clean(p, rotate=90))
    assert abs(a.width - b.height) <= 4 and abs(a.height - b.width) <= 4
    _same_signature(clean(sideways(p), rotate=90), clean(p))
    with pytest.raises(ValueError): clean(p, rotate=45)

def test_clean_takes_png_and_refuses_too_large_or_unknown_input():
    png = pymupdf.Pixmap(photo(800, 600)).tobytes("png")
    assert pymupdf.Pixmap(clean(png)).alpha
    for bad in (b"not an image", flat_form(), b"\xff\xd8" + b"\x00" * (30 * 2**20)):
        with pytest.raises(ValueError): clean(bad)

def test_commit_stores_the_approved_bytes_even_if_a_new_preview_lands(tmp_path, monkeypatch):
    s = SignatureStore(str(tmp_path)); approved = clean(photo(800, 600)); pid = s.set_pending(approved)
    newer = clean(photo(900, 500)); real_read = SignatureStore._read; calls = []
    def read(path):
        data = real_read(path)
        if path.endswith("pending.png") and not calls:
            calls.append(1); s.set_pending(newer)     # lands between the check and the store
        return data
    monkeypatch.setattr(s, "_read", read)
    assert s.commit(pid) is True
    monkeypatch.undo()
    assert s.get() == approved and s.status()["pending"] is True
    assert s.commit(SignatureStore(str(tmp_path)).set_pending(newer)) is True and s.get() == newer

def test_store_tightens_an_existing_directory(tmp_path):
    (tmp_path / "signature").mkdir(mode=0o755); (tmp_path / "signature").chmod(0o755)
    SignatureStore(str(tmp_path)).set_pending(clean(photo(800, 600)))
    assert (tmp_path / "signature").stat().st_mode & 0o777 == 0o700
    assert (tmp_path / "signature" / "pending.png").stat().st_mode & 0o777 == 0o600

def _inked(pix):
    return sum(1 for y in range(pix.height) for x in range(pix.width) if min(pix.pixel(x, y)[:3]) < 160)

def test_both_looks_show_over_a_white_form_field():
    out = draw_handwritten(white_field_form(), landmark_signature(), page=1, x=150, y=725, width=150)
    page = pymupdf.open(stream=out, filetype="pdf")[0]
    assert list(page.widgets()) == []
    assert _inked(page.get_pixmap(clip=pymupdf.Rect(150, 685, 300, 725))) > 600    # the 20 pt block alone is ~800 px
    out = draw_stamp(white_field_form(), page=1, x=150, y=725, width=150, signer_name="A. Example", when="2026-11-19 14:35")
    shot = pymupdf.open(stream=out, filetype="pdf")[0].get_pixmap(clip=pymupdf.Rect(150, 690, 300, 725))
    assert _inked(shot) > 200                                                        # name and small print inside the field

def test_erase_wipes_the_whole_signature_directory(tmp_path):
    s = SignatureStore(str(tmp_path)); s.commit(s.set_pending(clean(photo(800, 600))))
    s.set_pending(clean(photo(900, 500)))
    (tmp_path / "signature" / ".write-x.tmp").write_bytes(b"signature bytes")
    assert s.erase() == (True, []) and os.listdir(tmp_path / "signature") == []
    assert s.erase() == (False, []) and SignatureStore(str(tmp_path / "none")).erase() == (False, [])

def test_erase_reports_a_file_it_could_not_remove(tmp_path, monkeypatch):
    s = SignatureStore(str(tmp_path)); s.commit(s.set_pending(clean(photo(800, 600))))
    real = os.unlink
    monkeypatch.setattr(os, "unlink", lambda p, *a, **k: (_ for _ in ()).throw(PermissionError(13, "Permission denied", p))
                        if str(p).endswith("signature.png") else real(p, *a, **k))
    assert s.erase() == (False, ["signature.png"]) and s.get() is not None


def test_stamp_is_unchanged_by_page_fonts_named_like_its_own():
    from fixtures import blank_page, fonts_premapped, ink_in
    args = dict(page=1, x=72, y=720, width=180, signer_name="A. Example", when="2026-11-19 14:35")
    out = draw_stamp(fonts_premapped(("dvs", "sig")), **args)
    control = draw_stamp(blank_page(), **args)
    box = (72, 660, 252, 720)
    assert ink_in(control, 1, box) > 100 and ink_in(out, 1, box) == ink_in(control, 1, box)
    shown = [pymupdf.open(stream=p, filetype="pdf")[0].get_text() for p in (out, control)]
    assert shown[0] == shown[1] and "A. Example" in shown[0]


@pytest.mark.parametrize("call", ["replace", "fsync"])
def test_a_failed_signature_write_leaves_the_folder_as_it_was(tmp_path, monkeypatch, call):
    s = SignatureStore(str(tmp_path)); s.commit(s.set_pending(clean(photo(800, 600))))
    pid = s.set_pending(clean(photo(900, 500)))
    folder = tmp_path / "signature"
    before = {p.name: p.read_bytes() for p in folder.iterdir()}

    def broken(*a, **k):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(os, call, broken)
    with pytest.raises(OSError):
        s.set_pending(clean(photo(700, 500)))
    with pytest.raises(OSError):
        s.commit(pid)
    monkeypatch.undo()
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before


def test_stamp_fonts_are_subset():
    from fixtures import blank_page
    out = draw_stamp(blank_page(), page=1, x=72, y=720, width=180, signer_name="Łukasz Ćwik", when="2026-11-19 14:35")
    assert len(out) < 100_000
    assert "Łukasz Ćwik" in pymupdf.open(stream=out, filetype="pdf")[0].get_text()


def test_stamp_on_a_rotated_page_is_upright_where_displayed():
    from fixtures import ink_in, raw_span
    out = draw_stamp(rotated_form(), page=1, x=100, y=400, width=180, signer_name="A. Example", when="2026-11-19")
    assert ink_in(out, 1, (100, 340, 280, 400)) - ink_in(rotated_form(), 1, (100, 340, 280, 400)) > 200
    caption = raw_span(out, "SIGNED ELECTRONICALLY")     # unrotated coordinates; upright as displayed is (0, -1)
    assert caption["dir"] == (0.0, -1.0)
    shown = pymupdf.Point(caption["origin"]) * pymupdf.open(stream=out, filetype="pdf")[0].rotation_matrix
    assert 100 <= shown.x <= 140 and 340 <= shown.y <= 360


_LOOKS = {
    "stamp": lambda pdf, **k: draw_stamp(pdf, signer_name="A. Example", when="2026-12-09 18:00", **k),
    "handwritten": lambda pdf, **k: draw_handwritten(pdf, landmark_signature(), **k),
}


@pytest.mark.parametrize("look", sorted(_LOOKS))
def test_a_signature_lands_only_on_its_page_when_pages_share_content(look):
    out = _LOOKS[look](shared_contents_form(), page=1, x=72, y=700, width=150)
    box = (72, 640, 222, 700)
    assert ink_in(out, 1, box) > 0 and ink_in(out, 2, box) == 0


_NO_ROTATE, _NO_ZOOM, _INVISIBLE = pymupdf.PDF_ANNOT_IS_NO_ROTATE, pymupdf.PDF_ANNOT_IS_NO_ZOOM, pymupdf.PDF_ANNOT_IS_INVISIBLE
_FEE = (72, 72, 300, 100)


@pytest.mark.parametrize("look", sorted(_LOOKS))
@pytest.mark.parametrize("form", [
    lambda: annotated_form(36),                                  # print only: hidden on screen
    lambda: annotated_form(36, color=(1, 1, 0)),                 # the same in yellow: faint in grey, plain in colour
    lambda: annotated_form(32),                                  # hidden on screen
    lambda: indirect_flags_form("36"),                           # the same, flags kept in another object
    lambda: annotated_form(4 | _NO_ROTATE, rotation=90),         # kept upright on a turned page
    appearance_on_layer_form,                                    # its appearance on a layer switched off
    appearance_name_taken_form,                                  # flattening would replace the page's own drawing
    note_over_field_form,                                        # the note, left as it is, would cover the flat field
    lambda: annotated_form(36, color=(0.9, 0.9, 0.9)),           # light grey: a small move in every channel
])
def test_signing_refuses_when_flattening_would_change_how_a_page_looks(look, form):
    with pytest.raises(ValueError, match="would change how page 1 looks; nothing was signed"):
        _LOOKS[look](form(), page=1, x=400, y=500, width=150)


@pytest.mark.parametrize("form", [
    lambda: annotated_form(4),
    lambda: annotated_form(0),                                   # screen-only: seen by the operator; prints once signed
    lambda: annotated_form(4 | _NO_ZOOM | _NO_ROTATE),           # unrotated page: nothing to keep upright
    lambda: annotated_form(4, rotation=90),
    lambda: annotated_form(pymupdf.PDF_ANNOT_IS_HIDDEN, layer_on=False),   # hidden everywhere: nothing to differ
    lambda: annotated_form(pymupdf.PDF_ANNOT_IS_HIDDEN | _INVISIBLE),
    highlighted_form,                                            # flattening rounds it by a level or two
    lambda: indirect_flags_form("4"),
    hidden_link_form,                                            # a link draws nothing either way
])
def test_signing_flattens_what_stays_as_the_operator_saw_it(form):
    pdf = form()
    shown = pymupdf.open(stream=pdf, filetype="pdf")[0].get_pixmap(clip=pymupdf.Rect(_FEE)).samples
    out = _LOOKS["stamp"](pdf, page=1, x=400, y=500, width=150)
    flat = pymupdf.open(stream=out, filetype="pdf")[0]
    assert flat.get_pixmap(clip=pymupdf.Rect(_FEE)).samples == shown and list(flat.widgets()) == []


def test_signing_refuses_when_flattening_would_change_a_page_without_annotations():
    pdf = shared_resources_name_taken_form()
    assert "TOTAL DUE 900" in pymupdf.open(stream=pdf, filetype="pdf")[1].get_text()
    with pytest.raises(ValueError, match="would change how page 2 looks; nothing was signed"):
        _LOOKS["stamp"](pdf, page=1, x=400, y=500, width=150)


def test_a_document_without_annotations_is_not_flattened_or_compared(monkeypatch):
    import signature
    monkeypatch.setattr(signature, "_look", lambda *a: pytest.fail("rendered a page with nothing to flatten"))
    out = _LOOKS["stamp"](flat_form(), page=1, x=400, y=500, width=150)
    assert ink_in(out, 1, (400, 450, 550, 500)) > 0


@pytest.mark.parametrize("look", sorted(_LOOKS))
@pytest.mark.parametrize("form", [
    lambda: annotated_form(4 | _INVISIBLE),                      # PDF.js shows it, MuPDF does not
    lambda: indirect_flags_form("5"),                            # the same, flags kept in another object
    lambda: indirect_flags_form("(36)"),                         # flags that are not a number
    lambda: annotated_form(layer_on=False),                      # the operator's viewer can switch a layer
    lambda: annotated_form(layer_on=True),
])
def test_signing_refuses_fields_that_viewers_show_differently(look, form):
    with pytest.raises(ValueError, match="viewers can show differently .* nothing was signed"):
        _LOOKS[look](form(), page=1, x=400, y=500, width=150)


def test_signing_leaves_comments_and_attachments_as_they_are():
    pdf = notes_form()
    kinds = lambda data: sorted(t for _, t, _ in pymupdf.open(stream=data, filetype="pdf")[0].annot_xrefs())
    out = _LOOKS["stamp"](pdf, page=1, x=400, y=500, width=150)
    assert kinds(out) == sorted(k for k in kinds(pdf) if k != pymupdf.PDF_ANNOT_WIDGET)   # only the field went
    page = pymupdf.open(stream=out, filetype="pdf")[0]
    assert any(a.info["content"] == "Amended fee: 5000" for a in page.annots())
    attached = [a for a in page.annots() if a.type[0] == pymupdf.PDF_ANNOT_FILE_ATTACHMENT][0]
    assert attached.get_file() == b"Schedule A: repayment terms"


def test_a_note_that_viewers_show_differently_is_left_alone():
    doc = pymupdf.open(stream=annotated_form(), filetype="pdf")   # a field, so flattening runs
    note = doc[0].add_text_annot((400, 100), "A comment")
    note.set_flags(4 | _INVISIBLE)
    note.update()
    out = _LOOKS["stamp"](doc.tobytes(), page=1, x=400, y=500, width=150)
    assert [a.info["content"] for a in pymupdf.open(stream=out, filetype="pdf")[0].annots()] == ["A comment"]


@pytest.mark.parametrize("look", sorted(_LOOKS))
@pytest.mark.parametrize("cover", [
    lambda: covered_place_form(1.0),
    lambda: covered_place_form(0.95),                            # nearly opaque: a pale ghost of the signature
    lambda: covered_place_form(1.0, rect=(410, 462, 540, 490)),  # the middle of it: the stamp's name
    lambda: covered_place_form(0.3),                             # see-through: still over the signature
    lambda: _LOOKS["stamp"](covered_place_form(), page=1, x=72, y=720, width=150),   # a page signed elsewhere
])
def test_signing_refuses_a_place_covered_by_an_annotation(look, cover):
    with pytest.raises(ValueError, match="lies over the place for the signature on page 1; nothing was signed"):
        _LOOKS[look](cover(), page=1, x=400, y=500, width=150)


@pytest.mark.parametrize("look", sorted(_LOOKS))
def test_signing_beside_an_annotation_shows(look):
    out = _LOOKS[look](covered_place_form(), page=1, x=72, y=720, width=150)
    assert ink_in(out, 1, (72, 680, 222, 720)) > 0


@pytest.mark.parametrize("look", sorted(_LOOKS))
def test_signing_refuses_a_document_that_repeats_a_page(look):   # one stored before the open-time check
    with pytest.raises(ValueError, match="Pages 1 and 2 are the same page"):
        _LOOKS[look](repeated_page_form(), page=1, x=400, y=500, width=150)
