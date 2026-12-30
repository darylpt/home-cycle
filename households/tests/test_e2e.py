import hashlib
from datetime import timedelta

from asgiref.sync import async_to_sync, sync_to_async
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.utils import timezone
from households.models import Invitation
from playwright.async_api import expect, async_playwright


async def accept_confirmation(dialog):
    await dialog.accept()


async def dismiss_confirmation(dialog):
    await dialog.dismiss()


async def sign_up_and_open_household(base_url):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.goto(f"{base_url}/signup/")
            await expect(
                page.get_by_role("heading", name="Create your HomeCycle account")
            ).to_be_visible()

            await page.get_by_label("Username").fill("maki-caregiver")
            await page.get_by_label("Password", exact=True).fill("Sensible-care-pass-42!")
            await page.get_by_label("Confirm password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Create account").click()

            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.get_by_role("heading", name="Tasks", exact=True)).to_be_visible()
            await expect(
                page.get_by_role("link", name="Tasks", exact=True)
            ).to_have_attribute("aria-current", "page")
            await expect(page.get_by_role("link", name="Calendar")).to_be_visible()
            await expect(
                page.get_by_role("link", name="Household members")
            ).to_be_visible()
            await expect(page.get_by_role("link", name="+ Add task")).to_have_count(0)
            await expect(
                page.get_by_role("link", name="Add your first task")
            ).to_be_visible()
            await expect(page.get_by_text("Your household", exact=True)).to_be_visible()
            await expect(page.get_by_text("No tasks yet")).to_be_visible()
            await expect(
                page.get_by_role("link", name="Invite a household member")
            ).to_be_visible()

            await expect(page.locator(".primary-nav")).to_be_visible()
            await expect(page.locator(".mobile-nav")).to_be_hidden()
            await expect(page.get_by_role("link", name="Tasks", exact=True)).to_have_count(1)
            await page.set_viewport_size({"width": 390, "height": 844})
            await expect(page.locator(".primary-nav")).to_be_hidden()
            await expect(page.locator(".mobile-nav")).to_be_visible()
            await expect(page.get_by_role("link", name="Tasks", exact=True)).to_have_count(1)
            await expect(page.get_by_role("link", name="Calendar")).to_have_count(1)
            await expect(
                page.get_by_role("link", name="Household members", exact=True)
            ).to_have_count(1)
            focusable_header = await page.evaluate(
                """() => Array.from(document.querySelectorAll("header a, header button"))
                    .filter((el) => el.offsetParent !== null)
                    .map((el) => (el.getAttribute("aria-label") || el.textContent).trim())"""
            )
            assert focusable_header == [
                "HomeCycle home",
                "Sign out",
                "Tasks",
                "Calendar",
                "Household members",
            ]
            brand_box = await page.locator(".brand").bounding_box()
            account_box = await page.locator(".account-menu").bounding_box()
            nav_box = await page.locator(".mobile-nav").bounding_box()
            assert brand_box and account_box and nav_box
            assert abs(brand_box["y"] - account_box["y"]) <= 4
            assert nav_box["y"] > account_box["y"]

            await page.set_viewport_size({"width": 320, "height": 700})
            assert await page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
            await expect(page.locator(".mobile-nav")).to_be_visible()
        finally:
            await browser.close()


async def anonymous_schedule_redirects_to_sign_in(base_url):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.goto(f"{base_url}/")
            await expect(page.get_by_role("heading", name="Sign in to HomeCycle")).to_be_visible()
        finally:
            await browser.close()


async def signup_exposes_installable_pwa(base_url):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.goto(f"{base_url}/signup/")
            manifest_path = await page.locator('link[rel="manifest"]').get_attribute("href")
            assert manifest_path is not None

            response = await page.request.get(f"{base_url}{manifest_path}")
            assert response.ok
            manifest = await response.json()
            assert manifest["name"] == "HomeCycle"
            assert manifest["display"] == "standalone"
            assert manifest["id"] == "/"
            assert manifest["lang"] == "en"
            assert manifest["dir"] == "ltr"
            viewport = await page.locator('meta[name="viewport"]').get_attribute("content")
            assert viewport is not None and "viewport-fit=cover" in viewport
            icon_sizes = {
                size
                for icon in manifest["icons"]
                for size in icon["sizes"].split()
            }
            assert {"192x192", "512x512"} <= icon_sizes
            png_icons = [
                icon for icon in manifest["icons"] if icon["type"] == "image/png"
            ]
            assert any(
                icon["sizes"] == "192x192" and icon["src"].endswith(".png")
                for icon in png_icons
            )
            assert any(
                icon["sizes"] == "512x512" and icon["src"].endswith(".png")
                for icon in png_icons
            )
            assert any(
                icon["sizes"] == "512x512"
                and icon["purpose"] == "maskable"
                and icon["src"].endswith("icon-512-maskable.png")
                for icon in png_icons
            )
            apple_icon = await page.locator('link[rel="apple-touch-icon"]').get_attribute(
                "href"
            )
            assert apple_icon is not None and apple_icon.endswith("apple-touch-icon.png")
            assert await page.locator('meta[name="description"]').count() == 1

            sw_response = await page.request.get(f"{base_url}/service-worker.js")
            assert sw_response.ok
            assert sw_response.headers.get("service-worker-allowed") == "/"
            offline_response = await page.request.get(f"{base_url}/offline/")
            assert offline_response.ok
            offline_html = await offline_response.text()
            assert "You are offline" in offline_html
            assert "Try again" in offline_html
            assert "data-offline-retry" in offline_html
            offline_page = await browser.new_page()
            await offline_page.goto(f"{base_url}/offline/")
            await offline_page.get_by_role("button", name="Try again").click()
            await expect(
                offline_page.get_by_role("heading", name="Sign in to HomeCycle")
            ).to_be_visible()
            await offline_page.goto(f"{base_url}/offline/")
            await offline_page.context.set_offline(True)
            await offline_page.get_by_role("button", name="Try again").click()
            await expect(
                offline_page.locator("[data-offline-status]")
            ).to_have_text("Still offline. Reconnect and try again.")
            assert (
                await offline_page.evaluate("window.location.pathname")
                == "/offline/"
            )
            await offline_page.context.set_offline(False)
            await offline_page.close()

            await page.wait_for_function(
                "navigator.serviceWorker && navigator.serviceWorker.getRegistration()"
                ".then((registration) => Boolean(registration))"
            )
            scope = await page.evaluate(
                "navigator.serviceWorker.getRegistration()"
                ".then((registration) => registration && registration.scope)"
            )
            assert scope == f"{base_url}/"
        finally:
            await browser.close()


