"""Measure the dashboard and monitor in a real browser, with simulated trial data."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from dashboard_e2e import Dashboard, Page, scaffold, wait_for
from playwright.sync_api import expect
from test_e2e_sessions import choose_rig, fitted, launch, put, setup, switch

from alhazen.cli.monitor_proxy import saved_page
from alhazen.live_monitor.panels import frame_intervals_panel
from alhazen.live_monitor.runtime import page_html

BOXES = """doc => [...(doc ?? document).querySelectorAll('#grid .panel')].map(card => {
    const {x, y, width, height} = card.getBoundingClientRect();
    const footer = card.querySelector('footer');
    const children = [...card.children].filter(n => n.offsetHeight)
        .map(n => n.getBoundingClientRect());
    const before = [...card.children].filter(n => n !== footer && n.offsetHeight).at(-1);
    const drawing = card.querySelector('.plot > svg');
    return {
        title: card.querySelector('h2').textContent,
        empty: card.classList.contains('compact'),
        x, y, width, height,
        gap: footer.offsetHeight &&
            footer.getBoundingClientRect().top - before.getBoundingClientRect().bottom,
        innerGap: Math.max(0, ...children.slice(1).map((rect, i) => rect.top - children[i].bottom)),
        svgGap: drawing && (drawing.parentElement.getBoundingClientRect().bottom -
            drawing.getBoundingClientRect().bottom),
    };
})"""

REWARD_FOOTER = """doc => {
    const card = [...(doc ?? document).querySelectorAll('#grid .panel')].find(
        card => card.querySelector('h2').textContent === 'Reward earned'
    );
    const footer = card.querySelector('footer');
    return {
        footer: footer.getBoundingClientRect().toJSON(),
        boxes: [...footer.querySelectorAll('summary, button')].map(el => {
            const {x, y, right, height} = el.getBoundingClientRect();
            return {x, y: y + height / 2, right};
        }),
    };
}"""


def read_framed_monitor(tab: Any, ready: str, read: str) -> Any:
    return wait_for(
        lambda: tab.evaluate(
            f"""ready => {{
                const monitor = document.querySelector('iframe')?.contentDocument;
                return monitor?.querySelector(ready) ? ({read})(monitor) : null;
            }}""",
            ready,
        ),
        f"framed monitor content matching {ready}",
    )


def assert_card_spacing(cards: list[dict[str, Any]]) -> None:
    assert cards
    assert [c["empty"] for c in cards] == sorted(c["empty"] for c in cards)
    assert all(0 <= c["gap"] < 24 for c in cards), cards
    assert all(c["innerGap"] <= 24 for c in cards), cards
    assert all(c["svgGap"] is None or c["svgGap"] < 2 for c in cards), cards
    for c in cards:
        below = next(
            (other for other in cards if other["x"] == c["x"] and other["y"] > c["y"]), None
        )
        if below:
            assert 0 <= below["y"] - c["y"] - c["height"] <= 24, (c, below)


def assert_reward_footer(layout: dict[str, Any]) -> None:
    footer, boxes = layout["footer"], layout["boxes"]
    assert len(boxes) == 4 and max(b["y"] for b in boxes) - min(b["y"] for b in boxes) < 3, boxes
    assert all(footer["x"] <= b["x"] < b["right"] <= footer["x"] + footer["width"] for b in boxes)


def test_framed_target_map_fits_its_card(page: Page, dashboard: Dashboard) -> None:
    state = {
        "status": "complete",
        "panels": [
            {
                "title": "Validation",
                "section": "Eye tracker",
                "data": {
                    "form": "scatter",
                    "target_map": {
                        "kind": "validation",
                        "eyes": [
                            {
                                "eye": "right",
                                "label": "Right eye",
                                "worst_target": 1,
                                "targets": [
                                    {
                                        "n": 1,
                                        "at": [0, 0],
                                        "state": "collected",
                                        "offset": [0.1, 0.2],
                                        "error_deg": 0.22,
                                    },
                                    {"n": 2, "at": [5, 0], "state": "missing"},
                                ],
                            }
                        ],
                    },
                    "note": "Validation results",
                },
            },
            {"title": "Drift correction", "data": {"form": "empty"}},
        ],
    }
    context = page.page.context
    context.route(
        "**/target-map-frame",
        lambda route: route.fulfill(
            content_type="text/html",
            body='<iframe src="target-map-monitor?framed=1" '
            'style="width:330px;height:1200px"></iframe>',
        ),
    )
    context.route(
        "**/target-map-monitor?*",
        lambda route: route.fulfill(content_type="text/html", body=page_html(json.dumps(state))),
    )
    page.page.goto(f"{dashboard.origin}/target-map-frame")
    frame = page.page.frame_locator("iframe")
    target = frame.locator(".tm-target[data-n='2']")
    target.press("Enter")
    assert "Target 2" in frame.locator(".tm-loupe-head").inner_text()
    bounds = read_framed_monitor(
        page.page,
        ".panel:has(.tm[data-loupe=below]) .tm-loupe",
        """document => {
            const card = document.querySelector('.panel:has(.tm[data-loupe=below])');
            const bottom = selector => card.querySelector(selector).getBoundingClientRect().bottom;
            const top = selector => card.querySelector(selector).getBoundingClientRect().top;
            return {
                loupe: bottom('.tm-loupe'),
                totals: bottom('.tm'),
                note: top('.panel-note'),
                card: card.getBoundingClientRect().bottom,
                following: document.querySelector('.empty-grid .panel').getBoundingClientRect().top,
            };
        }""",
    )
    assert bounds["loupe"] < bounds["totals"] <= bounds["note"] < bounds["card"], bounds
    assert bounds["card"] < bounds["following"], bounds
    assert not page.errors, page.errors


@pytest.mark.parametrize("width", [440, 1650])
def test_framed_procedure_does_not_cover_trial(
    page: Page, dashboard: Dashboard, width: int
) -> None:
    state: dict[str, Any] = {"revision": 1, "status": "running", "has_eye_tracker": True}
    trial = {
        "trial_index": 1,
        "source": "procedure",
        "screen": {"width_dva": 40, "height_dva": 24},
        "procedure": {"id": 1, "targets": [{"n": 1, "at": [0, 10], "state": "active"}]},
    }
    tab = page.page
    tab.set_viewport_size({"width": width + 30, "height": 900})
    context = tab.context
    context.route(
        "**/guide-frame",
        lambda route: route.fulfill(
            content_type="text/html",
            body='<iframe src="guide-monitor?framed=1" '
            f'style="width:{width}px;height:1200px"></iframe>',
        ),
    )
    context.route(
        "**/guide-monitor?*",
        lambda route: route.fulfill(content_type="text/html", body=page_html("null")),
    )

    def monitor_api(route: Any) -> None:
        url = route.request.url
        if "/api/state?" in url:
            route.fulfill(json=state)
        elif "/api/trial?" in url and "&after=0&" in url:
            route.fulfill(json=trial)
        elif "/api/streams?" in url:
            route.fulfill(json={"gaze_traces": False, "camera": False})
        else:
            route.fulfill(status=204)

    context.route("**/api/**", monitor_api)
    tab.goto(f"{dashboard.origin}/guide-frame")
    frame = tab.frame_locator("iframe")
    active_target = frame.locator("#trial-stage .tm-walk[data-state=active]")
    active_target.wait_for()
    idle = read_framed_monitor(
        tab,
        "#trial-stage .tm-walk[data-state=active]",
        """document => ({
            bandHeight: document.querySelector('#guide-band').getBoundingClientRect().height,
            trialY: document.querySelector('#trial-view').getBoundingClientRect().y,
        })""",
    )
    assert idle["bandHeight"] <= 40
    state.update(
        revision=2,
        status="calibrating",
        procedure={
            "kind": "calibration",
            "instruction": "Look at the target. Press SPACE to accept.",
            "step": 1,
            "n": 5,
        },
        calibration_routine={"advance": "manual"},
    )
    frame.locator("#procedure").wait_for()
    frame.locator("#routine").wait_for()
    layout = read_framed_monitor(
        tab,
        "body:has(#routine:not([hidden])) #procedure:not([hidden])",
        """document => {
            const trial = document.querySelector('#trial-view').getBoundingClientRect();
            const gaps = ['procedure', 'routine'].map(id => {
                const b = document.getElementById(id).getBoundingClientRect();
                return Math.max(b.left - trial.right, trial.left - b.right, b.top - trial.bottom,
                    trial.top - b.bottom);
            });
            return {
                gap: Math.min(...gaps),
                bandHeight: document.querySelector('#guide-band').getBoundingClientRect().height,
                trialY: trial.y,
            };
        }""",
    )
    assert layout.pop("gap") >= 0
    if width == 1650:
        assert layout == idle
    frame.locator("#trial-trail").click(trial=True)
    assert active_target.is_visible()
    assert not page.errors, page.errors


@pytest.fixture(scope="session")
def ranged_estimate_project(home: Path) -> Path:
    project = scaffold(home, "ranged_estimate")
    task = project / "src/ranged_estimate/task.py"
    source = task.read_text(encoding="utf-8")
    hook = '    name = "ranged-estimate"\n'
    assert hook in source
    task.write_text(
        source.replace(
            hook,
            hook
            + """
    def trial_timing(self, condition, refresh_rate_hz):
        from alhazen.task.duration import TrialTiming, wait

        return TrialTiming([wait("Fixation", 238, minimum_s=33)])
