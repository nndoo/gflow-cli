"""UI-upload character create on flow.google.com (no describe, no generate)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from gflow_cli.api.character import Character
from gflow_cli.api.transports import migrated_character_create as mcc
from gflow_cli.api.transports.migrated_character import ProjectRead
from gflow_cli.errors import UiSelectorDriftError


def test_done_selector_matches_live_header_dom() -> None:
    # Live DOM 2026-12-10: no flow-character-header element exists; the
    # done button lives in div.header-right. The old scoped selector
    # matched nothing and every create/edit timed out after autosave.
    assert mcc.DONE_SELECTOR == ".header-right button.flow-button-secondary"


class _Locator:
    def __init__(self, page: _Page, selector: str) -> None:
        self._page = page
        self._selector = selector

    @property
    def first(self) -> _Locator:
        return self

    def nth(self, index: int) -> _Locator:
        return _Locator(self._page, f"{self._selector}[{index}]")

    async def count(self) -> int:
        return self._page.counts.get(self._selector, 1)

    async def wait_for(self, **_kw: Any) -> None:
        self._page.events.append(("wait", self._selector))

    async def click(self, **_kw: Any) -> None:
        self._page.events.append(("click", self._selector))
        if self._selector == mcc.NAME_EDIT_SELECTOR:
            self._page.counts[mcc.NAME_INPUT_SELECTOR] = 1

    async def fill(self, value: str) -> None:
        self._page.events.append(("fill", self._selector, value))

    async def press(self, key: str) -> None:
        self._page.events.append(("press", self._selector, key))

    async def inner_text(self) -> str:
        return self._page.texts.get(self._selector, "")


class _Chooser:
    def __init__(self, page: _Page) -> None:
        self._page = page

    async def set_files(self, files: Any) -> None:
        self._page.events.append(("set_files", files))


class _ChooserCtx:
    def __init__(self, page: _Page) -> None:
        self._page = page

    async def __aenter__(self) -> _ChooserCtx:
        return self

    async def __aexit__(self, *_exc: Any) -> bool:
        return False

    @property
    def value(self) -> Any:
        async def _get() -> _Chooser:
            return _Chooser(self._page)

        return _get()


class _Page:
    def __init__(self) -> None:
        self.events: list[Any] = []
        self.counts: dict[str, int] = {mcc.NAME_INPUT_SELECTOR: 0, mcc.VOICE_ITEM_SELECTOR: 2}
        # Measured live: entry text carries the ligature line first.
        self.texts = {
            f"{mcc.VOICE_ITEM_SELECTOR}[0]": "voice_selection\nAchernar\nFemale, soft",
            f"{mcc.VOICE_ITEM_SELECTOR}[1]": "voice_selection\nCallirrhoe\nFemale, easy-going",
        }
        self.url = "about:blank"

    def locator(self, selector: str) -> _Locator:
        return _Locator(self, selector)

    async def wait_for_timeout(self, _ms: int) -> None:
        return None

    async def goto(self, url: str, **_kw: Any) -> None:
        self.url = url
        self.events.append(("goto", url))

    def expect_file_chooser(self, **_kw: Any) -> _ChooserCtx:
        return _ChooserCtx(self)


def _char(name: str = "mbak_asri") -> Character:
    return Character(
        entity_id="ent-1",
        display_name=name,
        project_id="proj-1",
        workflow_ids=("wf-1",),
        voice="Callirrhoe",
        personality="ramah",
        thumbnail_media_id="media-1",
    )


async def test_upload_create_fills_editor_and_verifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    image = tmp_path / "face.jpg"
    image.write_bytes(b"x")
    page = _Page()

    async def fake_read(_page: Any, project_id: str) -> ProjectRead:
        assert project_id == "proj-1"
        return ProjectRead(characters=(_char(),), voices=())

    monkeypatch.setattr(mcc, "read_project", fake_read)
    result = await mcc.create_character_from_image(
        page,  # type: ignore[arg-type]
        "proj-1",
        name="mbak_asri",
        image_path=image,
        voice="Callirrhoe",
        personality="ramah",
        voice_performance="hangat santai",
    )
    assert result.entity_id == "ent-1"
    assert ("goto", "https://flow.google.com/project/proj-1/character") in page.events
    assert ("click", mcc.UPLOAD_SELECTOR) in page.events
    assert ("set_files", str(image)) in page.events
    assert ("fill", mcc.NAME_INPUT_SELECTOR, "mbak_asri") in page.events
    assert ("fill", mcc.PERSONALITY_SELECTOR, "ramah") in page.events
    assert ("fill", mcc.VOICE_SEARCH_SELECTOR, "Callirrhoe") in page.events
    assert ("click", f"{mcc.VOICE_ITEM_SELECTOR}[1]") in page.events
    assert ("fill", mcc.VOICE_PERFORMANCE_SELECTOR, "hangat santai") in page.events
    assert ("click", mcc.VOICE_ADD_SELECTOR) in page.events
    assert ("click", mcc.DONE_SELECTOR) in page.events
    # Personality is written before the voice picker opens.
    assert page.events.index(("fill", mcc.PERSONALITY_SELECTOR, "ramah")) < page.events.index(
        ("click", mcc.VOICE_BUTTON_SELECTOR)
    )
    # The describe box / generate arrow are never touched.
    assert not any("arrow_forward" in str(e) or "ProseMirror" in str(e) for e in page.events)


async def test_upload_create_unverified_name_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    image = tmp_path / "face.png"
    image.write_bytes(b"x")
    page = _Page()

    async def fake_read(_page: Any, _project_id: str) -> ProjectRead:
        return ProjectRead(characters=(_char("Karakter tanpa judul"),), voices=())

    monkeypatch.setattr(mcc, "read_project", fake_read)
    with pytest.raises(UiSelectorDriftError):
        await mcc.create_character_from_image(
            page,  # type: ignore[arg-type]
            "proj-1",
            name="mbak_asri",
            image_path=image,
        )


async def test_upload_create_polls_read_back_until_name_lands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Live 2026-12-10: first read-back missed the new name, a later list
    # showed it — a single immediate read is a false drift.
    image = tmp_path / "face.png"
    image.write_bytes(b"x")
    page = _Page()
    reads = {"n": 0}

    async def fake_read(_page: Any, _project_id: str) -> ProjectRead:
        reads["n"] += 1
        if reads["n"] < 3:
            return ProjectRead(characters=(_char("Karakter tanpa judul"),), voices=())
        return ProjectRead(characters=(_char(),), voices=())

    monkeypatch.setattr(mcc, "read_project", fake_read)
    result = await mcc.create_character_from_image(
        page,  # type: ignore[arg-type]
        "proj-1",
        name="mbak_asri",
        image_path=image,
    )
    assert result.entity_id == "ent-1"
    assert reads["n"] == 3


async def test_edit_existing_character(monkeypatch: pytest.MonkeyPatch) -> None:
    page = _Page()

    async def fake_read(_page: Any, project_id: str) -> ProjectRead:
        return ProjectRead(characters=(_char(),), voices=())

    monkeypatch.setattr(mcc, "read_project", fake_read)
    result = await mcc.edit_character(
        page,  # type: ignore[arg-type]
        "proj-1",
        "ent-1",
        voice="Callirrhoe",
        personality="ramah",
    )
    assert result.entity_id == "ent-1"
    assert ("goto", "https://flow.google.com/project/proj-1/character/ent-1") in page.events
    assert ("click", mcc.UPLOAD_SELECTOR) not in page.events


async def test_voice_failure_still_clicks_done(monkeypatch: pytest.MonkeyPatch) -> None:
    page = _Page()
    page.texts = {f"{mcc.VOICE_ITEM_SELECTOR}[0]": "voice_selection\nAchernar\nFemale"}

    async def fake_read(_page: Any, project_id: str) -> ProjectRead:
        return ProjectRead(characters=(_char(),), voices=())

    monkeypatch.setattr(mcc, "read_project", fake_read)
    with pytest.raises(UiSelectorDriftError):
        await mcc.edit_character(
            page,  # type: ignore[arg-type]
            "proj-1",
            "ent-1",
            voice="Callirrhoe",
            personality="ramah",
        )
    assert ("fill", mcc.PERSONALITY_SELECTOR, "ramah") in page.events
    assert ("click", mcc.DONE_SELECTOR) in page.events