async def create_task_archive_and_restore(base_url):
    today = timezone.localdate()
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            page.on("dialog", accept_confirmation)
            await page.goto(f"{base_url}/signup/")
            await page.get_by_label("Username").fill("task-manager")
            await page.get_by_label("Password", exact=True).fill("Sensible-care-pass-42!")
            await page.get_by_label("Confirm password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Create account").click()

            await page.get_by_role("link", name="Add your first task").click()
            await expect(page.get_by_role("heading", name="Add a recurring task")).to_be_visible()
            await page.get_by_label("Task name").fill("Maki bath")
            await page.get_by_label("Target interval in days").fill("7")
            await page.get_by_role("button", name="Save task").click()

            task = page.get_by_role("article", name="Maki bath")
            await expect(task).to_contain_text("Not logged yet")
            await expect(task).to_contain_text("Target: every 7 days")
            await task.get_by_role("link", name="Edit task").click()
            await page.get_by_label("Target interval in days").fill("10")
            await page.get_by_role("button", name="Save changes").click()
            task = page.get_by_role("article", name="Maki bath")
            await expect(task).to_contain_text("Target: every 10 days")
            for width in (1280, 768, 390):
                await page.set_viewport_size({"width": width, "height": 900})
                task = page.get_by_role("article", name="Maki bath")
                copy_box = await task.locator(".task-card-copy").bounding_box()
                card_box = await task.bounding_box()
                assert copy_box is not None and card_box is not None
                assert copy_box["width"] >= 220
                assert card_box["x"] >= 0 and card_box["x"] + card_box["width"] <= width + 1
                assert await task.evaluate(
                    "(el) => el.scrollWidth <= el.clientWidth + 1"
                )
                assert await page.evaluate(
                    "document.documentElement.scrollWidth <= window.innerWidth"
                )
            await page.set_viewport_size({"width": 1280, "height": 800})
            task = page.get_by_role("article", name="Maki bath")
            await expect(
                task.locator('form.quick-log-form input[name="csrfmiddlewaretoken"]')
            ).to_have_count(1)
            await task.get_by_role("button", name="Log done today").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.locator(".messages")).to_be_focused()
            await expect(page.locator(".messages")).to_contain_text("Completion recorded.")
            task = page.get_by_role("article", name="Maki bath")
            await expect(task).to_contain_text("Done today")
            await expect(task).to_contain_text("Last done")
            await expect(task.get_by_role("link", name="View history")).to_be_visible()
            await expect(task.get_by_role("link", name="Log earlier date")).to_be_visible()
            await expect(task.get_by_role("button", name="Archive task")).to_be_visible()

            page.remove_listener("dialog", accept_confirmation)
            page.once("dialog", dismiss_confirmation)
            await task.get_by_role("button", name="Archive task").click()
            await expect(task).to_be_visible()
            page.on("dialog", accept_confirmation)
            await task.get_by_role("button", name="Archive task").click()
            await expect(page.get_by_role("heading", name="No tasks yet")).to_be_visible()
            await expect(page.locator(".messages")).to_be_focused()
            await expect(page.locator(".messages")).to_contain_text("Task archived.")
            await page.get_by_role("link", name="Archived tasks").click()
            archived_task = page.get_by_role("article", name="Maki bath")
            await expect(archived_task).to_be_visible()
            await archived_task.get_by_role("link", name="View history").click()
            await expect(
                page.get_by_role("heading", name="Maki bath", exact=True)
            ).to_be_visible()
            await expect(page.get_by_text("Suggested next date")).to_have_count(0)
            await page.get_by_role("link", name="Back to archived tasks").click()
            archived_task = page.get_by_role("article", name="Maki bath")
            await archived_task.get_by_role("button", name="Restore task").click()
            await expect(page.get_by_role("article", name="Maki bath")).to_be_visible()
            restored = page.get_by_role("article", name="Maki bath")
            await restored.get_by_role("link", name="View history").click()
            await expect(
                page.get_by_role("article", name=f"Completion {today.isoformat()}")
            ).to_be_visible()
        finally:
            await browser.close()

async def log_correct_and_undo_completion(base_url):
    today = timezone.localdate()
    older = (today - timedelta(days=5)).isoformat()
    corrected = (today - timedelta(days=2)).isoformat()
    future = (today + timedelta(days=1)).isoformat()

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            page.set_default_timeout(5000)
            await page.goto(f"{base_url}/signup/")
            await page.get_by_label("Username").fill("history-caregiver")
            await page.get_by_label("Password", exact=True).fill("Sensible-care-pass-42!")
            await page.get_by_label("Confirm password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Create account").click()

            await page.get_by_role("link", name="Add your first task").click()
            await page.get_by_label("Task name").fill("Maki bath")
            await page.get_by_label("Target interval in days").fill("7")
            await page.get_by_role("button", name="Save task").click()
            await page.get_by_role("link", name="View history").click()

            await page.get_by_role("link", name="Log completion").click()
            await expect(page.get_by_role("link", name="+ Add task")).to_have_count(0)
            date_field = page.get_by_label("Completion date")
            await expect(date_field).to_have_value(today.isoformat())
            await expect(
                page.get_by_label("Completed by").locator("option:checked")
            ).to_have_text("history-caregiver")
            await page.get_by_role("button", name="Save completion").click()
            await expect(page).to_have_url(f"{base_url}/")

            await page.get_by_role("link", name="View history").click()
            await page.get_by_role("link", name="Log completion").click()
            await page.get_by_label("Completion date").fill(older)
            await page.get_by_label("Completed by").select_option("")
            await page.get_by_role("button", name="Save completion").click()
            await expect(page).to_have_url(f"{base_url}/")
            await page.get_by_role("link", name="View history").click()
            dates = await page.locator(".history-list time").evaluate_all(
                "(nodes) => nodes.map((node) => node.getAttribute('datetime'))"
            )
            assert dates == [today.isoformat(), older]

            completion = page.get_by_role("article", name=f"Completion {today.isoformat()}")
            await completion.get_by_role("link", name="Correct completion").click()
            await expect(page.get_by_role("link", name="+ Add task")).to_have_count(0)
            await page.get_by_role("button", name="Save correction").click()
            await expect(page.get_by_text("No changes to save.")).to_be_visible()
            await expect(page.locator(".message-info")).to_be_visible()
            await page.get_by_role("link", name="View history").click()

            completion = page.get_by_role("article", name=f"Completion {today.isoformat()}")
            await completion.get_by_role("link", name="Correct completion").click()
            await page.get_by_label("Completion date").fill(corrected)
            await page.get_by_label("Completed by").select_option("")
            await page.get_by_role("button", name="Save correction").click()
            await expect(page).to_have_url(f"{base_url}/")
            await page.get_by_role("link", name="View history").click()
            corrected_entry = page.get_by_role("article", name=f"Completion {corrected}")
            await expect(corrected_entry).to_contain_text("Unattributed")
            await expect(corrected_entry).to_contain_text("Edited")
            await corrected_entry.get_by_text("Correction history (1)").click()
            await expect(corrected_entry).to_contain_text("Changed by history-caregiver")
            await corrected_entry.get_by_role("button", name="Undo correction").click()
            await expect(page).to_have_url(f"{base_url}/")
            await page.get_by_role("link", name="View history").click()
            restored_entry = page.get_by_role("article", name=f"Completion {today.isoformat()}")
            await expect(restored_entry).to_contain_text("history-caregiver")
            await expect(restored_entry).to_contain_text("Edited")
            await restored_entry.get_by_text("Correction history (1)").click()
            await expect(restored_entry).to_contain_text("Undone")

            await page.get_by_role("link", name="Log completion").click()
            await page.get_by_label("Completion date").fill(today.isoformat())
            await page.get_by_role("button", name="Save completion").click()
            await expect(page.get_by_text("A completion already exists on this date.")).to_be_visible()
            await expect(page.locator("#id_completed_on_error")).to_be_visible()
            await expect(page.get_by_label("Completion date")).to_have_attribute(
                "aria-describedby", "id_completed_on_error"
            )

            await page.get_by_label("Completion date").evaluate(
                "(input) => input.removeAttribute('max')"
            )
            await page.get_by_label("Completion date").fill(future)
            await page.get_by_role("button", name="Save completion").click()
            await expect(page.get_by_text("Completion date cannot be in the future.")).to_be_visible()
        finally:
            await browser.close()


