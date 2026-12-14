import json
import os
import unittest

from playwright.sync_api import sync_playwright

from cp_ticket_bot import NoSeatsAvailableError, click_proceed_to_purchase


class CheckoutTests(unittest.TestCase):
    def setUp(self):
        self.playwright = sync_playwright().start()
        options = {"headless": True}
        if os.environ.get("CP_TEST_BROWSER_CHANNEL"):
            options["channel"] = os.environ["CP_TEST_BROWSER_CHANNEL"]
        self.browser = self.playwright.chromium.launch(**options)
        self.addCleanup(self.playwright.stop)
        self.addCleanup(self.browser.close)
        self.page = self.browser.new_page()
        self.page.route("https://www.cp.pt/test", lambda route: route.fulfill(
            content_type="text/html", body="""
            <button onclick="checkout()">Proceed to purchase</button>
            <main id="content">Select departure</main>
            <script>
            async function checkout() {
              let response = await fetch('/sale', {method: 'POST'});
              if (response.status === 401) {
                response = await fetch('/sale', {method: 'POST'});
              }
              document.querySelector('button').remove();
              if (response.ok) {
                document.querySelector('main').innerHTML =
                  '<label>Discount *</label><button>Next</button>';
              }
            }
            </script>
            """))

    def test_api_rejection_reports_server_reason(self):
        self.page.route("https://www.cp.pt/sale", lambda route: route.fulfill(
            status=409, content_type="application/json", body=json.dumps({
                "error": "FIXTURE:NO_SEATS", "description": "No seats available",
                "privateData": "must-not-be-logged",
            })))
        self.page.goto("https://www.cp.pt/test")
        with self.assertRaises(RuntimeError) as raised:
            click_proceed_to_purchase(self.page, False)
        self.assertIn("HTTP 409", str(raised.exception))
        self.assertIn("FIXTURE:NO_SEATS", str(raised.exception))
        self.assertIn("No seats available", str(raised.exception))
        self.assertNotIn("must-not-be-logged", str(raised.exception))

    def test_success_waits_for_purchase_form(self):
        self.page.route("https://www.cp.pt/sale", lambda route: route.fulfill(
            status=201, content_type="application/json", body='{"saleID": 123}'))
        self.page.goto("https://www.cp.pt/test")
        click_proceed_to_purchase(self.page, False)
        self.assertTrue(self.page.get_by_text("Discount *", exact=True).is_visible())

    def test_non_json_rejection_reports_status_without_response_body(self):
        self.page.route("https://www.cp.pt/sale", lambda route: route.fulfill(
            status=502, content_type="text/html", body="<h1>private upstream data</h1>"))
        self.page.goto("https://www.cp.pt/test")
        with self.assertRaises(RuntimeError) as raised:
            click_proceed_to_purchase(self.page, False)
        self.assertIn("HTTP 502", str(raised.exception))
        self.assertNotIn("private upstream data", str(raised.exception))

    def test_network_failure_reports_checkout_request_failure(self):
        self.page.route("https://www.cp.pt/sale", lambda route: route.abort("connectionreset"))
        self.page.goto("https://www.cp.pt/test")
        with self.assertRaises(RuntimeError) as raised:
            click_proceed_to_purchase(self.page, False)
        self.assertIn("POST /sale failed", str(raised.exception))
        self.assertIn("ERR_CONNECTION_RESET", str(raised.exception))

    def test_expired_token_retry_can_open_purchase_form(self):
        responses = [401, 201]
        self.page.route("https://www.cp.pt/sale", lambda route: route.fulfill(
            status=responses.pop(0), content_type="application/json", body='{}'))
        self.page.goto("https://www.cp.pt/test")
        click_proceed_to_purchase(self.page, False)
        self.assertTrue(self.page.get_by_text("Discount *", exact=True).is_visible())

    def test_failed_auth_retry_reports_unauthorized(self):
        self.page.route("https://www.cp.pt/sale", lambda route: route.fulfill(
            status=401, content_type="application/json", body='{"description":"Unauthorized"}'))
        self.page.goto("https://www.cp.pt/test")
        with self.assertRaises(RuntimeError) as raised:
            click_proceed_to_purchase(self.page, False, timeout_ms=1000)
        self.assertIn("HTTP 401", str(raised.exception))
        self.assertIn("Unauthorized", str(raised.exception))

    def test_existing_no_seats_dialog_preserves_retry_signal(self):
        self.page.set_content('''
            <button onclick="this.remove(); document.querySelector('main').textContent = 'No seats available'">
              Proceed to purchase
            </button><main></main>
        ''')
        with self.assertRaises(NoSeatsAvailableError):
            click_proceed_to_purchase(self.page, True)
