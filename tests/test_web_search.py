import unittest
from unittest.mock import patch

from backend.tool_executor import MCPToolExecutor


class FakeResponse:
    def __init__(self, body):
        self.body = body.encode("utf-8") if isinstance(body, str) else body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _limit=-1):
        return self.body


class WebSearchTests(unittest.TestCase):
    def setUp(self):
        self.executor = MCPToolExecutor(log_callback=lambda _message: None)

    def test_duckduckgo_parser_handles_nested_markup_and_redirects(self):
        page = """
        <div class="result">
          <h2><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fdocs">
            Example <b>Documentation</b>
          </a></h2>
          <a class="result__snippet">A <b>useful</b> result.</a>
        </div>
        """

        results = self.executor._parse_ddg_results(page, 5)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["title"], "Example Documentation")
        self.assertEqual(results[0]["url"], "https://example.com/docs")
        self.assertEqual(results[0]["snippet"], "A useful result.")

    @patch("urllib.request.urlopen")
    def test_search_falls_back_to_bing_rss_when_duckduckgo_is_blocked(self, urlopen):
        blocked = '<html><form id="challenge-form">captcha</form></html>'
        rss = """<?xml version="1.0"?>
        <rss><channel><item>
          <title>Fallback result</title>
          <link>https://example.org/result</link>
          <description>A &lt;b&gt;fallback&lt;/b&gt; snippet.</description>
        </item></channel></rss>
        """
        urlopen.side_effect = [FakeResponse(blocked), FakeResponse(rss)]

        output = self.executor._tool_web_search("test query", 3)

        self.assertIn("Source: Bing RSS", output)
        self.assertIn("Fallback result", output)
        self.assertIn("A fallback snippet.", output)
        self.assertEqual(urlopen.call_count, 2)

    @patch("urllib.request.urlopen")
    def test_search_reports_provider_failures_instead_of_false_no_results(self, urlopen):
        urlopen.side_effect = [
            FakeResponse("<html><body>unexpected layout</body></html>"),
            FakeResponse("<rss><channel></channel></rss>"),
        ]

        output = self.executor._tool_web_search("test query", 3)

        self.assertTrue(output.startswith("Error searching web: all providers failed"))
        self.assertIn("DuckDuckGo: no parseable results", output)
        self.assertIn("Bing RSS: no parseable results", output)


if __name__ == "__main__":
    unittest.main()