async def cadence_summaries_and_schedule_order(base_url):
    today = timezone.localdate()

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            page.set_default_timeout(5000)
            await page.goto(f"{base_url}/signup/")
            await page.get_by_label("Username").fill("cadence-caregiver")
            await page.get_by_label("Password", exact=True).fill("Sensible-care-pass-42!")
            await page.get_by_label("Confirm password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Create account").click()

            task_count = 0

            async def create_task(name, interval):
                nonlocal task_count
                add_link = "Add your first task" if task_count == 0 else "Add a task"
                await page.get_by_role("link", name=add_link).click()
                await page.get_by_label("Task name").fill(name)
                if interval is not None:
                    await page.get_by_label("Target interval in days").fill(str(interval))
                await page.get_by_role("button", name="Save task").click()
                task_count += 1

            async def add_completion(name, day):
                card = page.get_by_role("article", name=name)
                await card.get_by_role("link", name="View history").click()
                await page.get_by_role("link", name="Log completion").click()
                await page.get_by_label("Completion date").fill(day.isoformat())
                await page.get_by_role("button", name="Save completion").click()
                await expect(page.get_by_role("article", name=name)).to_be_visible()

            await create_task("Never routine", 7)
            await expect(
                page.get_by_role("article", name="Never routine")
            ).to_contain_text("Not logged yet")
            await create_task("Cadence routine", 4)
            await add_completion("Cadence routine", today - timedelta(days=16))
            await add_completion("Cadence routine", today - timedelta(days=10))
            cadence = page.get_by_role("article", name="Cadence routine")
            await expect(cadence).to_contain_text("Not enough history (2 dates)")
            await expect(cadence).to_contain_text("Done 10 days ago")
            await expect(cadence).to_contain_text(
                f"Last done {(today - timedelta(days=10)).strftime('%b %-d, %Y')}"
            )
            await add_completion("Cadence routine", today - timedelta(days=6))
            cadence = page.get_by_role("article", name="Cadence routine")
            await expect(cadence).to_contain_text("Done 6 days ago")
            await expect(cadence.locator(".task-cadence")).to_contain_text("5 days")
            await expect(cadence).to_contain_text(
                f"Suggested next date: {(today - timedelta(days=2)).strftime('%b %-d, %Y')}"
            )

            await add_completion("Cadence routine", today)
            await expect(cadence).to_contain_text("Done today")
            cadence = page.get_by_role("article", name="Cadence routine")
            await expect(cadence.locator(".task-cadence")).to_contain_text("6 days")
            await expect(cadence).to_contain_text(
                f"Suggested next date: {(today + timedelta(days=4)).strftime('%b %-d, %Y')}"
            )

            await cadence.get_by_role("link", name="Edit task").click()
            await page.get_by_label("Target interval in days").fill("8")
            await page.get_by_role("button", name="Save changes").click()
            cadence = page.get_by_role("article", name="Cadence routine")
            await expect(cadence.locator(".task-cadence")).to_contain_text("6 days")
            await expect(cadence).to_contain_text(
                f"Suggested next date: {(today + timedelta(days=8)).strftime('%b %-d, %Y')}"
            )

            await create_task("Sooner routine", 1)
            await add_completion("Sooner routine", today)
            await create_task("No target routine", None)
            for day_offset in (12, 8, 3):
                await add_completion("No target routine", today - timedelta(days=day_offset))
            no_target = page.get_by_role("article", name="No target routine")
            await expect(no_target.locator(".task-cadence")).to_contain_text("4.5 days")
            await add_completion("No target routine", today - timedelta(days=1))
            no_target = page.get_by_role("article", name="No target routine")
            await expect(no_target).to_contain_text("Done 1 day ago")
            await expect(no_target.locator(".task-cadence")).to_contain_text("4 days")
            await expect(no_target).not_to_contain_text("Suggested next date")

            task_names = await page.locator(
                'section[aria-label="Active tasks"] article h2'
            ).all_text_contents()
            assert task_names == [
                "Never routine",
                "Sooner routine",
                "Cadence routine",
                "No target routine",
            ]

            await cadence.get_by_role("link", name="View history").click()
            latest = page.get_by_role(
                "article",
                name=f"Completion {today.isoformat()}",
            )
            await latest.get_by_role("link", name="Correct completion").click()
            corrected_date = today - timedelta(days=18)
            await page.get_by_label("Completion date").fill(corrected_date.isoformat())
            await page.get_by_role("button", name="Save correction").click()
            await expect(page).to_have_url(f"{base_url}/")
            await page.get_by_role("article", name="Cadence routine").get_by_role(
                "link", name="View history"
            ).click()
            summary = page.get_by_role("region", name="Task summary")
            await expect(summary.locator(".task-cadence")).to_contain_text("4 days")
            await expect(summary).to_contain_text("Done 6 days ago")
            await expect(summary).to_contain_text(
                f"Last done {(today - timedelta(days=6)).strftime('%b %-d, %Y')}"
            )
            await expect(summary).to_contain_text(
                f"Suggested next date: {(today + timedelta(days=2)).strftime('%b %-d, %Y')}"
            )
            corrected_entry = page.get_by_role(
                "article",
                name=f"Completion {corrected_date.isoformat()}",
            )
            await corrected_entry.get_by_role("button", name="Undo correction").click()
            await expect(page).to_have_url(f"{base_url}/")
            await page.get_by_role("article", name="Cadence routine").get_by_role(
                "link", name="View history"
            ).click()
            summary = page.get_by_role("region", name="Task summary")
            await expect(summary.locator(".task-cadence")).to_contain_text("6 days")
            await expect(summary).to_contain_text("Done today")
            await expect(summary).to_contain_text(
                f"Last done {today.strftime('%b %-d, %Y')}"
            )
            await expect(summary).to_contain_text(
                f"Suggested next date: {(today + timedelta(days=8)).strftime('%b %-d, %Y')}"
            )
            await page.get_by_role("link", name="Back to tasks").click()
            cadence = page.get_by_role("article", name="Cadence routine")
            await expect(cadence.locator(".task-cadence")).to_contain_text("6 days")
        finally:
            await browser.close()

async def household_invitations_sharing_and_removal(base_url):
    today = timezone.localdate()
    earlier = today - timedelta(days=1)

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            owner_context = await browser.new_context(
                permissions=["clipboard-read", "clipboard-write"]
            )
            owner = await owner_context.new_page()
            owner.on("dialog", accept_confirmation)
            await owner.goto(f"{base_url}/signup/")
            await owner.get_by_label("Username").fill("member-inviter")
            await owner.get_by_label("Password", exact=True).fill("Sensible-care-pass-42!")
            await owner.get_by_label("Confirm password").fill("Sensible-care-pass-42!")
            await owner.get_by_role("button", name="Create account").click()
            await owner.get_by_role("link", name="Add your first task").click()
            await owner.get_by_label("Task name").fill("Shared bath")
            await owner.get_by_label("Target interval in days").fill("7")
            await owner.get_by_role("button", name="Save task").click()
            await owner.get_by_role("link", name="View history").click()
            await owner.get_by_role("link", name="Log completion").click()
            await owner.get_by_role("button", name="Save completion").click()
            await expect(owner).to_have_url(f"{base_url}/")

            await owner.get_by_role("link", name="Household members").click()
            await owner.get_by_role("button", name="Create invitation link").click()
            invite_input = owner.locator(".invite-link input")
            await expect(invite_input).to_have_attribute("readonly", "")
            invite_url = await invite_input.input_value()
            assert invite_url.startswith(f"{base_url}/invitations/")
            await expect(owner.get_by_text("expires in seven days")).to_be_visible()
            await expect(
                owner.get_by_text(
                    "Copy it now — it won't be shown again after you leave this page."
                )
            ).to_be_visible()
            await owner.get_by_role("button", name="Copy link").click()
            await expect(owner.locator("[data-copy-status]")).to_have_text(
                "Link copied."
            )

            invitee = await browser.new_page()
            invitee.on("dialog", accept_confirmation)
            invitee.set_default_timeout(5000)
            response = await invitee.goto(invite_url)
            assert response is not None and response.status == 200
            await expect(
                invitee.get_by_text("Invited by member-inviter")
            ).to_be_visible()
            await invitee.get_by_label("Username").fill("member-invitee")
            await invitee.get_by_label("Password", exact=True).fill("Sensible-care-pass-42!")
            await invitee.get_by_label("Confirm password").fill("Sensible-care-pass-42!")
            await invitee.get_by_role("button", name="Create account and join").click()
            shared_task = invitee.get_by_role("article", name="Shared bath")
            await expect(shared_task).to_be_visible()
            await shared_task.get_by_role("link", name="View history").click()
            await expect(
                invitee.get_by_role("article", name=f"Completion {today.isoformat()}")
            ).to_contain_text("Completed by member-inviter")
            await invitee.get_by_role("link", name="Log completion").click()
            await invitee.get_by_label("Completion date").fill(earlier.isoformat())
            await expect(
                invitee.get_by_label("Completed by").locator("option:checked")
            ).to_have_text("member-invitee")
            await invitee.get_by_role("button", name="Save completion").click()
            await expect(invitee).to_have_url(f"{base_url}/")
            await invitee.get_by_role("article", name="Shared bath").get_by_role(
                "link", name="View history"
            ).click()
            await expect(
                invitee.get_by_role("article", name=f"Completion {earlier.isoformat()}")
            ).to_contain_text("Completed by member-invitee")

            await invitee.get_by_role("link", name="Household members").click()
            await invitee.get_by_role("button", name="Create invitation link").click()
            await expect(invitee.locator(".invite-link input")).to_be_visible()
            invitee.remove_listener("dialog", accept_confirmation)
            invitee.once("dialog", dismiss_confirmation)
            await invitee.get_by_role("button", name="Revoke invitation").click()
            await expect(invitee.get_by_text("Active", exact=True)).to_be_visible()
            invitee.on("dialog", accept_confirmation)
            await invitee.get_by_role("button", name="Revoke invitation").click()
            await expect(invitee.get_by_text("Revoked", exact=True)).to_be_visible()

            reused_link_page = await browser.new_page()
            reused_response = await reused_link_page.goto(invite_url)
            assert reused_response is not None and reused_response.status == 410
            await expect(
                reused_link_page.get_by_role("heading", name="Invitation unavailable")
            ).to_be_visible()

            await owner.goto(f"{base_url}/members/")
            await owner.get_by_role("button", name="Create invitation link").click()
            revoked_url = await owner.locator(".invite-link input").input_value()
            assert revoked_url is not None
            await owner.get_by_role("button", name="Revoke invitation").click()
            await expect(owner.get_by_text("Revoked", exact=True)).to_have_count(2)
            revoked_response = await (await browser.new_page()).goto(revoked_url)
            assert revoked_response is not None and revoked_response.status == 410

            await owner.get_by_role("button", name="Create invitation link").click()
            expired_url = await owner.locator(".invite-link input").input_value()
            assert expired_url is not None
            token = expired_url.rstrip("/").rsplit("/", 1)[-1]
            digest = hashlib.sha256(token.encode()).hexdigest()
            updated = await sync_to_async(
                Invitation.objects.filter(token_digest=digest).update
            )(expires_at=timezone.now() - timedelta(seconds=1))
            assert updated == 1
            expired_response = await (await browser.new_page()).goto(expired_url)
            assert expired_response is not None and expired_response.status == 410
            await owner.reload()
            await expect(
                owner.get_by_text("Expired", exact=True)
            ).to_be_visible()

            await owner.get_by_role("button", name="Remove member-invitee").click()
            await expect(owner.locator(".member-list")).not_to_contain_text("member-invitee")
            await owner.get_by_role("link", name="Back to tasks").click()
            await owner.get_by_role("link", name="View history").click()
            await expect(
                owner.get_by_role("article", name=f"Completion {earlier.isoformat()}")
            ).to_contain_text("Completed by member-invitee")
            removed_response = await invitee.goto(f"{base_url}/")
            assert removed_response is not None and removed_response.status == 403
            await expect(
                invitee.get_by_role("heading", name="No household access")
            ).to_be_visible()
            await expect(
                invitee.get_by_text("not currently a member of a household")
            ).to_be_visible()
            await expect(
                invitee.get_by_role("button", name="Sign out")
            ).to_be_visible()
        finally:
            await browser.close()


