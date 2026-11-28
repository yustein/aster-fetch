"""Deterministic page fakes exercise catalogue control and evidence boundaries."""

import asyncio
import copy

import pytest

from aster_search import author_profile as profile

AUTHOR = "B07FB92Z7T"
HOME = f"https://www.amazon.com/stores/-/author/{AUTHOR}"
ALLBOOKS = HOME + "/allbooks"
A = "B000000001"
B = "B000000002"
C = "B000000003"


def card(asin=A, *, title="Observed book", links=None, **kwargs):
    return {
        "item_id": f"amzn1.asin.{asin}", "title": title,
        "title_source": "product_grid_title", "primary_url": f"https://www.amazon.com/dp/{asin}",
        "links": links or [{"url": f"https://www.amazon.com/dp/{asin}?ref_=tracking",
                            "text": title, "label": ""}],
        "cover": "https://m.media-amazon.com/images/I/example.jpg?tracking=removed",
        "text": title, **kwargs,
    }


def frame(cards=None, *, more=False, count=259, links=None, **kwargs):
    cards = [card()] if cards is None else cards
    return {
        "snapshot": {"cards": cards, "allbooks_urls": links or [],
                     "displayed_title_counts": [count] if count is not None else [],
                     "dom_card_count": len(cards), "truncated": False,
                     "scroll_y": 1000, "height": 1800, "viewport_height": 800},
        "controls": [{"label": "Show more"}] if more else [], **kwargs,
    }


class FakeControl:
    def __init__(self, page, data):
        self.page = page
        self.data = data

    async def is_visible(self):
        return self.data.get("visible", True)

    async def is_enabled(self):
        return self.data.get("enabled", True)

    async def inner_text(self):
        return self.data["label"]

    async def scroll_into_view_if_needed(self, *, timeout):
        assert 0 < timeout <= profile.CONTROL_ACTION_MS
        self.page.control_events.append("scroll_into_view")
        if self.data.get("scroll_error"):
            raise self.data["scroll_error"]

    async def click(self, *, timeout, trial=False):
        assert 0 < timeout <= profile.CONTROL_ACTION_MS
        self.page.control_events.append("trial" if trial else "click")
        if trial:
            if self.data.get("trial_error"):
                raise self.data["trial_error"]
            return
        self.page.clicks += 1
        self.page.advance("click")
        if self.data.get("click_error"):
            raise self.data["click_error"]


class FakeLocator:
    def __init__(self, page):
        self.page = page

    async def count(self):
        return len(self.page.current["controls"])

    def nth(self, index):
        return FakeControl(self.page, self.page.current["controls"][index])


class FakePage:
    def __init__(self, frames, *, url=ALLBOOKS):
        self.frames = frames
        self.index = 0
        self.url = url
        self.gotos = []
        self.clicks = 0
        self.scrolls = 0
        self.waits = []
        self.evaluations = []
        self.control_events = []
        self.wait_hook = None

    @property
    def current(self):
        return self.frames[self.index]

    def advance(self, kind):
        destination = self.current.get("advance_on_" + kind)
        if destination is not None:
            self.index = destination

    async def goto(self, url, *, wait_until, timeout):
        assert wait_until == "domcontentloaded" and timeout == 30_000
        self.gotos.append(url)
        self.advance("goto")
        self.url = self.current.get("redirect_to", url)

    async def wait_for_timeout(self, ms):
        self.waits.append(ms)
        if self.wait_hook:
            await self.wait_hook()

    def locator(self, selector):
        assert selector == 'button[class*="ShowMoreButton__button"]'
        return FakeLocator(self)

    async def evaluate(self, script, arg=None):
        self.evaluations.append(script)
        if script == profile.SNAPSHOT_SCRIPT:
            assert arg == {"max_cards": profile.MAX_CARDS, "max_links": profile.MAX_LINKS_PER_CARD}
            return copy.deepcopy(self.current["snapshot"])
        if script == profile.PROGRESS_SCRIPT:
            return {"count": self.current["snapshot"]["dom_card_count"],
                    "ids": [c["item_id"] for c in self.current["snapshot"]["cards"]]}
        if script == profile.SCROLL_SCRIPT:
            self.scrolls += 1
            self.advance("scroll")
            return None
        raise AssertionError("Unexpected script")


