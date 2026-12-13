"""Serve and automatically register the bundled Hybrid dashboard card."""

from hashlib import sha256
from pathlib import Path

from homeassistant.components.frontend import (
    DATA_EXTRA_MODULE_URL,
    add_extra_js_url,
    remove_extra_js_url,
)
from homeassistant.components.http import StaticPathConfig
from homeassistant.components.lovelace.resources import ResourceStorageCollection
from homeassistant.core import HomeAssistant

CARD_PATH = Path(__file__).parent / "www" / "volcano-hybrid-card.js"
CARD_URL = "/volcano_integration/volcano-hybrid-card.js"
_DATA_STATIC_PATH = "volcano_integration_static_path"


def _is_card_url(url: str) -> bool:
    """Match the local card path without parsing other integrations' URLs."""
    return url == CARD_URL or url.startswith((f"{CARD_URL}?", f"{CARD_URL}#"))


def _remove_extra_modules(hass: HomeAssistant, *, keep: str | None = None) -> None:
    manager = hass.data.get(DATA_EXTRA_MODULE_URL)
    # HA stores a non-iterable UrlManager; keep compatibility with plain URL sets.
    for url in tuple(getattr(manager, "urls", manager or ())):
        if url != keep and _is_card_url(url):
            remove_extra_js_url(hass, url)


async def async_setup_frontend(hass: HomeAssistant) -> None:
    """Register the card in Lovelace storage or load it as an extra module for YAML."""
    content = await hass.async_add_executor_job(CARD_PATH.read_bytes)
    url = f"{CARD_URL}?v={sha256(content).hexdigest()[:12]}"
    if not hass.data.get(_DATA_STATIC_PATH):
        await hass.http.async_register_static_paths(
            [StaticPathConfig(CARD_URL, str(CARD_PATH), True)]
        )
        hass.data[_DATA_STATIC_PATH] = True

    lovelace = hass.data["lovelace"]
    # HA 2024.11 used a dict; current HA uses LovelaceData.
    resources = lovelace["resources"] if isinstance(lovelace, dict) else lovelace.resources
    if not isinstance(resources, ResourceStorageCollection):
        add_extra_js_url(hass, url)
        _remove_extra_modules(hass, keep=url)
        return

    await resources.async_get_info()
    cards = [item for item in resources.async_items() if _is_card_url(item["url"])]
    module = {"url": url, "res_type": "module"}
    if not cards:
        await resources.async_create_item(module)
        return

    first, *duplicates = cards
    if first["url"] != url or first["type"] != "module":
        await resources.async_update_item(first["id"], module)
    for item in duplicates:
        await resources.async_delete_item(item["id"])


async def async_remove_frontend(hass: HomeAssistant) -> None:
    """Remove automatically loaded modules; never rewrite YAML resources."""
    _remove_extra_modules(hass)
    if (lovelace := hass.data.get("lovelace")) is None:
        return
    resources = lovelace["resources"] if isinstance(lovelace, dict) else lovelace.resources
    if isinstance(resources, ResourceStorageCollection):
        await resources.async_get_info()
        for item in list(resources.async_items()):
            if _is_card_url(item["url"]):
                await resources.async_delete_item(item["id"])