async def household_calendar_shows_logged_completions(base_url):
    today = timezone.localdate()
    first_day_of_month = today.replace(day=1)
    previous_month = (first_day_of_month - timedelta(days=1)).replace(day=1)
    first_completion = previous_month + timedelta(days=4)
    second_completion = previous_month + timedelta(days=10)
    suggested_date = second_completion + timedelta(days=3)

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            page.on("dialog", accept_confirmation)
            page.set_default_timeout(5000)
            await page.goto(f"{base_url}/signup/")
            await page.get_by_label("Username").fill("calendar-caregiver")
            await page.get_by_label("Password", exact=True).fill("Sensible-care-pass-42!")
            await page.get_by_label("Confirm password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Create account").click()

            task_count = 0

            async def create_task(name, interval=None):
                nonlocal task_count
                add_link = "Add your first task" if task_count == 0 else "Add a task"
                await page.get_by_role("link", name=add_link).click()
                await page.get_by_label("Task name").fill(name)
                if interval:
                    await page.get_by_label("Target interval in days").fill(str(interval))
                await page.get_by_role("button", name="Save task").click()
                task_count += 1

            async def log_completion(name, completed_on):
                task = page.get_by_role("article", name=name)
                await task.get_by_role("link", name="View history").click()
                await page.get_by_role("link", name="Log completion").click()
                await page.get_by_label("Completion date").fill(completed_on.isoformat())
                await page.get_by_role("button", name="Save completion").click()
                await expect(page.get_by_role("article", name=name)).to_be_visible()

            await create_task("Plant care", interval=3)
            await create_task("Bedding wash")
            await log_completion("Plant care", first_completion)
            await log_completion("Bedding wash", first_completion)
            await log_completion("Plant care", second_completion)
            await page.get_by_role("article", name="Bedding wash").get_by_role(
                "button", name="Archive task"
            ).click()
            await page.get_by_role("link", name="Calendar").click()
            await expect(page.get_by_role("heading", name="Calendar")).to_be_visible()
            await expect(page.locator(".calendar-modes")).to_have_count(0)
            await expect(page.locator(".calendar-grid")).to_be_visible()
            await expect(page.locator(".calendar-grid .calendar-entry")).to_have_count(0)
            await page.get_by_role("link", name="Previous month").click()
            await expect(
                page.get_by_role("heading", name=previous_month.strftime("%B %Y"))
            ).to_be_visible()

            calendar_grid = page.locator(".calendar-grid")
            await expect(calendar_grid.get_by_role("link", name="Plant care")).to_have_count(3)
            await expect(calendar_grid.get_by_role("link", name="Bedding wash")).to_have_count(1)
            archived_entry = calendar_grid.get_by_role("link", name="Bedding wash").locator("..")
            await expect(archived_entry.get_by_text("Archived task", exact=True)).to_be_visible()
            await expect(calendar_grid.get_by_text("Completed", exact=True)).to_have_count(3)
            await expect(calendar_grid.get_by_text("Suggested", exact=True)).to_have_count(1)
            await expect(
                calendar_grid.locator(f'td[data-date="{suggested_date.isoformat()}"]')
                .get_by_text("Suggested", exact=True)
            ).to_be_visible()
            blank_day = calendar_grid.locator(
                f'td[data-date="{previous_month.replace(day=2).isoformat()}"]'
            )
            await expect(blank_day.get_by_role("link")).to_have_count(0)
            await page.set_viewport_size({"width": 390, "height": 844})

            filters = page.locator("[data-calendar-filters]")
            filters_box = await filters.bounding_box()
            main_box = await page.locator(".calendar-main").bounding_box()
            assert filters_box is not None and main_box is not None
            assert filters_box["y"] <= main_box["y"]
            await expect(filters).not_to_have_attribute("open", "")

            agenda = page.locator(".calendar-agenda")
            await expect(agenda).to_be_visible()
            await expect(agenda.get_by_role("link", name="Plant care")).to_have_count(3)
            await expect(agenda.get_by_role("link", name="Bedding wash")).to_have_count(1)
            archived_agenda_entry = agenda.get_by_role(
                "link", name="Bedding wash"
            ).locator("..")
            await expect(
                archived_agenda_entry.get_by_text("Archived task", exact=True)
            ).to_be_visible()
            await expect(calendar_grid).not_to_be_visible()
            await expect(agenda).to_be_visible()
            await agenda.get_by_role("link", name="Plant care").first.click()
            await expect(page.get_by_role("heading", name="Plant care", exact=True)).to_be_visible()
            await expect(
                page.get_by_role("link", name="Back to calendar")
            ).to_be_visible()
            await page.get_by_role("link", name="Back to calendar").click()
            await expect(
                page.get_by_role("heading", name=previous_month.strftime("%B %Y"))
            ).to_be_visible()
            await page.set_viewport_size({"width": 1280, "height": 800})

            await page.get_by_role("link", name="Calendar").click()
            await page.get_by_role("link", name="Next month").click()
            next_month = (first_day_of_month.replace(day=28) + timedelta(days=4)).replace(day=1)
            await expect(
                page.get_by_role("heading", name=next_month.strftime("%B %Y"))
            ).to_be_visible()
            await expect(page.get_by_text("No completions or suggested dates in")).to_be_visible()
            await expect(page.locator(".calendar-grid .calendar-entry")).to_have_count(0)
        finally:
            await browser.close()