async def test_observed_allbooks_then_growth_preserves_card_aliases_and_provenance():
    page = FakePage([
        frame([card(A)], links=["https://evil.example/allbooks", ALLBOOKS + "?ref_=observed"],
              advance_on_goto=1),
        frame([card(A)], more=True, advance_on_click=2),
        frame([card(A), card(B)], count=2),
    ], url=HOME + "?private=not-output")
    result = await profile.expand_author_page(page, deadline_seconds=600)
    assert page.gotos == [ALLBOOKS + "?ref_=observed"]
    assert page.clicks == 1
    assert result["observed_card_count"] == 2
    assert result["cards"][0]["primary_asin"] == A
    assert result["cards"][0]["links"][0]["url"] == f"https://www.amazon.com/dp/{A}"
    assert result["cards"][0]["cover"] == "https://m.media-amazon.com/images/I/example.jpg"
    assert result["cards"][0]["source_urls"] == [HOME, ALLBOOKS]
    assert result["cards"][0]["author_association"] == "unverified"
    assert result["stop_reason"] == "observed_controls_exhausted"
    assert result["coverage"]["independently_verified_complete"] is False
    assert "private" not in str(result)


async def test_virtualized_replacement_retains_prior_cards_and_format_links():
    page = FakePage([
        frame([card(A, links=[{"url": f"https://www.amazon.com/dp/{A}", "text": "Title"},
                             {"url": f"https://www.amazon.com/dp/{C}", "text": "Paperback"}])],
              more=True, advance_on_click=1),
        frame([card(B)]),
    ])
    result = await profile.expand_author_page(page)
    assert [c["primary_asin"] for c in result["cards"]] == [A, B]
    assert result["observed_product_asin_count"] == 3
    assert result["final_dom_card_count"] == 1
    assert result["observed_allbooks_card_count"] == 2
    assert result["completeness"] == "partial"


async def test_grid_disappearance_keeps_original_cards_and_displayed_count():
    page = FakePage([
        frame([card(A)], more=True, advance_on_click=1),
        frame([], count=None),
    ])
    result = await profile.expand_author_page(page)
    assert result["stop_reason"] == "grid_disappeared"
    assert result["count_dropped"] is True
    assert result["displayed_title_count"] == 259
    assert result["observed_card_count"] == 1
    assert page.clicks == 1


async def test_worker_denial_hook_stops_without_additional_clicks():
    page = FakePage([frame([card(A)], more=True, advance_on_click=1), frame([], count=None)])
    result = await profile.expand_author_page(page, should_stop=lambda: page.clicks > 0)
    assert result["status"] == "blocked"
    assert result["stop_reason"] == "provider_blocked"
    assert result["displayed_title_count"] == 259
    assert result["observed_card_count"] == 1
    assert page.clicks == 1


async def test_three_no_growth_clicks_stop_without_claiming_exhaustion():
    page = FakePage([frame(more=True)])
    result = await profile.expand_author_page(page)
    assert page.clicks == 3
    assert result["stop_reason"] == "no_growth"
    assert result["coverage"]["independently_verified_complete"] is False


async def test_scroll_readiness_then_one_real_click_with_safe_diagnostics():
    page = FakePage([frame(more=True, advance_on_click=1), frame([card(A), card(B)])])
    result = await profile.expand_author_page(page, max_actions=1)
    assert page.control_events == ["scroll_into_view", "trial", "click"]
    assert profile.CONTROL_SETTLE_MS in page.waits
    action = result["actions"][0]
    assert action["click_attempted"] and action["click_completed"]
    assert action["stage"] == "load_more_complete"
    assert action["click_outcome"] == "growth_observed"
    assert action["cards_after"] == 2
    assert action["elapsed_ms"] >= 0
    assert result["load_more_dispatches"] == 1
    assert result["interaction_error"] is None


@pytest.mark.parametrize("failure, stage, events", [
    ("scroll_error", "load_more_scroll", ["scroll_into_view"]),
    ("trial_error", "load_more_readiness", ["scroll_into_view", "trial"]),
])
async def test_preparation_timeout_never_clicks_or_discloses_diagnostic_text(failure, stage, events):
    private_message = "https://example.invalid/?token=do-not-publish"
    page = FakePage([frame(controls=[{"label": "Show more", failure: TimeoutError(private_message)}])])
    result = await profile.expand_author_page(page)
    assert result["stop_reason"] == "page_interaction_error"
    assert result["interaction_error"] == {
        "stage": stage, "exception_type": "timeout", "code": stage + "_timeout",
    }
    assert page.clicks == 0
    assert page.control_events == events
    assert result["actions"][0]["click_outcome"] == "not_dispatched"
    assert result["actions"][0]["cards_after"] == 1
    assert "token" not in str(result) and "do-not-publish" not in str(result)


