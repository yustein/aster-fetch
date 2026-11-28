"""Fixed, bounded interactions with an already-open public Amazon author page.

The caller owns browser isolation and request policy. This module never supplies
credentials, changes networking, accepts script/selector input, or proves a full
bibliography. Only observed same-author All Books navigation and the catalogue's
specific Show More control are eligible for interaction.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit, urlunsplit

from .books import _amazon_url, _product_url
from .browser_limits import AUTHOR_BROWSER_MAX_TIMEOUT_SECONDS
from .security import URLRejected, parse_http_url

CARD_SELECTOR = '[data-testid="product-grid-item"]'
MORE_SELECTOR = 'button[class*="ShowMoreButton__button"]'
MORE_LABEL = re.compile(r"^(?:show|load)\s+more$", re.I)
AUTHOR_PATH = re.compile(r"^/stores/(?:[^/]+/)?author/([A-Z0-9]{10})(/allbooks)?/?$", re.I)
MAX_ACTIONS = 40
MAX_WAIT_MS = 8000
MAX_CARDS = 1000
MAX_LINKS_PER_CARD = 16
MAX_OUTPUT_CHARS = 800_000
MAX_SNAPSHOTS = 400
MAX_CONTROL_SCAN = 8
GROWTH_WAIT_MS = 8000
POLL_MS = 500
CONTROL_ACTION_MS = 15_000
CONTROL_SETTLE_MS = 250

# Bound data before crossing the browser protocol. These scripts are constants;
# neither callers nor page content can replace their selector or executable text.
SNAPSHOT_SCRIPT = r"""(limits) => {
  const tidy = (v, cap) => String(v || '').replace(/\s+/g, ' ').trim().slice(0, cap);
  const nodes = document.querySelectorAll('[data-testid="product-grid-item"]');
  const cards = [];
  let truncated = nodes.length > limits.max_cards;
  for (let i = 0; i < Math.min(nodes.length, limits.max_cards); i++) {
    const node = nodes[i];
    const named = node.querySelector('[data-testid="product-grid-title"]');
    const overlay = node.querySelector(
      '[data-testid*="overlay"][aria-label], [class*="Overlay"][aria-label], '
      + '[class*="overlay"][aria-label], a[aria-label]');
    const visibleTitle = tidy(named && named.textContent, 1000);
    const ariaTitle = tidy((named && named.getAttribute('aria-label'))
      || (overlay && overlay.getAttribute('aria-label')), 1000);
    const namedLink = named && (named.closest('a[href]') || named.querySelector('a[href]'));
    const primaryLink = namedLink || (overlay && overlay.closest('a[href]'));
    const anchors = node.querySelectorAll('a[href]');
    if (anchors.length > limits.max_links) truncated = true;
    const links = [];
    for (let j = 0; j < Math.min(anchors.length, limits.max_links); j++) {
      const a = anchors[j], href = a.href || '';
      if (href.length > 4096) { truncated = true; continue; }
      links.push({url: href, text: tidy(a.innerText || a.textContent, 500),
        label: tidy(a.getAttribute('aria-label') || a.getAttribute('title'), 500)});
    }
    const img = node.querySelector('img');
    cards.push({item_id: tidy(node.getAttribute('data-csa-c-item-id'), 100),
      title: visibleTitle || ariaTitle,
      title_source: visibleTitle ? 'product_grid_title' : (ariaTitle ? 'overlay_aria_label' : null),
      primary_url: primaryLink ? tidy(primaryLink.href, 4096) : null,
      links, cover: img ? tidy(img.currentSrc || img.src, 2048) : null,
      text: tidy(node.innerText || node.textContent, 2000)});
  }
  const allbooks = [];
  const authorLinks = document.querySelectorAll('a[href*="/author/"][href*="/allbooks"]');
  if (authorLinks.length > 30) truncated = true;
  for (let i = 0; i < Math.min(authorLinks.length, 30); i++) {
    const url = authorLinks[i].href || '';
    if (url.length <= 4096) allbooks.push(url);
  }
  // Do not return a document-sized innerText just to find the displayed count.
  const counts = new Set();
  const root = document.querySelector('main, [role="main"]') || document.body;
  let scanned = 0;
  if (root) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode()) && scanned++ < 10000) {
      const own = tidy(node.nodeValue, 128);
      const parent = node.parentElement;
      const joined = parent && parent.textContent.length <= 128 ? parent.textContent : '';
      for (const value of [own, joined]) {
        const match = /^\s*([0-9][0-9, .\u00a0]{0,15})\s*titles\s*$/i.exec(value);
        if (!match) continue;
        const digits = match[1].replace(/[, .\u00a0]/g, '');
        const number = Number(digits);
        if (Number.isSafeInteger(number) && number >= 0 && number <= 1000000) counts.add(number);
      }
    }
    if (node) truncated = true;
  }
  const height = Math.max(document.documentElement.scrollHeight,
    document.body ? document.body.scrollHeight : 0);
  return {cards, allbooks_urls: allbooks, displayed_title_counts: Array.from(counts).slice(0, 8),
    dom_card_count: nodes.length, truncated, scroll_y: window.scrollY,
    viewport_height: window.innerHeight, height};
}"""

PROGRESS_SCRIPT = r"""(limit) => {
  const nodes = document.querySelectorAll('[data-testid="product-grid-item"]');
  const ids = [];
  for (let i = 0; i < Math.min(nodes.length, limit); i++)
    ids.push(nodes[i].getAttribute('data-csa-c-item-id') || '');
  return {count: nodes.length, ids};
}"""

SCROLL_SCRIPT = """() => {
  window.scrollBy(0, Math.max(200, Math.floor(window.innerHeight * 0.8)));
}"""


def _text(value: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", value).strip()[:limit] if isinstance(value, str) else ""


def _author_identity(url: Any) -> tuple[str, str, str, bool] | None:
    checked = _amazon_url(url)
    if not checked:
        return None
    parsed = urlsplit(checked[0])
    if parsed.scheme != "https":
        return None
    path = unquote(parsed.path)
    if "\\" in path or any(ord(char) < 32 for char in path):
        return None
    if any(segment in {".", ".."} for segment in path.split("/")):
        return None
    matched = AUTHOR_PATH.fullmatch(path)
    if not matched:
        return None
    author = matched.group(1).upper()
    if any(key.casefold() in {"authorid", "author_id"} and value.upper() != author
           for key, value in parse_qsl(parsed.query)):
        return None
    public_url = urlunsplit(("https", "www." + checked[1], parsed.path, "", ""))
    return public_url, checked[1], author, bool(matched.group(2))


def _cover(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 2048:
        return None
    try:
        checked = parse_http_url(value)
        image_domains = ("media-amazon.com", "ssl-images-amazon.com", "images-amazon.com")
        if checked.scheme != "https" or not any(
            checked.host == domain or checked.host.endswith("." + domain)
            for domain in image_domains
        ):
            return None
        parsed = urlsplit(str(checked))
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    except (URLRejected, ValueError):
        return None


def _clean_card(raw: Any, source_url: str, market: str) -> dict | None:
    if not isinstance(raw, dict):
        return None
    observed = _text(raw.get("item_id"), 100)
    matched = re.fullmatch(r"amzn1\.asin\.([A-Z0-9]{10})", observed, re.I)
    primary = matched.group(1).upper() if matched else None
    main_link = _product_url(raw.get("primary_url"), source_url)
    if main_link and main_link["marketplace"] != market:
        return None
    if primary and main_link and primary != main_link["asin"]:
        return None
    if not primary and main_link:
        primary = main_link["asin"]
    links: dict[str, dict] = {}
    for link in (raw.get("links") or [])[:MAX_LINKS_PER_CARD]:
        if not isinstance(link, dict):
            continue
        product = _product_url(link.get("url"), source_url)
        if not product or product["marketplace"] != market:
            continue
        key = product["canonical_url"]
        record = {"url": key, "text": _text(link.get("text"), 500),
                  "label": _text(link.get("label"), 500)}
        old = links.get(key)
        if old:
            old["text"] = old["text"] or record["text"]
            old["label"] = old["label"] or record["label"]
        else:
            links[key] = record
    if not primary and len(links) == 1:
        primary = _product_url(next(iter(links)))["asin"]
    if not primary:
        return None
    # A metadata ASIN and a page card are observations, not byline verification.
    return {
        "primary_asin": primary, "asin": primary,
        "title": _text(raw.get("title"), 1000) or None,
        "title_source": raw.get("title_source")
        if raw.get("title_source") in {"product_grid_title", "overlay_aria_label"} else None,
        "links": list(links.values()), "cover": _cover(raw.get("cover")),
        "text": _text(raw.get("text"), 2000), "source_url": source_url,
        "source_urls": [source_url], "author_association": "unverified",
    }


@dataclass
class _State:
    source_url: str
    market: str
    author: str
    cards: dict[str, dict] = field(default_factory=dict)
    counts: list[int] = field(default_factory=list)
    actions: list[dict] = field(default_factory=list)
    limits: set[str] = field(default_factory=set)
    snapshots: int = 0
    size: int = 0
    dom_count: int = 0
    dom_truncated: bool = False
    count_dropped: bool = False
    final_url: str | None = None
    allbooks_selected: bool = False
    last_snapshot: dict = field(default_factory=dict)
    stage: str = "initial_snapshot"
    interaction_error: dict | None = None

    def observe(self, raw: Any, url: str) -> None:
        if not isinstance(raw, dict) or not isinstance(raw.get("cards"), list):
            raise ValueError("Invalid author snapshot")
        identity = _author_identity(url)
        if not identity or identity[1:3] != (self.market, self.author):
            raise ValueError("Author scope changed")
        self.final_url = identity[0]
        self.allbooks_selected = self.allbooks_selected or identity[3]
        self.snapshots += 1
        count = raw.get("dom_card_count")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError("Invalid card count")
        self.count_dropped = self.count_dropped or count < self.dom_count
        self.dom_count = count
        self.dom_truncated = self.dom_truncated or bool(raw.get("truncated"))
        if self.dom_truncated:
            self.limits.add("snapshot_truncated")
        for count in (raw.get("displayed_title_counts") or [])[:8]:
            if isinstance(count, int) and not isinstance(count, bool) and 0 <= count <= 1_000_000:
                if count not in self.counts:
                    self.counts.append(count)
        for raw_card in raw["cards"][:MAX_CARDS]:
            card = _clean_card(raw_card, identity[0], self.market)
            if not card:
                self.limits.add("unresolved_card_identity")
                continue
            key = card["primary_asin"]
            for link in card["links"]:
                if identity[3]:
                    link["observed_in_allbooks"] = True
            old = self.cards.get(key)
            if old:
                card["title"] = card["title"] or old["title"]
                card["title_source"] = card["title_source"] or old["title_source"]
                card["cover"] = card["cover"] or old["cover"]
                card["text"] = card["text"] or old["text"]
                card["source_url"] = old["source_url"]
                card["source_urls"] = list(dict.fromkeys(old["source_urls"] + [identity[0]]))[:4]
                by_url = {link["url"]: dict(link) for link in old["links"]}
                for link in card["links"]:
                    if link["url"] not in by_url:
                        by_url[link["url"]] = link
                    else:
                        previous = by_url[link["url"]]
                        if link.get("observed_in_allbooks"):
                            previous["observed_in_allbooks"] = True
                        previous["text"] = previous["text"] or link["text"]
                        previous["label"] = previous["label"] or link["label"]
                if len(by_url) > MAX_LINKS_PER_CARD:
                    self.limits.add("card_link_budget")
                card["links"] = list(by_url.values())[:MAX_LINKS_PER_CARD]
            elif len(self.cards) >= MAX_CARDS:
                self.limits.add("card_budget")
                break
            card["first_seen_action"] = old["first_seen_action"] if old else len(self.actions)
            card["last_seen_action"] = len(self.actions)
            card["observed_in_allbooks"] = identity[3] or bool(old and old["observed_in_allbooks"])
            old_size = len(json.dumps(old, ensure_ascii=False)) if old else 0
            new_size = len(json.dumps(card, ensure_ascii=False))
            if self.size - old_size + new_size > MAX_OUTPUT_CHARS:
                self.limits.add("card_output_budget")
                break
            self.size += new_size - old_size
            self.cards[key] = card
        self.last_snapshot = raw

    def result(self, reason: str) -> dict:
        products = {card["primary_asin"] for card in self.cards.values()}
        for card in self.cards.values():
            for link in card["links"]:
                products.add(_product_url(link["url"])["asin"])
        count = self.counts[0] if len(self.counts) == 1 else None
        allbooks_count = sum(card["observed_in_allbooks"] for card in self.cards.values())
        return {
            "status": "blocked" if reason == "provider_blocked" else ("ok" if self.cards else "error"),
            "profile": "amazon_author", "source_url": self.source_url,
            "final_url": self.final_url, "author_id": self.author, "marketplace": self.market,
            "cards": list(self.cards.values()), "observed_card_count": len(self.cards),
            "observed_allbooks_card_count": allbooks_count,
            "observed_product_asin_count": len(products),
            "displayed_title_count": count, "displayed_title_counts": self.counts,
            "allbooks_selected": self.allbooks_selected, "actions": self.actions,
            "actions_attempted": len(self.actions),
            "load_more_clicks": sum(action["kind"] == "load_more" for action in self.actions),
            "load_more_dispatches": sum(bool(action.get("click_attempted")) for action in self.actions),
            "scrolls_attempted": sum(action["kind"] == "scroll" for action in self.actions),
            "snapshots": self.snapshots, "final_dom_card_count": self.dom_count,
            "count_dropped": self.count_dropped, "dom_truncated": self.dom_truncated,
            "stop_reason": reason, "limits_hit": sorted(self.limits),
            "interaction_error": self.interaction_error,
            "completeness": "partial",
            "coverage": {
                "displayed_count_matched": count is not None and allbooks_count == count,
                "independently_verified_complete": False,
                "basis": "Cumulative observed product-grid cards, not a verified bibliography.",
            },
            "limitations": [
                "Card discovery does not verify authorship, edition relationships or availability.",
                "Displayed title counts describe this storefront view, not every work or marketplace.",
                "Only the fixed All Books and catalogue Show more/Load more interactions are attempted.",
            ],
        }


async def _snapshot(page: Any, state: _State) -> None:
    if state.snapshots >= MAX_SNAPSHOTS:
        state.limits.add("snapshot_budget")
        return
    raw = await page.evaluate(SNAPSHOT_SCRIPT, {
        "max_cards": MAX_CARDS, "max_links": MAX_LINKS_PER_CARD,
    })
    state.observe(raw, page.url)


async def _more_control(page: Any) -> tuple[Any | None, str | None]:
    controls = page.locator(MORE_SELECTOR)
    count = await controls.count()
    if count > MAX_CONTROL_SCAN:
        return None, "control_scan_budget"
    found = []
    for index in range(count):
        control = controls.nth(index)
        if await control.is_visible() and MORE_LABEL.fullmatch(_text(await control.inner_text(), 100)):
            found.append(control)
    if len(found) > 1:
        return None, "ambiguous_load_more"
    if found and not await found[0].is_enabled():
        return None, "load_more_disabled"
    return (found[0], None) if found else (None, None)


def _safe_interaction_error(exc: Exception, stage: str) -> dict:
    """Classify locally without serializing diagnostic text, URLs or page data."""
    error_type = type(exc)
    playwright_error = error_type.__module__.startswith("playwright.")
    if isinstance(exc, TimeoutError) or (playwright_error and error_type.__name__ == "TimeoutError"):
        family = "playwright_timeout" if playwright_error else "timeout"
        suffix = "timeout"
    elif playwright_error and error_type.__name__ == "TargetClosedError":
        family, suffix = "playwright_target_closed", "target_closed"
    elif playwright_error:
        family, suffix = "playwright_error", "failed"
    elif isinstance(exc, ValueError):
        family, suffix = "invalid_state", "invalid_state"
    else:
        family, suffix = "unexpected_error", "failed"
    return {"stage": stage, "exception_type": family, "code": f"{stage}_{suffix}"}


async def _load_more(
    page: Any, control: Any, state: _State, should_stop: Callable[[], bool] | None,
) -> tuple[bool, str | None]:
    """Prepare one control, dispatch at most one click, then observe its outcome."""
    loop = asyncio.get_running_loop()
    started = loop.time()
    before = set(state.cards)
    action: dict = {"kind": "load_more", "cards_before": len(before),
                    "click_attempted": False, "click_completed": False}
    state.actions.append(action)
    click_error = None

    def stage(value: str) -> None:
        state.stage = value
        action["stage"] = value

    def milliseconds_left() -> int:
        return max(1, int(CONTROL_ACTION_MS - (loop.time() - started) * 1000))

    try:
        try:
            # The same total budget covers scrolling, stability/actionability
            # and the actual click. A trial click sends no click input.
            async with asyncio.timeout(CONTROL_ACTION_MS / 1000):
                stage("load_more_scroll")
                await control.scroll_into_view_if_needed(timeout=milliseconds_left())
                await page.wait_for_timeout(CONTROL_SETTLE_MS)
                if should_stop and should_stop():
                    return False, "provider_blocked"
                stage("load_more_readiness")
                await control.click(trial=True, timeout=milliseconds_left())
                # Recheck the fixed exact-label control after layout settles;
                # do not act on an ambiguous/replaced catalogue control.
                control, problem = await _more_control(page)
                if problem or control is None:
                    reason = problem or "load_more_disappeared_before_click"
                    action["control_state"] = reason
                    state.limits.add(reason)
                    return False, reason
                if should_stop and should_stop():
                    return False, "provider_blocked"
                stage("load_more_click")
                action["click_attempted"] = True
                await control.click(timeout=milliseconds_left())
                action["click_completed"] = True
        except Exception as exc:
            click_error = _safe_interaction_error(exc, state.stage)
            action["error"] = click_error
            if not action["click_attempted"]:
                action["click_outcome"] = "not_dispatched"
                state.interaction_error = click_error
                return False, "page_interaction_error"
            # A click can be dispatched before Playwright reports a timeout.
            # Observe once; never retry that uncertain action.
            action["click_outcome"] = "uncertain"

        stage("load_more_growth")
        try:
            grew = await _wait_for_growth(page, state, before, should_stop)
        except Exception as exc:
            error = _safe_interaction_error(exc, state.stage)
            action["growth_error"] = error
            state.interaction_error = error
            return False, "page_interaction_error"
        action.update(cards_after=len(state.cards), grew=grew)
        if should_stop and should_stop():
            return grew, "provider_blocked"
        if click_error:
            if not grew:
                state.interaction_error = click_error
                return False, "load_more_click_uncertain"
            # New cards establish progress. A later iteration is a new
            # pagination action, not a redispatch of the failed click.
            action["click_outcome"] = "growth_observed_after_error"
        else:
            action["click_outcome"] = "growth_observed" if grew else "no_growth_observed"
        stage("load_more_complete")
        return grew, None
    finally:
        action["elapsed_ms"] = max(0, int((loop.time() - started) * 1000))
        action.setdefault("cards_after", len(state.cards))


async def _wait_for_growth(
    page: Any, state: _State, before: set[str], should_stop: Callable[[], bool] | None,
) -> bool:
    previous_count = state.dom_count
    for _ in range(GROWTH_WAIT_MS // POLL_MS):
        if should_stop and should_stop():
            return False
        await page.wait_for_timeout(POLL_MS)
        progress = await page.evaluate(PROGRESS_SCRIPT, MAX_CARDS)
        if not isinstance(progress, dict):
            raise ValueError("Invalid progress report")
        count = progress.get("count")
        identifiers = {
            str(item).removeprefix("amzn1.asin.").upper()
            for item in (progress.get("ids") or [])[:MAX_CARDS]
        }
        if count != previous_count or identifiers - before:
            await _snapshot(page, state)
            previous_count = state.dom_count
            if set(state.cards) - before:
                # Let one render turn settle; retain any newly observed cards.
                await page.wait_for_timeout(POLL_MS)
                await _snapshot(page, state)
                return True
    await _snapshot(page, state)
    return bool(set(state.cards) - before)


async def expand_author_page(
    page: Any, *, max_actions: int = 40, wait_ms: int = 5000,
    deadline_seconds: int = 180, should_stop: Callable[[], bool] | None = None,
    on_allbooks_loaded: Callable[[], Awaitable[None]] | None = None,
) -> dict:
    """Expand an already-open page using fixed, observed catalogue controls.

    ``wait_ms`` is the initial/navigation settling interval. Control preparation
    and one click share a fifteen-second budget, followed by up to eight seconds
    for card growth. A failed click is never redispatched. ``should_stop`` is an internal worker hook for
    a detected denial; it is never exposed as a tool argument or page callback.
    External cancellation propagates to the owning worker's cleanup path.
    """
    identity = _author_identity(page.url)
    if not identity:
        return {"status": "error", "stop_reason": "unsupported_author_url", "cards": [],
                "completeness": "partial", "coverage": {"independently_verified_complete": False}}
    state = _State(identity[0], identity[1], identity[2])
    if any(isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high
           for value, low, high in [(max_actions, 1, MAX_ACTIONS), (wait_ms, 100, MAX_WAIT_MS),
                                    (deadline_seconds, 1, AUTHOR_BROWSER_MAX_TIMEOUT_SECONDS)]):
        return state.result("invalid_argument")
    if should_stop is not None and not callable(should_stop):
        return state.result("invalid_argument")
    reason = "action_budget"
    try:
        async with asyncio.timeout(deadline_seconds):
            # Preserve server-rendered cards even if the later application fails.
            await _snapshot(page, state)
            if should_stop and should_stop():
                return state.result("provider_blocked")
            state.stage = "initial_settle"
            await page.wait_for_timeout(wait_ms)
            state.stage = "initial_snapshot"
            await _snapshot(page, state)
            if should_stop and should_stop():
                return state.result("provider_blocked")
            current = _author_identity(page.url)
            if not current[3]:
                target = None
                for url in (state.last_snapshot.get("allbooks_urls") or [])[:30]:
                    candidate = _author_identity(url)
                    if candidate and candidate[1:3] == (state.market, state.author) and candidate[3]:
                        target = url
                        break
                if target:
                    state.actions.append({"kind": "allbooks_navigation"})
                    state.stage = "allbooks_navigation"
                    await page.goto(target, wait_until="domcontentloaded", timeout=30_000)
                    state.stage = "allbooks_snapshot"
                    await _snapshot(page, state)
                    if on_allbooks_loaded is not None and not (should_stop and should_stop()):
                        await on_allbooks_loaded()
                    state.stage = "allbooks_settle"
                    await page.wait_for_timeout(wait_ms)
                    state.stage = "allbooks_snapshot"
                    await _snapshot(page, state)
                else:
                    return state.result("allbooks_link_not_observed")
            no_growth_clicks = 0
            stationary_scrolls = 0
            while len(state.actions) < max_actions:
                if should_stop and should_stop():
                    return state.result("provider_blocked")
                if state.limits.intersection({"card_budget", "card_output_budget", "snapshot_budget"}):
                    return state.result("capture_budget")
                state.stage = "control_scan"
                control, problem = await _more_control(page)
                if problem:
                    state.limits.add(problem)
                    return state.result(problem)
                if control is not None:
                    before = set(state.cards)
                    grew, problem = await _load_more(page, control, state, should_stop)
                    if problem:
                        return state.result(problem)
                    if state.dom_count == 0 and before:
                        return state.result("grid_disappeared")
                    no_growth_clicks = 0 if grew else no_growth_clicks + 1
                    if no_growth_clicks >= 3:
                        return state.result("no_growth")
                    stationary_scrolls = 0
                    continue
                if not state.dom_count:
                    return state.result("grid_disappeared" if state.cards else "no_catalogue_cards")
                before = set(state.cards)
                previous = state.last_snapshot
                state.actions.append({"kind": "scroll", "cards_before": len(before)})
                state.stage = "progressive_scroll"
                await page.evaluate(SCROLL_SCRIPT)
                state.stage = "progressive_settle"
                await page.wait_for_timeout(min(wait_ms, 1000))
                state.stage = "progressive_snapshot"
                await _snapshot(page, state)
                state.actions[-1]["cards_after"] = len(state.cards)
                current = state.last_snapshot
                stationary = (current.get("scroll_y") == previous.get("scroll_y")
                              and current.get("height") == previous.get("height")
                              and set(state.cards) == before)
                stationary_scrolls = stationary_scrolls + 1 if stationary else 0
                if not state.dom_count:
                    return state.result("grid_disappeared")
                if stationary_scrolls >= 3:
                    return state.result("observed_controls_exhausted")
            state.limits.add("action_budget")
    except TimeoutError:
        state.limits.add("time_budget")
        state.interaction_error = {"stage": state.stage, "exception_type": "timeout",
                                   "code": "author_profile_deadline"}
        reason = "time_budget"
    except Exception as exc:
        # Do not expose Playwright diagnostics, page text or query credentials.
        state.interaction_error = _safe_interaction_error(exc, state.stage)
        reason = "page_interaction_error"
    return state.result(reason)