async def calendar_shows_next_dates_and_jumps_to_their_month(base_url):
    today = timezone.localdate()

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            page.set_default_timeout(5000)
            await page.goto(f"{base_url}/signup/")
            await page.get_by_label("Username").fill("next-date-caregiver")
            await page.get_by_label("Password", exact=True).fill("Sensible-care-pass-42!")
            await page.get_by_label("Confirm password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Create account").click()

            task_count = 0

            async def create_task(name, interval):
                nonlocal task_count
                add_link = "Add your first task" if task_count == 0 else "Add a task"
                await page.get_by_role("link", name=add_link).click()
                await page.get_by_label("Task name").fill(name)
                await page.get_by_label("Target interval in days").fill(str(interval))
                await page.get_by_role("button", name="Save task").click()
                await expect(page).to_have_url(f"{base_url}/")
                task_count += 1

            async def log_today(name):
                task = page.get_by_role("article", name=name)
                await task.get_by_role("link", name="View history").click()
                await page.get_by_role("link", name="Log completion").click()
                await page.get_by_label("Completion date").fill(today.isoformat())
                await page.get_by_role("button", name="Save completion").click()
                await expect(page.get_by_role("article", name=name)).to_be_visible()

            intervals = (10, 20, 90, 150)
            for interval in intervals:
                await create_task(f"{interval} day task", interval)
                await log_today(f"{interval} day task")

            await page.get_by_role("link", name="Calendar").click()
            await expect(page.get_by_role("heading", name="Calendar")).to_be_visible()
            panel = page.get_by_role("region", name="Next suggested dates")
            await expect(panel).to_be_visible()
            suggested_dates = [
                today + timedelta(days=interval) for interval in intervals
            ]
            for suggested_date in suggested_dates[:3]:
                await expect(panel).to_contain_text(suggested_date.strftime("%b %-d"))
            for interval in intervals[:3]:
                await expect(
                    panel.get_by_role("link", name=f"{interval} day task")
                ).to_be_visible()
            await expect(panel.get_by_role("link", name="150 day task")).to_have_count(
                0
            )

            await panel.get_by_role("link", name="10 day task").click()
            await expect(
                page.get_by_role("heading", name="10 day task", exact=True)
            ).to_be_visible()
            await page.get_by_role("link", name="Back to calendar").click()
            await expect(page.get_by_role("heading", name="Calendar")).to_be_visible()

            target_month = suggested_dates[2].replace(day=1)
            empty_month = (target_month - timedelta(days=1)).replace(day=1)
            current_month = today.replace(day=1)
            while current_month < empty_month:
                await page.get_by_role("link", name="Next month").click()
                current_month = (current_month + timedelta(days=32)).replace(day=1)
                await expect(
                    page.get_by_role("heading", name=current_month.strftime("%B %Y"))
                ).to_be_visible()
            await expect(
                page.get_by_role("heading", name=empty_month.strftime("%B %Y"))
            ).to_be_visible()
            await expect(
                page.get_by_text("No completions or suggested dates in")
            ).to_be_visible()
            jump = page.get_by_role(
                "link", name=f"Jump to {target_month.strftime('%B %Y')}"
            )
            await expect(jump).to_be_visible()
            await jump.click()
            await expect(
                page.get_by_role("heading", name=target_month.strftime("%B %Y"))
            ).to_be_visible()
            agenda = page.locator(".calendar-agenda")
            await expect(agenda.get_by_role("link", name="90 day task")).to_have_count(1)
            await expect(agenda.get_by_text("Suggested", exact=True)).to_be_visible()

            await page.set_viewport_size({"width": 390, "height": 844})
            await page.get_by_role("link", name="Calendar").click()
            await expect(panel).to_be_visible()
            assert await page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
            panel_box = await panel.bounding_box()
            assert (
                panel_box is not None
                and panel_box["x"] >= 0
                and panel_box["x"] + panel_box["width"] <= 390
            )
            current_month = today.replace(day=1)
            while current_month < empty_month:
                await page.get_by_role("link", name="Next month").click()
                current_month = (current_month + timedelta(days=32)).replace(day=1)
                await expect(
                    page.get_by_role("heading", name=current_month.strftime("%B %Y"))
                ).to_be_visible()
            jump = page.get_by_role(
                "link", name=f"Jump to {target_month.strftime('%B %Y')}"
            )
            await expect(jump).to_be_visible()
            jump_box = await jump.bounding_box()
            assert (
                jump_box is not None
                and jump_box["x"] >= 0
                and jump_box["x"] + jump_box["width"] <= 390
            )
            await jump.click()
            await expect(
                page.get_by_role("heading", name=target_month.strftime("%B %Y"))
            ).to_be_visible()
            await expect(panel).to_be_visible()
            assert await page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
        finally:
            await browser.close()


