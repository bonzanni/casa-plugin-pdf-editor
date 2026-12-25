---
name: pdf-editor
description: Use when the operator asks you to fill in, complete or sign a PDF or a form (sent in chat or attached to an email), to send a signed PDF on, or to register, replace or remove the signature used for signing.
---

# Filling in and signing PDFs

Get the file into the handoff folder (`share_inbound_file` for a file the operator sent in chat, the Gmail plugin's `download_attachment` for an attachment) and call `open_pdf` with that path.

**You decide what goes where, by looking.** Each page comes as an image with a ruler in PDF points, plus facts: text lines, drawn lines, boxes and form fields, each with coordinates. The plugin never guesses what a blank is for; you read the page and judge. Use `look_at_page` for other pages, and its `region` to zoom in when a detail is too small to judge.

Take the values from what you already know about the operator. Ask only for what is missing, in one message.

Write with `write_on_pdf`. Every write returns the page image: look at it and fix anything misplaced (`undo_last_write`, or try first with `preview_only`) before the operator sees anything.

Then `send_pdf_to_chat` so the operator sees the draft.

## Signing

Signing is a protected call: Casa asks the operator with an approval message that already names the file, the draft and the look. Call `sign_pdf` with the filename and the `version` that `send_pdf_to_chat` returned for the draft you showed. The plugin signs only the draft sent last: a version that was never sent, or that changed since, is refused, and the refusal comes after the operator approved, so they have to approve twice. Send the draft first, every time, also when you wrote nothing on the file. Do not announce the request or ask in prose and wait: the approval message is posted at the moment of the call and anything you write in that turn arrives under it, so a line, if you add one, must read right below it. If it is refused because the document changed or the draft was not sent, send the current draft and call `sign_pdf` again.

Check `signature_status` first. If a signature is stored, the look is `handwritten`; if none is, it is `stamp`, a framed "signed electronically" box with the name in a script font, which needs `signer_name`. Tell the operator which one applies when you show the draft, in an earlier turn than the signing call. A document often has more than one place to sign (several pages, several parties' blocks for the same person): find every one before signing and pass them all in `places`, so one approval signs the whole document. Before the call, try every position with `placeholder` marks in `preview_only` mode, the same size as the signature: for handwritten the height is the width times `aspect` from `signature_status`, for the stamp a third of the width. Check in the image that each box sits on its line and clears the text around it; a signing that has to be undone and redone costs the operator a second approval. A placeholder and a place both give the bottom-left corner, so a box that sits right passes its x, y and width to `places` unchanged. If a place was missed, send the signed version and sign it again with just that place.

After signing, `send_pdf_to_chat` again with the `version` `sign_pdf` returned. To email the file, pass the `handoff_path` it returns to the Gmail plugin's attachment argument; only that tool returns a path.

## Registering a signature

The operator sends a photo of their signature on white paper. Get it into the handoff folder with `share_inbound_file` and call `preview_signature`. The operator sees the cleaned preview; you do not. If they say it is sideways or upside down, call it again with `rotate`. When they are happy, call `store_signature` with the `preview_id` it returned; Casa asks them to approve. `remove_signature` deletes it.

## Practical notes

- Coordinates are PDF points from the top-left of the page as displayed, x right, y down.
- Text is placed by its baseline: to write on a line, use a y a couple of points above the line's y.
- A mark over a form field can be covered by the field; the returned image shows it. Prefer setting the field's value.
- A text field cannot show characters outside Western European encoding (the refusal says so); use a text mark there instead.
- After setting form fields, look at each one (zoom with `look_at_page`'s `region`, using the `rect` in the report): a small field can clip a value the report accepted.
- The plugin only adds to the page. It cannot remove printed dots or text.
- A signed version has its form fields flattened; comments stay. Signing it again adds signatures; writing on it starts from the last unsigned version and needs every signature again.
- A refusal is a sentence to relay or act on, not something to retry unchanged.