async def test_uncertain_click_without_growth_is_not_retried():
    page = FakePage([frame(controls=[{"label": "Show more", "click_error": TimeoutError("private")}])])
    result = await profile.expand_author_page(page)
    assert page.clicks == 1
    assert result["stop_reason"] == "load_more_click_uncertain"
    assert result["observed_card_count"] == 1
    assert result["interaction_error"]["code"] == "load_more_click_timeout"
    assert result["actions"][0]["click_outcome"] == "uncertain"
    assert result["actions"][0]["cards_after"] == 1


async def test_growth_after_click_timeout_is_retained_without_redispatching():
    page = FakePage([
        frame(controls=[{"label": "Show more", "click_error": TimeoutError("private")}], advance_on_click=1),
        frame([card(A), card(B)], more=True, advance_on_click=2),
        frame([card(A), card(B), card(C)]),
    ])
    result = await profile.expand_author_page(page, max_actions=2)
    assert page.clicks == 2
    assert result["observed_card_count"] == 3
    assert result["actions"][0]["click_outcome"] == "growth_observed_after_error"
    assert result["actions"][0]["cards_after"] == 2
    assert result["actions"][1]["cards_before"] == 2
    assert result["actions"][1]["click_completed"] is True
    assert result["interaction_error"] is None


async def test_provider_denial_after_uncertain_click_stops_without_repetition():
    page = FakePage([frame(controls=[{"label": "Show more", "click_error": TimeoutError("private")}])])
    result = await profile.expand_author_page(page, should_stop=lambda: page.clicks > 0)
    assert result["stop_reason"] == "provider_blocked"
    assert page.clicks == 1


def test_playwright_error_classification_is_fixed_and_omits_raw_messages():
    playwright_timeout = type("TimeoutError", (Exception,), {"__module__": "playwright._impl._errors"})
    playwright_closed = type("TargetClosedError", (Exception,), {"__module__": "playwright._impl._errors"})
    assert profile._safe_interaction_error(playwright_timeout("secret"), "load_more_click") == {
        "stage": "load_more_click", "exception_type": "playwright_timeout", "code": "load_more_click_timeout",
    }
    assert profile._safe_interaction_error(playwright_closed("secret"), "load_more_readiness") == {
        "stage": "load_more_readiness", "exception_type": "playwright_target_closed",
        "code": "load_more_readiness_target_closed",
    }


@pytest.mark.parametrize("controls, reason", [
    ([{"label": "Show more"}, {"label": "Load more"}], "ambiguous_load_more"),
    ([{"label": "Show more", "enabled": False}], "load_more_disabled"),
    ([{"label": "Show more"}] * 9, "control_scan_budget"),
])
async def test_ambiguous_disabled_or_excessive_controls_are_not_clicked(controls, reason):
    page = FakePage([frame(controls=controls)])
    result = await profile.expand_author_page(page)
    assert result["stop_reason"] == reason
    assert page.clicks == 0


@pytest.mark.parametrize("label", ["Show more reviews", "Load more products now", "Buy now"])
async def test_only_exact_catalogue_expansion_names_are_eligible(label):
    page = FakePage([frame(controls=[{"label": label}])])
    result = await profile.expand_author_page(page)
    assert page.clicks == 0
    assert result["stop_reason"] == "observed_controls_exhausted"


@pytest.mark.parametrize("url", [
    "https://evil.example/stores/-/author/B07FB92Z7T/allbooks",
    "https://www.amazon.com/stores/-/author/B000000099/allbooks",
    "https://www.amazon.co.uk/stores/-/author/B07FB92Z7T/allbooks",
    "https://www.amazon.com/stores/-/author/B07FB92Z7T/allbooks?authorId=B000000099",
    "https://www.amazon.com/stores/../author/B07FB92Z7T/allbooks",
])
async def test_never_navigates_unrelated_author_marketplace_or_path(url):
    page = FakePage([frame(links=[url])], url=HOME)
    result = await profile.expand_author_page(page)
    assert page.gotos == []
    assert result["stop_reason"] == "allbooks_link_not_observed"


async def test_unexpected_navigation_preserves_prior_evidence_and_stops():
    page = FakePage([
        frame(links=[ALLBOOKS], advance_on_goto=1),
        frame(redirect_to="https://www.amazon.com/stores/-/author/B000000099/allbooks"),
    ], url=HOME)
    result = await profile.expand_author_page(page)
    assert result["stop_reason"] == "page_interaction_error"
    assert result["observed_card_count"] == 1
    assert page.clicks == 0


@pytest.mark.parametrize("kwargs", [
    {"max_actions": 0}, {"max_actions": 41}, {"max_actions": True},
    {"wait_ms": 99}, {"wait_ms": 8001}, {"wait_ms": False},
    {"deadline_seconds": 0}, {"deadline_seconds": 1201}, {"deadline_seconds": 1.5},
    {"should_stop": "untrusted script"},
])
async def test_invalid_budgets_never_interact(kwargs):
    page = FakePage([frame()])
    result = await profile.expand_author_page(page, **kwargs)
    assert result["stop_reason"] == "invalid_argument"
    assert not page.evaluations and not page.gotos and not page.waits