async def global_calendar_filters_classified_tasks_and_keeps_undated_tasks(base_url):
    today = timezone.localdate()
    suggested_date = today + timedelta(days=1)

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            page.set_default_timeout(5000)
            await page.goto(f"{base_url}/signup/")
            await page.get_by_label("Username").fill("global-calendar-user")
            await page.get_by_label("Password", exact=True).fill("Sensible-care-pass-42!")
            await page.get_by_label("Confirm password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Create account").click()

            task_count = 0

            async def create_task(name, category="", subcategory="", interval=None):
                nonlocal task_count
                add_link = "Add your first task" if task_count == 0 else "Add a task"
                await page.get_by_role("link", name=add_link).click()
                await page.get_by_label("Task name").fill(name)
                await page.get_by_label("Category", exact=True).fill(category)
                await page.get_by_label("Subcategory", exact=True).fill(subcategory)
                if interval:
                    await page.get_by_label("Target interval in days").fill(str(interval))
                await page.get_by_role("button", name="Save task").click()
                task_count += 1

            await create_task("Maki bath", "Dogs", "Bath", interval=1)
            await create_task("Maki vet", "Dogs", "Veterinary")
            await create_task("Motorcycle gas", "Motorcycle", "Gas")
            await create_task("Unsorted task")

            task = page.get_by_role("article", name="Maki vet")
            await task.get_by_role("link", name="Edit task").click()
            await expect(page.get_by_label("Category", exact=True)).to_have_value("Dogs")
            await expect(page.get_by_label("Subcategory", exact=True)).to_have_value("Veterinary")
            await page.get_by_label("Subcategory", exact=True).fill("Checkup")
            await page.get_by_role("button", name="Save changes").click()

            task = page.get_by_role("article", name="Maki bath")
            await task.get_by_role("link", name="View history").click()
            await page.get_by_role("link", name="Log completion").click()
            await page.get_by_label("Completion date").fill(today.isoformat())
            await page.get_by_role("button", name="Save completion").click()
            await expect(page).to_have_url(f"{base_url}/")

            await page.get_by_role("link", name="Calendar").click()
            await expect(page.get_by_role("heading", name="Calendar")).to_be_visible()
            await expect(page.locator(".calendar-modes")).to_have_count(0)
            await expect(
                page.get_by_role("heading", name=today.strftime("%B %Y"))
            ).to_be_visible()
            await expect(page.locator(".task-filter-list")).to_be_visible()
            undated = page.locator(".undated-task-list")
            await expect(undated.get_by_role("link", name="Maki vet")).to_be_visible()
            await expect(undated.get_by_role("link", name="Motorcycle gas")).to_be_visible()
            await expect(undated.get_by_role("link", name="Unsorted task")).to_be_visible()

            selected_month = today
            same_month = suggested_date.replace(day=1) == today.replace(day=1)
            expected_bath_entries = 2 if same_month else 1
            calendar_grid = page.locator(".calendar-grid")
            today_cell = calendar_grid.locator(f'td[data-date="{today.isoformat()}"]')
            await expect(today_cell.get_by_role("link", name="Maki bath")).to_have_count(1)
            await expect(today_cell.get_by_text("Completed", exact=True)).to_be_visible()
            if not same_month:
                await page.get_by_role("link", name="Next month").click()
                selected_month = suggested_date
                await expect(
                    page.get_by_role("heading", name=selected_month.strftime("%B %Y"))
                ).to_be_visible()
            await expect(calendar_grid.get_by_role("link", name="Maki bath")).to_have_count(
                expected_bath_entries
            )
            await expect(calendar_grid.get_by_text("Suggested", exact=True)).to_have_count(1)
            await expect(calendar_grid.get_by_role("link", name="Maki vet")).to_have_count(0)

            category_filters = page.get_by_role("navigation", name="Filter by category")
            await category_filters.get_by_role("link", name="Dogs", exact=True).click()
            await expect(
                page.get_by_role("heading", name=selected_month.strftime("%B %Y"))
            ).to_be_visible()
            await expect(page.locator(".calendar-grid").get_by_role("link", name="Maki bath")).to_have_count(expected_bath_entries)
            await expect(undated.get_by_role("link", name="Maki vet")).to_be_visible()
            await expect(undated.get_by_role("link", name="Motorcycle gas")).to_have_count(0)
            await expect(page.get_by_role("link", name="Clear filter")).to_be_visible()
            await expect(category_filters.get_by_role("link", name="Dogs", exact=True)).to_have_attribute(
                "aria-current", "true"
            )

            subcategory_filters = page.get_by_role("navigation", name="Filter by subcategory")
            await subcategory_filters.get_by_role("link", name="Bath", exact=True).click()
            await expect(page.locator(".calendar-grid").get_by_role("link", name="Maki bath")).to_have_count(expected_bath_entries)
            await expect(page.locator(".undated-task-list").get_by_role("link", name="Maki vet")).to_have_count(0)
            await expect(subcategory_filters.get_by_role("link", name="Bath", exact=True)).to_have_attribute(
                "aria-current", "true"
            )
            await expect(category_filters.get_by_role("link", name="Dogs", exact=True)).not_to_have_attribute(
                "aria-current", "true"
            )
            assert await page.locator('.calendar-filters a[aria-current="true"]').count() == 1

            task_filters = page.locator(".task-filter-list")
            await task_filters.get_by_role("link", name="Maki bath", exact=True).click()
            await expect(page.get_by_text("Showing Maki bath", exact=True)).to_be_visible()
            await expect(page.locator(".calendar-grid").get_by_role("link", name="Maki bath")).to_have_count(expected_bath_entries)
            await expect(page.locator(".undated-task-list")).to_contain_text(
                "No undated tasks match this filter."
            )

            await page.set_viewport_size({"width": 390, "height": 844})
            filters = page.locator("[data-calendar-filters]")
            assert await filters.evaluate("(node) => node.open") is True
            await expect(
                page.get_by_text("Showing Maki bath", exact=True)
            ).to_be_visible()
            await page.get_by_role("link", name="Clear filter").click()
            await expect(page.get_by_text("Showing Maki bath", exact=True)).to_have_count(0)

            await page.set_viewport_size({"width": 768, "height": 1024})
            await page.get_by_role("link", name="Calendar").click()
            await expect(page.locator(".calendar-grid")).to_be_visible()
            await expect(page.locator(".weekday-short").first).to_be_visible()
            grid_box = await page.locator(".calendar-grid").bounding_box()
            assert grid_box is not None
            assert grid_box["x"] >= 0 and grid_box["x"] + grid_box["width"] <= 768
            assert await page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
            if not same_month:
                await page.get_by_role("link", name="Next month").click()
                await expect(
                    page.get_by_role("heading", name=suggested_date.strftime("%B %Y"))
                ).to_be_visible()

            await page.set_viewport_size({"width": 390, "height": 844})
            await page.get_by_role("link", name="Calendar").click()
            filters = page.locator("[data-calendar-filters]")
            assert await filters.evaluate("(node) => node.open") is False
            await page.locator(".calendar-filters > summary").click()
            await expect(page.locator(".task-filter-list")).to_be_visible()
            if not same_month:
                await page.get_by_role("link", name="Next month").click()
                await expect(
                    page.get_by_role("heading", name=suggested_date.strftime("%B %Y"))
                ).to_be_visible()
            await expect(page.locator(".calendar-grid")).not_to_be_visible()
            await expect(page.locator(".calendar-agenda").get_by_role("link", name="Maki bath")).to_have_count(expected_bath_entries)
            calendar_link = page.get_by_role("link", name="Calendar")
            calendar_box = await calendar_link.bounding_box()
            assert (
                calendar_box is not None
                and 0 <= calendar_box["x"]
                and calendar_box["x"] + calendar_box["width"] <= 390
            )
            await expect(page.get_by_role("link", name="+ Add task")).to_be_visible()
            await page.set_viewport_size({"width": 320, "height": 700})
            assert await page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
            brand_box = await page.locator(".brand").bounding_box()
            account_box = await page.locator(".account-menu").bounding_box()
            add_task_box = await page.get_by_role("link", name="+ Add task").bounding_box()
            signout_box = await page.get_by_role("button", name="Sign out").bounding_box()
            nav_box = await page.locator(".mobile-nav").bounding_box()
            header_box = await page.locator(".site-header").bounding_box()
            assert all(
                box is not None
                for box in (
                    brand_box,
                    account_box,
                    add_task_box,
                    signout_box,
                    nav_box,
                    header_box,
                )
            )
            assert abs(brand_box["y"] - account_box["y"]) <= 6
            assert account_box["height"] <= 48
            assert abs(add_task_box["y"] - signout_box["y"]) <= 2
            assert nav_box["y"] > account_box["y"]
            assert header_box["height"] <= 120
        finally:
            await browser.close()


async def invalid_login_focuses_error_summary_and_skip_link(base_url):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            page.set_default_timeout(5000)
            await page.goto(f"{base_url}/signup/")
            assert await page.evaluate("document.activeElement === document.body")
            skip_link = page.locator(".skip-link")
            await page.keyboard.press("Tab")
            await expect(skip_link).to_be_focused()
            await expect(skip_link).to_be_visible()
            assert (
                await skip_link.evaluate(
                    "(el) => getComputedStyle(el).outlineStyle"
                )
                != "none"
            )
            await page.keyboard.press("Enter")
            main = page.locator("#main-content")
            await expect(main).to_be_focused()
            assert await main.evaluate(
                "(el) => getComputedStyle(el).outlineStyle"
            ) == "none"

            await page.goto(f"{base_url}/signup/")
            await page.get_by_label("Username").fill("focus-invalid-user")
            await page.get_by_label("Password", exact=True).fill(
                "Sensible-care-pass-42!"
            )
            await page.get_by_label("Confirm password").fill(
                "Different-care-pass-42!"
            )
            await page.get_by_role("button", name="Create account").click()
            await expect(page.locator("#id_password2")).to_be_focused()

            await page.goto(f"{base_url}/login/")
            await page.get_by_label("Username").fill("missing-user")
            await page.get_by_label("Password").fill("Wrong-pass-42!")
            await page.get_by_role("button", name="Sign in").click()
            error_summary = page.locator("#form-non-field-errors")
            await expect(error_summary).to_be_visible()
            await expect(error_summary).to_be_focused()
            assert await page.evaluate("document.activeElement !== document.body")
            assert (
                await page.evaluate("document.activeElement.id")
                == "form-non-field-errors"
            )
        finally:
            await browser.close()


