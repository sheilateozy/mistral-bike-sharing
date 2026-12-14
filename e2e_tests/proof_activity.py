"""Record the activity page's proof video, asserting each result as it goes.

Start the server on the scratch database (see src/velib/web/README.md), then:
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
    """The operator's hour view, then the engineer's trace, on the real scratch database."""
    page.goto(f"{url}/?source=scratch")
    expect(page.get_by_role("heading", level=1)).to_contain_text("in Paris")
    proof.chapter("The hour view", "It opens on the runs made most recently, marked Replay")
    picker = page.get_by_role("combobox", name="Runs to show")
    expect(picker.get_by_role("option").first).to_contain_text("trace-read-a")
    expect(page.get_by_text("Replay", exact=True)).to_be_visible()
    proof.hold()

    proof.chapter("Pick another set of runs", "The replay dev-job-check, run on 4 December")
    picker.select_option(label="Replay dev-job-check (3 hours)")
    expect(page.get_by_role("heading", level=1)).to_contain_text("Friday 4 December, 10:00")
    proof.hold(2)

    proof.chapter("Step back one hour", "With the arrow at the bottom right")
    page.get_by_role("button", name="Previous hour").click()
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_contain_text("09:00")
    card = page.get_by_role("article", name="Francoeur - Marcadet")
    expect(card).to_contain_text("Most urgent station this hour")
    expect(card).to_contain_text("Add 4 bikes now")
    proof.hold(4)

    proof.chapter("Quiet anomalies sit behind a count")
    page.get_by_role("button", name=re.compile("anomal(y|ies) checked")).click()
    expect(page.get_by_text(re.compile("Anomaly checked, nothing to act on"))).to_be_visible()
    proof.hold(2)

    proof.chapter("An hour the replay didn't cover", "Said plainly, nothing filled in")
    page.keyboard.press("ArrowLeft")
    page.keyboard.press("ArrowLeft")
    expect(heading).to_contain_text("07:00")
    expect(page.get_by_text(re.compile("This replay didn't cover this hour"))).to_be_visible()
    proof.hold(2)
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    expect(heading).to_contain_text("09:00")
    trace_view(page, proof)


def trace_view(page: playwright.sync_api.Page, proof: Proof) -> None:
    """The engineer's view of one run, then the live database's honest empty state."""
    proof.chapter("Open a trace", "For the engineer: here the agent changed code's move")
    page.get_by_role("article", name="Place des Abbesses").get_by_role(
        "button", name=re.compile("Open trace")
    ).click()
    panel = page.get_by_role("dialog")
    expect(panel.get_by_text("Changed code's move").first).to_be_visible()
    expect(panel.get_by_text("mistral-large-4-0")).to_be_visible()
    proof.hold(3)

    detail = panel.get_by_role("region", name="Step detail")
    proof.chapter("Settings and tool definitions")
    panel.get_by_role("button", name=re.compile("Settings and tools")).click()
    expect(detail).to_contain_text("Reasoning effort")
    proof.hold(3)

    proof.chapter("A query and its rows")
    panel.get_by_role("button", name=re.compile(r"query_data, q\d+")).first.click()
    expect(detail).to_contain_text("Objective")
    proof.hold(3)

    proof.chapter("A web search and its pages")
    panel.get_by_role("button", name=re.compile(r"web_search, w\d+")).first.click()
    expect(detail).to_contain_text("Objective")
    proof.hold(3)

    proof.chapter("The saved decision", "Each citation opens the call behind it")
    panel.get_by_role("button", name=re.compile("Saved decision")).click()
    citation = detail.get_by_role("link", name=re.compile(r"^q\d+$")).first
    expect(citation).to_be_visible()
    proof.hold(2)
    citation.click()
    expect(page).to_have_url(re.compile("step=call-"))
    expect(detail.get_by_role("table")).to_be_visible()
    proof.hold(3)

    proof.chapter("Close the trace", "Escape")
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()

    proof.chapter("The live database", "No agent hours yet, said plainly")
    page.get_by_role("button", name=re.compile("live database", re.IGNORECASE)).click()
    expect(page.get_by_role("status")).to_contain_text(re.compile("live database", re.IGNORECASE))
    proof.hold(3)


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
