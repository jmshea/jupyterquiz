"""Offline browser regression for MathJax rendering in quizzes.

Install IPython and Playwright, then provision local MathJax distributions:
    npm install --ignore-scripts mathjax2@npm:mathjax@2.7.9 \
        mathjax3@npm:mathjax@3.2.2 mathjax4@npm:mathjax@4.0.0

Set JUPYTERQUIZ_MATHJAX_DIR to the resulting node_modules directory.
Run: python -m unittest discover -s tests -p test_mathjax_rendering.py
"""
import importlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

try:
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright
except ImportError:
    sync_playwright = None


MATHJAX_DIR = os.environ.get("JUPYTERQUIZ_MATHJAX_DIR")
QUIZ = [
    {
        "type": "multiple_choice",
        "question": "Select the result of $2+2$.",
        "answers": [
            {"answer": "$4$", "correct": True, "feedback": "Yes: $2+2=4$."},
            {"answer": "$5$", "correct": False, "feedback": "No: $2+2=4$."},
        ],
    },
    {
        "type": "numeric",
        "question": "Calculate $3+1$.",
        "answers": [
            {"value": 4, "correct": True, "feedback": "Yes: $3+1=4$."},
        ],
    },
    {
        "type": "string",
        "question": "Type the word for $1+1$.",
        "answers": [
            {"answer": "two", "correct": True, "feedback": "Yes: $1+1=2$."},
        ],
    },
]


@unittest.skipUnless(sync_playwright and MATHJAX_DIR, "Local browser and MathJax required")
class MathJaxRenderingTest(unittest.TestCase):
    def test_mathjax_initial_and_feedback(self):
        display_module = importlib.import_module("jupyterquiz.dynamic.display")
        with patch.object(display_module, "display") as display:
            display_module.display_quiz(QUIZ, shuffle_answers=False)
        html, javascript = [call.args[0].data for call in display.call_args_list]
        directory = Path(MATHJAX_DIR).resolve()

        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as playwright:
            launch = {}
            executable = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE")
            if executable:
                launch["executable_path"] = executable
            browser = playwright.chromium.launch(
                args=["--allow-file-access-from-files"], **launch
            )
            try:
                for major, late in ((2, False), (3, False), (4, False), (4, True)):
                    with self.subTest(major=major, late=late, stage="library"):
                        self._run_version(
                            browser, directory, Path(tmp), major, html, javascript, late
                        )
            finally:
                browser.close()

    def _assert_rendered(self, locator):
        try:
            locator.first.wait_for(state="attached", timeout=3000)
        except PlaywrightTimeoutError:
            self.fail("The formula was not rendered.")

    def _run_version(self, browser, directory, tmp, major, html, javascript, late):
        if major == 2:
            library = (directory / "mathjax2" / "MathJax.js").as_uri()
            script = (
                '<script type="text/x-mathjax-config">'
                "MathJax.Hub.Config({skipStartupTypeset:true,showMathMenu:false});"
                f'</script><script src="{library}?config=TeX-AMS_SVG"></script>'
            )
            rendered = ".MathJax_SVG"
        else:
            library = directory / f"mathjax{major}"
            library = library / ("es5/tex-svg.js" if major == 3 else "tex-svg.js")
            config = {"startup": {"typeset": False},
                      "options": {"enableMenu": False},
                      "svg": {"fontCache": "none"}}
            if major == 4:
                config["options"].update({"enableSpeech": False, "enableExplorer": False})
                config["loader"] = {"paths": {
                    "mathjax-newcm": (directory / "@mathjax/mathjax-newcm-font").as_uri()
                }}
            script = f"<script>window.MathJax = {json.dumps(config)};</script>"
            if not late:
                script += f'<script src="{library.as_uri()}"></script>'
            rendered = "mjx-container"
        file = tmp / f"mathjax{major}-{late}.html"
        file.write_text(
            "<!doctype html><meta charset='utf-8'>" + script
            + "<body><p id='probe'>\\(1+2\\)</p>" + html + "</div>",
            encoding="utf-8",
        )
        context = browser.new_context(offline=True)
        blocked = []
        def route_request(route):
            if route.request.url.startswith(("file:", "data:")):
                route.continue_()
            else:
                blocked.append(route.request.url)
                route.abort()
        context.route("**/*", route_request)
        try:
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            page.goto(file.as_uri())
            if late:
                # A quiz can be created while the MathJax global is still config-only.
                page.add_script_tag(content=javascript)
                page.add_script_tag(url=library.as_uri())
            if major == 2:
                page.wait_for_function("() => !!(window.MathJax && MathJax.Hub)")
                page.evaluate(
                    "() => new Promise(resolve => MathJax.Hub.Queue("
                    "['Typeset', MathJax.Hub, 'probe'], resolve))"
                )
            else:
                page.wait_for_function("() => !!(window.MathJax && MathJax.startup && MathJax.startup.promise)")
                page.evaluate("() => MathJax.startup.promise")
                page.evaluate("() => MathJax.typesetPromise([document.getElementById('probe')])")
            self.assertGreater(page.locator(f"#probe {rendered}").count(), 0,
                               "The local MathJax fixture itself must be functional.")

            if not late:
                page.add_script_tag(content=javascript)
            quiz = page.locator(".Quiz")
            quiz.nth(2).wait_for()

            for index in range(3):
                with self.subTest(major=major, late=late, stage=f"initial-{index}"):
                    self._assert_rendered(quiz.nth(index).locator(rendered))

            quiz.nth(0).locator("label.MCButton").first.click()
            quiz.nth(1).locator("input.Input-text").fill("4")
            quiz.nth(1).locator("input.Input-text").press("Enter")
            quiz.nth(2).locator("input.Input-text").fill("two")
            quiz.nth(2).locator("input.Input-text").press("Enter")

            for index in range(3):
                with self.subTest(major=major, late=late, stage=f"feedback-{index}"):
                    feedback = quiz.nth(index).locator(".Feedback")
                    self.assertIn("correct", feedback.get_attribute("class").split())
                    self._assert_rendered(feedback.locator(rendered))

            # Feedback replacement must still render math for a new answer.
            quiz.nth(0).locator("label.MCButton").nth(1).click()
            with self.subTest(major=major, late=late, stage="replacement-feedback"):
                feedback = quiz.nth(0).locator(".Feedback")
                self.assertIn("incorrect", feedback.get_attribute("class").split())
                self._assert_rendered(feedback.locator(rendered))
            self.assertEqual(errors, [])
            self.assertEqual(blocked, [])
        finally:
            context.close()
