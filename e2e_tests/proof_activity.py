"""Record the activity page's proof video, asserting each result as it goes.

Start the server on the development week's database (see src/velib/web/README.md), then:
    uv run --project e2e_tests python e2e_tests/proof_activity.py --url http://127.0.0.1:8000 --out <dir>/proof.mp4

Needs Google Chrome and Playwright's ffmpeg (`playwright install ffmpeg`).
Exits non-zero if any assertion fails; the partial video is still saved.
"""

import argparse
import logging
import re
import shutil
import subprocess
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import playwright.sync_api

WIDTH, HEIGHT = 1440, 900
logger = logging.getLogger(__name__)


class Proof:
    """Thin helpers that keep the recording readable."""

    def __init__(self, page: playwright.sync_api.Page) -> None:
        self.page = page

    def chapter(self, title: str, description: str | None = None, seconds: float = 2.5) -> None:
        """Show a caption card before the next step, and wait while it shows."""
        self.page.screencast.show_chapter(title, description=description, duration=seconds * 1000)
        self.page.wait_for_timeout(seconds * 1000 + 200)

    def type_into(self, label: str, text: str) -> None:
        """Type visibly into the field with this accessible label."""
        field = self.page.get_by_label(label)
        field.click()
        field.press_sequentially(text, delay=60)
        self.page.wait_for_timeout(800)

    def hold(self, seconds: float = 3) -> None:
        """Pause so the viewer can read the result."""
        self.page.wait_for_timeout(seconds * 1000)


expect = playwright.sync_api.expect


def flow(page: playwright.sync_api.Page, proof: Proof, url: str) -> None:
    """The operator's hour view, then the engineer's trace, on the real development week's database."""
    page.goto(f"{url}/?source=development")
    expect(page.get_by_role("heading", level=1)).to_contain_text("in Paris")
    proof.chapter("The hour view", "It opens on the runs made most recently")
    sets = page.request.get(f"{url}/api/sources/development/overview").json()["run_sets"]
    proof.hold()

    proof.chapter("Every set of runs, newest first", "Named by when it ran and what it covers")
    page.get_by_role("button", name=re.compile("^Run set: ")).click()
    choices = page.get_by_role("list", name="Run sets").get_by_role("button")
    expect(choices.first).to_have_attribute("aria-current", "true")
    proof.hold(3)
    index = next(i for i, s in enumerate(sets) if s["label"] == "dev-job-check")
    choices.nth(index).click()
    expect(page.get_by_role("heading", level=1)).to_contain_text("Friday 4 December, 10:00")
    proof.hold(2)

    proof.chapter("Step back one hour", "With the arrow under the headline")
    page.get_by_role("button", name="Previous hour").click()
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_contain_text("09:00")
    card = page.get_by_role("article", name="Francoeur - Marcadet")
    expect(card).to_contain_text("Most urgent")
    expect(card).to_contain_text("Add 4 bikes now")
    proof.hold(3)

    proof.chapter("A card and its dot light up together")
    page.get_by_role("article", name="Danton - Serpente").hover()
    expect(page.get_by_role("article", name="Danton - Serpente")).to_have_attribute(
        "data-hot", "true"
    )
    proof.hold(2)
    page.get_by_role("article", name="Place des Abbesses").get_by_role(
        "button", name="Show more"
    ).click()
    proof.hold(3)

    proof.chapter("A card with a report is marked by its name")
    expect(
        page.get_by_role("article", name="Marché Saint-Germain").get_by_text(
            "Unusual trips: Nothing found +1", exact=True
        )
    ).to_be_visible()
    proof.hold(3)

    proof.chapter("A quiet anomaly is named under the map", "A click opens its trace")
    page.get_by_role(
        "button", name="Anomaly checked at Vigée-Lebrun - Anselme Payen, nothing to act on"
    ).click()
    expect(
        page.get_by_role("dialog").get_by_role("heading", name="Vigée-Lebrun - Anselme Payen")
    ).to_be_visible()
    proof.hold(2)
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_be_hidden()

    proof.chapter("An hour these runs didn't cover", "Said plainly, nothing filled in")
    page.keyboard.press("ArrowLeft")
    page.keyboard.press("ArrowLeft")
    expect(heading).to_contain_text("07:00")
    expect(page.get_by_text("These runs didn't cover this hour.")).to_be_visible()
    proof.hold(2)
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    expect(heading).to_contain_text("09:00")
    trace_view(page, proof)