""",
            1,
        ),
        encoding="utf-8",
    )
    return project


def hold_first_background_poll(page: Page) -> list[Any]:
    tab = page.page
    polled: list[Any] = []
    requests = 0

    def delay_poll(route: Any) -> None:
        nonlocal requests
        requests += 1
        if requests == 2:
            polled.append(route)
        else:
            route.continue_()

    tab.route("**/api/state", delay_poll)
    return polled


def release_background_poll(page: Page, polled: list[Any]) -> None:
    def poll_requested() -> Any:
        if polled:
            return polled.pop(0)
        page.page.wait_for_timeout(50)
        return None

    wait_for(poll_requested, "the dashboard's first background poll").continue_()


def test_subject_section_stays_open_on_first_background_redraw(
    page: Page, dashboard: Dashboard
) -> None:
    tab = page.page
    tab.set_viewport_size({"width": 390, "height": 660})
    tab.goto("about:blank")
    polled = hold_first_background_poll(page)
    project = dashboard.project("audit_scaffold")["id"]
    tab.goto(f"{dashboard.origin}/#/setup?project={project}&mode=test")
    typed = tab.locator("#launch-form details.typed")
    typed.locator("summary").click()
    subject = typed.locator("[name=usubject]")
    subject.wait_for()
    tab.evaluate("""() => {
        document.querySelector('#launch-form details.typed').dataset.beforePoll = 'true';
    }""")

    release_background_poll(page, polled)
    wait_for(
        lambda: tab.evaluate("""() => {
            const typed = document.querySelector('#launch-form details.typed');
            return typed && !typed.dataset.beforePoll;
        }"""),
        "the subject section to be redrawn",
    )
    assert subject.is_visible()


DISPLAY_PROBLEM = "The rig config does not match the fullscreen drawing surface."


@contextmanager
def frequent_launch_redraws(tab: Any) -> Iterator[None]:
    timer = tab.evaluate("""() => new Promise(resolve => {
        const redraw = K.onRefresh.find(refresh => refresh.name === 'launchRow');
        const timer = setInterval(() => {
            redraw();
            resolve(timer);
        }, 4);
    })""")
    try:
        yield
    finally:
        tab.evaluate("timer => clearInterval(timer)", timer)


def blocker_state(tab: Any) -> dict[str, Any]:
    return tab.evaluate("""() => {
        const details = document.querySelector('.launchbar .launch-blocker details');
        const summary = details.querySelector('summary');
        return {open: details.open, focused: summary === document.activeElement,
                reason: summary.textContent, scrollY};
    }""")


def mismatched_display(route: Any, problem: str = DISPLAY_PROBLEM) -> None:
    response = route.fetch()
    data = response.json()
    for rig in data["configs"]:
        rig["display"] = {"surface": [1280, 720], "problem": problem}
    route.fulfill(response=response, json=data)


@pytest.mark.parametrize("state", ["open", "closed", "changed"])
def test_launch_blocker_survives_background_redraw(
    page: Page, dashboard: Dashboard, state: str
) -> None:
    tab = page.page
    tab.set_viewport_size({"width": 2900, "height": 660})
    tab.goto("about:blank")
    polled = hold_first_background_poll(page)
    tab.route("**/api/machine-rigs", lambda route: mismatched_display(route))
    project = dashboard.project("audit_scaffold")["id"]
    tab.goto(f"{dashboard.origin}/#/setup?project={project}&mode=run")
    details = tab.locator(".launch-blocker details")
    summary = details.locator("summary")
    summary.wait_for()
    assert DISPLAY_PROBLEM in summary.inner_text()
    summary.click()
    details.locator("p").wait_for()
    if state == "closed":
        tab.keyboard.press("Enter")
        details.locator("p").wait_for(state="hidden")
    with frequent_launch_redraws(tab):
        assert blocker_state(tab)["focused"]

    scroll_y = tab.evaluate("""() => {
        document.querySelector('#launch-form').dataset.beforePoll = 'true';
        scrollTo(0, 350);
        return scrollY;
    }""")
    assert scroll_y == 350
    new_reason = "The fullscreen display changed."
    if state == "changed":
        tab.evaluate(
            "(reason) => { for (const rig of K.rigs) rig.display.problem = reason; }",
            new_reason,
        )
    release_background_poll(page, polled)
    wait_for(
        lambda: tab.evaluate(
            "() => document.querySelector('#launch-form:not([data-before-poll])') !== null"
        ),
        "the launch form to be redrawn",
    )
    with frequent_launch_redraws(tab):
        blocker = blocker_state(tab)
        assert blocker["open"] == (state == "open")
        assert blocker["focused"]
        assert (new_reason if state == "changed" else DISPLAY_PROBLEM) in blocker["reason"]
    if state != "changed":
        assert blocker["scrollY"] == scroll_y
    else:
        tab.keyboard.press("Enter")
        details.locator("p").wait_for()
        assert details.locator("p").inner_text() == new_reason


@pytest.mark.parametrize(
    ("width", "theme"), [(390, "light"), (390, "dark"), (1010, "light"), (2900, "light")]
)
def test_run_controls_stay_at_the_top(
    page: Page, dashboard: Dashboard, width: int, theme: str, request: pytest.FixtureRequest
) -> None:
    tab = page.page
    tab.set_viewport_size({"width": width, "height": 660})
    problem = DISPLAY_PROBLEM + " Check that the recorded rig dimensions match the current display."
    tab.route("**/api/machine-rigs", lambda route: mismatched_display(route, problem))
    if width == 390:
        project = request.getfixturevalue("ranged_estimate_project")
        if not any(p["name"] == project.name for p in dashboard.get("/api/state")["projects"]):
            dashboard.post("/api/manage/register", {"path": str(project), "python": ""})
        with page.page.expect_response(
            lambda response: (
                response.url.endswith("/api/estimate")
                and response.request.post_data_json.get("mode") == "test"
            )
        ) as asked:
            setup(page, dashboard, "test", project.name)
        put(page, "usubject", "LongSubjectNameForTheNarrowLaunchBar")
        put(page, "uinitials", "AB")
        page.page.locator("#launch-form [name=uinitials]").blur()
        estimate = asked.value.json()
        duration = estimate["headline"]
        assert duration == "67 s – 8 min", estimate
        page.page.get_by_role("button", name=f"Estimate: {duration}", exact=True).wait_for()
        page.page.evaluate("document.documentElement.style.scrollbarGutter = 'stable'")
    else:
        setup(page, dashboard, "run")
    if theme == "dark":
        page.page.evaluate("K.acts['r4-theme']({dataset:{arg:'dark'}})")
        wait_for(
            lambda: tab.evaluate("() => document.documentElement.dataset.theme === 'dark'"),
            "dark theme",
        )
    bar = page.page.locator(".launchbar")
    form = page.page.locator("#launch-form")
    target = form.locator("[name=extra]")
    with frequent_launch_redraws(tab):
        assert tab.evaluate("""() => {
            const bar = document.querySelector('.launchbar');
            const form = document.querySelector('#launch-form');
            return Boolean(bar.compareDocumentPosition(form) & Node.DOCUMENT_POSITION_FOLLOWING);
        }""")
    assert bar.get_by_text("Cannot start.", exact=True).is_visible()
    fix = bar.get_by_role("button", name="Fix", exact=True)
    fix.wait_for()
    assert fix.get_attribute("data-name") == "r4-rig"
    if width == 390:
        page.page.evaluate("scrollTo(0, 450)")
    reason = bar.locator(".launch-blocker summary")
    full_reason = bar.locator(".launch-blocker details p")
    assert not full_reason.is_visible()
    tab.evaluate("() => document.fonts.ready.then(() => true)")
    with frequent_launch_redraws(tab):
        line = tab.evaluate("""() => {
            const line = document.querySelector('.launchbar .launch-blocker summary span');
            return {overflow: getComputedStyle(line).textOverflow,
                    clipped: line.scrollWidth > line.clientWidth};
        }""")
        assert line["overflow"] == "ellipsis"
        if width <= 1010:
            assert line["clipped"]
    reason.click()
    full_reason.wait_for()
    assert full_reason.is_visible()
    assert full_reason.inner_text() in reason.inner_text()
    assert fix.is_visible()
    tab.keyboard.press("Space")
    full_reason.wait_for(state="hidden")
    tab.keyboard.press("Enter")
    full_reason.wait_for()
    tab.keyboard.press("Enter")
    full_reason.wait_for(state="hidden")
    with frequent_launch_redraws(tab):
        wait_for(
            lambda: tab.evaluate("""() => {
                const bar = document.querySelector('.launchbar');
                const padding = getComputedStyle(document.documentElement).scrollPaddingBlockStart;
                return bar && !bar.querySelector('.launch-blocker details[open]') &&
                    parseFloat(padding) === bar.offsetHeight;
            }"""),
            "the collapsed launch bar's scroll clearance",
        )
        tab.evaluate("""() => {
            document.querySelector('#launch-form [name=extra]')
                .scrollIntoView({block: 'start', behavior: 'instant'});
        }""")
        wait_for(lambda: tab.evaluate("() => scrollY > 0"), "the form to scroll")
        selectors = ".est, .simfirst, .go" + (", .launch-blocker button" if width > 390 else "")
        geometry = tab.evaluate(
            """selectors => {
            const bar = document.querySelector('.launchbar');
            const {y, height, bottom, left, right} = bar.getBoundingClientRect();
            const target = document.querySelector('#launch-form [name=extra]');
            const targetTop = target.getBoundingClientRect().top;
            const controls = [...bar.querySelectorAll(selectors)]
                .map(el => el.getBoundingClientRect());
            return {
                y, height, bottom, targetTop, scrollY,
                rows: controls.map(rect => rect.top + rect.height / 2),
                fits: controls.every(rect => rect.left >= left && rect.right <= right),
            };
        }""",
            selectors,
        )
    assert 0 <= geometry["y"] <= 8 and geometry["height"] <= (110 if width == 390 else 62), geometry
    rows = geometry["rows"]
    assert len(rows) == (3 if width == 390 else 4) and max(rows) - min(rows) <= 3, rows
    assert geometry["fits"], geometry
    assert geometry["targetTop"] >= geometry["bottom"] - 1, geometry
    target.focus()
    page.page.keyboard.press("Enter")
    assert not page.page.locator("[data-act=r4-stop]").count()


def test_launch_bar_shows_estimate_refusal_without_fix(page: Page, dashboard: Dashboard) -> None:
    message = "Run mode records real data, but this rig sets `real_data: false`."

    def no_display_problem(route: Any) -> None:
        response = route.fetch()
        data = response.json()
        for rig in data["configs"]:
            rig["display"] = {}
        route.fulfill(response=response, json=data)

    page.page.route("**/api/machine-rigs", no_display_problem)
    page.page.route(
        "**/api/estimate",
        lambda route: route.fulfill(json={"status": "refused", "reason": message}),
    )
    setup(page, dashboard, "run")
    put(page, "usubject", "s01")
    put(page, "uinitials", "AB")

    bar = page.page.locator(".launchbar")
    summary = bar.locator(".launch-blocker summary").filter(has_text=message)
    summary.wait_for()
    assert summary.inner_text() == f"Cannot start. {message}"
    assert bar.get_by_role("button", name="Fix", exact=True).count() == 0
    assert bar.locator("[data-act=r4-start]").is_disabled()


def test_live_frame_drops_and_accuracy_denominators(
    page: Page, dashboard: Dashboard, tmp_path: Path
) -> None:
    tab = page.page

    def estimate(route: Any) -> None:
        response = route.fetch()
        data = response.json()
        if data.get("counts"):
            data["counts"]["trials"] = 3
        route.fulfill(response=response, json=data)

    tab.route("**/api/estimate", estimate)
    pid = setup(page, dashboard, "simulate")
    put(page, "usubject", "framelabels")
    put(page, "uinitials", "AB")
    switch(page, "headless", True)
    tab.set_viewport_size({"width": 390, "height": 900})
    frame_drops = None
    final = {}
    trials = [
        [True, True],
        [True, True],
        [False, True],
        ["", False],
        ["", False],
    ]
    accuracy = {
        "trials": len(trials),
        "completed": 3,
        "success": {"of": 3, "success": 2},
        "outcomes": [
            {"label": "correct", "name": "Correct", "count": 2},
            {"label": "wrong", "name": "Wrong", "count": 1},
            {"label": "fixation_break", "name": "Fixation break", "count": 2},
        ],
    }

    def live_report(route: Any) -> None:
        report = {"available": True, **accuracy}
        if frame_drops is not None:
            report["frame_drops"] = frame_drops
        route.fulfill(json=report)

    def final_report(route: Any) -> None:
        response = route.fetch()
        final.update(response.json())
        route.fulfill(response=response, json={**final, **accuracy})

    def trials_table(route: Any) -> None:
        route.fulfill(json={"columns": ["success", "completed"], "rows": trials})

    tab.route("**/api/runs/*/live", live_report)
    tab.route("**/api/data/final?*", final_report)
    tab.route("**/api/data/table?*kind=trials", trials_table)

    def capture(name: str, selector: str) -> None:
        tab.locator(selector).screenshot(path=tmp_path / f"{name}.png")

    def label_fits(label: str, copies: int) -> bool:
        return tab.evaluate(
            """([label, copies]) => {
                const elements = [...document.querySelectorAll('figcaption, .liveside .k')]
                    .filter(n => n.textContent === label);
                return elements.length === copies && elements.every(el => {
                    const {left, right} = el.getBoundingClientRect();
                    return left >= 0 && right <= innerWidth && el.scrollWidth <= el.clientWidth;
                });
            }""",
            [label, copies],
        )

    launch_id = launch(page, dashboard)["id"]
    tab.evaluate("route => { location.hash = route }", f"#/live?project={pid}")
    counts = tab.locator(".liveside .counts")
    drops = counts.locator('[data-live="drops"]')
    label = "Correct (2 of 3 completed trials)"
    correct = tab.get_by_role("img", name=f"{label}: 67%")
    expect(correct).to_be_visible()
    expect(counts.get_by_text(label, exact=True)).to_be_visible()
    expect(counts.locator('[data-live="trials-n"]')).to_have_text("3 of 3")
    expect(tab.locator('[data-live="outcomes"]')).to_have_text(
        "Correct 2 · Wrong 1 · Fixation break 2"
    )
    expect(drops).to_have_text("–")
    capture("live-missing-drops", ".liveside")
    frame_drops = 0
    expect(drops).to_have_text("0")
    capture("live-zero-drops", ".liveside")
    frame_drops = 6
    expect(drops).to_have_text("6")
    capture("live-changing-drops", ".liveside")
    assert label_fits(label, 2)

    assert dashboard.wait_run(launch_id, 90)["status"] == "completed"
    wait_for(
        lambda: tab.evaluate("true") and isinstance(final.get("frame_drops"), int),
        "the saved monitor's measured frame count",
    )
    expect(drops).to_have_text(str(final["frame_drops"]))

    tab.evaluate("route => { location.hash = route }", f"#/results?project={pid}")
    expect(tab.get_by_role("img", name="Correct (2 of 5 trial attempts): 40%")).to_be_visible()
    drop_dial = tab.get_by_role("img", name="Dropped frames (", exact=False)
    expect(drop_dial.locator("text")).to_have_text(str(final["frame_drops"]))
    assert label_fits("Correct (2 of 5 trial attempts)", 1)
    capture("results-trial-attempts", ".results .dials")
    tab.set_viewport_size({"width": 1440, "height": 900})
    capture("results-trial-attempts-wide", ".results .dials")


def test_finished_frame_drops_without_a_live_monitor(
    page: Page, dashboard: Dashboard, experiment: Path, request: pytest.FixtureRequest
) -> None:
    rig = fitted(dashboard, "no-live-monitor", live_monitor={"enabled": False})
    rig_id = dashboard.rig(rig)["id"]
    request.addfinalizer(lambda: dashboard.post("/api/machine-rigs/delete", {"id": rig_id}))
    pid = setup(page, dashboard, "simulate")
    choose_rig(page, rig)
    put(page, "usubject", "framedropsnomonitor")
    put(page, "uinitials", "AB")
    switch(page, "headless", True)
    run = launch(page, dashboard)
    finished = dashboard.wait_run(run["id"], 90)
    assert finished["status"] == "completed"
    folder = next((experiment / "data-rehearsal").rglob("sub-framedropsnomonitor/ses-*/run-*"))
    assert not (folder / "figures/live_monitor.html").exists()

    page.open(f"#/results?project={pid}")
    dial = page.page.get_by_role("img", name="Dropped frames (", exact=False).locator("text")
    expect(dial).to_have_text(re.compile(r"^\d+$"))
    count = dial.text_content()

    page.open(f"#/live?project={pid}")
    drops = page.page.locator('[data-live="drops"]')
    expect(drops).to_have_text(count)
    page.go(f"#/results?project={pid}")
    expect(dial).to_have_text(count)
    returned = page.page.evaluate(
        """route => {
            history.pushState(null, '', route);
            window.dispatchEvent(new HashChangeEvent('hashchange'));
            return document.querySelector('[data-live="drops"]').textContent;
        }""",
        f"#/live?project={pid}",
    )
    assert returned == count


def test_simulated_monitor_cards_stay_put_and_fill_their_room(
    page: Page, dashboard: Dashboard, experiment: Path
) -> None:
    pid = setup(page, dashboard, "simulate")
    put(page, "usubject", "widelayout")
    put(page, "uinitials", "AB")
    switch(page, "headless", True)
    context = page.page.context
    promoted = "Performance"

    def delay_first_chart(route: Any) -> None:
        response = route.fetch()
        if response.status != 200:
            route.fulfill(response=response)
            return
        snapshot = response.json()
        if snapshot["n_trials"] <= 1:
            for panel in snapshot["panels"]:
                if panel["title"] == promoted:
                    panel["data"] = {"form": "empty", "message": "No data yet"}
        route.fulfill(response=response, json=snapshot)

    context.route("**/monitor/api/state?*", delay_first_chart)
    captures: dict[int, list[dict[str, Any]]] = {}
    layout: dict[int, dict[str, Any]] = {}

    def record(n: int, boxes: list[dict[str, Any]], regions: dict[str, Any]) -> None:
        captures.setdefault(n, boxes)
        layout.setdefault(n, regions)

    context.expose_function("recordWideCards", record)
    context.add_init_script(rf"""addEventListener('DOMContentLoaded', () => {{
        const grid = document.getElementById('grid'), counts = document.getElementById('counts');
        if (!grid || !counts) return;
        const boxes = {BOXES};
        new MutationObserver(() => {{
            const n = Number(counts.textContent.match(/^(\d+) trials/)?.[1]);
            if (!n || !grid.children.length) return;
            const regions = Object.fromEntries([...document.querySelectorAll(
                '#guide-band, #trial-view, #trial-stage, .trial-under, .trial-controls'
            )].map(el => [el.id || el.className, el.offsetHeight]));
            regions.procedure = !document.getElementById('procedure').hidden;
            window.recordWideCards(n, boxes(), {{...regions, innerHeight, scrollY}});
        }}).observe(grid, {{childList:true}});
    }});""")
    tab = page.page
    tab.set_viewport_size({"width": 1010, "height": 900})
    run_id = launch(page, dashboard)["id"]
    try:
        tab.locator("[data-act=r4-stop]").wait_for()
        tab.evaluate("route => { location.hash = route }", f"#/live?project={pid}")
        tab.frame_locator(".monpane iframe").locator(".panel h2").first.wait_for()

        def finished() -> dict[str, Any] | None:
            tab.wait_for_timeout(100)
            detail = dashboard.get(f"/api/runs/{run_id}")
            return detail if detail["status"] not in ("running", "starting", "stopping") else None

        done = wait_for(finished, "the simulated run to end", 90)
        assert done["status"] == "completed", done["log"][-1500:]
    finally:
        if dashboard.get(f"/api/runs/{run_id}")["status"] in ("running", "starting"):
            dashboard.post("/api/stop", {"id": run_id})
            dashboard.wait_run(run_id)

    folder = next((experiment / "data-rehearsal").rglob("sub-widelayout/ses-*/run-*"))
    state = json.loads((folder / "figures/live_monitor_state.json").read_text(encoding="utf-8"))
    assert not page.errors, page.errors
    last = state["n_trials"]
    assert last > 1 and 1 in captures and last in captures, (last, sorted(captures))

    def places(cards: list[dict[str, Any]]) -> dict[str, tuple[float, float, float]]:
        return {c["title"]: (c["x"], c["y"], c["width"]) for c in cards if not c["empty"]}

    first = places(captures[1])
    for n, cards in captures.items():
        assert {title: places(cards).get(title) for title in first} == first, (n, layout)
        assert_card_spacing(cards)
    assert first and promoted not in first and promoted in places(captures[last])
    assert list(places(captures[last])).index(promoted) >= len(first)
    assert not layout[1]["procedure"] and not layout[last]["procedure"]
    assert layout[1]["guide-band"] == layout[last]["guide-band"] <= 40

    state.pop("calibration_routine", None)
    histogram = next(p for p in state["panels"] if p["title"] == "Frame intervals")
    reward = next(p for p in state["panels"] if p["title"] == "Reward earned")
    if reward["data"]["form"] == "empty":
        reward["data"] = {
            "form": "line",
            "series": [{"name": "reward delivered", "points": [[i, i * 0.3] for i in range(22)]}],
        }

    def saved_with_timing(longest: float) -> str:
        histogram.update(
            frame_intervals_panel([1 / 60] * 378 + [0.025] * 41 + [longest], 1 / 60, 0.020)
        )
        histogram["section"] = "Behaviour"
        old_page = f"<script>const STATIC_STATE = {json.dumps(state)};</script>"
        rebuilt = saved_page(old_page)
        assert rebuilt is not None and '"section": "Behavior"' in rebuilt
        return rebuilt

    saved_layouts = {1010: saved_with_timing(0.025), 2900: saved_with_timing(0.050)}

    def serve_saved(route: Any) -> None:
        width = saved.viewport_size["width"]
        route.fulfill(content_type="text/html", body=saved_layouts[width])

    context.route("**/wide-saved*", serve_saved)
    context.route(
        "**/wide-frame",
        lambda route: route.fulfill(
            content_type="text/html",
            body="<style>body{margin:0}iframe{display:block;width:100%;height:3000px;border:0}</style>"
            '<iframe src="wide-saved?framed=1"></iframe>',
        ),
    )
    saved = context.new_page()
    try:
        for width, columns in ((1010, 3), (2900, 5)):
            saved.set_viewport_size({"width": width, "height": 900})
            saved.goto(f"{dashboard.origin}/wide-frame")
            frame = saved.frame_locator("iframe")
            cards = read_framed_monitor(saved, "#grid .panel", BOXES)
            assert len({c["x"] for c in cards if c["y"] == cards[0]["y"]}) >= columns
            assert all(c["width"] <= 560 for c in cards), cards
            assert_card_spacing(cards)
            assert_reward_footer(read_framed_monitor(saved, "#grid .panel", REWARD_FOOTER))
            note = frame.locator(".panel-note[data-status=critical]").filter(
                has_text="42 dropped frames"
            )
            summary = note.locator("summary")
            assert summary.is_visible() and summary.inner_text() == "Warning: 42 dropped frames"
            summary.press("Enter")
            full_note = note.locator(".note-full")
            assert full_note.is_visible()
            assert ("1 frame longer than 2.5 periods" in full_note.inner_text()) == (width == 2900)
            summary.click()
            assert full_note.is_hidden()
        for width in (1010, 2900):
            saved.set_viewport_size({"width": width, "height": 900})
            saved.goto(f"{dashboard.origin}/wide-saved")
            grid = saved.locator("#grid")
            grid.locator(".panel").first.wait_for()
            cards = saved.evaluate(BOXES)
            assert all(c["width"] <= 560 for c in cards)
            assert_card_spacing(cards)
            assert_reward_footer(saved.evaluate(REWARD_FOOTER))
    finally:
        saved.close()
