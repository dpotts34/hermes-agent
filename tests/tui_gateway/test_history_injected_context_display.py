"""Context a plugin or memory injected into a multimodal ask never shows as the user's own words.

Hermes appends that context to the ask as a durable text part and stamps the ask as ``typed_ask``
(turn_context._append_multimodal_context); the saved row flattens both into one string.
"""

import base64

from tui_gateway import server

CONTEXT = "PLUGIN MODE ACTIVE\n\nper-turn instructions a pre_llm_call plugin injected"


def _image(tmp_path):
    image = tmp_path / "shot.png"
    image.write_bytes(b"image bytes")
    return str(image), "data:image/png;base64," + base64.b64encode(b"image bytes").decode()


def _row(content, ask):
    return {"role": "user", "content": content, "display_metadata": {"typed_ask": ask}}


def test_saved_image_ask_hides_the_appended_context(tmp_path):
    path, _ = _image(tmp_path)
    ask = f"Look at this\n\n[Image attached at: {path}]"
    without = server._history_to_messages([{"role": "user", "content": ask + "\n[screenshot]"}])
    displayed = server._history_to_messages([_row(ask + "\n[screenshot]\n" + CONTEXT, ask)])
    assert displayed[0]["text"] == without[0]["text"]
    assert "PLUGIN MODE ACTIVE" not in displayed[0]["text"]


def test_default_caption_image_ask_hides_the_appended_context(tmp_path):
    path, url = _image(tmp_path)
    ask = f"What do you see in this image?\n\n[Image attached at: {path}]"
    parts = [{"type": "text", "text": ask}, {"type": "image_url", "image_url": {"url": url}}]
    without = server._history_to_messages([{"role": "user", "content": parts}])
    displayed = server._history_to_messages([_row([*parts, {"type": "text", "text": CONTEXT}], ask)])
    assert displayed[0]["text"] == without[0]["text"]
    assert "PLUGIN MODE ACTIVE" not in displayed[0]["text"]


def test_row_that_does_not_start_with_its_typed_ask_stays_as_stored(tmp_path):
    path, _ = _image(tmp_path)
    content = f"Edited text\n\n[Image attached at: {path}]\n[screenshot]\n" + CONTEXT
    displayed = server._history_to_messages([_row(content, f"Look at this\n\n[Image attached at: {path}]")])
    assert "PLUGIN MODE ACTIVE" in displayed[0]["text"]