async def test_action_budget_preserves_new_cards_without_overclaiming():
    page = FakePage([frame(more=True, advance_on_click=1), frame([card(A), card(B)], more=True)])
    result = await profile.expand_author_page(page, max_actions=1)
    assert page.clicks == 1
    assert result["stop_reason"] == "action_budget"
    assert result["observed_card_count"] == 2
    assert "action_budget" in result["limits_hit"]


async def test_output_budget_is_explicit(monkeypatch):
    monkeypatch.setattr(profile, "MAX_OUTPUT_CHARS", 100)
    page = FakePage([frame()])
    result = await profile.expand_author_page(page)
    assert result["observed_card_count"] == 0
    assert "card_output_budget" in result["limits_hit"]
    assert result["stop_reason"] == "capture_budget"


async def test_conflicting_card_identity_is_rejected():
    page = FakePage([frame([card(A, primary_url=f"https://www.amazon.com/dp/{B}")])])
    result = await profile.expand_author_page(page)
    assert result["cards"] == []
    assert "unresolved_card_identity" in result["limits_hit"]


async def test_cross_market_links_and_private_covers_are_discarded():
    page = FakePage([frame([card(A, cover="https://127.0.0.1/secret",
                                links=[{"url": f"https://www.amazon.co.uk/dp/{B}"}])])])
    result = await profile.expand_author_page(page)
    assert result["cards"][0]["links"] == []
    assert result["cards"][0]["cover"] is None


async def test_display_count_match_still_never_proves_complete_bibliography():
    page = FakePage([frame(count=1)])
    result = await profile.expand_author_page(page)
    assert result["coverage"]["displayed_count_matched"] is True
    assert result["coverage"]["independently_verified_complete"] is False
    assert result["completeness"] == "partial"


async def test_timeout_retains_initial_evidence():
    page = FakePage([frame()])

    async def slow_wait():
        await asyncio.sleep(5)

    page.wait_hook = slow_wait
    result = await profile.expand_author_page(page, deadline_seconds=1)
    assert result["stop_reason"] == "time_budget"
    assert result["observed_card_count"] == 1


async def test_external_cancellation_propagates_to_worker_cleanup():
    page = FakePage([frame()])
    started = asyncio.Event()

    async def waiting():
        started.set()
        await asyncio.Event().wait()

    page.wait_hook = waiting
    task = asyncio.create_task(profile.expand_author_page(page))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_observed_short_store_path_is_supported():
    short = f"https://www.amazon.com/stores/author/{AUTHOR}/allbooks"
    page = FakePage([
        frame([card(A)], links=[short], advance_on_goto=1),
        frame([card(A), card(B)], count=2),
    ], url=HOME)
    result = await profile.expand_author_page(page)
    assert page.gotos == [short]
    assert result["observed_allbooks_card_count"] == 2


async def test_long_deadline_retains_the_final_three_after_256_cards():
    first = [card(f"B{i:09d}", title=f"Fixture book {i}") for i in range(1, 257)]
    final = [card(f"B{i:09d}", title=f"Fixture book {i}") for i in range(257, 260)]
    page = FakePage([
        frame(first, more=True, advance_on_click=1),
        frame(first + final),
    ])

    result = await profile.expand_author_page(page, deadline_seconds=1200)

    assert result["observed_allbooks_card_count"] == 259
    assert result["coverage"]["displayed_count_matched"] is True
    assert [row["primary_asin"] for row in result["cards"][-3:]] == [
        f"B{i:09d}" for i in range(257, 260)
    ]
    assert page.clicks == 1


@pytest.mark.parametrize("enter_from_home", [True, False])
async def test_allbooks_state_hook_runs_once_on_navigation_and_scopes_format_links(enter_from_home):
    with_sibling = card(A, links=[{"url": f"https://www.amazon.com/dp/{C}"}])
    page = (FakePage([frame([with_sibling], links=[ALLBOOKS], advance_on_goto=1), frame([card(A)])], url=HOME)
            if enter_from_home else FakePage([frame([with_sibling])]))
    observed = []

    async def record_grid():
        observed.append(page.url)

    result = await profile.expand_author_page(page, on_allbooks_loaded=record_grid)
    assert observed == ([ALLBOOKS] if enter_from_home else [])
    sibling = next(link for link in result["cards"][0]["links"] if link["url"].endswith(C))
    assert bool(sibling.get("observed_in_allbooks")) is not enter_from_home