def trace_view(page: playwright.sync_api.Page, proof: Proof) -> None:
    """The engineer's view of one run, then the live database's honest empty state."""
    proof.chapter(
        "A citation opens the trace", "For the engineer: here the agent changed code's move"
    )
    card = page.get_by_role("article", name="Place des Abbesses")
    card.get_by_role("link", name="w4").first.click()
    panel = page.get_by_role("dialog")
    detail = panel.get_by_role("region", name="Step detail")
    expect(detail.get_by_role("heading", level=3)).to_contain_text("Final answer")
    expect(panel.get_by_text("mistral-large-4-0")).to_be_visible()
    expect(detail.get_by_role("button", name=re.compile(r"\bw4\b"))).to_have_attribute(
        "aria-expanded", "true"
    )
    proof.hold(4)

    proof.chapter("The answer against code's proposal")
    detail.evaluate("node => node.scrollTo({top: 0, behavior: 'smooth'})")
    expect(detail.get_by_text("Code's proposal", exact=True)).to_be_visible()
    proof.hold(4)

    steps = panel.get_by_role("navigation", name="Steps of the run")
    proof.chapter("A failed call stands out", "Its error first")
    steps.get_by_role("button", name=re.compile("query_data, failed")).first.click()
    expect(detail.get_by_text(re.compile("does not exist")).first).to_be_visible()
    proof.hold(3)

    proof.chapter("Thinking, then a query and its rows", "Up and down walk the steps")
    page.keyboard.press("ArrowUp")
    expect(detail.get_by_role("heading", level=3)).to_have_text("Thinking")
    proof.hold(2)
    with_rows = re.compile(r"query_data \[q\d+\]\s*[1-9]\d* rows?")
    steps.get_by_role("button", name=with_rows).first.click()
    expect(detail.get_by_role("table")).to_be_visible()
    proof.hold(3)

    proof.chapter("A web search and its pages")
    steps.get_by_role("button", name=re.compile(r"web_search \[w\d+")).first.click()
    expect(detail.get_by_role("link").first).to_be_visible()
    proof.hold(3)

    proof.chapter("The same station's next run", "Right arrow, same step")
    page.keyboard.press("ArrowRight")
    expect(panel.get_by_text("10:00 in Paris")).to_be_visible()
    proof.hold(3)

    proof.chapter("Close the trace", "Escape")
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()

    answers(page, proof, page.url.split("/?")[0])

    proof.chapter("The live database", "Not reachable from here, said plainly")
    page.get_by_role("button", name="Live", exact=True).click()
    expect(page.get_by_role("status")).to_contain_text(re.compile("live database", re.IGNORECASE))
    proof.hold(3)


def answers(page: playwright.sync_api.Page, proof: Proof, url: str) -> None:
    """A keep and a refused answer, from the newest set holding both under today's rules."""
    label = "trace-read-b"
    keep, refused = None, None
    overview = page.request.get(f"{url}/api/sources/development/overview").json()
    run_set = next(s for s in overview["run_sets"] if s["label"] == label)
    for mark in run_set["hours"]:
        hour = page.request.get(
            f"{url}/api/sources/development/hours/{mark['clock']}?label={label}"
        ).json()
        for station in hour["stations"]:
            run = (station["decision"] or {}).get("agent_run_id")
            if not run:
                continue
            trace = page.request.get(f"{url}/api/sources/development/runs/{run}").json()
            move = (trace["proposal"] or {}).get("move") or {}
            if (
                keep is None
                and station["decision"]["decision"] == "keep"
                and move.get("bikes_needed")
            ):
                keep = f"hour={mark['clock']}&run={run}&step=answer"
            calls = [c for step in trace["steps"] for c in step.get("tools", [])]
            bad = next((c for c in calls if c["answer"] and not c["ok"]), None)
            if refused is None and bad:
                refused = f"hour={mark['clock']}&run={run}&step=call-{bad['seq']}"
    if keep is None or refused is None:
        raise SystemExit(f"{label} needs a keep of a real move and a refused answer")
    detail = page.get_by_role("dialog").get_by_role("region", name="Step detail")

    proof.chapter("A keep shows code's move, kept", "Never the empty answer a keep is sent with")
    page.goto(f"{url}/?source=development&label={label}&{keep}")
    expect(detail.get_by_text("Code's proposal, kept", exact=True)).to_be_visible()
    proof.hold(4)

    proof.chapter("A refused answer reads like the final one", "The refusal on top")
    page.goto(f"{url}/?source=development&label={label}&{refused}")
    expect(detail.get_by_text(re.compile("^Refused: "))).to_be_visible()
    proof.hold(4)
    detail.get_by_text("Agent note for itself in the next run").scroll_into_view_if_needed()
    proof.hold(3)
    page.keyboard.press("Escape")


@contextmanager
def recording(out_mp4: Path, headless: bool) -> Generator[tuple[playwright.sync_api.Page, Proof]]:
    """Open Chrome recording a video; on exit, save it as an MP4 at `out_mp4`."""
    webm = out_mp4.with_suffix(".webm")
    with playwright.sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=headless, slow_mo=250)
        page = browser.new_page(viewport={"width": WIDTH, "height": HEIGHT})
        try:
            with (
                page.screencast.start(path=webm, size={"width": WIDTH, "height": HEIGHT}),
                page.screencast.show_actions(
                    cursor="pointer", duration=1200, position="bottom-right"
                ),
            ):
                yield page, Proof(page)
        finally:
            browser.close()
            export(webm, out_mp4)


def export(webm: Path, out_mp4: Path) -> None:
    """Convert to a widely playable MP4 and save review frames next to it."""
    if not webm.exists():
        return
    executable = shutil.which("ffmpeg")
    if executable is None:
        raise SystemExit("ffmpeg is missing. Install it with: brew install ffmpeg")
    ffmpeg = [executable, "-nostdin", "-v", "error", "-y"]
    subprocess.run(
        [
            *ffmpeg,
            "-i",
            webm,
            "-c:v",
            "libx264",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            out_mp4,
        ],
        check=True,
    )
    frames = out_mp4.parent / f"{out_mp4.stem}-frames"
    frames.mkdir(exist_ok=True)
    subprocess.run(
        [*ffmpeg, "-i", out_mp4, "-vf", "fps=1/2", frames / "frame-%03d.png"], check=True
    )
    subprocess.run(
        [*ffmpeg, "-sseof", "-0.5", "-i", out_mp4, "-frames:v", "1", frames / "last.png"],
        check=True,
    )
    webm.unlink()
    logger.info("Video: %s", out_mp4)
    logger.info("Frames to review: %s", frames)


def main() -> None:
    """Record the flow; exit non-zero if any of its checks failed."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://localhost:5173")
    parser.add_argument("--out", type=Path, required=True, help="Output .mp4 path")
    parser.add_argument("--headed", action="store_true", help="Show the browser window")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with recording(args.out.resolve(), headless=not args.headed) as (page, proof):
        flow(page, proof, args.url)


if __name__ == "__main__":
    main()
