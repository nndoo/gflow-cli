"""Create a Character on flow.google.com by uploading a reference image.

The labs ``flow.createEntity`` route is retired on this host (401/404), and the
create page's describe box mints through a generate (``C4BZMd``). The page also
carries a standalone Upload control, measured live 2026-12-10: clicking it opens
a file chooser directly (no rights dialog), and choosing a file mints the
entity and lands in the editor ("Karakter tanpa judul" / untitled) at zero
credit. This driver takes exactly that path and never touches the describe
box, the generate arrow, or the body-mode control.

Selectors are structural (custom-element + ligature), never display text, per
the locale-invariance rule. The one text match is the voice name, a proper
name that is not localised — the same exception the model picker uses.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import structlog

from gflow_cli.api.transports.migrated_character import read_project
from gflow_cli.errors import UiSelectorDriftError

if TYPE_CHECKING:
    from pathlib import Path

    from playwright.async_api import Page

    from gflow_cli.api.character import Character

log = structlog.get_logger(__name__)

CREATE_URL = "https://flow.google.com/project/{project_id}/character"
EDIT_URL = "https://flow.google.com/project/{project_id}/character/{entity_id}"

#: Footer Upload control on the create page (measured 2026-12-10). Its sibling
#: "add from project" carries the ``add`` ligature, so ``upload`` discriminates.
UPLOAD_SELECTOR = (
    "flow-create-character-footer "
    "button.create-character-footer-mode-button:has(mat-icon:text-is('upload'))"
)
#: Editor fields (spike 2026-09-06, screenshot 2026-12-10).
NAME_INPUT_SELECTOR = "input.name-input"
NAME_EDIT_SELECTOR = "button:has(mat-icon:text-is('edit'))"
PERSONALITY_SELECTOR = "textarea.personality-textarea"
#: The voice button sits immediately before the personality textarea in the
#: editor's left column; it carries no measured ligature, so anchor on DOM
#: order relative to the textarea instead of its translated label.
VOICE_BUTTON_SELECTOR = (
    "xpath=//textarea[contains(@class,'personality-textarea')]/preceding::button[1]"
)
#: Voice picker dialog (measured live 2026-12-10): a virtual-scroll asset
#: list whose entries are ``button.asset-item[role=option]`` with inner text
#: "voice_selection\\n<Name>\\n<description>" — the ligature line is why a
#: startswith(name) match missed every voice. Clicking an entry only
#: previews it; the add button below commits it to the character.
VOICE_ITEM_SELECTOR = "button.asset-item[role='option']"
VOICE_SEARCH_SELECTOR = "input.search-input"
VOICE_PERFORMANCE_SELECTOR = "textarea.performance-input"
VOICE_ADD_SELECTOR = "button.detail-add-to-prompt-btn"
#: Header done/save control. Live DOM 2026-12-10: there is no
#: ``flow-character-header`` element — the done button is the
#: ``flow-button-secondary`` inside ``div.header-right``. Scoping to the
#: nonexistent element made every create/edit time out after autosave.
DONE_SELECTOR = ".header-right button.flow-button-secondary"
#: Bonus-points promo dialog (live DOM 2026-12-10, azooldek): overlays the
#: create page and intercepts the Upload click until dismissed.
PROMO_CLOSE_SELECTOR = "flow-g1-promo-dialog button.close-button"

_TIMEOUT_MS = 30_000


def _drift(what: str) -> UiSelectorDriftError:
    return UiSelectorDriftError(
        detail=f"migrated character create: {what} (host=migrated)",
    )


async def _dismiss_promo(page: Page) -> None:
    """Close the bonus-points promo dialog when it overlays the page."""
    close = page.locator(PROMO_CLOSE_SELECTOR).first
    if await page.locator(PROMO_CLOSE_SELECTOR).count():
        try:
            await close.click(timeout=5000)
            await close.wait_for(state="hidden", timeout=5000)
        except Exception:  # noqa: BLE001 - promo is best-effort dismissal
            log.warning("character.promo_dismiss_failed")


async def _pick_voice(page: Page, voice: str, voice_performance: str | None = None) -> None:
    await page.locator(VOICE_BUTTON_SELECTOR).first.click(timeout=_TIMEOUT_MS)
    items = page.locator(VOICE_ITEM_SELECTOR)
    await items.first.wait_for(state="visible", timeout=_TIMEOUT_MS)
    # The list is virtual-scrolled (only ~15 of 30 voices in the DOM), so
    # filter by name through the dialog search box before scanning.
    search = page.locator(VOICE_SEARCH_SELECTOR).first
    if await page.locator(VOICE_SEARCH_SELECTOR).count():
        await search.fill(voice)
        await page.wait_for_timeout(800)
    seen: list[str] = []
    for index in range(await items.count()):
        lines = [
            line.strip()
            for line in (await items.nth(index).inner_text()).splitlines()
            if line.strip()
        ]
        seen.extend(lines)
        if voice in lines:
            await items.nth(index).click(timeout=_TIMEOUT_MS)
            break
    else:
        raise _drift(f"voice picker rendered no {voice!r} entry; saw {sorted(set(seen))[:20]}")
    if voice_performance:
        await page.locator(VOICE_PERFORMANCE_SELECTOR).first.fill(voice_performance)
    # Selecting an entry only previews it; this button commits the voice.
    await page.locator(VOICE_ADD_SELECTOR).first.click(timeout=_TIMEOUT_MS)
    await page.locator(VOICE_ADD_SELECTOR).first.wait_for(state="hidden", timeout=_TIMEOUT_MS)


async def _fill_editor(
    page: Page,
    *,
    name: str | None = None,
    voice: str | None = None,
    personality: str | None = None,
    voice_performance: str | None = None,
) -> None:
    """Fill the character editor and click done.

    Personality is written before the voice picker opens, and a voice
    failure still clicks done before re-raising — a picker miss must not
    discard the name/personality already typed.
    """
    if name is not None:
        name_input = page.locator(NAME_INPUT_SELECTOR).first
        if not await page.locator(NAME_INPUT_SELECTOR).count():
            await page.locator(NAME_EDIT_SELECTOR).first.click(timeout=_TIMEOUT_MS)
            await name_input.wait_for(state="visible", timeout=_TIMEOUT_MS)
        await name_input.fill(name)
        await name_input.press("Enter")
    if personality:
        await page.locator(PERSONALITY_SELECTOR).first.fill(personality)
    if voice:
        try:
            await _pick_voice(page, voice, voice_performance)
        except Exception:
            try:
                await page.locator(DONE_SELECTOR).first.click(timeout=_TIMEOUT_MS)
            except Exception:  # noqa: BLE001 - preserve the voice failure
                log.warning("character.editor_done_after_voice_failure_failed")
            raise
    await page.locator(DONE_SELECTOR).first.click(timeout=_TIMEOUT_MS)
    await page.wait_for_timeout(1500)


def _verify(
    character: Character,
    *,
    name: str | None,
    voice: str | None,
    personality: str | None,
) -> None:
    if name is not None and character.display_name != name:
        raise _drift(f"character read back as {character.display_name!r}, expected {name!r}")
    if voice is not None and character.voice != voice:
        raise _drift(f"character voice read back as {character.voice!r}, expected {voice!r}")
    if personality is not None and character.personality != personality:
        raise _drift("character personality did not read back as written")


async def _read_back_verified(
    page: Page,
    project_id: str,
    *,
    match_name: str | None = None,
    match_id: str | None = None,
    name: str | None,
    voice: str | None,
    personality: str | None,
) -> Character | None:
    """Poll read-back until the save lands (live 2026-12-10: the entity
    read back under its new name seconds after the first read missed it,
    so a single immediate read reports a false drift)."""
    for attempt in range(10):
        read = await read_project(page, project_id)
        for character in read.characters:
            if match_name is not None and character.display_name != match_name:
                continue
            if match_id is not None and character.entity_id != match_id:
                continue
            try:
                _verify(character, name=name, voice=voice, personality=personality)
            except UiSelectorDriftError:
                break
            return character
        if attempt < 9:
            await page.wait_for_timeout(3000)
    return None


async def create_character_from_image(
    page: Page,
    project_id: str,
    *,
    name: str,
    image_path: Path,
    voice: str | None = None,
    personality: str | None = None,
    voice_performance: str | None = None,
) -> Character:
    """Upload *image_path* as a new character, name it, and verify by read-back.

    Zero credit: no describe, no generate. The entity is minted by the upload
    itself, so a failure after ``set_files`` leaves an untitled character in
    the project — the read-back check at the end is what proves the name (and
    therefore the save) actually landed.
    """
    await page.goto(
        CREATE_URL.format(project_id=project_id),
        wait_until="domcontentloaded",
        timeout=45_000,
    )
    upload = page.locator(UPLOAD_SELECTOR).first
    await upload.wait_for(state="visible", timeout=_TIMEOUT_MS)
    await _dismiss_promo(page)
    async with page.expect_file_chooser(timeout=_TIMEOUT_MS) as chooser_info:
        await upload.click(timeout=_TIMEOUT_MS)
    chooser = await chooser_info.value
    await chooser.set_files(str(image_path))
    log.info("character.create_upload_submitted", project_id=project_id, name=name)

    # Editor render is the upload-accepted signal.
    await page.locator(PERSONALITY_SELECTOR).first.wait_for(state="visible", timeout=_TIMEOUT_MS)

    await _fill_editor(
        page,
        name=name,
        voice=voice,
        personality=personality,
        voice_performance=voice_performance,
    )

    character = await _read_back_verified(
        page,
        project_id,
        match_name=name,
        name=name,
        voice=voice,
        personality=personality,
    )
    if character is not None:
        log.info(
            "character.create_upload_verified",
            project_id=project_id,
            entity_id=character.entity_id,
            name=name,
        )
        return character
    raise _drift(
        f"uploaded character did not read back under name {name!r}; "
        "an untitled entity may remain in the project"
    )


async def edit_character(
    page: Page,
    project_id: str,
    entity_id: str,
    *,
    name: str | None = None,
    voice: str | None = None,
    personality: str | None = None,
    voice_performance: str | None = None,
) -> Character:
    """Complete an existing character in its editor; never mints a new one."""
    await page.goto(
        EDIT_URL.format(project_id=project_id, entity_id=entity_id),
        wait_until="domcontentloaded",
        timeout=45_000,
    )
    await page.locator(PERSONALITY_SELECTOR).first.wait_for(state="visible", timeout=_TIMEOUT_MS)
    await _dismiss_promo(page)
    await _fill_editor(
        page,
        name=name,
        voice=voice,
        personality=personality,
        voice_performance=voice_performance,
    )
    character = await _read_back_verified(
        page,
        project_id,
        match_id=entity_id,
        name=name,
        voice=voice,
        personality=personality,
    )
    if character is not None:
        log.info(
            "character.edit_verified",
            project_id=project_id,
            entity_id=entity_id,
        )
        return character
    raise _drift(f"edited character {entity_id!r} did not read back")


__all__ = [
    "CREATE_URL",
    "DONE_SELECTOR",
    "EDIT_URL",
    "NAME_EDIT_SELECTOR",
    "NAME_INPUT_SELECTOR",
    "PERSONALITY_SELECTOR",
    "PROMO_CLOSE_SELECTOR",
    "UPLOAD_SELECTOR",
    "VOICE_ADD_SELECTOR",
    "VOICE_BUTTON_SELECTOR",
    "VOICE_ITEM_SELECTOR",
    "VOICE_PERFORMANCE_SELECTOR",
    "VOICE_SEARCH_SELECTOR",
    "create_character_from_image",
    "edit_character",
]