async def long_content_does_not_overflow_small_viewports(base_url):
    long_username = "long-username-" + "x" * 70
    long_invitee = "long-remove-target-" + "y" * 60
    long_category = "LongCategory" + "c" * 48
    long_task = "LongTask" + "t" * 112

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            page.set_default_timeout(5000)
            await page.goto(f"{base_url}/signup/")
            await page.get_by_label("Username").fill(long_username)
            await page.get_by_label("Password", exact=True).fill(
                "Sensible-care-pass-42!"
            )
            await page.get_by_label("Confirm password").fill(
                "Sensible-care-pass-42!"
            )
            await page.get_by_role("button", name="Create account").click()
            await expect(page).to_have_url(f"{base_url}/")

            await page.get_by_role("link", name="Add your first task").click()
            await page.get_by_label("Task name").fill(long_task)
            await page.get_by_label("Category", exact=True).fill(long_category)
            await page.get_by_label("Target interval in days").fill("7")
            await page.get_by_role("button", name="Save task").click()
            await expect(page).to_have_url(f"{base_url}/")
            await page.get_by_role("article", name=long_task).get_by_role(
                "button", name="Log done today"
            ).click()
            await expect(page).to_have_url(f"{base_url}/")
            task_detail_href = await page.get_by_role(
                "article", name=long_task
            ).get_by_role("link", name="View history").get_attribute("href")
            assert task_detail_href is not None
            task_detail_path = task_detail_href.split("?", 1)[0]
            completion_create_path = (
                task_detail_path.rstrip("/") + "/completions/new/"
            )

            await page.get_by_role("link", name="Household members").click()
            await page.get_by_role("button", name="Create invitation link").click()
            invite_url = await page.locator(".invite-link input").input_value()
            invitee = await browser.new_page()
            invitee.set_default_timeout(5000)
            response = await invitee.goto(invite_url)
            assert response is not None and response.status == 200
            await invitee.get_by_label("Username").fill(long_invitee)
            await invitee.get_by_label("Password", exact=True).fill(
                "Sensible-care-pass-42!"
            )
            await invitee.get_by_label("Confirm password").fill(
                "Sensible-care-pass-42!"
            )
            await invitee.get_by_role("button", name="Create account and join").click()
            await expect(
                invitee.get_by_role("heading", name="Tasks", exact=True)
            ).to_be_visible()
            await invitee.close()

            await page.goto(f"{base_url}/members/")
            remove_button = page.get_by_role(
                "button", name=f"Remove {long_invitee}"
            )
            await expect(remove_button).to_be_visible()

            for width in (320, 390, 768):
                await page.set_viewport_size({"width": width, "height": 900})
                for path in (
                    f"{base_url}/members/",
                    f"{base_url}/calendar/",
                    f"{base_url}/",
                    f"{base_url}{completion_create_path}",
                ):
                    await page.goto(path)
                    await expect(page.locator("#main-content")).to_be_visible()
                    assert await page.evaluate(
                        "document.documentElement.scrollWidth <= window.innerWidth"
                    ), (path, width)
                    if path.endswith("/members/"):
                        member_text = page.locator(".member-list li > span").filter(
                            has_text=long_username
                        )
                        await expect(member_text).to_be_visible()
                        await expect(remove_button).to_be_visible()
                        for selector in (".member-list", ".member-section"):
                            container = page.locator(selector).first
                            assert await container.evaluate(
                                "(el) => el.scrollWidth <= el.clientWidth + 1"
                            ), (selector, width)
                    elif path.endswith("/calendar/"):
                        agenda = page.locator(".calendar-agenda")
                        await expect(
                            agenda.get_by_role("link", name=long_task, exact=True)
                        ).to_be_visible()
                        if width <= 420:
                            first_item = page.locator(
                                ".calendar-agenda-list > li"
                            ).first
                            heading_box = await first_item.locator(
                                "h3"
                            ).bounding_box()
                            entries_box = await first_item.locator(
                                "ul"
                            ).bounding_box()
                            assert (
                                heading_box is not None
                                and entries_box is not None
                                and entries_box["y"]
                                >= heading_box["y"] + heading_box["height"] - 1
                            )
                        for selector in (".calendar-agenda", ".next-dates"):
                            container = page.locator(selector)
                            if await container.count():
                                assert await container.first.evaluate(
                                    "(el) => el.scrollWidth <= el.clientWidth + 1"
                                ), (selector, width)
                    elif path.endswith("/completions/new/"):
                        eyebrow = page.locator(".eyebrow").first
                        await expect(eyebrow).to_contain_text(long_task)
                        assert await eyebrow.evaluate(
                            "(el) => el.scrollWidth <= el.clientWidth + 1"
                        ), ("completion eyebrow", width)
                    else:
                        await expect(
                            page.get_by_role("article", name=long_task)
                        ).to_be_visible()
                        await expect(
                            page.locator(".task-kind").first
                        ).to_contain_text(long_category)

            await page.set_viewport_size({"width": 320, "height": 900})
            await page.goto(f"{base_url}/members/")
            page.on("dialog", accept_confirmation)
            await page.get_by_role(
                "button", name=f"Remove {long_invitee}"
            ).click()
            removal_message = page.locator(".message").first
            await expect(removal_message).to_contain_text(long_invitee)
            for width in (320, 390):
                await page.set_viewport_size({"width": width, "height": 900})
                assert await page.evaluate(
                    "document.documentElement.scrollWidth <= window.innerWidth"
                ), ("removal message", width)
                assert await removal_message.evaluate(
                    "(el) => el.scrollWidth <= el.clientWidth + 1"
                ), ("removal message", width)
        finally:
            await browser.close()


async def service_worker_offline_fallback_never_caches_authenticated_html(
    base_url,
):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            page.set_default_timeout(8000)
            await page.goto(f"{base_url}/signup/")
            await page.get_by_label("Username").fill("offline-cache-user")
            await page.get_by_label("Password", exact=True).fill(
                "Sensible-care-pass-42!"
            )
            await page.get_by_label("Confirm password").fill(
                "Sensible-care-pass-42!"
            )
            await page.get_by_role("button", name="Create account").click()
            await expect(page).to_have_url(f"{base_url}/")

            await page.wait_for_function(
                "navigator.serviceWorker && "
                "navigator.serviceWorker.ready.then(() => true)"
            )
            await page.reload()
            await page.wait_for_function(
                "Boolean(navigator.serviceWorker.controller)"
            )
            await page.wait_for_function(
                """async () => {
                    const names = await caches.keys();
                    for (const name of names) {
                        const cache = await caches.open(name);
                        if (await cache.match("/offline/")) {
                            return true;
                        }
                    }
                    return false;
                }"""
            )
            cached_paths = await page.evaluate(
                """async () => {
                    const names = await caches.keys();
                    const urls = [];
                    for (const name of names) {
                        const cache = await caches.open(name);
                        for (const request of await cache.keys()) {
                            urls.push(new URL(request.url).pathname);
                        }
                    }
                    return urls;
                }"""
            )
            assert "/offline/" in cached_paths
            assert "/" not in cached_paths
            assert "/members/" not in cached_paths

            await page.context.set_offline(True)
            await page.goto(f"{base_url}/", wait_until="domcontentloaded")
            await expect(
                page.get_by_role("heading", name="You are offline")
            ).to_be_visible()
            html = await page.content()
            assert "offline-cache-user" not in html
            await page.context.set_offline(False)
        finally:
            await browser.close()


async def text_resize_200_percent_layout_stays_usable(base_url):
    today = timezone.localdate()
    yesterday = today - timedelta(days=1)
    task_name = "Accessibility audit task with a long name for 200 percent resize"

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page(viewport={"width": 1280, "height": 800})
            page.set_default_timeout(8000)
            await page.goto(f"{base_url}/signup/")
            await page.get_by_label("Username").fill("text-resize-user")
            await page.get_by_label("Password", exact=True).fill(
                "Sensible-care-pass-42!"
            )
            await page.get_by_label("Confirm password").fill(
                "Sensible-care-pass-42!"
            )
            await page.get_by_role("button", name="Create account").click()
            await expect(page).to_have_url(f"{base_url}/")

            await page.get_by_role("link", name="Add your first task").click()
            await page.get_by_label("Task name").fill(task_name)
            await page.get_by_label("Category", exact=True).fill("Home Care")
            await page.get_by_label("Target interval in days").fill("7")
            await page.get_by_role("button", name="Save task").click()
            await expect(page).to_have_url(f"{base_url}/")
            await page.get_by_role("article", name=task_name).get_by_role(
                "button", name="Log done today"
            ).click()
            await expect(page).to_have_url(f"{base_url}/")

            task_detail_href = await page.get_by_role(
                "article", name=task_name
            ).get_by_role("link", name="View history").get_attribute("href")
            assert task_detail_href is not None
            task_detail_path = task_detail_href.split("?", 1)[0]

            await page.get_by_role("article", name=task_name).get_by_role(
                "link", name="View history"
            ).click()
            completion = page.get_by_role(
                "article", name=f"Completion {today.isoformat()}"
            )
            await completion.get_by_role("link", name="Correct completion").click()
            await page.get_by_label("Completion date").fill(yesterday.isoformat())
            await page.get_by_role("button", name="Save correction").click()
            await expect(page).to_have_url(f"{base_url}/")
            await page.get_by_role("article", name=task_name).get_by_role(
                "link", name="View history"
            ).click()
            await page.get_by_role("link", name="Log completion").click()
            await page.get_by_label("Completion date").fill(today.isoformat())
            await page.get_by_role("button", name="Save completion").click()
            await expect(page).to_have_url(f"{base_url}/")

            async def inspect_200_percent(path):
                await page.goto(f"{base_url}{path}")
                await page.evaluate(
                    """() => {
                        document.documentElement.style.fontSize = "200%";
                    }"""
                )
                await page.evaluate(
                    "() => new Promise((resolve) => requestAnimationFrame(() => resolve()))"
                )
                return await page.evaluate(
                    """() => {
                        const rect = (element) => {
                            const box = element.getBoundingClientRect();
                            return {
                                left: box.left,
                                right: box.right,
                                width: box.width,
                                height: box.height,
                            };
                        };
                        const h1 = document.querySelector("h1");
                        const monthNav = document.querySelector(".month-navigation");
                        const monthNavItems = monthNav
                            ? [...monthNav.querySelectorAll("a, h2, span")].map(rect)
                            : [];
                        const cells = [...document.querySelectorAll(".calendar-day")];
                        const badges = [...document.querySelectorAll(".badge")];
                        const historyCards = [
                            ...document.querySelectorAll(".history-card"),
                        ];
                        const taskCards = [
                            ...document.querySelectorAll(".task-card"),
                        ];
                        return {
                            innerWidth: window.innerWidth,
                            scrollWidth: document.documentElement.scrollWidth,
                            h1: h1 ? rect(h1) : null,
                            monthNav: monthNav ? rect(monthNav) : null,
                            monthNavItems,
                            cellOverflow: cells.map(
                                (cell) => cell.scrollWidth - cell.clientWidth
                            ),
                            cellRects: cells.map(rect),
                            badgeCount: badges.length,
                            badgeOverflow: badges.map(
                                (badge) => badge.scrollWidth - badge.clientWidth
                            ),
                            badgeRects: badges.map(rect),
                            historyCount: historyCards.length,
                            historyOverflow: historyCards.map(
                                (card) => card.scrollWidth - card.clientWidth
                            ),
                            historyRects: historyCards.map(rect),
                            taskOverflow: taskCards.map(
                                (card) => card.scrollWidth - card.clientWidth
                            ),
                            taskRects: taskCards.map(rect),
                        };
                    }"""
                )

            paths = (
                "/",
                task_detail_path,
                "/calendar/",
                "/calendar/?month=3500-01",
            )
            for path in paths:
                metrics = await inspect_200_percent(path)
                assert metrics["scrollWidth"] <= metrics["innerWidth"], (path, metrics)
                assert metrics["h1"] is not None, path
                assert metrics["h1"]["width"] >= 120, (path, metrics["h1"])
                assert metrics["h1"]["left"] >= -1, (path, metrics["h1"])
                assert metrics["h1"]["right"] <= metrics["innerWidth"] + 1, (
                    path,
                    metrics["h1"],
                )
                if path.startswith("/calendar/"):
                    assert metrics["monthNav"] is not None, path
                    assert metrics["monthNav"]["left"] >= -1, (path, metrics["monthNav"])
                    assert (
                        metrics["monthNav"]["right"] <= metrics["innerWidth"] + 1
                    ), (path, metrics["monthNav"])
                    assert metrics["monthNavItems"], path
                    for item in metrics["monthNavItems"]:
                        assert item["width"] > 0, (path, item)
                        assert item["left"] >= -1, (path, item)
                        assert item["right"] <= metrics["innerWidth"] + 1, (
                            path,
                            item,
                        )
                    for overflow in metrics["cellOverflow"]:
                        assert overflow <= 1, (path, overflow)
                    for cell_rect in metrics["cellRects"]:
                        assert cell_rect["left"] >= -1, (path, cell_rect)
                        assert cell_rect["right"] <= metrics["innerWidth"] + 1, (
                            path,
                            cell_rect,
                        )
                if path == task_detail_path:
                    assert metrics["badgeCount"] >= 1, path
                    assert metrics["historyCount"] >= 1, path
                    for overflow in metrics["badgeOverflow"]:
                        assert overflow <= 1, (path, overflow)
                    for overflow in metrics["historyOverflow"]:
                        assert overflow <= 1, (path, overflow)
                    for rect in metrics["badgeRects"] + metrics["historyRects"]:
                        assert rect["left"] >= -1, (path, rect)
                        assert rect["right"] <= metrics["innerWidth"] + 1, (
                            path,
                            rect,
                        )
                if path == "/":
                    assert metrics["taskRects"], path
                    for overflow in metrics["taskOverflow"]:
                        assert overflow <= 1, (path, overflow)
                    for rect in metrics["taskRects"]:
                        assert rect["left"] >= -1, (path, rect)
                        assert rect["right"] <= metrics["innerWidth"] + 1, (
                            path,
                            rect,
                        )
        finally:
            await browser.close()


class HomeCycleBrowserTests(StaticLiveServerTestCase):
    def test_new_member_can_create_account_and_open_empty_household(self):
        async_to_sync(sign_up_and_open_household)(self.live_server_url)
    def test_household_schedule_requires_sign_in(self):
        async_to_sync(anonymous_schedule_redirects_to_sign_in)(self.live_server_url)

    def test_public_pages_expose_installable_pwa_metadata(self):
        async_to_sync(signup_exposes_installable_pwa)(self.live_server_url)
    def test_member_can_manage_and_restore_recurring_tasks(self):
        async_to_sync(create_task_archive_and_restore)(self.live_server_url)
    def test_member_can_log_backdate_correct_and_undo_completions(self):
        async_to_sync(log_correct_and_undo_completion)(self.live_server_url)

    def test_task_cadence_summary_and_schedule_order(self):
        async_to_sync(cadence_summaries_and_schedule_order)(self.live_server_url)

    def test_invitation_sharing_expiry_revoke_and_member_removal(self):
        async_to_sync(household_invitations_sharing_and_removal)(self.live_server_url)
    def test_calendar_shows_logged_completions_and_month_navigation(self):
        async_to_sync(household_calendar_shows_logged_completions)(self.live_server_url)

    def test_calendar_shows_next_dates_and_jumps_to_their_month(self):
        async_to_sync(calendar_shows_next_dates_and_jumps_to_their_month)(
            self.live_server_url
        )

    def test_global_calendar_filters_classified_tasks_and_keeps_undated_tasks(self):
        async_to_sync(
            global_calendar_filters_classified_tasks_and_keeps_undated_tasks
        )(self.live_server_url)

    def test_invalid_login_focuses_error_summary_and_skip_link(self):
        async_to_sync(invalid_login_focuses_error_summary_and_skip_link)(
            self.live_server_url
        )

    def test_long_content_does_not_overflow_small_viewports(self):
        async_to_sync(long_content_does_not_overflow_small_viewports)(
            self.live_server_url
        )

    def test_service_worker_offline_fallback_never_caches_authenticated_html(self):
        async_to_sync(
            service_worker_offline_fallback_never_caches_authenticated_html
        )(self.live_server_url)

    def test_text_resize_200_percent_layout_stays_usable(self):
        async_to_sync(text_resize_200_percent_layout_stays_usable)(
            self.live_server_url
        )
