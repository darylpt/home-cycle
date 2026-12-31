import hashlib
import re
from datetime import date, timedelta

from asgiref.sync import async_to_sync, sync_to_async
from django.contrib.auth.models import User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.utils import timezone
from households.models import (
    Completion,
    compute_suggested_date,
    CompletionRevision,
    Household,
    Invitation,
    Membership,
    Task,
    TaskCategory,
)
from playwright.async_api import expect, async_playwright


async def accept_confirmation(dialog):
    await dialog.accept()


async def dismiss_confirmation(dialog):
    await dialog.dismiss()


async def expect_top_header(page, h1_id, h1_text):
    heading = page.locator(f"#{h1_id}")
    await expect(heading).to_have_count(1)
    await expect(heading).to_have_class("visually-hidden")
    await expect(heading).to_have_text(h1_text)
    await expect(page.locator(".page-context-header .context-title")).to_be_visible()

async def set_every_n_days(page, days):
    await page.get_by_label("Every N days", exact=False).check()
    await page.get_by_label("Number of days").fill(str(days))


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
            await expect_top_header(page, "home-title", "Care tasks")
            await expect(
                page.get_by_role("link", name="Care tasks", exact=True)
            ).to_have_attribute("aria-current", "page")
            await expect(page.get_by_role("link", name="Calendar")).to_be_visible()
            await expect(
                page.get_by_role("link", name="Household members")
            ).to_be_visible()
            await expect(page.get_by_role("link", name="+ Add task")).to_have_count(0)
            await expect(
                page.get_by_role("link", name="Add your first task")
            ).to_be_visible()
            await expect(page.get_by_text("Your household", exact=True)).to_have_count(0)
            await expect(page.get_by_text("No care tasks yet")).to_be_visible()
            await expect(
                page.get_by_role("link", name="Invite a household member")
            ).to_be_visible()

            await expect(page.locator(".primary-nav")).to_be_visible()
            await expect(page.locator(".mobile-nav")).to_be_hidden()
            await expect(page.get_by_role("link", name="Care tasks", exact=True)).to_have_count(1)
            await page.set_viewport_size({"width": 390, "height": 844})
            await expect(page.locator(".primary-nav")).to_be_hidden()
            await expect(page.locator(".mobile-nav")).to_be_visible()
            await expect(page.get_by_role("link", name="Care tasks", exact=True)).to_have_count(1)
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
                "Care tasks",
                "Calendar",
                "Household members",
                "Settings",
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
            await page.goto(f"{base_url}/signup/")
            await page.get_by_label("Username").fill("task-manager")
            await page.get_by_label("Password", exact=True).fill("Sensible-care-pass-42!")
            await page.get_by_label("Confirm password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Create account").click()

            await page.get_by_role("link", name="Add your first task").click()
            await expect(page.get_by_role("heading", name="Add a care task")).to_be_visible()
            await page.get_by_label("Task name").fill("Maki bath")
            await set_every_n_days(page, "7")
            await page.get_by_role("button", name="Save task").click()

            task = page.get_by_role("article", name="Maki bath")
            await expect(task).to_contain_text("Not logged yet")
            await expect(task).to_contain_text("Target: Every 7 days")
            await task.get_by_role("link", name="Maki bath", exact=True).click()
            await expect(
                page.get_by_role("heading", name="Maki bath", exact=True)
            ).to_be_visible()
            await expect(page.get_by_role("link", name="Edit task")).to_be_visible()
            await page.get_by_role("link", name="Edit task").click()
            await expect(page.get_by_role("heading", name="Edit care task")).to_be_visible()
            await set_every_n_days(page, "10")
            await page.get_by_role("button", name="Save changes").click()
            task = page.get_by_role("article", name="Maki bath")
            await expect(task).to_contain_text("Target: Every 10 days")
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
            await expect(page.locator(".messages")).to_contain_text(
                "Completion recorded for Maki bath."
            )
            task = page.get_by_role("article", name="Maki bath")
            await expect(task).to_contain_text("Done today")
            await expect(task).to_contain_text("Last done")
            await expect(task.get_by_role("link", name="View history")).to_be_visible()
            await expect(task.get_by_role("link", name="Log another date")).to_be_visible()
            await expect(page.get_by_text("Archive task")).to_have_count(0)
            await expect(task.get_by_role("link", name="Edit task")).to_have_count(0)

            await task.get_by_role("link", name="View history").click()
            await expect(
                page.get_by_role("heading", name="Maki bath", exact=True)
            ).to_be_visible()
            await expect(
                page.locator(".page-heading .task-actions")
            ).not_to_contain_text("Archive task")
            archive_details = page.locator(".task-lifecycle details.archive-confirm")
            archive_summary = archive_details.locator("summary")
            await expect(archive_summary).to_be_visible()
            await expect(archive_summary).to_have_text("Archive task")
            await archive_summary.click()
            await expect(
                page.get_by_role("button", name="Confirm archive")
            ).to_be_visible()
            await expect(archive_details).to_have_attribute("open", "")
            await page.get_by_role("link", name="Cancel", exact=True).click()
            await expect(archive_details).not_to_have_attribute("open", "")
            await expect(archive_summary).to_be_focused()
            await expect(
                page.get_by_role("heading", name="Maki bath", exact=True)
            ).to_be_visible()
            await archive_summary.click()
            await page.get_by_role("button", name="Confirm archive").click()
            await expect(page.get_by_role("heading", name="No care tasks yet")).to_be_visible()
            await expect(page.locator(".messages")).to_be_focused()
            await expect(page.locator(".messages")).to_contain_text("Task archived.")
            await page.get_by_role("link", name="Archived tasks").click()
            archived_task = page.get_by_role("article", name="Maki bath")
            await expect(archived_task).to_be_visible()
            await expect(archived_task).to_contain_text("Last done")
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
                page.get_by_role(
                    "article", name=today.strftime('%b %-d, %Y')
                )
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
            await set_every_n_days(page, "7")
            await page.get_by_role("button", name="Save task").click()
            await page.get_by_role("link", name="View history").click()

            await page.get_by_role("link", name="Log completion").click()
            await expect(page.get_by_role("link", name="+ Add task")).to_have_count(0)
            date_field = page.get_by_label("Completion date")
            await expect(date_field).to_have_value(today.isoformat())
            await expect(
                page.get_by_label("Recorded by").locator("option:checked")
            ).to_have_text("history-caregiver")
            await page.get_by_role("button", name="Save completion").click()
            await expect(page).to_have_url(f"{base_url}/")

            await page.get_by_role("link", name="View history").click()
            await page.get_by_role("link", name="Log completion").click()
            await page.get_by_label("Completion date").fill(older)
            await page.get_by_label("Recorded by").select_option("")
            await page.get_by_role("button", name="Save completion").click()
            await expect(page).to_have_url(f"{base_url}/")
            await page.get_by_role("link", name="View history").click()
            dates = await page.locator(".history-list time").evaluate_all(
                "(nodes) => nodes.map((node) => node.getAttribute('datetime'))"
            )
            assert dates == [today.isoformat(), older]

            today_label = today.strftime('%b %-d, %Y')
            corrected_label = date.fromisoformat(corrected).strftime('%b %-d, %Y')
            completion = page.get_by_role("article", name=today_label)
            await completion.get_by_role(
                "link", name=f"Correct completion on {today_label}", exact=True
            ).click()
            await expect(page.get_by_role("link", name="+ Add task")).to_have_count(0)
            await page.get_by_role("button", name="Save correction").click()
            await expect(page.get_by_text("No changes to save.")).to_be_visible()
            await expect(page.locator(".message-info")).to_be_visible()
            await page.get_by_role("link", name="View history").click()

            completion = page.get_by_role("article", name=today_label)
            await completion.get_by_role(
                "link", name=f"Correct completion on {today_label}", exact=True
            ).click()
            await page.get_by_label("Completion date").fill(corrected)
            await page.get_by_label("Recorded by").select_option("")
            await page.get_by_role("button", name="Save correction").click()
            await expect(page).to_have_url(f"{base_url}/")
            await page.get_by_role("link", name="View history").click()
            corrected_entry = page.get_by_role("article", name=corrected_label)
            await expect(corrected_entry).to_contain_text("No member attributed")
            await expect(corrected_entry).to_contain_text("Edited")
            await corrected_entry.get_by_text("Correction history (1)").click()
            await expect(corrected_entry).to_contain_text("Changed by history-caregiver")
            await corrected_entry.get_by_role(
                "button", name=f"Undo correction on {corrected_label}", exact=True
            ).click()
            await expect(page).to_have_url(f"{base_url}/")
            await page.get_by_role("link", name="View history").click()
            restored_entry = page.get_by_role("article", name=today_label)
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
                    await set_every_n_days(page, str(interval))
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
            await expect(cadence).to_contain_text("2 recorded")
            await expect(cadence).not_to_contain_text("Not enough history")
            await expect(cadence).to_contain_text("Done 10 days ago")
            await expect(cadence).to_contain_text(
                f"Last done {(today - timedelta(days=10)).strftime('%b %-d, %Y')}"
            )
            await add_completion("Cadence routine", today - timedelta(days=6))
            cadence = page.get_by_role("article", name="Cadence routine")
            await expect(cadence).to_contain_text("Done 6 days ago")
            await expect(cadence.locator(".task-cadence")).to_contain_text("5 days")
            await expect(cadence).to_contain_text(
                f"Suggested: {(today - timedelta(days=2)).strftime('%b %-d, %Y')}"
            )

            await add_completion("Cadence routine", today)
            await expect(cadence).to_contain_text("Done today")
            cadence = page.get_by_role("article", name="Cadence routine")
            await expect(cadence.locator(".task-cadence")).to_contain_text("6 days")
            await expect(cadence).to_contain_text(
                f"Suggested: {(today + timedelta(days=4)).strftime('%b %-d, %Y')}"
            )

            await cadence.get_by_role("link", name="Cadence routine", exact=True).click()
            await page.get_by_role("link", name="Edit task").click()
            await set_every_n_days(page, "8")
            await page.get_by_role("button", name="Save changes").click()
            cadence = page.get_by_role("article", name="Cadence routine")
            await expect(cadence.locator(".task-cadence")).to_contain_text("6 days")
            await expect(cadence).to_contain_text(
                f"Suggested: {(today + timedelta(days=8)).strftime('%b %-d, %Y')}"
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
            await expect(no_target).not_to_contain_text("Suggested:")

            done_today_names = await page.locator(
                'section[aria-labelledby="done-today-heading"] article h3'
            ).all_text_contents()
            assert done_today_names == [
                "Sooner routine",
                "Cadence routine",
            ]
            remaining_names = await page.locator(
                'section[aria-labelledby="remaining-tasks-heading"] article h3'
            ).all_text_contents()
            assert remaining_names == [
                "Never routine",
                "No target routine",
            ]

            await cadence.get_by_role("link", name="View history").click()
            latest = page.get_by_role(
                "article",
                name=today.strftime('%b %-d, %Y'),
            )
            await latest.get_by_role(
                "link", name=f"Correct completion on {today.strftime('%b %-d, %Y')}", exact=True
            ).click()
            corrected_date = today - timedelta(days=18)
            await page.get_by_label("Completion date").fill(corrected_date.isoformat())
            await page.get_by_role("button", name="Save correction").click()
            await expect(page).to_have_url(f"{base_url}/")
            await page.get_by_role("article", name="Cadence routine").get_by_role(
                "link", name="View history"
            ).click()
            summary = page.get_by_role("region", name="Task summary")
            await expect(summary.locator(".task-cadence")).to_contain_text("4 days")
            await expect(summary).to_contain_text("6 days ago")
            await expect(summary).to_contain_text("Last done")
            await expect(summary).to_contain_text(
                (today - timedelta(days=6)).strftime('%b %-d, %Y')
            )
            await expect(summary.locator(".task-suggestion")).to_contain_text(
                (today + timedelta(days=2)).strftime('%b %-d, %Y')
            )
            await expect(summary).to_contain_text("Suggested next date")
            corrected_entry = page.get_by_role(
                "article",
                name=corrected_date.strftime('%b %-d, %Y'),
            )
            await corrected_entry.get_by_role(
                "button",
                name=f"Undo correction on {corrected_date.strftime('%b %-d, %Y')}",
                exact=True,
            ).click()
            await expect(page).to_have_url(f"{base_url}/")
            await page.get_by_role("article", name="Cadence routine").get_by_role(
                "link", name="View history"
            ).click()
            summary = page.get_by_role("region", name="Task summary")
            await expect(summary.locator(".task-cadence")).to_contain_text("6 days")
            await expect(summary).to_contain_text("Today")
            await expect(summary).to_contain_text("Last done")
            await expect(summary).to_contain_text(
                today.strftime('%b %-d, %Y')
            )
            await expect(summary.locator(".task-suggestion")).to_contain_text(
                (today + timedelta(days=8)).strftime('%b %-d, %Y')
            )
            await page.get_by_role("link", name="Back to care tasks").click()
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
            await set_every_n_days(owner, "7")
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
                invitee.get_by_role("article", name=today.strftime('%b %-d, %Y'))
            ).to_contain_text("Recorded by member-inviter")
            await invitee.get_by_role("link", name="Log completion").click()
            await invitee.get_by_label("Completion date").fill(earlier.isoformat())
            await expect(
                invitee.get_by_label("Recorded by").locator("option:checked")
            ).to_have_text("member-invitee")
            await invitee.get_by_role("button", name="Save completion").click()
            await expect(invitee).to_have_url(f"{base_url}/")
            await invitee.get_by_role("article", name="Shared bath").get_by_role(
                "link", name="View history"
            ).click()
            await expect(
                invitee.get_by_role("article", name=earlier.strftime('%b %-d, %Y'))
            ).to_contain_text("Recorded by member-invitee")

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
            await owner.get_by_role("link", name="Care tasks", exact=True).click()
            await owner.get_by_role("link", name="View history").click()
            await expect(
                owner.get_by_role("article", name=earlier.strftime('%b %-d, %Y'))
            ).to_contain_text("Recorded by member-invitee")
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
                    await set_every_n_days(page, str(interval))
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
                "link", name="Bedding wash", exact=True
            ).click()
            await page.locator(".archive-confirm > summary").click()
            await page.get_by_role("button", name="Confirm archive").click()
            await expect(page).to_have_url(f"{base_url}/")
            await page.get_by_role("link", name="Calendar").click()
            await expect_top_header(page, "calendar-title", "Calendar")
            await expect(page.locator(".calendar-modes")).to_have_count(0)
            await expect(page.locator(".calendar-grid")).to_be_visible()
            await expect(page.locator(".calendar-grid .calendar-entry")).to_have_count(0)
            await page.get_by_role("link", name="Previous month").click()
            await expect(
                page.get_by_role("heading", name=previous_month.strftime("%B %Y"))
            ).to_be_visible()

            calendar_grid = page.locator(".calendar-grid")
            legend = page.locator(".calendar-legend")
            await expect(legend).to_contain_text("Completed")
            await expect(legend).to_contain_text("Suggested (estimate)")
            await expect(legend).to_contain_text("Archived")
            await expect(legend.locator(".calendar-legend-chip.is-completed svg")).to_be_visible()
            await expect(legend.locator(".calendar-legend-chip.is-suggested svg")).to_be_visible()
            await expect(calendar_grid.get_by_text("Completed", exact=True)).to_have_count(0)
            await expect(calendar_grid.get_by_text("Suggested", exact=True)).to_have_count(0)
            await expect(calendar_grid.locator(".calendar-entry-kind")).to_have_count(0)
            await expect(
                calendar_grid.get_by_role("link", name="Completed: Plant care", exact=True)
            ).to_have_count(2)
            await expect(
                calendar_grid.get_by_role("link", name="Suggested estimate: Plant care", exact=True)
            ).to_have_count(1)
            await expect(
                calendar_grid.get_by_role("link", name="Completed: Bedding wash Archived", exact=True)
            ).to_have_count(1)
            archived_entry = calendar_grid.get_by_role(
                "link", name="Completed: Bedding wash Archived", exact=True
            ).locator("..")
            await expect(archived_entry.locator(".calendar-entry-archived")).to_contain_text("Archived")
            archived_entry_icon = archived_entry.locator(".calendar-entry-icon svg")
            await expect(archived_entry_icon).to_have_attribute("aria-hidden", "true")
            await expect(
                calendar_grid.locator(f'td[data-date="{suggested_date.isoformat()}"]')
                .locator(".calendar-entry.is-suggested .calendar-entry-link")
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
            await expect(
                agenda.get_by_role("link", name="Completed: Plant care", exact=True)
            ).to_have_count(2)
            await expect(
                agenda.get_by_role("link", name="Suggested estimate: Plant care", exact=True)
            ).to_have_count(1)
            await expect(
                agenda.get_by_role("link", name="Completed: Bedding wash Archived", exact=True)
            ).to_have_count(1)
            archived_agenda_entry = agenda.get_by_role(
                "link", name="Completed: Bedding wash Archived", exact=True
            ).locator("..")
            await expect(
                archived_agenda_entry.locator(".calendar-entry-archived")
            ).to_contain_text("Archived")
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
            await expect(page.get_by_text("No completions, scheduled dates, or suggested dates in")).to_be_visible()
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
                await set_every_n_days(page, str(interval))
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
            await expect_top_header(page, "calendar-title", "Calendar")
            panel = page.get_by_role("region", name="Upcoming dates")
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
            await expect_top_header(page, "calendar-title", "Calendar")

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
                page.get_by_text("No completions, scheduled dates, or suggested dates in")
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
            await expect(
                agenda.get_by_role(
                    "link", name="Suggested estimate: 90 day task", exact=True
                )
            ).to_have_count(1)
            await expect(agenda.get_by_text("Suggested", exact=True)).to_have_count(0)
            await expect(agenda.locator(".calendar-entry-kind")).to_have_count(0)
            await expect(page.locator(".calendar-legend")).to_contain_text(
                "Suggested (estimate)"
            )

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
                    await set_every_n_days(page, str(interval))
                await page.get_by_role("button", name="Save task").click()
                task_count += 1

            await create_task("Maki bath", "Dogs", "Bath", interval=1)
            await create_task("Maki vet", "Dogs", "Veterinary")
            await create_task("Motorcycle gas", "Motorcycle", "Gas")
            await create_task("Unsorted task")

            task = page.get_by_role("article", name="Maki vet")
            await task.get_by_role("link", name="Maki vet", exact=True).click()
            await page.get_by_role("link", name="Edit task").click()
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
            await expect_top_header(page, "calendar-title", "Calendar")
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
            await expect(
                today_cell.get_by_role("link", name="Completed: Maki bath", exact=True)
            ).to_have_count(1)
            if not same_month:
                await page.get_by_role("link", name="Next month").click()
                selected_month = suggested_date
                await expect(
                    page.get_by_role("heading", name=selected_month.strftime("%B %Y"))
                ).to_be_visible()
            await expect(calendar_grid.get_by_role("link", name="Maki bath")).to_have_count(
                expected_bath_entries
            )
            await expect(
                calendar_grid.get_by_role("link", name="Suggested estimate: Maki bath", exact=True)
            ).to_have_count(1)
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
            await expect(category_filters.get_by_role("link", name="Dogs", exact=True)).to_have_attribute(
                "data-ancestor", "true"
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
            await expect(
                page.locator(".page-context-header").get_by_role(
                    "link", name="Add a task", exact=True
                )
            ).to_be_visible()
            await expect(
                page.locator(".account-menu").get_by_role("link", name="+ Add task")
            ).to_have_count(0)
            await page.set_viewport_size({"width": 320, "height": 700})
            assert await page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
            brand_box = await page.locator(".brand").bounding_box()
            account_box = await page.locator(".account-menu").bounding_box()
            add_task_box = await page.locator(".page-context-header").get_by_role(
                "link", name="Add a task", exact=True
            ).bounding_box()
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
            assert abs(signout_box["y"] - account_box["y"]) <= 6
            assert add_task_box["y"] >= header_box["y"] + header_box["height"] - 1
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
            await set_every_n_days(page, "7")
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
                invitee.locator("#home-title")
            ).to_have_count(1)
            await expect(invitee.locator("#home-title")).to_have_class(
                "visually-hidden"
            )
            await expect(
                invitee.locator(".page-context-header .context-title")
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
                            agenda.locator(".calendar-entry-link").filter(has_text=long_task).first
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
            await set_every_n_days(page, "7")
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
                "article", name=today.strftime('%b %-d, %Y')
            )
            await completion.get_by_role(
                "link",
                name=f"Correct completion on {today.strftime('%b %-d, %Y')}",
                exact=True,
            ).click()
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
                        const contextTitle = document.querySelector(
                            ".page-context-header .context-title"
                        );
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
                            h1Hidden: h1 ? h1.classList.contains("visually-hidden") : false,
                            h1Text: h1 ? h1.textContent.trim() : null,
                            contextTitle: contextTitle ? rect(contextTitle) : null,
                            contextTitleFont: contextTitle
                                ? parseFloat(getComputedStyle(contextTitle).fontSize)
                                : null,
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
                assert metrics["h1Text"], path
                top_level = path == "/" or path.startswith("/calendar/")
                if top_level:
                    assert metrics["h1Hidden"] is True, (path, metrics["h1"])
                    assert metrics["contextTitle"] is not None, path
                    context_title = metrics["contextTitle"]
                    assert context_title["width"] >= 120, (path, context_title)
                    assert context_title["left"] >= -1, (path, context_title)
                    assert context_title["right"] <= metrics["innerWidth"] + 1, (
                        path,
                        context_title,
                    )
                    assert metrics["contextTitleFont"] >= 30, (
                        path,
                        metrics["contextTitleFont"],
                    )
                else:
                    assert metrics["h1Hidden"] is False, (path, metrics["h1"])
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



async def calendar_encoding_current_month_and_mobile_today(base_url):
    today = timezone.localdate()
    first_day = today.replace(day=1)

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page(viewport={"width": 1280, "height": 800})
            page.on("dialog", accept_confirmation)
            page.set_default_timeout(8000)
            await page.goto(f"{base_url}/signup/")
            await page.get_by_label("Username").fill("calendar-encoding-e2e")
            await page.get_by_label("Password", exact=True).fill("Sensible-care-pass-42!")
            await page.get_by_label("Confirm password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Create account").click()
            await expect(page).to_have_url(f"{base_url}/")

            await page.get_by_role("link", name="Calendar").click()
            empty_calendar = page.locator(".empty-state.calendar-empty-state")
            await expect(empty_calendar).to_be_visible()
            await expect(empty_calendar.get_by_role("heading", name="No tasks yet")).to_be_visible()
            await expect(
                empty_calendar.get_by_role("link", name="Add a task", exact=True)
            ).to_be_visible()
            await expect(page.locator(".calendar-grid")).to_have_count(0)
            await expect(page.locator(".calendar-filters")).to_have_count(0)
            await expect(page.get_by_role("link", name="+ Add task")).to_have_count(0)

            await page.get_by_role("link", name="Care tasks", exact=True).click()
            task_count = 0

            async def create_task(name, category="", subcategory="", interval=None):
                nonlocal task_count
                add_link = "Add your first task" if task_count == 0 else "Add a task"
                await page.get_by_role("link", name=add_link, exact=True).click()
                await page.get_by_label("Task name").fill(name)
                await page.get_by_label("Category", exact=True).fill(category)
                await page.get_by_label("Subcategory", exact=True).fill(subcategory)
                if interval:
                    await set_every_n_days(page, str(interval))
                await page.get_by_role("button", name="Save task").click()
                await expect(page).to_have_url(f"{base_url}/")
                task_count += 1

            async def log_completion(task_name, completed_on, archive=False):
                await page.get_by_role("article", name=task_name).get_by_role(
                    "link", name=task_name, exact=True
                ).click()
                await page.get_by_role("link", name="Log completion").click()
                await page.get_by_label("Completion date").fill(completed_on.isoformat())
                await page.get_by_role("button", name="Save completion").click()
                await expect(page).to_have_url(f"{base_url}/")
                if archive:
                    await page.get_by_role("article", name=task_name).get_by_role(
                        "link", name=task_name, exact=True
                    ).click()
                    await page.locator(".archive-confirm > summary").click()
                    await page.get_by_role("button", name="Confirm archive").click()
                    await expect(page).to_have_url(f"{base_url}/")

            await create_task("Plant care", "Dogs", "Bath", interval=2)
            await create_task("Today task")
            await create_task("Archived care")
            await create_task("Pillowcase thoroughly counters")
            await log_completion("Plant care", first_day)
            await log_completion("Today task", today)
            await log_completion("Archived care", first_day, archive=True)
            await log_completion("Pillowcase thoroughly counters", today)

            await page.get_by_role("link", name="Calendar").click()
            await expect(
                page.get_by_role("heading", name=today.strftime("%B %Y"))
            ).to_be_visible()
            legend = page.locator(".calendar-legend")
            await expect(legend).to_be_visible()
            await expect(legend).to_contain_text("Completed")
            await expect(legend).to_contain_text("Scheduled")
            await expect(legend).to_contain_text("Suggested (estimate)")
            await expect(legend).to_contain_text("Archived")
            await expect(legend.locator("svg")).to_have_count(4)
            await expect(
                legend.locator(".calendar-legend-chip.is-completed svg")
            ).to_have_attribute("aria-hidden", "true")
            await expect(
                legend.locator(".calendar-legend-chip.is-scheduled svg")
            ).to_have_attribute("aria-hidden", "true")
            await expect(
                legend.locator(".calendar-legend-chip.is-suggested svg")
            ).to_have_attribute("aria-hidden", "true")

            calendar_grid = page.locator(".calendar-grid")
            await expect(
                calendar_grid.get_by_role("link", name="Completed: Plant care", exact=True)
            ).to_have_count(1)
            await expect(
                calendar_grid.get_by_role("link", name="Suggested estimate: Plant care", exact=True)
            ).to_have_count(1)
            await expect(
                calendar_grid.get_by_role("link", name="Completed: Today task", exact=True)
            ).to_have_count(1)
            await expect(
                calendar_grid.get_by_role("link", name="Completed: Archived care Archived", exact=True)
            ).to_have_count(1)
            await expect(calendar_grid.get_by_text("Completed", exact=True)).to_have_count(0)
            await expect(calendar_grid.get_by_text("Suggested", exact=True)).to_have_count(0)
            archived_entry = calendar_grid.get_by_role(
                "link", name="Completed: Archived care Archived", exact=True
            ).locator("..")
            await expect(archived_entry.locator(".calendar-entry-archived")).to_contain_text(
                "Archived"
            )
            await expect(
                calendar_grid.locator(".calendar-entry svg").first
            ).to_have_attribute("aria-hidden", "true")

            completed_style = await page.locator(
                ".calendar-entry.is-completed .calendar-entry-link"
            ).first.evaluate(
                "(el) => { const s = getComputedStyle(el); return {borderTop: s.borderTopStyle, borderLeft: s.borderLeftStyle, bg: s.backgroundColor}; }"
            )
            suggested_style = await page.locator(
                ".calendar-entry.is-suggested .calendar-entry-link"
            ).first.evaluate(
                "(el) => { const s = getComputedStyle(el); return {borderTop: s.borderTopStyle, borderLeft: s.borderLeftStyle, bg: s.backgroundColor}; }"
            )
            assert completed_style["borderTop"] == "solid"
            assert completed_style["borderLeft"] == "solid"
            assert suggested_style["borderTop"] == "dashed"
            assert suggested_style["borderLeft"] == "dashed"
            assert completed_style["bg"] != suggested_style["bg"]
            archived_style = await page.locator(
                ".calendar-entry.is-archived .calendar-entry-link"
            ).first.evaluate(
                "(el) => { const s = getComputedStyle(el); return {borderTop: s.borderTopColor, borderLeft: s.borderLeftColor, bg: s.backgroundColor, color: s.color}; }"
            )
            assert archived_style["borderTop"] == "rgb(115, 127, 120)"
            assert archived_style["borderLeft"] == "rgb(115, 127, 120)"
            assert archived_style["bg"] == "rgb(239, 237, 230)"
            assert archived_style["color"] == "rgb(29, 42, 37)"
            archived_link_name = await calendar_grid.locator(
                ".calendar-entry.is-archived .calendar-entry-link"
            ).first.evaluate(r"(el) => el.textContent.replace(/\s+/g, ' ').trim()")
            assert "Completed:" in archived_link_name and "Archived" in archived_link_name

            today_style = await page.locator(
                ".calendar-day.is-today .calendar-date"
            ).evaluate(
                "(el) => { const s = getComputedStyle(el); return {bg: s.backgroundColor, color: s.color}; }"
            )
            assert today_style["bg"] == "rgb(40, 99, 79)"
            assert today_style["color"] == "rgb(255, 255, 255)"
            await expect(
                page.locator(".page-context-header").get_by_role(
                    "link", name="Add a task", exact=True
                )
            ).to_be_visible()
            await expect(
                page.locator(".account-menu").get_by_role("link", name="+ Add task")
            ).to_have_count(0)

            async def measure_word_wrapping():
                await page.evaluate(
                    "() => new Promise((resolve) => requestAnimationFrame(() => resolve()))"
                )
                return await page.evaluate(
                    """() => {
                        const links = [...document.querySelectorAll(".calendar-grid .calendar-entry-link")];
                        const link = links.find((el) => {
                            const title = el.querySelector(".calendar-entry-title");
                            return title && title.textContent.includes("Pillowcase");
                        });
                        if (!link) return {found: false};
                        const title = link.querySelector(".calendar-entry-title");
                        const icon = link.querySelector(".calendar-entry-icon");
                        const titleRect = title.getBoundingClientRect();
                        const iconRect = icon.getBoundingClientRect();
                        const node = title.firstChild;
                        const text = node.textContent;
                        const wordLines = {};
                        for (const word of ["Pillowcase", "thoroughly", "counters"]) {
                            const start = text.indexOf(word);
                            const tops = new Set();
                            for (let index = start; index < start + word.length; index += 1) {
                                const range = document.createRange();
                                range.setStart(node, index);
                                range.setEnd(node, index + 1);
                                tops.add(Math.round(range.getBoundingClientRect().top));
                            }
                            wordLines[word] = tops.size;
                        }
                        return {
                            found: true,
                            linkOverflow: link.scrollWidth - link.clientWidth,
                            titleHeight: titleRect.height,
                            iconTopDelta: iconRect.top - titleRect.top,
                            iconCenter: iconRect.top + iconRect.height / 2,
                            titleCenter: titleRect.top + titleRect.height / 2,
                            wordLines,
                        };
                    }"""
                )

            for width in (1280, 768):
                await page.set_viewport_size({"width": width, "height": 900})
                metrics = await measure_word_wrapping()
                assert metrics["found"] is True, width
                assert metrics["linkOverflow"] <= 1, (width, metrics)
                assert metrics["wordLines"] == {
                    "Pillowcase": 1,
                    "thoroughly": 1,
                    "counters": 1,
                }, (width, metrics)
                assert metrics["iconTopDelta"] >= -1, (width, metrics)
                assert metrics["iconTopDelta"] <= 8, (width, metrics)
                if metrics["titleHeight"] > 30:
                    assert metrics["iconCenter"] < metrics["titleCenter"], (width, metrics)
                archived_metrics = await page.evaluate(
                    """() => {
                        const tag = document.querySelector(".calendar-grid .calendar-entry.is-archived .calendar-entry-archived");
                        if (!tag) return null;
                        const link = tag.closest(".calendar-entry-link");
                        const text = tag.querySelector("span").firstChild;
                        const tops = new Set();
                        for (let index = 0; index < text.textContent.length; index += 1) {
                            const range = document.createRange();
                            range.setStart(text, index);
                            range.setEnd(text, index + 1);
                            tops.add(Math.round(range.getBoundingClientRect().top));
                        }
                        const rect = tag.getBoundingClientRect();
                        const linkRect = link.getBoundingClientRect();
                        return {
                            whiteSpace: getComputedStyle(tag).whiteSpace,
                            lines: tops.size,
                            within: rect.right <= linkRect.right + 1,
                            overflow: link.scrollWidth - link.clientWidth,
                        };
                    }"""
                )
                assert archived_metrics is not None, width
                assert archived_metrics["whiteSpace"] == "nowrap", (width, archived_metrics)
                assert archived_metrics["lines"] == 1, (width, archived_metrics)
                assert archived_metrics["within"] is True, (width, archived_metrics)
                assert archived_metrics["overflow"] <= 1, (width, archived_metrics)
                assert await page.evaluate(
                    "document.documentElement.scrollWidth <= window.innerWidth"
                ), width
            await page.set_viewport_size({"width": 1280, "height": 800})

            await page.get_by_role("link", name="Previous month").click()
            current_month_link = page.locator(".calendar-current-month").get_by_role(
                "link", name="Current month"
            )
            await expect(current_month_link).to_be_visible()
            await current_month_link.click()
            await expect(
                page.get_by_role("heading", name=today.strftime("%B %Y"))
            ).to_be_visible()

            await page.set_viewport_size({"width": 390, "height": 844})
            filters = page.locator("[data-calendar-filters]")
            assert await filters.evaluate("(node) => node.open") is False
            await expect(legend).to_be_visible()
            await expect(page.locator(".calendar-grid-wrap")).not_to_be_visible()
            agenda = page.locator(".calendar-agenda")
            await expect(agenda).to_be_visible()
            today_heading = agenda.locator('h3[aria-current="date"]')
            await expect(today_heading).to_be_visible()
            await expect(today_heading.locator(".today-cue")).to_have_text("Today")
            await expect(
                agenda.get_by_role("link", name="Completed: Today task", exact=True)
            ).to_be_visible()

            await page.set_viewport_size({"width": 1280, "height": 800})
            await expect(filters).to_have_attribute("open", "")
            category_filters = page.get_by_role("navigation", name="Filter by category")
            await category_filters.get_by_role("link", name="Dogs", exact=True).click()
            subcategory_filters = page.get_by_role("navigation", name="Filter by subcategory")
            await subcategory_filters.get_by_role("link", name="Bath", exact=True).click()
            dogs_link = category_filters.get_by_role("link", name="Dogs", exact=True)
            await expect(dogs_link).not_to_have_attribute("aria-current", "true")
            await expect(dogs_link).to_have_attribute("data-ancestor", "true")
            assert await page.locator('.calendar-filters a[aria-current="true"]').count() == 1
            await expect(
                page.locator(".task-filter-list li.is-archived .tag-archived")
            ).to_have_text("Archived")
        finally:
            await browser.close()


async def tablet_768_header_and_filter_disclosure(base_url):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page(viewport={"width": 768, "height": 1024})
            page.set_default_timeout(8000)
            await page.goto(f"{base_url}/signup/")
            await page.get_by_label("Username").fill("tablet-768-user")
            await page.get_by_label("Password", exact=True).fill("Sensible-care-pass-42!")
            await page.get_by_label("Confirm password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Create account").click()
            await page.get_by_role("link", name="Add your first task").click()
            await page.get_by_label("Task name").fill("Tablet task")
            await page.get_by_role("button", name="Save task").click()
            await expect(page).to_have_url(f"{base_url}/")
            task_href = await page.get_by_role("article", name="Tablet task").get_by_role(
                "link", name="Tablet task", exact=True
            ).get_attribute("href")
            assert task_href is not None
            task_path = task_href.split("?", 1)[0]

            await page.get_by_role("link", name="Calendar").click()
            await expect(page.locator("[data-calendar-filters]")).to_be_visible()
            filters = page.locator("[data-calendar-filters]")
            assert await filters.evaluate("(node) => node.open") is False
            await expect(page.locator(".calendar-grid")).to_be_visible()
            await expect(page.locator(".weekday-short").first).to_be_visible()
            await expect(
                page.locator(".page-context-header").get_by_role(
                    "link", name="Add a task", exact=True
                )
            ).to_be_visible()
            await expect(
                page.locator(".account-menu").get_by_role("link", name="+ Add task")
            ).to_have_count(0)
            await expect(page.locator(".account-name")).to_be_hidden()
            await expect(page.locator(".primary-nav")).to_be_visible()
            await expect(page.locator(".mobile-nav")).to_be_hidden()
            assert await page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
            header_box = await page.locator(".site-header").bounding_box()
            brand_box = await page.locator(".brand").bounding_box()
            nav_box = await page.locator(".primary-nav").bounding_box()
            account_box = await page.locator(".account-menu").bounding_box()
            assert all(box is not None for box in (header_box, brand_box, nav_box, account_box))
            assert header_box["height"] <= 92
            assert abs(brand_box["y"] - nav_box["y"]) <= 10
            assert abs(brand_box["y"] - account_box["y"]) <= 10

            await page.goto(f"{base_url}/members/")
            await expect(page.get_by_role("link", name="+ Add task")).to_have_count(0)
            assert await page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
            header_box = await page.locator(".site-header").bounding_box()
            assert header_box is not None and header_box["height"] <= 92

            await page.goto(f"{base_url}{task_path}")
            await expect(page.get_by_role("link", name="+ Add task")).to_have_count(0)
            assert await page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
            header_box = await page.locator(".site-header").bounding_box()
            assert header_box is not None and header_box["height"] <= 92

            task_id = task_path.strip("/").split("/")[-1]
            await page.goto(f"{base_url}/calendar/?task={task_id}")
            assert await page.locator("[data-calendar-filters]").evaluate(
                "(node) => node.open"
            ) is True
        finally:
            await browser.close()


async def form_errors_and_status_pages(base_url):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page(viewport={"width": 1280, "height": 800})
            page.set_default_timeout(8000)
            await page.goto(f"{base_url}/signup/")
            await page.get_by_label("Username").fill("form-error-e2e")
            await page.get_by_label("Password", exact=True).fill("Sensible-care-pass-42!")
            await page.get_by_label("Confirm password").fill("Different-care-pass-42!")
            await page.get_by_role("button", name="Create account").click()
            field_error = page.locator("#id_password2_error")
            await expect(field_error).to_be_visible()
            await expect(page.locator("#id_password2")).to_be_focused()
            await expect(field_error.locator("ul")).to_have_count(0)
            await expect(field_error.locator(".field-error-text")).to_be_visible()
            border_color = await page.locator("#id_password2").evaluate(
                "(el) => getComputedStyle(el).borderColor"
            )
            assert border_color == "rgb(155, 56, 49)"

            await page.goto(f"{base_url}/login/")
            await page.get_by_label("Username").fill("missing-account")
            await page.get_by_label("Password").fill("Wrong-pass-42!")
            await page.get_by_role("button", name="Sign in").click()
            summary = page.locator("#form-non-field-errors")
            await expect(summary).to_be_visible()
            await expect(summary).to_be_focused()
            summary_style = await summary.evaluate(
                "(el) => { const s = getComputedStyle(el); return {bg: s.backgroundColor, borderLeft: s.borderLeftColor, paddingLeft: s.paddingLeft}; }"
            )
            assert summary_style["bg"] == "rgb(248, 235, 233)"
            assert summary_style["borderLeft"] == "rgb(155, 56, 49)"
            assert float(summary_style["paddingLeft"].replace("px", "")) > 0

            offline = await browser.new_page(viewport={"width": 1280, "height": 800})
            offline.set_default_timeout(8000)
            await offline.goto(f"{base_url}/offline/")
            await expect(offline.get_by_role("heading", name="You are offline")).to_be_visible()
            await expect(offline.locator(".site-header .brand")).to_be_visible()
            await expect(offline.locator(".skip-link")).to_have_count(1)
            await expect(offline.locator(".status-state svg")).to_have_attribute(
                "aria-hidden", "true"
            )
            assert "✺" not in (await offline.content())
            offline_metrics = await offline.locator(".status-state").evaluate(
                "(el) => ({width: el.getBoundingClientRect().width, h1: parseFloat(getComputedStyle(el.querySelector('h1')).fontSize)})"
            )
            assert offline_metrics["width"] <= 544
            assert offline_metrics["h1"] >= 28
            await expect(offline.locator("[data-offline-status]")).to_have_attribute(
                "role", "status"
            )
            await expect(offline.locator("[data-offline-status]")).to_have_attribute(
                "aria-live", "polite"
            )
            await offline.context.set_offline(True)
            await offline.get_by_role("button", name="Try again").click()
            await expect(offline.locator("[data-offline-status]")).to_contain_text(
                "Still offline"
            )
            status_style = await offline.locator("[data-offline-status]").evaluate(
                "(el) => { const s = getComputedStyle(el); return {color: s.color, bg: s.backgroundColor}; }"
            )
            assert status_style["color"] == "rgb(155, 56, 49)"
            assert status_style["bg"] == "rgb(248, 235, 233)"
            await offline.context.set_offline(False)
            await offline.close()

            unavailable = await browser.new_page(viewport={"width": 1280, "height": 800})
            response = await unavailable.goto(f"{base_url}/invitations/not-a-real-token/")
            assert response is not None and response.status == 410
            await expect(
                unavailable.get_by_role("heading", name="Invitation unavailable")
            ).to_be_visible()
            await expect(unavailable.locator(".status-state svg")).to_have_attribute(
                "aria-hidden", "true"
            )
            unavailable_html = await unavailable.content()
            for glyph in ("✦", "⌂", "✺"):
                assert glyph not in unavailable_html
            unavailable_metrics = await unavailable.locator(".status-state").evaluate(
                "(el) => ({width: el.getBoundingClientRect().width, h1: parseFloat(getComputedStyle(el.querySelector('h1')).fontSize)})"
            )
            assert unavailable_metrics["width"] <= 544
            assert unavailable_metrics["h1"] >= 28
            await unavailable.close()

            await sync_to_async(User.objects.create_user)(
                username="memberless-e2e",
                password="Memberless-pass-42!",
            )
            forbidden = await browser.new_page(viewport={"width": 1280, "height": 800})
            await forbidden.goto(f"{base_url}/login/")
            await forbidden.get_by_label("Username").fill("memberless-e2e")
            await forbidden.get_by_label("Password").fill("Memberless-pass-42!")
            await forbidden.get_by_role("button", name="Sign in").click()
            response = await forbidden.goto(f"{base_url}/")
            assert response is not None and response.status == 403
            await expect(
                forbidden.get_by_role("heading", name="No household access")
            ).to_be_visible()
            await expect(forbidden.locator(".status-state svg")).to_have_attribute(
                "aria-hidden", "true"
            )
            assert "⌂" not in (await forbidden.content())
            forbidden_metrics = await forbidden.locator(".status-state").evaluate(
                "(el) => ({width: el.getBoundingClientRect().width, h1: parseFloat(getComputedStyle(el.querySelector('h1')).fontSize)})"
            )
            assert forbidden_metrics["width"] <= 544
            assert forbidden_metrics["h1"] >= 28
            await forbidden.close()

            await page.goto(f"{base_url}/signup/")
            await page.get_by_label("Username").fill("form-task-user")
            await page.get_by_label("Password", exact=True).fill("Sensible-care-pass-42!")
            await page.get_by_label("Confirm password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Create account").click()
            await page.goto(f"{base_url}/tasks/new/")
            await expect(page.locator(".required-mark")).to_have_count(1)
            await expect(page.locator(".required-mark")).to_have_text("Required")
            await page.get_by_label("Task name").fill("Walk dog")
            await page.get_by_label("Subcategory", exact=True).fill("Morning")
            await page.get_by_role("button", name="Save task").click()
            subcategory_error = page.locator("#id_subcategory_label_error")
            await expect(subcategory_error).to_be_visible()
            await expect(page.locator("#id_subcategory_label")).to_be_focused()
            help_text = page.locator("#id_subcategory_label_helptext")
            await expect(help_text).to_be_visible()
            order = await page.evaluate(
                """() => {
                    const error = document.querySelector("#id_subcategory_label_error");
                    const help = document.querySelector("#id_subcategory_label_helptext");
                    return Boolean(error.compareDocumentPosition(help) & Node.DOCUMENT_POSITION_FOLLOWING);
                }"""
            )
            assert order
            error_style = await page.locator("#id_subcategory_label").evaluate(
                "(el) => { const s = getComputedStyle(el); return {border: s.borderColor, outline: s.outlineColor}; }"
            )
            assert error_style["border"] == "rgb(155, 56, 49)"
            assert error_style["outline"] == "rgb(155, 56, 49)"

            await page.goto(f"{base_url}/tasks/new/")
            await page.get_by_label("Task name").fill("Walk dog radio")
            await page.evaluate(
                """() => {
                    const form = document.querySelector("form[data-task-form]");
                    form.querySelectorAll('input[name="scheduling_mode"]').forEach((input) => {
                        input.checked = false;
                    });
                    const bogus = document.createElement("input");
                    bogus.type = "hidden";
                    bogus.name = "scheduling_mode";
                    bogus.value = "bogus";
                    form.appendChild(bogus);
                }"""
            )
            await page.get_by_role("button", name="Save task").click()
            radiogroup = page.get_by_role("radiogroup", name="Scheduling mode")
            await expect(radiogroup).to_be_visible()
            await expect(radiogroup).to_have_attribute(
                "aria-labelledby", "id_scheduling_mode_legend"
            )
            await expect(radiogroup).to_have_attribute(
                "aria-describedby",
                "id_scheduling_mode_helptext id_scheduling_mode_error",
            )
            await expect(radiogroup).to_have_attribute("aria-invalid", "true")
            fieldset = page.locator("fieldset.field-fieldset").filter(
                has=page.locator("#id_scheduling_mode_legend")
            )
            await expect(fieldset).to_have_attribute(
                "class", "field field-fieldset"
            )
            assert await fieldset.get_attribute("aria-describedby") is None
            assert await fieldset.get_attribute("aria-invalid") is None
            radio_attrs = await page.locator(
                'input[name="scheduling_mode"]'
            ).evaluate_all(
                """(inputs) => inputs.map((input) => ({
                    describedby: input.getAttribute("aria-describedby"),
                    invalid: input.getAttribute("aria-invalid"),
                }))"""
            )
            assert len(radio_attrs) == 2, radio_attrs
            assert all(
                attrs["describedby"] is None and attrs["invalid"] is None
                for attrs in radio_attrs
            ), radio_attrs
            await expect(page.locator("#id_scheduling_mode_0")).to_be_focused()
            order = await page.evaluate(
                """() => {
                    const error = document.querySelector("#id_scheduling_mode_error");
                    const help = document.querySelector("#id_scheduling_mode_helptext");
                    return Boolean(error.compareDocumentPosition(help) & Node.DOCUMENT_POSITION_FOLLOWING);
                }"""
            )
            assert order
        finally:
            await browser.close()


async def members_status_pills_and_revoke_aria(base_url):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page(viewport={"width": 1280, "height": 800})
            page.on("dialog", accept_confirmation)
            page.set_default_timeout(8000)
            await page.goto(f"{base_url}/signup/")
            await page.get_by_label("Username").fill("members-e2e-owner")
            await page.get_by_label("Password", exact=True).fill("Sensible-care-pass-42!")
            await page.get_by_label("Confirm password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Create account").click()
            await page.get_by_role("link", name="Household members").click()
            await expect(page.get_by_role("link", name="+ Add task")).to_have_count(0)
            await expect(page.locator("#members-title")).to_have_count(1)
            await expect(page.locator("#members-title")).to_have_class("visually-hidden")
            await expect(
                page.locator(".page-context-header .context-title")
            ).to_have_text("1 household member")
            await expect(
                page.locator(".page-context-header").get_by_role(
                    "button", name="Create invitation link"
                )
            ).to_be_visible()
            await page.get_by_role("button", name="Create invitation link").click()
            await expect(page.locator(".invite-warning")).to_be_visible()
            warning_color = await page.locator(".invite-warning").evaluate(
                "(el) => getComputedStyle(el).color"
            )
            assert warning_color == "rgb(155, 56, 49)"
            copy_status = page.locator("[data-copy-status]")
            await expect(copy_status).to_have_attribute("role", "status")
            await expect(copy_status).to_have_attribute("aria-live", "polite")

            active_pill = page.locator(".invitation-list .status-pill.status-active")
            await expect(active_pill).to_have_text("Active")
            active_pill_style = await active_pill.evaluate(
                "(el) => { const s = getComputedStyle(el); return {bg: s.backgroundColor, color: s.color}; }"
            )
            assert active_pill_style["bg"] == "rgb(235, 243, 239)"
            assert active_pill_style["color"] == "rgb(31, 79, 63)"
            await expect(page.locator(".invitation-date")).to_contain_text("Expires")
            await expect(page.locator(".invitation-created")).to_contain_text(
                "Created by members-e2e-owner"
            )
            member_row = page.locator(".member-list li").first
            member_height = await member_row.evaluate(
                "(el) => el.getBoundingClientRect().height"
            )
            assert member_height >= 44
            revoke = page.locator(".invitation-list button").filter(
                has_text="Revoke invitation"
            )
            revoke_label = await revoke.get_attribute("aria-label")
            assert revoke_label is not None
            assert revoke_label.startswith("Revoke invitation created ")
            assert "expiring " in revoke_label

            await revoke.click()
            await expect(page.locator(".status-pill.status-revoked")).to_have_text(
                "Revoked"
            )
            revoked_pill_style = await page.locator(".status-pill.status-revoked").evaluate(
                "(el) => { const s = getComputedStyle(el); return {bg: s.backgroundColor, color: s.color}; }"
            )
            assert revoked_pill_style["bg"] == "rgb(248, 235, 233)"
            assert revoked_pill_style["color"] == "rgb(155, 56, 49)"
            await expect(page.locator(".invitation-date")).to_contain_text("Revoked")
            await expect(
                page.locator(".invitation-list button").filter(has_text="Revoke invitation")
            ).to_have_count(0)
            last_row_border = await page.locator(".invitation-list li").last.evaluate(
                "(el) => getComputedStyle(el).borderBottomWidth"
            )
            assert last_row_border in ("0px", "0")
        finally:
            await browser.close()


async def mobile_flex_basis_gap_regression(base_url):
    today = timezone.localdate()
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page(viewport={"width": 390, "height": 844})
            page.set_default_timeout(8000)
            await page.goto(f"{base_url}/signup/")
            await page.get_by_label("Username").fill("flex-gap-user")
            await page.get_by_label("Password", exact=True).fill("Sensible-care-pass-42!")
            await page.get_by_label("Confirm password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Create account").click()
            await page.get_by_role("link", name="Add your first task").click()
            await page.get_by_label("Task name").fill("Gap regression task")
            await page.get_by_role("button", name="Save task").click()
            await expect(page).to_have_url(f"{base_url}/")
            await page.goto(f"{base_url}/")
            for selector in (".page-context-copy", ".page-context-header"):
                box = await page.locator(selector).bounding_box()
                assert box is not None
                if selector == ".page-context-copy":
                    assert box["height"] < 180, box
            heading_box = await page.locator(".page-context-header").bounding_box()
            assert heading_box is not None and heading_box["width"] <= 390
            assert await page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )

            await page.get_by_role("article", name="Gap regression task").get_by_role(
                "link", name="Gap regression task", exact=True
            ).click()
            await page.get_by_role("link", name="Log completion").click()
            await page.get_by_label("Completion date").fill(today.isoformat())
            await page.get_by_role("button", name="Save completion").click()
            await expect(page).to_have_url(f"{base_url}/")
            await page.get_by_role("article", name="Gap regression task").get_by_role(
                "link", name="View history"
            ).click()
            history_card = page.locator(".history-card").first
            main_box = await history_card.locator(".history-card-main").bounding_box()
            actions_box = await history_card.locator(".history-row-actions").bounding_box()
            assert main_box is not None and actions_box is not None
            assert main_box["height"] < 180, main_box
            assert actions_box["y"] >= main_box["y"] + main_box["height"] - 1
            assert actions_box["y"] - (main_box["y"] + main_box["height"]) <= 24
            assert await history_card.evaluate(
                "(el) => el.scrollWidth <= el.clientWidth + 1"
            )
        finally:
            await browser.close()


async def text_resize_200_percent_all_major_pages(base_url):
    today = timezone.localdate()
    raw_token = "resize-invitation-token"
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            owner = await sync_to_async(User.objects.create_user)(
                username="resize-owner",
                password="Sensible-care-pass-42!",
            )
            household = await sync_to_async(Household.objects.create)()
            await sync_to_async(Membership.objects.create)(
                user=owner, household=household
            )
            active = await sync_to_async(Task.objects.create)(
                household=household,
                name="Accessibility audit task with a long name for 200 percent resize",
                target_interval_days=7,
            )
            archived = await sync_to_async(Task.objects.create)(
                household=household,
                name="Archived accessibility audit task",
                archived_at=timezone.now(),
            )
            await sync_to_async(Completion.objects.create)(
                task=active, completed_on=today
            )
            await sync_to_async(Completion.objects.create)(
                task=archived, completed_on=today
            )
            await sync_to_async(Invitation.objects.create)(
                household=household,
                created_by=owner,
                token_digest=hashlib.sha256(raw_token.encode()).hexdigest(),
                expires_at=timezone.now() + timedelta(days=7),
            )
            memberless = await sync_to_async(User.objects.create_user)(
                username="resize-memberless",
                password="Sensible-care-pass-42!",
            )

            page = await browser.new_page(viewport={"width": 1280, "height": 800})
            page.set_default_timeout(8000)

            async def inspect(path, expect_status=None):
                response = await page.goto(f"{base_url}{path}")
                if expect_status is not None:
                    assert response is not None and response.status == expect_status
                await page.evaluate(
                    """() => { document.documentElement.style.fontSize = "200%"; }"""
                )
                await page.evaluate(
                    "() => new Promise((resolve) => requestAnimationFrame(() => resolve()))"
                )
                return await page.evaluate(
                    """() => {
                        const rect = (el) => {
                            if (!el) return null;
                            const box = el.getBoundingClientRect();
                            return {left: box.left, right: box.right, top: box.top, bottom: box.bottom, width: box.width, height: box.height};
                        };
                        const h1 = document.querySelector("h1");
                        const contextTitle = document.querySelector(
                            ".page-context-header .context-title"
                        );
                        const headerItems = [...document.querySelectorAll("header a, header button")]
                            .filter((el) => el.offsetParent !== null)
                            .map(rect);
                        const monthNav = document.querySelector(".month-navigation");
                        const monthItems = monthNav
                            ? [...monthNav.querySelectorAll("a, h2, span")].map((el) => ({...rect(el), text: el.textContent.trim(), display: getComputedStyle(el).display}))
                            : [];
                        const cardOverlaps = [...document.querySelectorAll(".task-card")].map((card) => {
                            const copy = rect(card.querySelector(".task-card-copy"));
                            const actions = rect(card.querySelector(".task-actions"));
                            const overlap = copy && actions && !(actions.top >= copy.bottom - 1 || actions.left >= copy.right - 1 || copy.left >= actions.right - 1 || copy.top >= actions.bottom - 1);
                            return {overlap, overflow: card.scrollWidth - card.clientWidth};
                        });
                        const historyOverlaps = [...document.querySelectorAll(".history-card")].map((card) => {
                            const copy = rect(card.querySelector(".history-card-main"));
                            const actions = rect(card.querySelector(".history-row-actions"));
                            const overlap = copy && actions && !(actions.top >= copy.bottom - 1 || actions.left >= copy.right - 1 || copy.left >= actions.right - 1 || copy.top >= actions.bottom - 1);
                            return {overlap, overflow: card.scrollWidth - card.clientWidth};
                        });
                        const heading = document.querySelector(".page-heading");
                        const headingCopy = heading ? rect(heading.querySelector(".page-heading-copy")) : null;
                        const headingActions = heading ? rect(heading.querySelector(".task-actions")) : null;
                        const headingOverlap = headingCopy && headingActions && !(headingActions.top >= headingCopy.bottom - 1 || headingActions.left >= headingCopy.right - 1 || headingCopy.left >= headingActions.right - 1 || headingCopy.top >= headingActions.bottom - 1);
                        const visibleNav = [...document.querySelectorAll("header nav a")]
                            .filter((el) => el.offsetParent !== null)
                            .map((el) => ({...rect(el), text: el.textContent.trim()}));
                        const gridWrap = document.querySelector(".calendar-grid-wrap");
                        const agenda = document.querySelector(".calendar-agenda");
                        return {
                            innerWidth: window.innerWidth,
                            scrollWidth: document.documentElement.scrollWidth,
                            h1: rect(h1),
                            h1Font: h1 ? parseFloat(getComputedStyle(h1).fontSize) : null,
                            h1Hidden: h1 ? h1.classList.contains("visually-hidden") : false,
                            h1Text: h1 ? h1.textContent.trim() : null,
                            contextTitle: contextTitle ? rect(contextTitle) : null,
                            contextTitleFont: contextTitle
                                ? parseFloat(getComputedStyle(contextTitle).fontSize)
                                : null,
                            headerItems,
                            monthItems,
                            cardOverlaps,
                            historyOverlaps,
                            headingOverlap,
                            visibleNav,
                            gridDisplay: gridWrap ? getComputedStyle(gridWrap).display : null,
                            agendaVisible: agenda ? agenda.offsetParent !== null : false,
                            statusState: document.querySelector(".status-state") ? rect(document.querySelector(".status-state")) : null,
                        };
                    }"""
                )

            async def assert_metrics(path, metrics, require_nav=True):
                assert metrics["scrollWidth"] <= metrics["innerWidth"], (path, metrics)
                assert metrics["h1"] is not None, path
                assert metrics["h1Text"], path
                if metrics["h1Hidden"]:
                    assert metrics["contextTitle"] is not None, path
                    context_title = metrics["contextTitle"]
                    assert context_title["left"] >= -1, (path, context_title)
                    assert context_title["right"] <= metrics["innerWidth"] + 1, (
                        path,
                        context_title,
                    )
                    assert context_title["width"] >= 120, (path, context_title)
                    assert metrics["contextTitleFont"] is not None, path
                    assert metrics["contextTitleFont"] >= 30, (
                        path,
                        metrics["contextTitleFont"],
                    )
                else:
                    assert metrics["h1"]["left"] >= -1, (path, metrics["h1"])
                    assert metrics["h1"]["right"] <= metrics["innerWidth"] + 1, (path, metrics["h1"])
                    assert metrics["h1"]["width"] >= 120, (path, metrics["h1"])
                    if metrics["h1Font"] is not None:
                        assert metrics["h1Font"] >= 30, (path, metrics["h1Font"])
                for item in metrics["headerItems"]:
                    assert item["width"] > 0, (path, item)
                    assert item["left"] >= -1, (path, item)
                    assert item["right"] <= metrics["innerWidth"] + 1, (path, item)
                if require_nav:
                    assert metrics["visibleNav"], (path, metrics["visibleNav"])
                for item in metrics["visibleNav"]:
                    assert item["left"] >= -1 and item["right"] <= metrics["innerWidth"] + 1, (path, item)
                assert not metrics["headingOverlap"], path
                for card in metrics["cardOverlaps"]:
                    assert not card["overlap"], (path, card)
                    assert card["overflow"] <= 1, (path, card)
                for card in metrics["historyOverlaps"]:
                    assert not card["overlap"], (path, card)
                    assert card["overflow"] <= 1, (path, card)
                if path.startswith("/calendar/"):
                    assert metrics["monthItems"], path
                    for item in metrics["monthItems"]:
                        if item["display"] == "none":
                            continue
                        assert item["width"] > 0, (path, item)
                        assert item["height"] <= 220, (path, item)
                        assert item["left"] >= -1 and item["right"] <= metrics["innerWidth"] + 1, (path, item)
                    assert metrics["gridDisplay"] == "none", (path, metrics["gridDisplay"])
                    assert metrics["agendaVisible"], path
                if metrics["statusState"]:
                    assert metrics["statusState"]["left"] >= -1, (path, metrics["statusState"])
                    assert metrics["statusState"]["right"] <= metrics["innerWidth"] + 1, (path, metrics["statusState"])

            # Anonymous pages first.
            for path in ("/login/", "/signup/", "/offline/"):
                metrics = await inspect(path)
                await assert_metrics(path, metrics, require_nav=False)
            metrics = await inspect(
                f"/invitations/{raw_token}/"
            )
            await assert_metrics(f"/invitations/{raw_token}/", metrics, require_nav=False)

            await page.goto(f"{base_url}/login/")
            await page.get_by_label("Username").fill("resize-owner")
            await page.get_by_label("Password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Sign in").click()
            await expect(page).to_have_url(f"{base_url}/")

            authenticated_paths = (
                "/",
                "/calendar/",
                f"/tasks/{active.pk}/",
                "/tasks/new/",
                "/members/",
                "/settings/",
                "/tasks/archived/",
                f"/tasks/{archived.pk}/",
                f"/tasks/{active.pk}/completions/new/",
            )
            for path in authenticated_paths:
                metrics = await inspect(path)
                await assert_metrics(path, metrics)

            # Memberless 403 page at 200% text.
            await page.locator('header form[action="/logout/"] button[type="submit"]').click()
            await expect(page).to_have_url(f"{base_url}/login/")
            await page.get_by_label("Username").fill("resize-memberless")
            await page.get_by_label("Password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Sign in").click()
            metrics = await inspect("/", expect_status=403)
            await assert_metrics("/", metrics, require_nav=False)
            assert metrics["statusState"] is not None
        finally:
            await browser.close()


async def coarse_pointer_task_title_target(base_url):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            owner = await sync_to_async(User.objects.create_user)(
                username="coarse-target-owner",
                password="Sensible-care-pass-42!",
            )
            household = await sync_to_async(Household.objects.create)()
            await sync_to_async(Membership.objects.create)(
                user=owner, household=household
            )
            await sync_to_async(Task.objects.create)(
                household=household,
                name="Coarse pointer task",
            )
            context = await browser.new_context(has_touch=True)
            page = await context.new_page()
            page.set_default_timeout(8000)
            await page.goto(f"{base_url}/login/")
            await page.get_by_label("Username").fill("coarse-target-owner")
            await page.get_by_label("Password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Sign in").click()
            await expect(page).to_have_url(f"{base_url}/")
            assert await page.evaluate(
                "window.matchMedia('(any-pointer: coarse)').matches"
            )
            title_link = page.get_by_role("article", name="Coarse pointer task").get_by_role(
                "link", name="Coarse pointer task", exact=True
            )
            await expect(title_link).to_be_visible()
            box = await title_link.bounding_box()
            assert box is not None and box["height"] >= 44, box
            await context.close()
        finally:
            await browser.close()


async def assert_no_document_overflow(page, label):
    assert await page.evaluate(
        "document.documentElement.scrollWidth <= window.innerWidth"
    ), label


async def assert_containers_no_overflow(page, selectors, label):
    for selector in selectors:
        matching = page.locator(selector)
        count = await matching.count()
        for index in range(count):
            overflow = await matching.nth(index).evaluate(
                "(el) => el.scrollWidth - el.clientWidth"
            )
            assert overflow <= 1, (label, selector, index, overflow)


async def completion_notes_create_edit_undo_and_calendar_indicator(base_url):
    today = timezone.localdate()
    older = today - timedelta(days=5)
    phrase = "note-phrase-zq7"
    initial_note = (
        "Vet said: rest 2 days\n"
        "<script>window.__noteInjected = true</script> "
        f"<b>not bold</b>\n{phrase}"
    )
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page(viewport={"width": 1280, "height": 900})
            page.set_default_timeout(8000)
            await page.goto(f"{base_url}/signup/")
            await page.get_by_label("Username").fill("notes-caregiver")
            await page.get_by_label("Password", exact=True).fill("Sensible-care-pass-42!")
            await page.get_by_label("Confirm password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Create account").click()
            await expect(page).to_have_url(f"{base_url}/")

            await page.get_by_role("link", name="Add your first task").click()
            await page.get_by_label("Task name").fill("Maki bath")
            await set_every_n_days(page, "7")
            await page.get_by_role("button", name="Save task").click()
            await expect(page).to_have_url(f"{base_url}/")

            await page.get_by_role("link", name="Add a task").click()
            await page.get_by_label("Task name").fill("Other task")
            await page.get_by_role("button", name="Save task").click()
            await expect(page).to_have_url(f"{base_url}/")

            await page.get_by_role("article", name="Maki bath").get_by_role(
                "link", name="Maki bath", exact=True
            ).click()
            await expect(
                page.get_by_role("heading", name="Maki bath", exact=True)
            ).to_be_visible()
            await page.get_by_role("link", name="Log completion").click()
            await expect(
                page.get_by_role("heading", name="Log completion")
            ).to_be_visible()
            await expect(page).to_have_url(
                re.compile(rf"{re.escape(base_url)}/tasks/\d+/completions/new/")
            )
            note_factory = page.get_by_label("Note (optional)")
            await expect(note_factory).to_be_visible()
            await expect(note_factory).to_have_attribute("rows", "3")
            await expect(note_factory).to_have_attribute("maxlength", "2000")
            await expect(note_factory).to_have_attribute(
                "aria-describedby", "id_note_helptext"
            )
            await expect(page.locator("#id_note_helptext")).to_contain_text(
                "Optional context to remember"
            )
            note_field_div = note_factory.locator(
                "xpath=ancestor::div[contains(@class,'field')]"
            )
            await expect(note_field_div.locator(".required-mark")).to_have_count(0)
            date_field_div = page.get_by_label("Completion date").locator(
                "xpath=ancestor::div[contains(@class,'field')]"
            )
            await expect(date_field_div.locator(".required-mark")).to_have_text(
                "Required"
            )

            for width in (1280, 390, 320):
                await page.set_viewport_size({"width": width, "height": 900})
                await assert_no_document_overflow(page, ("completion form", width))
                await assert_containers_no_overflow(
                    page,
                    [".form-card", ".field"],
                    ("completion form", width),
                )
            await page.set_viewport_size({"width": 1280, "height": 900})

            await note_factory.evaluate("(el) => el.removeAttribute('maxlength')")
            await note_factory.fill("x" * 2001)
            await page.get_by_role("button", name="Save completion").click()
            await expect(page.locator("#id_note_error")).to_contain_text(
                "at most 2000 characters"
            )
            invalid_note = page.get_by_label("Note (optional)")
            await expect(invalid_note).to_have_attribute("aria-invalid", "true")
            await expect(invalid_note).to_have_attribute(
                "aria-describedby", "id_note_helptext id_note_error"
            )

            await invalid_note.fill(initial_note)
            await page.get_by_role("button", name="Save completion").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.locator(".messages")).to_contain_text(
                "Completion recorded."
            )
            await page.get_by_role("article", name="Maki bath").get_by_role(
                "link", name="View history"
            ).click()
            await expect(
                page.get_by_role("heading", name="Maki bath", exact=True)
            ).to_be_visible()
            await expect(page.locator(".history-card .badge-edited")).to_have_count(0)
            note_text = page.locator(".history-note-text")
            await expect(note_text).to_be_visible()
            assert await note_text.text_content() == initial_note
            note_styles = await note_text.evaluate(
                """(el) => {
                    const style = getComputedStyle(el);
                    return {
                        whiteSpace: style.whiteSpace,
                        overflowWrap: style.overflowWrap,
                    };
                }"""
            )
            assert note_styles == {
                "whiteSpace": "pre-wrap",
                "overflowWrap": "anywhere",
            }, note_styles
            assert await page.evaluate("() => window.__noteInjected") is None
            await expect(page.locator(".history-note script")).to_have_count(0)
            await expect(page.locator(".history-note b")).to_have_count(0)
            persisted_notes = await sync_to_async(
                lambda: list(
                    Completion.objects.filter(
                        task__name="Maki bath",
                        task__household__members__user__username="notes-caregiver",
                    ).values_list("note", flat=True)
                )
            )()
            assert persisted_notes == [initial_note], persisted_notes
            assert all("\r" not in note for note in persisted_notes)

            multiline_entry = page.get_by_role(
                "article", name=today.strftime('%b %-d, %Y')
            )
            await multiline_entry.get_by_role(
                "link",
                name=f"Correct completion on {today.strftime('%b %-d, %Y')}",
                exact=True,
            ).click()
            await expect(
                page.get_by_role("heading", name="Correct completion")
            ).to_be_visible()
            await expect(page.get_by_label("Note (optional)")).to_have_value(
                initial_note
            )
            await page.get_by_role("button", name="Save correction").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.locator(".messages")).to_contain_text(
                "No changes to save."
            )
            await expect(page.locator(".message-info")).to_be_visible()
            revision_count = await sync_to_async(CompletionRevision.objects.count)()
            assert revision_count == 0, revision_count
            await page.get_by_role("article", name="Maki bath").get_by_role(
                "link", name="View history"
            ).click()
            await expect(
                page.get_by_role("heading", name="Maki bath", exact=True)
            ).to_be_visible()
            multiline_entry = page.get_by_role(
                "article", name=today.strftime('%b %-d, %Y')
            )
            await expect(multiline_entry.locator(".badge-edited")).to_have_count(0)
            await expect(
                multiline_entry.get_by_text("Correction history")
            ).to_have_count(0)
            assert await multiline_entry.locator(
                ".history-note-text"
            ).text_content() == initial_note

            await page.get_by_role("link", name="Log completion").click()
            await page.get_by_label("Completion date").fill(older.isoformat())
            await page.get_by_label("Note (optional)").fill("First short note")
            await page.get_by_role("button", name="Save completion").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.locator(".messages")).to_contain_text(
                "Completion recorded."
            )
            await page.get_by_role("article", name="Maki bath").get_by_role(
                "link", name="View history"
            ).click()
            await expect(
                page.get_by_role("heading", name="Maki bath", exact=True)
            ).to_be_visible()

            summary_before = await page.get_by_role(
                "region", name="Task summary"
            ).inner_text()
            older_entry = page.get_by_role(
                "article", name=older.strftime('%b %-d, %Y')
            )
            await older_entry.get_by_role(
                "link",
                name=f"Correct completion on {older.strftime('%b %-d, %Y')}",
                exact=True,
            ).click()
            await expect(
                page.get_by_role("heading", name="Correct completion")
            ).to_be_visible()
            await expect(page.get_by_label("Note (optional)")).to_have_value(
                "First short note"
            )
            await page.get_by_label("Note (optional)").fill("Second short note")
            await page.get_by_role("button", name="Save correction").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.locator(".messages")).to_contain_text(
                "Completion corrected."
            )
            await expect(page.locator(".messages")).to_be_focused()
            await page.get_by_role("article", name="Maki bath").get_by_role(
                "link", name="View history"
            ).click()
            await expect(
                page.get_by_role("heading", name="Maki bath", exact=True)
            ).to_be_visible()
            edited_entry = page.get_by_role(
                "article", name=older.strftime('%b %-d, %Y')
            )
            await expect(edited_entry).to_contain_text("Edited")
            await expect(edited_entry).to_contain_text("Correction history (1)")
            assert await page.get_by_role(
                "region", name="Task summary"
            ).inner_text() == summary_before
            assert (
                await edited_entry.locator(".history-note-text").text_content()
                == "Second short note"
            )
            await edited_entry.get_by_text("Correction history (1)").click()
            await expect(edited_entry).to_contain_text(
                "Changed by notes-caregiver"
            )
            previews = await edited_entry.locator(
                ".revision-note-preview"
            ).all_text_contents()
            assert previews == ["First short note", "Second short note"], previews
            await expect(
                edited_entry.get_by_text("Show full note change")
            ).to_have_count(0)

            await edited_entry.get_by_role(
                "button",
                name=f"Undo correction on {older.strftime('%b %-d, %Y')}",
                exact=True,
            ).click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.locator(".messages")).to_contain_text(
                "Correction undone."
            )
            await page.get_by_role("article", name="Maki bath").get_by_role(
                "link", name="View history"
            ).click()
            await expect(
                page.get_by_role("heading", name="Maki bath", exact=True)
            ).to_be_visible()
            restored_entry = page.get_by_role(
                "article", name=older.strftime('%b %-d, %Y')
            )
            await expect(restored_entry).to_contain_text("Edited")
            await expect(restored_entry).to_contain_text("Recorded by notes-caregiver")
            assert (
                await restored_entry.locator(".history-note-text").text_content()
                == "First short note"
            )
            await restored_entry.get_by_text("Correction history (1)").click()
            await expect(restored_entry).to_contain_text("Undone")
            await expect(restored_entry).to_contain_text("Correction history (1)")

            today_entry = page.get_by_role(
                "article", name=today.strftime('%b %-d, %Y')
            )
            assert (
                await today_entry.locator(".history-note-text").text_content()
                == initial_note
            )
            await expect(today_entry.locator(".badge-edited")).to_have_count(0)
            assert await page.get_by_role(
                "region", name="Task summary"
            ).inner_text() == summary_before

            for width in (1280, 390, 320):
                await page.set_viewport_size({"width": width, "height": 900})
                await assert_no_document_overflow(page, ("task detail", width))
                await assert_containers_no_overflow(
                    page,
                    [
                        ".history-card",
                        ".history-note",
                        ".history-note-text",
                        ".revision-history",
                        ".revision-list",
                    ],
                    ("task detail", width),
                )
            await page.set_viewport_size({"width": 1280, "height": 900})

            await page.get_by_role("link", name="Care tasks", exact=True).click()
            await expect(page).to_have_url(f"{base_url}/")
            await page.get_by_role("article", name="Other task").get_by_role(
                "button", name="Log done today"
            ).click()
            await expect(page.locator(".messages")).to_contain_text(
                "Completion recorded for Other task."
            )
            await page.get_by_role("link", name="Calendar").click()
            await expect_top_header(page, "calendar-title", "Calendar")

            calendar_grid = page.locator(".calendar-grid")
            calendar_main = page.locator(".calendar-main")
            legend = page.locator(".calendar-legend")
            await expect(legend).to_contain_text("Has note")
            await expect(legend.locator(".calendar-legend-chip.is-note")).to_be_visible()
            noted_link = calendar_grid.get_by_role(
                "link", name="Completed: Maki bath Has note", exact=True
            ).first
            await expect(noted_link).to_be_visible()
            noted_indicator = noted_link.locator("..").locator(".calendar-entry-note")
            await expect(noted_indicator).to_be_visible()
            await expect(noted_indicator.locator("svg")).to_have_attribute(
                "aria-hidden", "true"
            )
            await expect(
                noted_indicator.locator(".visually-hidden")
            ).to_have_text("Has note")
            other_link = calendar_grid.get_by_role(
                "link", name="Completed: Other task", exact=True
            )
            await expect(other_link).to_be_visible()
            await expect(
                other_link.locator("..").locator(".calendar-entry-note")
            ).to_have_count(0)
            calendar_text = await calendar_main.inner_text()
            for hidden_text in (phrase, "First short note", "Second short note"):
                assert hidden_text not in calendar_text

            for width in (1280, 390, 320):
                await page.set_viewport_size({"width": width, "height": 900})
                await assert_no_document_overflow(page, ("calendar", width))
                await assert_containers_no_overflow(
                    page,
                    [
                        ".calendar-main",
                        ".calendar-grid-wrap",
                        ".calendar-agenda",
                        ".calendar-entry-link",
                        ".calendar-entry-content",
                    ],
                    ("calendar", width),
                )

            await page.set_viewport_size({"width": 390, "height": 844})
            await expect(calendar_grid).not_to_be_visible()
            agenda = page.locator(".calendar-agenda")
            await expect(agenda).to_be_visible()
            mobile_link = agenda.get_by_role(
                "link", name="Completed: Maki bath Has note", exact=True
            ).first
            await expect(mobile_link).to_be_visible()
            mobile_indicator = mobile_link.locator("..").locator(
                ".calendar-entry-note"
            )
            await expect(mobile_indicator).to_be_visible()
            await expect(mobile_indicator.locator("svg")).to_have_attribute(
                "aria-hidden", "true"
            )
            await expect(
                mobile_indicator.locator(".visually-hidden")
            ).to_have_text("Has note")
            assert phrase not in await agenda.inner_text()

            await page.reload()
            await expect(
                page.locator(".calendar-agenda").get_by_role(
                    "link", name="Completed: Maki bath Has note", exact=True
                ).first
            ).to_be_visible()
            await expect(
                page.locator(".calendar-legend-chip.is-note")
            ).to_be_visible()
            await page.locator(".calendar-agenda").get_by_role(
                "link", name="Completed: Maki bath Has note", exact=True
            ).first.click()
            await expect(
                page.get_by_role("heading", name="Maki bath", exact=True)
            ).to_be_visible()
            note_texts = await page.locator(".history-note-text").all_text_contents()
            assert initial_note in note_texts
            assert "First short note" in note_texts
            await page.reload()
            await expect(
                page.get_by_role("heading", name="Maki bath", exact=True)
            ).to_be_visible()
            note_texts = await page.locator(".history-note-text").all_text_contents()
            assert initial_note in note_texts
            assert "First short note" in note_texts
        finally:
            await browser.close()


async def completion_notes_long_wrapping_mobile_and_200_percent(base_url):
    today = timezone.localdate()
    long_old = (
        "OLD_NOTE_START\n"
        + "A" * 250
        + "\n"
        + ("old detail text " * 100)
        + "OLD_NOTE_END"
    )
    long_new = (
        "NEW_NOTE_START\n"
        + "B" * 250
        + "\n"
        + ("new detail text " * 100)
        + "NEW_NOTE_END"
    )
    assert len(long_old) <= 2000 and len(long_new) <= 2000
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            owner = await sync_to_async(User.objects.create_user)(
                username="long-note-user",
                password="Sensible-care-pass-42!",
            )
            household = await sync_to_async(Household.objects.create)()
            await sync_to_async(Membership.objects.create)(
                user=owner, household=household
            )
            task = await sync_to_async(Task.objects.create)(
                household=household,
                name="Long note task",
                target_interval_days=7,
            )
            completion = await sync_to_async(Completion.objects.create)(
                task=task,
                completed_on=today,
                attributed_to=owner,
                note=long_new,
            )
            await sync_to_async(CompletionRevision.objects.create)(
                completion=completion,
                previous_completed_on=today,
                previous_attributed_to=owner,
                previous_note=long_old,
                new_completed_on=today,
                new_attributed_to=owner,
                new_note=long_new,
                changed_by=owner,
            )
            detail_path = f"/tasks/{task.pk}/"
            edit_path = (
                f"/tasks/{task.pk}/completions/{completion.pk}/edit/"
            )

            page = await browser.new_page(viewport={"width": 1280, "height": 900})
            page.set_default_timeout(8000)
            await page.goto(f"{base_url}/login/")
            await page.get_by_label("Username").fill("long-note-user")
            await page.get_by_label("Password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Sign in").click()
            await expect(page).to_have_url(f"{base_url}/")

            for width in (1280, 390, 320):
                await page.set_viewport_size({"width": width, "height": 900})
                await page.goto(f"{base_url}{detail_path}")
                note_text = page.locator(".history-note-text")
                await expect(note_text).to_be_visible()
                assert await note_text.text_content() == long_new
                assert await note_text.evaluate(
                    """(el) => {
                        const style = getComputedStyle(el);
                        return style.whiteSpace === "pre-wrap"
                            && style.overflowWrap === "anywhere";
                    }"""
                ), ("note styles", width)
                await assert_no_document_overflow(page, ("long detail", width))
                await assert_containers_no_overflow(
                    page,
                    [
                        ".history-card",
                        ".history-note",
                        ".history-note-text",
                        ".revision-history",
                        ".revision-list",
                        ".revision-note-change",
                    ],
                    ("long detail", width),
                )
                await page.locator(".revision-history > summary").click()
                previews = await page.locator(".revision-note-preview").all_text_contents()
                assert len(previews) == 2, previews
                for preview in previews:
                    assert len(preview) <= 80, preview
                    assert "…" in preview, preview
                    assert "OLD_NOTE_END" not in preview
                    assert "NEW_NOTE_END" not in preview
                full_details = page.locator("details.revision-note-full")
                await expect(full_details).to_be_visible()
                await full_details.locator("summary").click()
                full_texts = full_details.locator(".revision-note-full-text")
                await expect(full_texts).to_have_count(2)
                assert await full_texts.nth(0).text_content() == long_old
                assert await full_texts.nth(1).text_content() == long_new
                assert await full_texts.first.evaluate(
                    """(el) => {
                        const style = getComputedStyle(el);
                        return style.whiteSpace === "pre-wrap"
                            && style.overflowWrap === "anywhere";
                    }"""
                ), ("full note styles", width)
                await assert_no_document_overflow(page, ("long detail full", width))
                await assert_containers_no_overflow(
                    page,
                    [
                        ".history-card",
                        ".history-note",
                        ".history-note-text",
                        ".revision-note-full",
                        ".revision-note-full-text",
                    ],
                    ("long detail full", width),
                )

                await page.goto(f"{base_url}{edit_path}")
                textarea = page.get_by_label("Note (optional)")
                await expect(textarea).to_have_value(long_new)
                box = await textarea.bounding_box()
                assert box is not None
                assert box["x"] >= -1 and box["x"] + box["width"] <= width + 1, (
                    "textarea bounds",
                    width,
                    box,
                )
                await assert_no_document_overflow(page, ("long form", width))
                await assert_containers_no_overflow(
                    page,
                    [".form-card", ".field"],
                    ("long form", width),
                )

                await page.goto(f"{base_url}/calendar/")
                await expect_top_header(page, "calendar-title", "Calendar")
                calendar_text = await page.locator(".calendar-main").inner_text()
                assert "OLD_NOTE_END" not in calendar_text
                assert "NEW_NOTE_END" not in calendar_text
                assert "A" * 250 not in calendar_text
                assert "B" * 250 not in calendar_text
                await assert_no_document_overflow(page, ("long calendar", width))
                await assert_containers_no_overflow(
                    page,
                    [
                        ".calendar-main",
                        ".calendar-grid-wrap",
                        ".calendar-agenda",
                        ".calendar-entry-link",
                        ".calendar-entry-content",
                    ],
                    ("long calendar", width),
                )

            await page.set_viewport_size({"width": 1280, "height": 800})

            await page.goto(f"{base_url}{detail_path}")
            await page.locator(".revision-history > summary").click()
            await page.locator("details.revision-note-full > summary").click()
            await page.evaluate(
                """() => { document.documentElement.style.fontSize = "200%"; }"""
            )
            await page.evaluate(
                "() => new Promise((resolve) => requestAnimationFrame(() => resolve()))"
            )
            await assert_no_document_overflow(page, "200% long detail")
            await assert_containers_no_overflow(
                page,
                [
                    ".history-card",
                    ".history-note",
                    ".history-note-text",
                    ".revision-note-change",
                    ".revision-note-full",
                    ".revision-note-full-text",
                ],
                "200% long detail",
            )

            await page.goto(f"{base_url}{edit_path}")
            await page.evaluate(
                """() => { document.documentElement.style.fontSize = "200%"; }"""
            )
            await page.evaluate(
                "() => new Promise((resolve) => requestAnimationFrame(() => resolve()))"
            )
            await assert_no_document_overflow(page, "200% long form")
            await assert_containers_no_overflow(
                page,
                [".form-card", ".field"],
                "200% long form",
            )

            await page.goto(f"{base_url}/calendar/")
            await page.evaluate(
                """() => { document.documentElement.style.fontSize = "200%"; }"""
            )
            await page.evaluate(
                "() => new Promise((resolve) => requestAnimationFrame(() => resolve()))"
            )
            await assert_no_document_overflow(page, "200% long calendar")
            await expect(page.locator(".calendar-grid-wrap")).to_be_hidden()
            await expect(page.locator(".calendar-agenda")).to_be_visible()
            await assert_containers_no_overflow(
                page,
                [
                    ".calendar-main",
                    ".calendar-agenda",
                    ".calendar-entry-link",
                    ".calendar-entry-content",
                ],
                "200% long calendar",
            )
        finally:
            await browser.close()


async def next_date_scheduling_create_log_edit_undo_and_calendar(base_url):
    today = timezone.localdate()
    next_month_first = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
    interval_to_next_month = (next_month_first - today).days
    updated_next = next_month_first + timedelta(days=2)
    previous_month = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    empty_month = (previous_month - timedelta(days=1)).replace(day=1)
    target_month_label = next_month_first.replace(day=1).strftime("%B %Y")

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page(viewport={"width": 1280, "height": 800})
            page.on("dialog", accept_confirmation)
            page.set_default_timeout(8000)
            await page.goto(f"{base_url}/signup/")
            await page.get_by_label("Username").fill("next-date-scheduling-e2e")
            await page.get_by_label("Password", exact=True).fill(
                "Sensible-care-pass-42!"
            )
            await page.get_by_label("Confirm password").fill(
                "Sensible-care-pass-42!"
            )
            await page.get_by_role("button", name="Create account").click()
            await expect(page).to_have_url(f"{base_url}/")

            await page.get_by_role("link", name="Add your first task").click()
            await page.get_by_label("Task name").fill("Maki vet")
            await page.get_by_label("Category", exact=True).fill("Dogs")
            await page.get_by_label("Subcategory", exact=True).fill("Veterinary")
            await set_every_n_days(page, "5")
            await page.get_by_role(
                "radio", name="Set next date after each completion"
            ).check()
            interval_field = page.locator("[data-interval-only-field]")
            await expect(interval_field).to_be_hidden()
            await expect(
                page.get_by_label("Number of days")
            ).to_be_disabled()
            await expect(
                page.get_by_role("group", name="Scheduling mode")
            ).to_be_visible()
            await expect(page.locator("#id_scheduling_mode_legend")).to_have_text(
                "Scheduling mode"
            )
            await page.get_by_role("button", name="Save task").click()
            await expect(page).to_have_url(f"{base_url}/")

            await page.get_by_role("link", name="Add a task", exact=True).click()
            await page.get_by_label("Task name").fill("Maki bath")
            await expect(
                page.get_by_role(
                    "radio", name="Suggest from target interval"
                )
            ).to_be_checked()
            await set_every_n_days(page, interval_to_next_month)
            await page.get_by_role("button", name="Save task").click()
            await expect(page).to_have_url(f"{base_url}/")

            vet_card = page.get_by_role("article", name="Maki vet")
            await expect(vet_card).to_contain_text("Next date set each time")
            await expect(vet_card).to_contain_text("No next date set")
            await expect(vet_card.get_by_text("Suggested")).to_have_count(0)
            await expect(vet_card).not_to_contain_text("Target")
            await expect(
                vet_card.get_by_role("link", name="Log completion")
            ).to_be_visible()
            await expect(vet_card.locator(".quick-log-form")).to_have_count(0)
            await expect(
                vet_card.get_by_role("button", name="Log done today")
            ).to_have_count(0)

            bath_card = page.get_by_role("article", name="Maki bath")
            await expect(
                bath_card.get_by_role("button", name="Log done today")
            ).to_be_visible()
            await expect(bath_card.locator(".quick-log-form")).to_be_visible()
            await bath_card.get_by_role("button", name="Log done today").click()
            await expect(page.locator(".messages")).to_contain_text(
                "Completion recorded for Maki bath."
            )
            await expect(bath_card).to_contain_text("Done today")
            await expect(bath_card).to_contain_text("Suggested:")
            await expect(
                bath_card.get_by_role("button", name="Log done today")
            ).to_have_count(0)

            await vet_card.get_by_role("link", name="Log completion").click()
            await expect(
                page.get_by_role("heading", name="Log completion")
            ).to_be_visible()
            await expect(page.locator(".intro")).to_contain_text(
                "an optional next date"
            )
            completion_date = page.get_by_label("Completion date")
            await expect(completion_date).to_have_value(today.isoformat())
            next_date_input = page.get_by_label("Next date (optional)")
            await expect(next_date_input).to_be_visible()
            await expect(next_date_input).to_have_attribute("type", "date")
            await next_date_input.fill((today - timedelta(days=1)).isoformat())
            await page.get_by_role("button", name="Save completion").click()
            await expect(
                page.get_by_text("Next date cannot be before the completion date.")
            ).to_be_visible()
            await expect(next_date_input).to_have_attribute("aria-invalid", "true")
            await expect(next_date_input).to_have_attribute(
                "aria-describedby",
                "id_next_date_helptext id_next_date_error",
            )
            error_box = await page.locator("#id_next_date_error").bounding_box()
            help_box = await page.locator("#id_next_date_helptext").bounding_box()
            assert error_box and help_box and error_box["y"] < help_box["y"]
            await next_date_input.fill(next_month_first.isoformat())
            await page.get_by_label("Note (optional)").fill(
                "Vet said: bring vaccine card and watch appetite"
            )
            await page.get_by_role("button", name="Save completion").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.locator(".messages")).to_contain_text(
                "Completion recorded."
            )
            vet_card = page.get_by_role("article", name="Maki vet")
            await expect(vet_card.locator(".task-next-date time")).to_have_attribute(
                "datetime", next_month_first.isoformat()
            )
            await expect(vet_card).not_to_contain_text("Suggested")
            await expect(vet_card).to_contain_text("Done today")

            await vet_card.get_by_role("link", name="Maki vet", exact=True).click()
            await expect(
                page.get_by_role("heading", name="Maki vet", exact=True)
            ).to_be_visible()
            task_pk = int(re.search(r"/tasks/(\d+)/", page.url).group(1))
            summary = page.get_by_role("region", name="Task summary")
            await expect(summary).to_contain_text("Next date:")
            await expect(summary).to_contain_text(
                next_month_first.strftime("%b %-d, %Y")
            )
            await expect(
                summary.get_by_role("link", name="Update next date")
            ).to_be_visible()
            detail_history = page.locator(".history-section")
            await expect(detail_history).to_contain_text("Recorded next date:")
            await expect(detail_history).to_contain_text(
                "Vet said: bring vaccine card and watch appetite"
            )

            await summary.get_by_role("link", name="Update next date").click()
            await expect(
                page.get_by_role("heading", name="Correct completion")
            ).to_be_visible()
            await expect(
                page.get_by_label("Next date (optional)")
            ).to_have_value(next_month_first.isoformat())
            await page.get_by_label("Next date (optional)").fill(
                updated_next.isoformat()
            )
            await page.get_by_role("button", name="Save correction").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.locator(".messages")).to_contain_text(
                "Completion corrected."
            )
            await expect(
                page.get_by_role("article", name="Maki vet").locator(
                    ".task-next-date time"
                )
            ).to_have_attribute("datetime", updated_next.isoformat())

            await page.get_by_role("article", name="Maki vet").get_by_role(
                "link", name="Maki vet", exact=True
            ).click()
            await expect(
                page.get_by_role("heading", name="Maki vet", exact=True)
            ).to_be_visible()
            await expect(page.locator(".badge-edited")).to_be_visible()
            completion_card = page.get_by_role(
                "article",
                name=today.strftime('%b %-d, %Y'),
            )
            await expect(completion_card).to_contain_text("Edited")
            await expect(completion_card).to_contain_text(
                "Correction history (1)"
            )
            await completion_card.get_by_text("Correction history (1)").click()
            revision_line = completion_card.locator(
                ".revision-next-date-change"
            )
            await expect(revision_line).to_be_visible()
            await expect(revision_line).to_contain_text(
                next_month_first.strftime("%b %-d, %Y")
            )
            await expect(revision_line).to_contain_text(
                updated_next.strftime("%b %-d, %Y")
            )
            await expect(
                completion_card.locator(
                    ".revision-next-date-change .visually-hidden"
                )
            ).to_have_text(" changed to ")
            await completion_card.get_by_role(
                "button",
                name=f"Undo correction on {today.strftime('%b %-d, %Y')}",
                exact=True,
            ).click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.locator(".messages")).to_contain_text(
                "Correction undone."
            )
            await expect(
                page.get_by_role("article", name="Maki vet").locator(
                    ".task-next-date time"
                )
            ).to_have_attribute("datetime", next_month_first.isoformat())

            await page.goto(f"{base_url}/tasks/{task_pk}/")
            await expect(
                page.get_by_role("heading", name="Maki vet", exact=True)
            ).to_be_visible()
            await page.get_by_role("link", name="Log completion").click()
            await page.get_by_label("Completion date").fill(
                (today - timedelta(days=3)).isoformat()
            )
            await page.get_by_label("Next date (optional)").fill(today.isoformat())
            await page.get_by_label("Note (optional)").fill("Backdated check")
            await page.get_by_role("button", name="Save completion").click()
            await expect(
                page.get_by_role("heading", name="Maki vet", exact=True)
            ).to_be_visible()
            await expect(
                page.get_by_role("region", name="Task summary").locator(
                    ".task-next-date time"
                )
            ).to_have_attribute("datetime", next_month_first.isoformat())
            older_card = page.get_by_role(
                "article",
                name=(today - timedelta(days=3)).strftime('%b %-d, %Y'),
            )
            await expect(older_card).to_contain_text("Recorded next date:")
            await expect(older_card).to_contain_text(today.strftime("%b %-d, %Y"))

            today_card = page.get_by_role(
                "article",
                name=today.strftime('%b %-d, %Y'),
            )
            await today_card.get_by_role(
                "link",
                name=f"Correct completion on {today.strftime('%b %-d, %Y')}",
                exact=True,
            ).click()
            await expect(
                page.get_by_label("Next date (optional)")
            ).to_have_value(next_month_first.isoformat())
            await page.get_by_label("Next date (optional)").fill("")
            await page.get_by_role("button", name="Save correction").click()
            await expect(
                page.get_by_role("heading", name="Maki vet", exact=True)
            ).to_be_visible()
            await expect(
                page.get_by_role("region", name="Task summary")
            ).to_contain_text("No next date set")
            await expect(
                page.get_by_role("region", name="Task summary").get_by_role(
                    "link", name="Set next date"
                )
            ).to_be_visible()
            await page.get_by_role("region", name="Task summary").get_by_role(
                "link", name="Set next date"
            ).click()
            await expect(
                page.get_by_label("Next date (optional)")
            ).to_have_value("")
            await page.get_by_label("Next date (optional)").fill(
                next_month_first.isoformat()
            )
            await page.get_by_role("button", name="Save correction").click()
            await expect(
                page.get_by_role("region", name="Task summary").locator(
                    ".task-next-date time"
                )
            ).to_have_attribute("datetime", next_month_first.isoformat())

            await page.get_by_role("link", name="Care tasks", exact=True).click()
            await expect(
                page.get_by_role("article", name="Maki vet")
            ).to_contain_text(
                next_month_first.strftime("%b %-d, %Y")
            )
            await page.get_by_role("link", name="Calendar").click()
            await expect_top_header(page, "calendar-title", "Calendar")
            legend = page.locator(".calendar-legend")
            await expect(legend).to_contain_text("Completed")
            await expect(legend).to_contain_text("Scheduled")
            await expect(legend).to_contain_text("Suggested (estimate)")
            await expect(
                legend.locator(".calendar-legend-chip.is-scheduled")
            ).to_be_visible()
            await expect(
                legend.locator(".calendar-legend-chip.is-scheduled svg")
            ).to_be_visible()
            completed_style = await page.locator(
                ".calendar-entry.is-completed .calendar-entry-link"
            ).first.evaluate(
                "(el) => { const s = getComputedStyle(el); return {borderTop: s.borderTopStyle, borderLeft: s.borderLeftStyle, bg: s.backgroundColor}; }"
            )
            assert completed_style["borderTop"] == "solid"
            assert completed_style["borderLeft"] == "solid"

            upcoming = page.get_by_role("region", name="Upcoming dates")
            await expect(upcoming).to_be_visible()
            await expect(upcoming).to_contain_text("Scheduled")
            await expect(upcoming).to_contain_text("Suggested")
            await expect(
                upcoming.get_by_role("link", name="Maki vet")
            ).to_be_visible()
            await expect(
                upcoming.get_by_role("link", name="Maki bath")
            ).to_be_visible()
            await expect(
                upcoming.locator(".tag-scheduled")
            ).to_be_visible()
            await expect(
                upcoming.locator(".tag-suggested")
            ).to_be_visible()
            await expect(upcoming).to_contain_text(
                next_month_first.strftime("%b %-d")
            )

            await page.locator(".filter-group").get_by_role(
                "link", name="Dogs", exact=True
            ).click()
            await expect(page).to_have_url(re.compile(r"category=\d+"))
            await expect(
                page.get_by_role("region", name="Upcoming dates").get_by_role(
                    "link", name="Maki vet"
                )
            ).to_be_visible()
            await expect(
                page.get_by_role("region", name="Upcoming dates").get_by_role(
                    "link", name="Maki bath"
                )
            ).to_have_count(0)
            await page.get_by_role("link", name="Clear filter").click()
            await expect(
                page.get_by_role("region", name="Upcoming dates").get_by_role(
                    "link", name="Maki bath"
                )
            ).to_be_visible()

            current_month = today.replace(day=1)
            while current_month > empty_month:
                await page.get_by_role("link", name="Previous month").click()
                current_month = (
                    current_month - timedelta(days=1)
                ).replace(day=1)
                await expect(
                    page.get_by_role(
                        "heading", name=current_month.strftime("%B %Y")
                    )
                ).to_be_visible()
            await expect(
                page.get_by_text(
                    "No completions, scheduled dates, or suggested dates in"
                )
            ).to_be_visible()
            jump = page.get_by_role(
                "link", name=f"Jump to {target_month_label}"
            )
            await expect(jump).to_be_visible()
            await jump.click()
            await expect(
                page.get_by_role("heading", name=target_month_label)
            ).to_be_visible()

            calendar_grid = page.locator(".calendar-grid")
            scheduled_link = calendar_grid.get_by_role(
                "link", name="Scheduled next date: Maki vet", exact=True
            )
            await expect(scheduled_link).to_be_visible()
            await expect(
                calendar_grid.get_by_role(
                    "link", name="Suggested estimate: Maki bath", exact=True
                )
            ).to_be_visible()
            scheduled_entry = page.locator(
                ".calendar-grid .calendar-entry.is-scheduled"
            )
            await expect(scheduled_entry).to_have_count(1)
            await expect(
                scheduled_entry.locator(".calendar-entry-icon svg.icon-calendar")
            ).to_be_visible()
            await expect(
                scheduled_entry.locator(".calendar-entry-icon svg")
            ).to_have_attribute("aria-hidden", "true")
            await expect(
                scheduled_entry.locator(".calendar-entry-note")
            ).to_have_count(0)
            scheduled_style = await scheduled_entry.locator(
                ".calendar-entry-link"
            ).evaluate(
                "(el) => { const s = getComputedStyle(el); return {borderTop: s.borderTopStyle, borderLeft: s.borderLeftStyle, bg: s.backgroundColor}; }"
            )
            suggested_style = await page.locator(
                ".calendar-entry.is-suggested .calendar-entry-link"
            ).first.evaluate(
                "(el) => { const s = getComputedStyle(el); return {borderTop: s.borderTopStyle, borderLeft: s.borderLeftStyle, bg: s.backgroundColor}; }"
            )
            assert scheduled_style["borderTop"] == "solid"
            assert scheduled_style["borderLeft"] == "double"
            assert scheduled_style["bg"] == "rgb(245, 238, 220)"
            assert suggested_style["borderTop"] == "dashed"
            assert suggested_style["borderLeft"] == "dashed"
            assert completed_style["bg"] != scheduled_style["bg"]
            assert suggested_style["bg"] != scheduled_style["bg"]

            await page.locator(".task-filter-list").get_by_role(
                "link", name="Maki vet", exact=True
            ).click()
            await expect(page).to_have_url(re.compile(r"task=\d+"))
            await expect(
                page.locator(".calendar-grid").get_by_role(
                    "link", name="Scheduled next date: Maki vet", exact=True
                )
            ).to_be_visible()
            await expect(
                page.locator(".calendar-grid").get_by_role(
                    "link", name="Suggested estimate: Maki bath", exact=True
                )
            ).to_have_count(0)
            await page.get_by_role("link", name="Clear filter").click()
            await expect(
                page.locator(".calendar-grid").get_by_role(
                    "link", name="Suggested estimate: Maki bath", exact=True
                )
            ).to_be_visible()

            await page.locator(".calendar-grid").get_by_role(
                "link", name="Scheduled next date: Maki vet", exact=True
            ).click()
            await expect(
                page.get_by_role("heading", name="Maki vet", exact=True)
            ).to_be_visible()
            await page.locator(".archive-confirm > summary").click()
            await page.get_by_role("button", name="Confirm archive").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(
                page.get_by_role("article", name="Maki vet")
            ).to_have_count(0)

            await page.goto(f"{base_url}/calendar/")
            await expect_top_header(page, "calendar-title", "Calendar")
            await expect(
                page.locator(".calendar-grid .calendar-entry.is-scheduled")
            ).to_have_count(0)
            archived_entry = page.locator(
                ".calendar-grid .calendar-entry.is-completed.is-archived"
            ).first
            await expect(archived_entry).to_be_visible()
            await expect(archived_entry).to_contain_text("Maki vet")
            await expect(archived_entry).to_contain_text("Archived")
            await expect(
                page.get_by_role("region", name="Upcoming dates").get_by_role(
                    "link", name="Maki vet"
                )
            ).to_have_count(0)

            await page.goto(
                f"{base_url}/calendar/?month={next_month_first.strftime('%Y-%m')}"
            )
            await expect(
                page.get_by_role("heading", name=target_month_label)
            ).to_be_visible()
            await expect(
                page.locator(".calendar-grid").get_by_role(
                    "link", name="Scheduled next date: Maki vet", exact=True
                )
            ).to_have_count(0)
            await expect(
                page.locator(".calendar-grid").get_by_role(
                    "link", name="Suggested estimate: Maki bath", exact=True
                )
            ).to_be_visible()

            await page.goto(f"{base_url}/tasks/{task_pk}/")
            archived_summary = page.get_by_role("region", name="Task summary")
            await expect(archived_summary).not_to_contain_text("Next date:")
            await expect(archived_summary).not_to_contain_text("No next date set")
            await expect(
                archived_summary.get_by_role("link", name="Update next date")
            ).to_have_count(0)
            await expect(
                archived_summary.get_by_role("link", name="Set next date")
            ).to_have_count(0)
            await expect(
                page.locator(".history-section").get_by_text(
                    "Recorded next date:"
                ).first
            ).to_be_visible()
            await page.get_by_role("button", name="Restore task").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(
                page.get_by_role("article", name="Maki vet").locator(
                    ".task-next-date time"
                )
            ).to_have_attribute("datetime", next_month_first.isoformat())

            await page.goto(
                f"{base_url}/calendar/?month={next_month_first.strftime('%Y-%m')}"
            )
            await expect(
                page.locator(".calendar-grid").get_by_role(
                    "link", name="Scheduled next date: Maki vet", exact=True
                )
            ).to_be_visible()

            for width, height in ((390, 844), (320, 700)):
                await page.set_viewport_size({"width": width, "height": height})
                await page.goto(
                    f"{base_url}/calendar/?month={next_month_first.strftime('%Y-%m')}"
                )
                await expect(page.locator(".calendar-agenda")).to_be_visible()
                await expect(page.locator(".calendar-grid")).to_be_hidden()
                await expect(
                    page.locator(".calendar-agenda").get_by_role(
                        "link", name="Scheduled next date: Maki vet", exact=True
                    )
                ).to_be_visible()
                filters = page.locator("[data-calendar-filters]")
                await expect(filters).not_to_have_attribute("open", "")
                await filters.locator("summary").click()
                await expect(filters).to_have_attribute("open", "")
                await expect(
                    filters.get_by_role("link", name="Maki vet", exact=True)
                ).to_be_visible()
                await assert_no_document_overflow(
                    page, ("next-date calendar mobile", width)
                )
                await assert_containers_no_overflow(
                    page,
                    [
                        ".calendar-main",
                        ".calendar-agenda",
                        ".calendar-entry-link",
                        ".calendar-entry-content",
                        ".next-dates",
                        ".calendar-filters",
                    ],
                    ("next-date calendar mobile", width),
                )
        finally:
            await browser.close()


async def next_date_scheduling_mobile_and_200_percent_resize(base_url):
    today = timezone.localdate()
    scheduled_next = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            owner = await sync_to_async(User.objects.create_user)(
                username="next-date-resize-owner",
                password="Sensible-care-pass-42!",
            )
            household = await sync_to_async(Household.objects.create)()
            await sync_to_async(Membership.objects.create)(
                user=owner, household=household
            )
            vet_task = await sync_to_async(Task.objects.create)(
                household=household,
                name="Maki vet with a longer scheduled care label",
                scheduling_mode=Task.SchedulingMode.NEXT_DATE,
            )
            vet_completion = await sync_to_async(Completion.objects.create)(
                task=vet_task,
                completed_on=today,
                attributed_to=owner,
                next_date=scheduled_next,
                note="Vet instructions with a long line to confirm wrapping stays usable",
            )
            await sync_to_async(CompletionRevision.objects.create)(
                completion=vet_completion,
                previous_completed_on=today - timedelta(days=2),
                previous_attributed_to=owner,
                previous_note="Older vet instructions plus context",
                previous_next_date=today,
                new_completed_on=today,
                new_attributed_to=owner,
                new_note="Vet instructions with a long line to confirm wrapping stays usable",
                new_next_date=scheduled_next,
                changed_by=owner,
            )
            bath_task = await sync_to_async(Task.objects.create)(
                household=household,
                name="Maki bath",
                target_interval_days=(scheduled_next - today).days,
            )
            await sync_to_async(Completion.objects.create)(
                task=bath_task,
                completed_on=today,
                attributed_to=owner,
            )
            detail_path = f"/tasks/{vet_task.pk}/"
            completion_new_path = f"/tasks/{vet_task.pk}/completions/new/"
            calendar_path = (
                f"/calendar/?month={scheduled_next.strftime('%Y-%m')}"
            )

            page = await browser.new_page(viewport={"width": 1280, "height": 800})
            page.set_default_timeout(8000)
            await page.goto(f"{base_url}/login/")
            await page.get_by_label("Username").fill("next-date-resize-owner")
            await page.get_by_label("Password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Sign in").click()
            await expect(page).to_have_url(f"{base_url}/")

            async def check_page(path, label, width, height, at_200_percent=False):
                await page.set_viewport_size({"width": width, "height": height})
                await page.goto(f"{base_url}{path}")
                if path == detail_path:
                    await page.locator(".revision-history > summary").click()
                    await expect(
                        page.locator(".revision-next-date-change")
                    ).to_be_visible()
                    await expect(
                        page.locator(".revision-note-change")
                    ).to_be_visible()
                if at_200_percent:
                    await page.evaluate(
                        '() => { document.documentElement.style.fontSize = "200%"; }'
                    )
                await page.evaluate(
                    "() => new Promise((resolve) => requestAnimationFrame(() => resolve()))"
                )
                await assert_no_document_overflow(page, (label, width))
                await assert_containers_no_overflow(
                    page,
                    [
                        ".page-shell",
                        ".form-card",
                        ".field",
                        ".field-fieldset",
                        ".task-card",
                        ".task-summary",
                        ".history-card",
                        ".revision-history",
                        ".revision-list",
                        ".revision-next-date-change",
                        ".revision-note-change",
                        ".calendar-main",
                        ".calendar-agenda",
                        ".next-dates",
                        ".next-date-card",
                        ".calendar-entry-link",
                        ".calendar-entry-content",
                    ],
                    (label, width),
                )
                if path == "/tasks/new/":
                    await expect(page.locator("#id_scheduling_mode_legend")).to_be_visible()
                    await expect(
                        page.locator('input[name="scheduling_mode"]')
                    ).to_have_count(2)
                elif path == "/":
                    await expect(page.locator(".task-list")).to_be_visible()
                elif path == completion_new_path:
                    await expect(
                        page.get_by_label("Next date (optional)")
                    ).to_be_visible()
                    await expect(page.locator("#id_note")).to_be_visible()
                elif path == detail_path:
                    await expect(
                        page.get_by_role("region", name="Task summary")
                    ).to_contain_text("Next date:")
                    await expect(
                        page.locator(".history-next-date").first
                    ).to_contain_text("Recorded next date:")
                elif path == calendar_path:
                    await expect(
                        page.get_by_role("region", name="Upcoming dates")
                    ).to_be_visible()
                    if width <= 390 or at_200_percent:
                        await expect(
                            page.locator(".calendar-grid-wrap")
                        ).to_be_hidden()
                        await expect(
                            page.locator(".calendar-agenda")
                        ).to_be_visible()
                        scheduled_agenda = page.locator(
                            ".calendar-agenda .calendar-entry.is-scheduled"
                        )
                        await expect(scheduled_agenda).to_have_count(1)
                        await expect(scheduled_agenda).to_be_visible()
                        suggested_agenda = page.locator(
                            ".calendar-agenda .calendar-entry.is-suggested"
                        )
                        await expect(suggested_agenda).to_have_count(1)
                        await expect(suggested_agenda).to_be_visible()
                    else:
                        await expect(
                            page.locator(".calendar-grid-wrap")
                        ).to_be_visible()
                        await expect(
                            page.locator(
                                ".calendar-grid .calendar-entry.is-scheduled"
                            )
                        ).to_have_count(1)
                        await expect(
                            page.locator(
                                ".calendar-grid .calendar-entry.is-suggested"
                            )
                        ).to_have_count(1)

            paths = (
                ("/tasks/new/", "next-date task form"),
                ("/", "next-date schedule"),
                (completion_new_path, "next-date completion form"),
                (detail_path, "next-date detail"),
                (calendar_path, "next-date calendar"),
            )
            for path, label in paths:
                await check_page(path, label, 1280, 800, at_200_percent=True)
            for width, height in ((390, 844), (320, 700)):
                for path, label in paths:
                    await check_page(path, label, width, height)
        finally:
            await browser.close()


async def task_detail_design_overhaul_responsive_and_accessible(base_url):
    today = timezone.localdate()
    deep_name = "Deep clean bathroom grout"
    deep_note = (
        "Scrubbed shower corners with baking soda paste.\n"
        "Checked silicone seal — still intact."
    )

    def date_label(value):
        return value.strftime("%b %-d, %Y")

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page(viewport={"width": 1280, "height": 800})
            page.set_default_timeout(8000)
            await page.goto(f"{base_url}/signup/")
            await page.get_by_label("Username").fill("overhaul-caregiver")
            await page.get_by_label("Password", exact=True).fill(
                "Sensible-care-pass-42!"
            )
            await page.get_by_label("Confirm password").fill(
                "Sensible-care-pass-42!"
            )
            await page.get_by_role("button", name="Create account").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page).to_have_title("Care tasks · HomeCycle")
            await expect_top_header(page, "home-title", "Care tasks")
            await expect(
                page.locator(".primary-nav").get_by_role(
                    "link", name="Care tasks", exact=True
                )
            ).to_have_attribute("aria-current", "page")
            await expect(page.get_by_text("No care tasks yet")).to_be_visible()
            await expect(page.get_by_text("Shared care task")).to_have_count(0)

            await page.get_by_role("link", name="Add your first task").click()
            await expect(
                page.get_by_role("heading", name="Add a care task")
            ).to_be_visible()
            await page.get_by_label("Task name").fill(deep_name)
            await page.get_by_label("Category", exact=True).fill("Home")
            await page.get_by_label("Subcategory", exact=True).fill("Cleaning")
            await set_every_n_days(page, "7")
            await page.get_by_role("button", name="Save task").click()
            await expect(page).to_have_url(f"{base_url}/")
            deep_card = page.get_by_role("article", name=deep_name)
            await expect(deep_card).to_contain_text("Home / Cleaning")

            user = await sync_to_async(User.objects.get)(
                username="overhaul-caregiver"
            )
            household = await sync_to_async(Household.objects.get)(
                members__user=user
            )
            deep_task = await sync_to_async(Task.objects.get)(
                household=household, name=deep_name
            )
            for offset in (35, 30, 24, 18, 13, 9, 5, 2, 0):
                await sync_to_async(Completion.objects.create)(
                    task=deep_task,
                    completed_on=today - timedelta(days=offset),
                    attributed_to=None if offset == 5 else user,
                    note=deep_note if offset == 18 else "",
                )
            sparse_task = await sync_to_async(Task.objects.create)(
                household=household,
                name="Sparse care",
                target_interval_days=7,
            )
            for offset in (10, 3):
                await sync_to_async(Completion.objects.create)(
                    task=sparse_task,
                    completed_on=today - timedelta(days=offset),
                    attributed_to=user,
                )
            scheduled_task = await sync_to_async(Task.objects.create)(
                household=household,
                name="Maki vet next",
                scheduling_mode=Task.SchedulingMode.NEXT_DATE,
            )
            scheduled_next = today + timedelta(days=5)
            for offset in (20, 10, 0):
                await sync_to_async(Completion.objects.create)(
                    task=scheduled_task,
                    completed_on=today - timedelta(days=offset),
                    attributed_to=user,
                    next_date=scheduled_next if offset == 0 else None,
                )
            dense_task = await sync_to_async(Task.objects.create)(
                household=household,
                name="Dense multi-year care",
                target_interval_days=120,
            )
            for offset in (2000, 1750, 1500, 1250, 1000, 750, 500, 250, 1):
                await sync_to_async(Completion.objects.create)(
                    task=dense_task,
                    completed_on=today - timedelta(days=offset),
                    attributed_to=user,
                )

            deep_path = f"/tasks/{deep_task.pk}/"
            await page.goto(f"{base_url}{deep_path}")
            revised_date = today - timedelta(days=2)
            revised_card = page.get_by_role("article", name=date_label(revised_date))
            await revised_card.get_by_role(
                "link",
                name=f"Correct completion on {date_label(revised_date)}",
                exact=True,
            ).click()
            await expect(page.get_by_label("Note (optional)")).to_be_visible()
            await page.get_by_label("Note (optional)").fill("Updated after review")
            await page.get_by_role("button", name="Save correction").click()
            await expect(
                page.get_by_role("heading", name=deep_name, exact=True)
            ).to_be_visible()
            await expect(page.locator(".messages")).to_contain_text(
                "Completion corrected."
            )

            await expect(
                page.locator(".primary-nav").get_by_role(
                    "link", name="Care tasks", exact=True
                )
            ).to_have_attribute("aria-current", "page")
            back_link = page.locator(".detail-back-nav .back-link")
            await expect(back_link).to_contain_text("Back to care tasks")
            meta_row = page.locator(".detail-meta-row")
            await expect(meta_row).to_contain_text("Home")
            await expect(meta_row).to_contain_text("Cleaning")
            await expect(meta_row).to_contain_text("/")

            heading_actions = page.locator(".page-heading .task-actions")
            action_labels = await heading_actions.locator("a, button").all_text_contents()
            assert [label.strip() for label in action_labels] == [
                "Log completion",
                "Edit task",
            ], action_labels
            await expect(heading_actions.get_by_role("link", name="Log completion")).to_be_visible()
            await expect(heading_actions.get_by_role("link", name="Edit task")).to_be_visible()
            await expect(heading_actions.get_by_text("Archive task")).to_have_count(0)
            await expect(page.locator(".page-heading .button-primary")).to_have_count(1)
            await expect(page.locator(".page-heading .button-quiet")).to_have_count(1)

            summary = page.get_by_role("region", name="Task summary")
            await expect(summary.locator(".summary-stat")).to_have_count(4)
            summary_labels = await summary.locator("dt.stat-label").all_text_contents()
            assert [label.strip() for label in summary_labels] == [
                "Last done",
                "Rhythm",
                "Target",
                "Next",
            ], summary_labels
            await expect(summary).to_contain_text("Today")
            await expect(summary.locator(".summary-footnote")).to_have_count(1)
            await expect(summary.locator(".summary-footnote")).to_contain_text(
                "Suggested dates are estimates from last completion and target rhythm, not deadlines."
            )
            stat_boxes = []
            for index in range(4):
                stat_boxes.append(
                    await summary.locator(".summary-stat").nth(index).bounding_box()
                )
            assert all(box is not None for box in stat_boxes), stat_boxes
            assert max(box["y"] for box in stat_boxes) - min(
                box["y"] for box in stat_boxes
            ) <= 2, stat_boxes
            assert all(
                stat_boxes[index]["x"] < stat_boxes[index + 1]["x"]
                for index in range(3)
            ), stat_boxes

            async def assert_rhythm_geometry(
                label,
                horizontal,
                allow_internal_scroll=False,
                expected_last_pill="7d",
            ):
                metrics = await page.evaluate(
                    """() => {
                        const rect = (el) => {
                            const r = el.getBoundingClientRect();
                            return {left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height};
                        };
                        const overlap = (a, b) => !(a.right <= b.left || b.right <= a.left || a.bottom <= b.top || b.bottom <= a.top);
                        const strip = document.querySelector(".rhythm-strip");
                        const section = document.querySelector(".rhythm-section");
                        const pills = [...strip.querySelectorAll(".rhythm-gap-pill")].map(rect).filter((r) => r.width > 0 && r.height > 0);
                        const nodes = [...strip.querySelectorAll(".rhythm-node-wrap")].map(rect);
                        const dots = [...strip.querySelectorAll(".rhythm-dot")].map(rect);
                        const lines = [...strip.querySelectorAll(".rhythm-connector-line")].map(rect).filter((r) => r.right > r.left);
                        const pillOverlaps = [];
                        for (const p of pills) {
                            if (nodes.some((n) => overlap(p, n))) pillOverlaps.push("node");
                            if (dots.some((d) => overlap(p, d))) pillOverlaps.push("dot");
                        }
                        const pillTexts = [...strip.querySelectorAll(".rhythm-gap-pill")].map((el) => {
                            const clone = el.cloneNode(true);
                            clone.querySelectorAll(".visually-hidden").forEach((n) => n.remove());
                            return clone.textContent.trim();
                        });
                        return {
                            scrollWidth: strip.scrollWidth,
                            clientWidth: strip.clientWidth,
                            section: rect(section),
                            strip: rect(strip),
                            pills: pills.length,
                            pillOverlaps,
                            pillTexts,
                            dotCenters: dots.map((r) => (r.top + r.bottom) / 2),
                            lineCenters: lines.map((r) => (r.top + r.bottom) / 2),
                            mobileGaps: [...strip.querySelectorAll(".rhythm-mobile-gap")].map((el) => ({display: getComputedStyle(el).display, text: el.textContent.trim()})),
                        };
                    }"""
                )
                if allow_internal_scroll:
                    assert metrics["scrollWidth"] >= metrics["clientWidth"], (
                        label,
                        metrics["scrollWidth"],
                        metrics["clientWidth"],
                    )
                else:
                    assert metrics["scrollWidth"] <= metrics["clientWidth"] + 1, (
                        label,
                        metrics["scrollWidth"],
                        metrics["clientWidth"],
                    )
                assert metrics["strip"]["left"] >= metrics["section"]["left"] - 1, label
                assert metrics["strip"]["right"] <= metrics["section"]["right"] + 1, label
                assert metrics["pillOverlaps"] == [], (label, metrics["pillOverlaps"])
                if horizontal:
                    assert metrics["pills"] == 8, (label, metrics["pills"])
                    assert metrics["pillTexts"][-1] == expected_last_pill, (
                        label,
                        metrics["pillTexts"],
                    )
                    assert metrics["dotCenters"] and metrics["lineCenters"], (label, metrics)
                    for dot_y in metrics["dotCenters"]:
                        for line_y in metrics["lineCenters"]:
                            assert abs(dot_y - line_y) <= 2, (label, dot_y, line_y)
                else:
                    assert metrics["pills"] == 0, (label, metrics["pills"])
                    visible_gaps = [
                        gap for gap in metrics["mobileGaps"] if gap["display"] != "none"
                    ]
                    assert visible_gaps, (label, metrics["mobileGaps"])
                return metrics

            async def assert_cadence_table(label, width):
                await page.locator(".rhythm-table-disclosure > summary").click()
                table_wrap = page.locator(".rhythm-table-wrap")
                await expect(table_wrap).to_be_visible()
                await expect(table_wrap).to_have_attribute("tabindex", "0")
                await expect(table_wrap).to_have_attribute("role", "region")
                await expect(table_wrap).to_have_attribute(
                    "aria-label", "Completion cadence table"
                )
                await expect(page.locator(".rhythm-table")).to_be_visible()
                metrics = await page.evaluate(
                    """() => {
                        const wrap = document.querySelector(".rhythm-table-wrap");
                        const table = document.querySelector(".rhythm-table");
                        const section = document.querySelector(".rhythm-section");
                        const cells = [...table.querySelectorAll("th, td")];
                        const wrapStyle = getComputedStyle(wrap);
                        const tableStyle = getComputedStyle(table);
                        const rect = (el) => {
                            const r = el.getBoundingClientRect();
                            return {left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height};
                        };
                        wrap.focus();
                        return {
                            tableLayout: tableStyle.tableLayout,
                            minWidth: parseFloat(tableStyle.minWidth),
                            tableWidth: table.getBoundingClientRect().width,
                            wrapOverflowX: wrapStyle.overflowX,
                            wrapScrollWidth: wrap.scrollWidth,
                            wrapClientWidth: wrap.clientWidth,
                            wrapBox: rect(wrap),
                            sectionBox: rect(section),
                            cellOverflowWrap: cells.length ? getComputedStyle(cells[0]).overflowWrap : "",
                            cellWordBreak: cells.length ? getComputedStyle(cells[0]).wordBreak : "",
                            dateWhiteSpace: cells.length ? getComputedStyle(cells[0]).whiteSpace : "",
                            focused: document.activeElement === wrap,
                        };
                    }"""
                )
                assert metrics["focused"], (label, metrics)
                assert metrics["tableLayout"] == "auto", (label, metrics)
                assert metrics["minWidth"] >= 400, (label, metrics["minWidth"])
                assert metrics["wrapOverflowX"] == "auto", (label, metrics)
                assert metrics["cellOverflowWrap"] == "normal", (label, metrics)
                assert metrics["cellWordBreak"] == "normal", (label, metrics)
                assert metrics["dateWhiteSpace"] == "nowrap", (label, metrics)
                assert metrics["wrapBox"]["left"] >= metrics["sectionBox"]["left"] - 1, (
                    label,
                    metrics,
                )
                assert metrics["wrapBox"]["right"] <= metrics["sectionBox"]["right"] + 1, (
                    label,
                    metrics,
                )
                if width in (390, 320):
                    assert metrics["wrapScrollWidth"] > metrics["wrapClientWidth"], (
                        label,
                        metrics,
                    )
                    assert metrics["tableWidth"] >= 400, (label, metrics["tableWidth"])
                return metrics

            rhythm_section = page.locator(".rhythm-section")
            await expect(rhythm_section).to_be_visible()
            await expect(rhythm_section.locator("#rhythm-title")).to_have_text(
                "Completion rhythm"
            )
            await expect(rhythm_section.locator("#rhythm-summary")).to_contain_text(
                "Showing the 8 most recent of 9 recorded completions"
            )
            await expect(rhythm_section.locator(".rhythm-item")).to_have_count(9)
            await expect(
                rhythm_section.locator(".rhythm-item.is-recorded")
            ).to_have_count(8)
            await expect(
                rhythm_section.locator(".rhythm-item.is-suggested")
            ).to_have_count(1)
            strip_display = await rhythm_section.locator(".rhythm-strip").evaluate(
                "(el) => getComputedStyle(el).display"
            )
            assert strip_display == "flex", strip_display
            short_display = await rhythm_section.locator(
                ".rhythm-date-short"
            ).first.evaluate("(el) => getComputedStyle(el).display")
            full_display = await rhythm_section.locator(
                ".rhythm-date-full"
            ).first.evaluate("(el) => getComputedStyle(el).display")
            assert short_display != "none" and full_display == "none", (
                short_display,
                full_display,
            )
            await assert_rhythm_geometry("desktop 1280", horizontal=True)
            await assert_cadence_table("desktop 1280", 1280)
            table = rhythm_section.locator(".rhythm-table")
            headers = await table.locator("thead th").all_text_contents()
            assert [header.strip() for header in headers] == [
                "Date",
                "Status",
                "Gap from previous",
                "Compared to target",
            ], headers
            await expect(table.locator("tbody tr")).to_have_count(9)
            await rhythm_section.locator(
                ".rhythm-table-disclosure > summary"
            ).click()
            await expect(table).to_be_hidden()

            history_rows = page.locator(".history-card")
            await expect(history_rows).to_have_count(9)
            row_titles = await page.locator(".history-row-title").all_text_contents()
            assert all(not title.startswith("Completion ") for title in row_titles)
            await expect(
                page.get_by_text("Recorded by overhaul-caregiver").first
            ).to_be_visible()
            await expect(
                page.get_by_text("No member attributed").first
            ).to_be_visible()
            gaps = await page.locator(".history-gap").all_text_contents()
            assert "First recorded" in gaps, gaps
            assert any("after previous" in gap for gap in gaps), gaps
            action_names = await page.locator(
                ".history-row-actions a, .history-row-actions button"
            ).evaluate_all(
                "(els) => els.map((el) => el.getAttribute('aria-label'))"
            )
            assert len(action_names) == 10, action_names
            assert len(set(action_names)) == 10, action_names
            assert sum(
                name.startswith("Correct completion on ") for name in action_names
            ) == 9
            assert sum(
                name.startswith("Undo correction on ") for name in action_names
            ) == 1
            assert all(
                name in {
                    f"Correct completion on {date_label(today - timedelta(days=offset))}"
                    for offset in (35, 30, 24, 18, 13, 9, 5, 2, 0)
                }
                or name
                == f"Undo correction on {date_label(revised_date)}"
                for name in action_names
            ), action_names

            note = page.locator(".history-note-text").filter(
                has_text="Scrubbed shower corners"
            )
            await expect(note).to_be_visible()
            assert await note.text_content() == deep_note
            note_styles = await note.evaluate(
                """(el) => {
                    const noteWrap = el.closest(".history-note");
                    const card = el.closest(".history-card");
                    const wrapStyle = getComputedStyle(noteWrap);
                    const textStyle = getComputedStyle(el);
                    return {
                        maxWidth: wrapStyle.maxWidth,
                        noteWidth: noteWrap.getBoundingClientRect().width,
                        cardWidth: card.getBoundingClientRect().width,
                        whiteSpace: textStyle.whiteSpace,
                        overflowWrap: textStyle.overflowWrap,
                    };
                }"""
            )
            assert note_styles["maxWidth"] not in ("none", ""), note_styles
            assert note_styles["noteWidth"] <= note_styles["cardWidth"] * 0.8, note_styles
            assert note_styles["noteWidth"] < note_styles["cardWidth"], note_styles
            assert note_styles["whiteSpace"] == "pre-wrap", note_styles
            assert note_styles["overflowWrap"] == "anywhere", note_styles

            edited_card = page.get_by_role("article", name=date_label(revised_date))
            await expect(edited_card).to_contain_text("Edited")
            await expect(edited_card).to_contain_text("Correction history (1)")
            await edited_card.get_by_text("Correction history (1)").click()
            await expect(edited_card).to_contain_text("Changed by overhaul-caregiver")
            await edited_card.get_by_role(
                "button",
                name=f"Undo correction on {date_label(revised_date)}",
                exact=True,
            ).click()
            await expect(page.locator(".messages")).to_contain_text(
                "Correction undone."
            )
            edited_card = page.get_by_role("article", name=date_label(revised_date))
            await expect(edited_card).to_contain_text("Edited")
            await edited_card.get_by_text("Correction history (1)").click()
            await expect(edited_card).to_contain_text("Undone")
            await expect(
                edited_card.get_by_role("button", name="Undo correction", exact=False)
            ).to_have_count(0)

            async def check_detail_viewport(width, height, at_200_percent=False):
                await page.set_viewport_size({"width": width, "height": height})
                await page.goto(f"{base_url}{deep_path}")
                if at_200_percent:
                    await page.evaluate(
                        '() => { document.documentElement.style.fontSize = "200%"; }'
                    )
                await page.evaluate(
                    "() => new Promise((resolve) => requestAnimationFrame(() => resolve()))"
                )
                label = ("detail", width, at_200_percent)
                await assert_no_document_overflow(page, label)
                vertical = at_200_percent or width <= 900
                strip_style = await page.locator(".rhythm-strip").evaluate(
                    "(el) => getComputedStyle(el).display"
                )
                assert strip_style == ("grid" if vertical else "flex"), (
                    label,
                    strip_style,
                )
                short_style = await page.locator(".rhythm-date-short").first.evaluate(
                    "(el) => getComputedStyle(el).display"
                )
                full_style = await page.locator(".rhythm-date-full").first.evaluate(
                    "(el) => getComputedStyle(el).display"
                )
                if vertical:
                    assert short_style == "none", (label, short_style)
                    assert full_style != "none", (label, full_style)
                else:
                    assert short_style != "none", (label, short_style)
                    assert full_style == "none", (label, full_style)
                await assert_rhythm_geometry(label, horizontal=not vertical)
                await assert_cadence_table(label, width)
                archive_details = page.locator(".task-lifecycle details.archive-confirm")
                await archive_details.locator("summary").click()
                await expect(page.locator(".archive-confirm-panel")).to_be_visible()
                await assert_no_document_overflow(page, (label, "archive open"))
                await assert_containers_no_overflow(
                    page,
                    [
                        ".page-shell",
                        ".task-summary",
                        ".rhythm-section",
                        ".rhythm-strip",
                        ".history-card",
                        ".task-lifecycle",
                        ".archive-confirm-panel",
                    ],
                    label,
                )
                if at_200_percent or width == 1280:
                    buttons = page.locator(".page-heading .task-actions .button")
                    await expect(buttons).to_have_count(2)
                    first = await buttons.nth(0).bounding_box()
                    second = await buttons.nth(1).bounding_box()
                    assert first is not None and second is not None
                    assert abs(first["height"] - second["height"]) <= 2, (
                        label,
                        first,
                        second,
                    )
                    assert abs(first["y"] - second["y"]) <= 2, (
                        label,
                        first,
                        second,
                    )
                if width == 320:
                    nav_links = page.locator(".mobile-nav a")
                    await expect(nav_links).to_have_count(4)
                    boxes = [await nav_links.nth(i).bounding_box() for i in range(4)]
                    assert all(box is not None for box in boxes), boxes
                    assert max(box["y"] for box in boxes) - min(
                        box["y"] for box in boxes
                    ) <= 2, boxes
                    for box in boxes:
                        assert box["x"] >= -1 and box["x"] + box["width"] <= width + 1, box
                    nav_box = await page.locator(".mobile-nav").bounding_box()
                    assert nav_box is not None and nav_box["height"] < 90, nav_box
                    await expect(nav_links.nth(0)).to_have_text("Care tasks")
                    await expect(nav_links.nth(1)).to_have_text("Calendar")
                    await expect(nav_links.nth(2)).to_have_text("Members")
                    await expect(nav_links.nth(3)).to_have_text("Settings")

            await check_detail_viewport(1024, 800)
            await check_detail_viewport(900, 800)
            await check_detail_viewport(820, 800)
            await check_detail_viewport(768, 1024)
            await check_detail_viewport(390, 844)
            await check_detail_viewport(320, 568)
            await check_detail_viewport(1280, 800, at_200_percent=True)

            dense_path = f"/tasks/{dense_task.pk}/"
            for width in (1024, 920):
                await page.set_viewport_size({"width": width, "height": 800})
                await page.goto(f"{base_url}{dense_path}")
                await page.evaluate(
                    "() => new Promise((resolve) => requestAnimationFrame(() => resolve()))"
                )
                await assert_no_document_overflow(page, ("dense", width))
                strip_style = await page.locator(".rhythm-strip").evaluate(
                    "(el) => getComputedStyle(el).display"
                )
                assert strip_style == "flex", (width, strip_style)
                dense_metrics = await assert_rhythm_geometry(
                    ("dense", width),
                    horizontal=True,
                    allow_internal_scroll=True,
                    expected_last_pill="120d",
                )
                assert dense_metrics["scrollWidth"] > dense_metrics["clientWidth"], (
                    width,
                    dense_metrics["scrollWidth"],
                    dense_metrics["clientWidth"],
                )

            touch_context = await browser.new_context(
                viewport={"width": 390, "height": 844}, has_touch=True
            )
            touch_page = await touch_context.new_page()
            touch_page.set_default_timeout(8000)
            await touch_page.goto(f"{base_url}/login/")
            await touch_page.get_by_label("Username").fill("overhaul-caregiver")
            await touch_page.get_by_label("Password", exact=True).fill(
                "Sensible-care-pass-42!"
            )
            await touch_page.get_by_role("button", name="Sign in").click()
            await expect(touch_page).to_have_url(f"{base_url}/")
            await touch_page.goto(f"{base_url}{deep_path}")
            assert await touch_page.evaluate(
                "window.matchMedia('(any-pointer: coarse)').matches"
            )
            for selector in (
                ".back-link",
                ".row-action",
                ".archive-confirm > summary",
                ".rhythm-table-disclosure > summary",
                ".revision-history > summary",
            ):
                box = await touch_page.locator(selector).first.bounding_box()
                assert box is not None, selector
                assert box["height"] >= 44, (selector, box)
                assert box["width"] >= 44, (selector, box)
            await assert_no_document_overflow(touch_page, ("touch", 390))
            await touch_page.goto(f"{base_url}/tasks/{scheduled_task.pk}/")
            update_link = touch_page.locator(".task-next-date-action a")
            await expect(update_link).to_be_visible()
            update_box = await update_link.bounding_box()
            assert update_box is not None and update_box["height"] >= 44, update_box
            await touch_context.close()

            await page.set_viewport_size({"width": 1280, "height": 800})
            await page.goto(f"{base_url}{deep_path}")
            archive_details = page.locator(".task-lifecycle details.archive-confirm")
            archive_summary = archive_details.locator("summary")
            await expect(archive_details).not_to_have_attribute("open", "")
            await archive_summary.click()
            await expect(page.locator(".archive-confirm-panel")).to_be_visible()
            await expect(page.get_by_role("button", name="Confirm archive")).to_be_visible()
            await page.keyboard.press("Escape")
            await expect(page.locator(".archive-confirm-panel")).to_be_hidden()
            await expect(archive_summary).to_be_focused()
            await archive_summary.click()
            cancel_link = page.get_by_role("link", name="Cancel", exact=True)
            await expect(cancel_link).to_have_attribute("href", deep_path)
            await cancel_link.click()
            await expect(page).to_have_url(f"{base_url}{deep_path}")
            await expect(page.locator(".archive-confirm-panel")).to_be_hidden()
            await expect(archive_summary).to_be_focused()
            await archive_summary.click()
            await page.get_by_role("button", name="Confirm archive").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.locator(".messages")).to_contain_text("Task archived.")
            await expect(
                page.get_by_role("article", name=deep_name)
            ).to_have_count(0)

            await page.get_by_role("link", name="Archived tasks").click()
            archived_card = page.get_by_role("article", name=deep_name)
            await expect(archived_card).to_be_visible()
            await archived_card.get_by_role("link", name="View history").click()
            await expect(
                page.get_by_role("heading", name=deep_name, exact=True)
            ).to_be_visible()
            archived_meta = page.locator(".detail-meta-row")
            await expect(archived_meta).to_contain_text("Archived task")
            await expect(archived_meta).to_contain_text("Home")
            await expect(archived_meta).to_contain_text("Cleaning")
            archived_actions = page.locator(".page-heading .task-actions")
            await expect(
                archived_actions.get_by_role("button", name="Restore task")
            ).to_be_visible()
            await expect(archived_actions.locator("a, button")).to_have_count(1)
            await expect(page.locator(".task-lifecycle")).to_have_count(0)
            archived_summary = page.get_by_role("region", name="Task summary")
            await expect(archived_summary).to_contain_text("Status")
            await expect(archived_summary).to_contain_text("Archived")
            await expect(archived_summary).to_contain_text("No upcoming dates")
            await expect(archived_summary).not_to_contain_text("Suggested next date")
            await expect(archived_summary.locator(".summary-footnote")).to_have_count(0)
            await expect(page.locator(".rhythm-section")).to_be_visible()
            await expect(
                page.locator(".rhythm-section .rhythm-item.is-recorded")
            ).to_have_count(8)
            await expect(
                page.locator(".rhythm-section .rhythm-item.is-suggested")
            ).to_have_count(0)
            await page.get_by_role("button", name="Restore task").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.get_by_role("article", name=deep_name)).to_be_visible()

            await page.goto(f"{base_url}/tasks/{sparse_task.pk}/")
            await expect(page.locator(".rhythm-section")).to_have_count(0)
            sparse_summary = page.get_by_role("region", name="Task summary")
            await expect(sparse_summary).to_contain_text("Not enough history")
            await expect(sparse_summary).to_contain_text(
                "2 recorded completions (needs 3)"
            )

            await page.goto(f"{base_url}/tasks/{scheduled_task.pk}/")
            await expect(page.locator(".rhythm-section")).to_be_visible()
            await expect(
                page.locator(".rhythm-section .rhythm-item.is-scheduled")
            ).to_have_count(1)
            await expect(page.locator(".rhythm-legend")).to_contain_text(
                "Next date (scheduled)"
            )
            scheduled_summary = page.get_by_role("region", name="Task summary")
            await expect(scheduled_summary).to_contain_text("Schedule")
            await expect(scheduled_summary).to_contain_text("Next date:")
            update_next_link = scheduled_summary.get_by_role(
                "link", name="Update next date"
            )
            await expect(update_next_link).to_be_visible()
            update_next_box = await update_next_link.bounding_box()
            assert update_next_box is not None and update_next_box["height"] >= 24, (
                update_next_box
            )
            await expect(scheduled_summary.locator(".summary-footnote")).to_have_count(0)
            scheduled_dot_style = await page.locator(
                ".rhythm-dot.is-scheduled"
            ).first.evaluate(
                """(el) => {
                    const style = getComputedStyle(el);
                    return {borderStyle: style.borderTopStyle, background: style.backgroundColor};
                }"""
            )
            assert scheduled_dot_style["borderStyle"] == "solid", scheduled_dot_style
            assert scheduled_dot_style["background"] == "rgb(245, 238, 220)", (
                scheduled_dot_style
            )
        finally:
            await browser.close()


async def care_tasks_landing_redesign_responsive_and_accessible(base_url):
    today = timezone.localdate()
    password = "Sensible-care-pass-42!"
    username = "landing-redesign-e2e"
    long_name = (
        "Quarterly deep-clean of refrigerator coils, gasket seals, and drip pan "
        "assembly for the main kitchen appliance upgrades"
    )
    long_category = "Household Appliances & Heavy Maintenance"
    long_subcategory = "Kitchen Refrigeration"

    async def login(page, account_name):
        await page.goto(f"{base_url}/login/")
        await page.get_by_label("Username").fill(account_name)
        await page.get_by_label("Password").fill(password)
        await page.get_by_role("button", name="Sign in").click()
        await expect(page).to_have_url(f"{base_url}/")

    async def wait_for_layout(page):
        await page.evaluate(
            "() => new Promise((resolve) => requestAnimationFrame(() => resolve()))"
        )

    async def assert_layout(page, label):
        await assert_no_document_overflow(page, label)
        await assert_containers_no_overflow(
            page,
            [
                ".page-shell",
                ".task-card",
                ".date-chip",
                ".task-actions",
                ".card-secondary-actions",
            ],
            label,
        )
        overlaps = await page.evaluate(
            """() => {
                const rect = (el) => {
                    const r = el.getBoundingClientRect();
                    return {left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height};
                };
                const overlap = (a, b) => !(
                    a.right <= b.left + 1 ||
                    b.right <= a.left + 1 ||
                    a.bottom <= b.top + 1 ||
                    b.bottom <= a.top + 1
                );
                const out = [];
                for (const card of document.querySelectorAll(".task-card")) {
                    const copy = card.querySelector(".task-card-copy");
                    const chip = card.querySelector(".date-chip");
                    const actions = card.querySelector(".task-actions");
                    const pairs = [
                        ["copy-actions", copy, actions],
                        ["copy-chip", copy, chip],
                        ["chip-actions", chip, actions],
                    ];
                    for (const [name, first, second] of pairs) {
                        if (!first || !second) continue;
                        const a = rect(first);
                        const b = rect(second);
                        if (a.width <= 0 || b.width <= 0) continue;
                        if (overlap(a, b)) {
                            const title = card.querySelector("h3");
                            out.push({name, title: title ? title.textContent.trim() : ""});
                        }
                    }
                }
                return out;
            }"""
        )
        assert not overlaps, (label, overlaps)
        rhythm_sizes = await page.locator(".task-rhythm-line").evaluate_all(
            """(els) => els
                .filter((el) => el.offsetParent !== null)
                .map((el) => parseFloat(getComputedStyle(el).fontSize))"""
        )
        assert rhythm_sizes and all(size >= 12 for size in rhythm_sizes), (
            label,
            rhythm_sizes,
        )

    async def card_metrics(page):
        return await page.evaluate(
            """() => {
                const cards = [...document.querySelectorAll(".task-card")].map((card) => {
                    const box = card.getBoundingClientRect();
                    const title = card.querySelector("h3");
                    return {
                        name: title ? title.textContent.trim() : "",
                        top: box.top,
                        bottom: box.bottom,
                        height: box.height,
                        done: card.classList.contains("is-done-today"),
                        hasQuickLog: Boolean(card.querySelector(".quick-log-form")),
                        hasScheduledChip: Boolean(card.querySelector(".date-chip.is-scheduled")),
                        hasUnsetChip: Boolean(card.querySelector(".date-chip.is-unset")),
                        primary: card.querySelectorAll(".button-primary").length,
                    };
                });
                return {
                    cards,
                    innerHeight: window.innerHeight,
                    aboveFold: cards.filter(
                        (card) => card.top >= 0 && card.bottom <= window.innerHeight + 1
                    ).length,
                };
            }"""
        )

    async def assert_coarse_targets(page, label, threshold):
        bad = await page.evaluate(
            """(threshold) => {
                const bad = [];
                for (const el of document.querySelectorAll("main a, main button, header a, header button")) {
                    if (el.classList.contains("skip-link")) continue;
                    if (el.offsetParent === null) continue;
                    const r = el.getBoundingClientRect();
                    if (r.width <= 0 || r.height <= 0) continue;
                    if (r.height < threshold - 0.5) {
                        bad.push({
                            text: (el.getAttribute("aria-label") || el.textContent || "").trim().slice(0, 60),
                            tag: el.tagName,
                            height: r.height,
                        });
                    }
                }
                return bad;
            }""",
            threshold,
        )
        assert not bad, (label, bad)

    async def assert_fine_targets(page, label, threshold):
        bad = await page.evaluate(
            """(threshold) => {
                const bad = [];
                for (const el of document.querySelectorAll("main a, main button, header a, header button")) {
                    if (el.classList.contains("skip-link")) continue;
                    if (el.offsetParent === null) continue;
                    const r = el.getBoundingClientRect();
                    if (r.width <= 0 || r.height <= 0) continue;
                    if (r.height < threshold - 0.5) {
                        bad.push({
                            text: (el.getAttribute("aria-label") || el.textContent || "").trim().slice(0, 60),
                            tag: el.tagName,
                            height: r.height,
                        });
                    }
                }
                return bad;
            }""",
            threshold,
        )
        assert not bad, (label, bad)

    async def assert_card_target_spacing(page, label, minimum_gap=7.5):
        bad = await page.evaluate(
            """(minimumGap) => {
                const controls = (card) => [...card.querySelectorAll("a, button")].filter((el) => {
                    if (el.offsetParent === null) return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                });
                const bad = [];
                for (const card of document.querySelectorAll(".task-card")) {
                    const elements = controls(card);
                    const title = card.querySelector("h3");
                    for (let i = 0; i < elements.length; i += 1) {
                        for (let j = i + 1; j < elements.length; j += 1) {
                            const a = elements[i].getBoundingClientRect();
                            const b = elements[j].getBoundingClientRect();
                            const dx = Math.max(0, Math.max(a.left, b.left) - Math.min(a.right, b.right));
                            const dy = Math.max(0, Math.max(a.top, b.top) - Math.min(a.bottom, b.bottom));
                            const gap = dx > 0 && dy > 0 ? Math.hypot(dx, dy) : Math.max(dx, dy);
                            if (gap < minimumGap) {
                                bad.push({
                                    title: title ? title.textContent.trim() : "",
                                    first: (elements[i].getAttribute("aria-label") || elements[i].textContent || "").trim().slice(0, 50),
                                    second: (elements[j].getAttribute("aria-label") || elements[j].textContent || "").trim().slice(0, 50),
                                    gap,
                                });
                            }
                        }
                    }
                }
                return bad;
            }""",
            minimum_gap,
        )
        assert not bad, (label, bad)

    async def assert_csp(page, label):
        csp = await page.evaluate(
            """() => ({
                inlineStyleAttrs: document.querySelectorAll("[style]").length,
                inlineScripts: document.querySelectorAll("script:not([src])").length,
                externalScripts: document.querySelectorAll("script[src]").length,
                inlineHandlers: [...document.querySelectorAll("*")].flatMap((el) =>
                    [...el.attributes]
                        .filter((attr) => /^on/i.test(attr.name))
                        .map((attr) => attr.name)
                ).length,
            })"""
        )
        assert csp == {
            "inlineStyleAttrs": 0,
            "inlineScripts": 0,
            "externalScripts": 2,
            "inlineHandlers": 0,
        }, (label, csp)

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            user = await sync_to_async(User.objects.create_user)(
                username=username, password=password
            )
            household = await sync_to_async(Household.objects.create)()
            await sync_to_async(Membership.objects.create)(
                user=user, household=household
            )
            await sync_to_async(Task.objects.create)(
                household=household,
                name="Winterize Outdoor Faucets",
                archived_at=timezone.now(),
            )
            plants = await sync_to_async(TaskCategory.resolve)(
                household, "Plants", "Indoor"
            )
            pets_vet = await sync_to_async(TaskCategory.resolve)(
                household, "Pets", "Veterinary"
            )
            pets_groom = await sync_to_async(TaskCategory.resolve)(
                household, "Pets", "Grooming"
            )
            long_cat = await sync_to_async(TaskCategory.resolve)(
                household, long_category, long_subcategory
            )

            water = await sync_to_async(Task.objects.create)(
                household=household,
                name="Water Indoor Herbs",
                target_interval_days=1,
                category=plants,
            )
            for offset in (4, 3, 2, 1):
                await sync_to_async(Completion.objects.create)(
                    task=water,
                    completed_on=today - timedelta(days=offset),
                    attributed_to=user,
                )
            maki = await sync_to_async(Task.objects.create)(
                household=household,
                name="Maki Vet",
                scheduling_mode=Task.SchedulingMode.NEXT_DATE,
                category=pets_vet,
            )
            far_future = await sync_to_async(Task.objects.create)(
                household=household,
                name="Far Future Follow-up",
                scheduling_mode=Task.SchedulingMode.NEXT_DATE,
            )
            dog = await sync_to_async(Task.objects.create)(
                household=household,
                name="Dog Grooming",
                scheduling_mode=Task.SchedulingMode.NEXT_DATE,
                category=pets_groom,
            )
            await sync_to_async(Task.objects.create)(
                household=household,
                name="Never logged",
                target_interval_days=7,
            )
            await sync_to_async(Task.objects.create)(
                household=household,
                name="No target task",
            )
            sparse = await sync_to_async(Task.objects.create)(
                household=household,
                name="Sparse Dusting",
                target_interval_days=7,
                category=plants,
            )
            for offset in (6, 3):
                await sync_to_async(Completion.objects.create)(
                    task=sparse,
                    completed_on=today - timedelta(days=offset),
                )
            long_task = await sync_to_async(Task.objects.create)(
                household=household,
                name=long_name,
                scheduling_mode=Task.SchedulingMode.NEXT_DATE,
                category=long_cat,
            )
            await sync_to_async(Completion.objects.create)(
                task=long_task,
                completed_on=today - timedelta(days=2),
                next_date=date(9999, 12, 31),
            )

            context = await browser.new_context(
                viewport={"width": 1280, "height": 800}
            )
            page = await context.new_page()
            page.set_default_timeout(8000)
            await login(page, username)
            await expect(page).to_have_title("Care tasks · HomeCycle")
            await expect_top_header(page, "home-title", "Care tasks")
            assert (
                await page.locator("section[aria-labelledby='done-today-heading']").count()
                == 0
            )
            assert (
                await page.locator("section[aria-labelledby='active-tasks-heading']").count()
                == 1
            )
            await expect(page.locator("#active-tasks-heading")).to_have_text(
                "Active care tasks"
            )
            await assert_csp(page, "initial schedule")
            disclaimer = "Suggested dates are estimates, not deadlines."
            await expect(page.locator(".page-context-header .context-note")).to_have_text(
                disclaimer
            )
            assert (
                await page.locator("body").inner_text()
            ).count("Suggested dates are estimates") == 1
            await expect(page.locator(".page-context-header .context-summary")).to_be_visible()

            await page.set_viewport_size({"width": 390, "height": 844})
            await page.goto(f"{base_url}/")
            active_water = page.get_by_role("article", name="Water Indoor Herbs")
            await expect(active_water.locator(".quick-log-form")).to_be_visible()
            await expect(
                active_water.locator(".date-chip.is-suggested")
            ).to_be_visible()
            await expect(active_water).to_contain_text("Target: Every day")
            await expect(active_water).to_contain_text("Usually every 1 day")
            await expect(active_water).to_contain_text("4 recorded")
            active_water_box = await active_water.bounding_box()
            assert active_water_box is not None and active_water_box["height"] <= 220, (
                active_water_box
            )
            await page.set_viewport_size({"width": 1280, "height": 800})
            await page.goto(f"{base_url}/")

            # Full-form far-future next-date log.
            far_card = page.get_by_role("article", name="Far Future Follow-up")
            await expect(far_card).to_contain_text("Next date set each time")
            await expect(far_card).to_contain_text("No next date set")
            await far_card.get_by_role("link", name="Log completion").click()
            await expect(
                page.get_by_role("heading", name="Log completion")
            ).to_be_visible()
            await page.get_by_label("Completion date").fill(today.isoformat())
            await page.get_by_label("Next date (optional)").fill("9999-12-31")
            await page.get_by_role("button", name="Save completion").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.locator(".messages")).to_be_focused()
            await expect(page.locator(".messages")).to_contain_text(
                "Completion recorded."
            )
            done_section = page.locator(
                'section[aria-labelledby="done-today-heading"]'
            )
            await expect(done_section.get_by_role("heading", level=2)).to_have_text(
                "Done today (1)"
            )
            far_card = page.get_by_role("article", name="Far Future Follow-up")
            await expect(
                far_card.locator(".task-next-date time")
            ).to_have_attribute("datetime", "9999-12-31")
            await expect(far_card).to_contain_text("Dec 31, 9999")

            # Full-form next-date log for Maki Vet pins the newest card first.
            maki_card = page.get_by_role("article", name="Maki Vet")
            await maki_card.get_by_role("link", name="Log completion").click()
            await expect(
                page.get_by_role("heading", name="Log completion")
            ).to_be_visible()
            await page.get_by_label("Completion date").fill(today.isoformat())
            await page.get_by_label("Next date (optional)").fill("2027-02-13")
            await page.get_by_role("button", name="Save completion").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.locator(".messages")).to_be_focused()
            await expect(page.locator(".messages")).to_contain_text(
                "Completion recorded."
            )
            done_section = page.locator(
                'section[aria-labelledby="done-today-heading"]'
            )
            await expect(done_section.get_by_role("heading", level=2)).to_have_text(
                "Done today (2)"
            )
            await expect(
                done_section.locator("article h3")
            ).to_have_text(["Maki Vet", "Far Future Follow-up"])
            maki_card = page.get_by_role("article", name="Maki Vet")
            await expect(maki_card.locator(".status-pill.status-done-today")).to_be_visible()
            await expect(
                maki_card.locator(".status-done-today .icon-check")
            ).to_be_visible()
            await expect(
                maki_card.locator(".status-done-today .icon-check")
            ).to_have_attribute("aria-hidden", "true")
            scheduled_chip = maki_card.locator(".date-chip.is-scheduled")
            await expect(scheduled_chip).to_be_visible()
            await expect(
                scheduled_chip.locator(".icon-calendar")
            ).to_have_attribute("aria-hidden", "true")
            await expect(
                maki_card.locator(".task-next-date time")
            ).to_have_attribute("datetime", "2027-02-13")
            await expect(maki_card.locator(".button-primary")).to_have_count(0)
            await expect(maki_card.locator(".card-action-link")).to_have_count(2)
            await expect(
                page.locator(
                    'section[aria-labelledby="remaining-tasks-heading"] '
                    'article[aria-labelledby^="task-title-"]'
                ).filter(has_text="Maki Vet")
            ).to_have_count(0)
            chip_style = await scheduled_chip.evaluate(
                """(el) => {
                    const s = getComputedStyle(el);
                    return {
                        borderTopStyle: s.borderTopStyle,
                        borderLeftStyle: s.borderLeftStyle,
                        backgroundColor: s.backgroundColor,
                        color: s.color,
                    };
                }"""
            )
            assert chip_style["borderTopStyle"] == "solid"
            assert chip_style["borderLeftStyle"] == "double"
            assert chip_style["backgroundColor"] == "rgb(245, 238, 220)"
            assert chip_style["color"] == "rgb(74, 53, 16)"
            status_style = await maki_card.locator(
                ".status-pill.status-done-today"
            ).evaluate(
                """(el) => {
                    const s = getComputedStyle(el);
                    return {
                        backgroundColor: s.backgroundColor,
                        borderColor: s.borderColor,
                        color: s.color,
                    };
                }"""
            )
            assert status_style["backgroundColor"] == "rgb(235, 243, 239)"
            assert status_style["borderColor"] == "rgb(40, 99, 79)"
            assert status_style["color"] == "rgb(31, 79, 63)"
            maki_box = await maki_card.bounding_box()
            assert maki_box is not None
            assert maki_box["y"] >= 0 and maki_box["y"] + maki_box["height"] <= 800
            task_list_style = await maki_card.locator("..").evaluate(
                """(el) => {
                    const s = getComputedStyle(el);
                    return {
                        borderTopWidth: s.borderTopWidth,
                        borderLeftWidth: s.borderLeftWidth,
                        background: s.backgroundColor,
                        overflow: s.overflow,
                    };
                }"""
            )
            assert task_list_style["borderTopWidth"] == "1px", task_list_style
            assert task_list_style["background"] == "rgb(255, 255, 255)", task_list_style
            done_card_style = await maki_card.evaluate(
                """(el) => {
                    const s = getComputedStyle(el);
                    return {borderLeftWidth: s.borderLeftWidth, background: s.backgroundColor};
                }"""
            )
            assert done_card_style["borderLeftWidth"] == "0px", done_card_style
            assert done_card_style["background"] == "rgb(255, 255, 255)", done_card_style
            done_rows = maki_card.locator("..").locator(".task-card")
            if await done_rows.count() > 1:
                second_row_border = await done_rows.nth(1).evaluate(
                    "(el) => getComputedStyle(el).borderTopWidth"
                )
                assert second_row_border == "1px", second_row_border
            await page.set_viewport_size({"width": 390, "height": 844})
            await page.goto(f"{base_url}/")
            maki_card = page.get_by_role("article", name="Maki Vet")
            maki_box = await maki_card.bounding_box()
            assert maki_box is not None
            assert maki_box["y"] >= 0 and maki_box["y"] + maki_box["height"] <= 844
            await page.set_viewport_size({"width": 1280, "height": 800})
            await page.goto(f"{base_url}/")

            # One-tap quick log moves the interval card above Maki Vet.
            water_card = page.get_by_role("article", name="Water Indoor Herbs")
            await water_card.get_by_role("button", name="Log done today").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.locator(".messages")).to_be_focused()
            await expect(page.locator(".messages")).to_contain_text(
                "Completion recorded for Water Indoor Herbs."
            )
            done_section = page.locator(
                'section[aria-labelledby="done-today-heading"]'
            )
            await expect(done_section.get_by_role("heading", level=2)).to_have_text(
                "Done today (3)"
            )
            await expect(
                done_section.locator("article h3")
            ).to_have_text(
                ["Water Indoor Herbs", "Maki Vet", "Far Future Follow-up"]
            )
            water_card = page.get_by_role("article", name="Water Indoor Herbs")
            await expect(water_card).to_contain_text("Target: Every day")
            await expect(water_card).to_contain_text("Usually every 1 day")
            await expect(water_card).to_contain_text("5 recorded")
            await expect(water_card).not_to_contain_text("logs)")
            await expect(water_card).not_to_contain_text("1 days")
            await expect(water_card.locator(".button-primary")).to_have_count(0)
            await expect(
                water_card.locator(".date-chip.is-suggested .icon-clock")
            ).to_be_visible()
            await expect(water_card.locator(".card-action-link")).to_have_count(2)
            water_box = await water_card.bounding_box()
            assert water_box is not None
            assert water_box["y"] >= 0 and water_box["y"] + water_box["height"] <= 800
            await page.set_viewport_size({"width": 390, "height": 844})
            await page.goto(f"{base_url}/")
            water_card = page.get_by_role("article", name="Water Indoor Herbs")
            water_box = await water_card.bounding_box()
            assert water_box is not None
            assert water_box["y"] >= 0 and water_box["y"] + water_box["height"] <= 844
            await page.set_viewport_size({"width": 1280, "height": 800})
            await page.goto(f"{base_url}/")

            # Form copy: Add/Edit care task on forms; detail keeps Edit task.
            await page.goto(f"{base_url}/tasks/new/")
            await expect(page).to_have_title("Add a care task · HomeCycle")
            await expect(
                page.get_by_role("heading", name="Add a care task", exact=True)
            ).to_be_visible()
            await expect(page.locator(".intro")).to_contain_text("care task")
            await page.goto(f"{base_url}/tasks/{maki.pk}/")
            await expect(
                page.get_by_role("heading", name="Maki Vet", exact=True)
            ).to_be_visible()
            await expect(page.get_by_role("link", name="Edit task")).to_be_visible()
            await page.get_by_role("link", name="Edit task").click()
            await expect(page).to_have_title("Edit care task · HomeCycle")
            await expect(
                page.get_by_role("heading", name="Edit care task", exact=True)
            ).to_be_visible()
            await page.goto(f"{base_url}/")

            # Desktop density & action hierarchy.
            desktop_metrics = await card_metrics(page)
            ordinary_desktop = [
                card
                for card in desktop_metrics["cards"]
                if card["name"] != long_name
            ]
            assert ordinary_desktop, desktop_metrics
            for card in ordinary_desktop:
                assert card["height"] <= 160, card
            assert desktop_metrics["aboveFold"] >= 3, desktop_metrics
            for card in desktop_metrics["cards"]:
                if card["done"]:
                    assert card["primary"] == 0, card
                else:
                    assert card["primary"] == 1, card
            quiet_styles = await page.locator(".card-action-link").evaluate_all(
                """(els) => els.map((el) => {
                    const s = getComputedStyle(el);
                    return {
                        borderTopWidth: s.borderTopWidth,
                        borderRightWidth: s.borderRightWidth,
                        borderBottomWidth: s.borderBottomWidth,
                        borderLeftWidth: s.borderLeftWidth,
                    };
                })"""
            )
            assert quiet_styles
            for style in quiet_styles:
                assert all(value == "0px" for value in style.values()), style

            # Fine-pointer mobile density.
            await page.set_viewport_size({"width": 390, "height": 844})
            await page.goto(f"{base_url}/")
            mobile_metrics = await card_metrics(page)
            ordinary_mobile = [
                card
                for card in mobile_metrics["cards"]
                if card["name"] != long_name
            ]
            for card in ordinary_mobile:
                assert card["height"] <= 220, card

            # Edge-case layout across viewports and 200% text resize.
            for width, height in ((1280, 800), (768, 1024), (390, 844), (320, 568)):
                await page.set_viewport_size({"width": width, "height": height})
                await page.goto(f"{base_url}/")
                await wait_for_layout(page)
                await assert_layout(page, f"landing {width}px")
                long_card = page.get_by_role("article", name=long_name)
                await expect(long_card).to_contain_text(long_category)
                await expect(long_card).to_contain_text(long_subcategory)
                await expect(long_card).to_contain_text("Dec 31, 9999")
                await expect(
                    long_card.locator(".task-next-date time")
                ).to_have_attribute("datetime", "9999-12-31")
                await assert_fine_targets(page, f"fine {width}px", 24)
            await page.set_viewport_size({"width": 1280, "height": 800})
            await page.goto(f"{base_url}/")
            await page.evaluate(
                '() => { document.documentElement.style.fontSize = "200%"; }'
            )
            await wait_for_layout(page)
            await assert_layout(page, "landing 1280 200%")
            long_card = page.get_by_role("article", name=long_name)
            await expect(long_card).to_contain_text("Dec 31, 9999")

            # Coarse-pointer heights, targets, and layout.
            coarse_context = await browser.new_context(
                viewport={"width": 390, "height": 844},
                has_touch=True,
            )
            coarse_page = await coarse_context.new_page()
            coarse_page.set_default_timeout(8000)
            await login(coarse_page, username)
            assert await coarse_page.evaluate(
                "window.matchMedia('(any-pointer: coarse)').matches"
            )
            await wait_for_layout(coarse_page)
            coarse_metrics = await card_metrics(coarse_page)
            for card in coarse_metrics["cards"]:
                if card["name"] == long_name:
                    continue
                if card["done"]:
                    assert card["height"] <= 220, card
                elif card["hasScheduledChip"] or card["hasUnsetChip"]:
                    assert card["height"] <= 220, card
                elif card["hasQuickLog"]:
                    assert card["height"] <= 255, card
                assert card["height"] <= 255, card
            coarse_sparse = next(
                card
                for card in coarse_metrics["cards"]
                if card["name"] == "Sparse Dusting"
            )
            assert coarse_sparse["hasQuickLog"] is True
            assert coarse_sparse["height"] <= 255, coarse_sparse
            await assert_layout(coarse_page, "coarse 390px")
            await assert_coarse_targets(coarse_page, "coarse 390px", 44)
            await assert_card_target_spacing(coarse_page, "coarse 390px", 7.5)
            coarse_link_styles = await coarse_page.locator(
                ".card-action-link"
            ).evaluate_all(
                """(els) => els.map((el) => {
                    const s = getComputedStyle(el);
                    return {
                        borderTopWidth: s.borderTopWidth,
                        minHeight: s.minHeight,
                        height: el.getBoundingClientRect().height,
                    };
                })"""
            )
            for style in coarse_link_styles:
                assert style["borderTopWidth"] == "0px", style
                assert style["height"] >= 44 - 0.5, style
            await coarse_page.set_viewport_size({"width": 320, "height": 568})
            await coarse_page.goto(f"{base_url}/")
            await wait_for_layout(coarse_page)
            await assert_layout(coarse_page, "coarse 320px")
            await assert_coarse_targets(coarse_page, "coarse 320px", 44)
            await assert_card_target_spacing(coarse_page, "coarse 320px", 7.5)
            await coarse_context.close()

            # Accessibility, contrast, and CSP on the mixed landing page.
            await page.set_viewport_size({"width": 1280, "height": 800})
            await page.goto(f"{base_url}/")
            await assert_csp(page, "mixed schedule after flows")
            a11y = await page.evaluate(
                """() => {
                    const headings = [...document.querySelectorAll("h1,h2,h3,h4,h5,h6")].map((h) => ({
                        level: Number(h.tagName[1]),
                        text: h.textContent.trim(),
                    }));
                    let outlineOk = headings.length > 0 && headings[0].level === 1;
                    for (let i = 1; i < headings.length; i += 1) {
                        if (headings[i].level > headings[i - 1].level + 1) outlineOk = false;
                    }
                    const ids = [...document.querySelectorAll("[id]")].map((el) => el.id);
                    const duplicates = [...new Set(ids.filter((id, index) => ids.indexOf(id) !== index))];
                    const actions = [];
                    for (const card of document.querySelectorAll(".task-card")) {
                        const title = card.querySelector("h3");
                        const titleLink = card.querySelector("h3 a");
                        if (title && titleLink) {
                            actions.push({
                                kind: "title",
                                cardTitle: title.textContent.trim(),
                                text: titleLink.textContent.trim(),
                                aria: titleLink.getAttribute("aria-label"),
                            });
                        }
                        for (const el of card.querySelectorAll("a, button")) {
                            if (el === titleLink) continue;
                            actions.push({
                                kind: "action",
                                cardTitle: title ? title.textContent.trim() : "",
                                text: el.textContent.trim(),
                                aria: el.getAttribute("aria-label"),
                            });
                        }
                    }
                    const contrast = (() => {
                        const parse = (value) => value.match(/\\d+(?:\\.\\d+)?/g).slice(0, 3).map(Number);
                        const luminance = ([r, g, b]) => {
                            const convert = (channel) => {
                                const v = channel / 255;
                                return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
                            };
                            return 0.2126 * convert(r) + 0.7152 * convert(g) + 0.0722 * convert(b);
                        };
                        const ratio = (fg, bg) => {
                            const first = luminance(parse(fg));
                            const second = luminance(parse(bg));
                            return (Math.max(first, second) + 0.05) / (Math.min(first, second) + 0.05);
                        };
                        const out = {};
                        for (const selector of [
                            ".date-chip.is-scheduled",
                            ".date-chip.is-suggested",
                            ".date-chip.is-unset",
                            ".status-done-today",
                            ".card-action-link",
                        ]) {
                            const el = document.querySelector(selector);
                            if (!el) { out[selector] = null; continue; }
                            const style = getComputedStyle(el);
                            let background = style.backgroundColor;
                            if (/rgba\\(0, 0, 0, 0\\)/.test(background)) {
                                const card = el.closest(".task-card");
                                background = card ? getComputedStyle(card).backgroundColor : "rgb(255, 255, 255)";
                            }
                            out[selector] = ratio(style.color, background);
                        }
                        return out;
                    })();
                    return {headings, outlineOk, duplicates, actions, contrast};
                }"""
            )
            assert a11y["outlineOk"], a11y
            assert a11y["duplicates"] == [], a11y
            for action in a11y["actions"]:
                if action["kind"] == "title":
                    assert action["aria"] is None, action
                    assert action["text"] == action["cardTitle"], action
                else:
                    assert action["aria"] == f'{action["text"]} for {action["cardTitle"]}', action
            for selector, ratio in a11y["contrast"].items():
                assert ratio is not None and ratio >= 4.5, (selector, ratio)

            # Keyboard focus order and visible 3px focus outlines.
            focus_order = []
            for _ in range(60):
                await page.keyboard.press("Tab")
                info = await page.evaluate(
                    """() => {
                        const el = document.activeElement;
                        if (!el || el === document.body) return null;
                        const style = getComputedStyle(el);
                        const rect = el.getBoundingClientRect();
                        return {
                            name: (el.getAttribute("aria-label") || el.textContent || "").trim(),
                            tag: el.tagName,
                            outlineWidth: style.outlineWidth,
                            outlineStyle: style.outlineStyle,
                            outlineColor: style.outlineColor,
                            width: rect.width,
                            height: rect.height,
                        };
                    }"""
                )
                if not info:
                    continue
                focus_order.append(info)
                if info["name"] == "Archived tasks":
                    break
            assert focus_order, "no focus stops"
            assert focus_order[0]["name"] == "Skip to main content", focus_order[0]
            for item in focus_order:
                assert item["width"] > 0 and item["height"] > 0, item
                assert item["outlineWidth"] == "3px", item
                assert item["outlineStyle"] == "solid", item
                assert item["outlineColor"] == "rgb(40, 99, 79)", item
            names = [item["name"] for item in focus_order]
            assert names[-1] == "Archived tasks", names

            def focus_index(name):
                assert name in names, (name, names)
                return names.index(name)

            assert (
                focus_index("Skip to main content")
                < focus_index("HomeCycle home")
                < focus_index("Care tasks")
                < focus_index("Sign out")
                < focus_index("Add a task")
                < focus_index("Water Indoor Herbs")
                < focus_index("Log another date for Water Indoor Herbs")
                < focus_index("View history for Water Indoor Herbs")
                < focus_index("Maki Vet")
                < focus_index("Log another date for Maki Vet")
                < focus_index("View history for Maki Vet")
                < focus_index("Dog Grooming")
                < focus_index("Log completion for Dog Grooming")
                < focus_index("View history for Dog Grooming")
                < focus_index("Sparse Dusting")
                < focus_index("Log done today for Sparse Dusting")
                < focus_index("Archived tasks")
            )

            def set_active_tasks(active_pks):
                Task.objects.filter(household=household).exclude(
                    pk__in=active_pks
                ).update(archived_at=timezone.now())
                Task.objects.filter(household=household, pk__in=active_pks).update(
                    archived_at=None
                )

            # Four landing states, then archive/restore via UI.
            await sync_to_async(set_active_tasks)(set())
            await page.goto(f"{base_url}/")
            await expect(
                page.get_by_role("heading", name="No care tasks yet", exact=True)
            ).to_be_visible()
            await expect(page.locator(".empty-state")).to_be_visible()
            assert await page.locator(".task-card").count() == 0
            assert await page.locator(".task-group").count() == 0
            assert await page.get_by_role("link", name="Add a task", exact=True).count() == 0
            await expect(page.get_by_role("link", name="Archived tasks")).to_be_visible()

            await sync_to_async(set_active_tasks)({dog.pk})
            await page.goto(f"{base_url}/")
            assert (
                await page.locator("section[aria-labelledby='done-today-heading']").count()
                == 0
            )
            await expect(page.locator("#active-tasks-heading")).to_have_text(
                "Active care tasks"
            )
            await expect(page.locator("#active-tasks-heading")).to_have_class(
                "visually-hidden"
            )
            await expect(page.get_by_role("article", name="Dog Grooming")).to_be_visible()

            await sync_to_async(set_active_tasks)({maki.pk, dog.pk})
            await page.goto(f"{base_url}/")
            done_section = page.locator(
                'section[aria-labelledby="done-today-heading"]'
            )
            await expect(done_section.get_by_role("heading", level=2)).to_have_text(
                "Done today (1)"
            )
            await expect(
                page.locator('#remaining-tasks-heading')
            ).to_have_text("Up next")
            await expect(done_section.locator("article h3")).to_have_text(["Maki Vet"])
            remaining_section = page.locator(
                'section[aria-labelledby="remaining-tasks-heading"]'
            )
            await expect(remaining_section.locator("article h3")).to_have_text(
                ["Dog Grooming"]
            )
            assert await page.locator(".empty-state").count() == 0

            await sync_to_async(set_active_tasks)(
                {water.pk, maki.pk, far_future.pk}
            )
            await page.goto(f"{base_url}/")
            done_section = page.locator(
                'section[aria-labelledby="done-today-heading"]'
            )
            await expect(done_section.get_by_role("heading", level=2)).to_have_text(
                "Done today (3)"
            )
            await expect(done_section.locator("article h3")).to_have_text(
                ["Water Indoor Herbs", "Maki Vet", "Far Future Follow-up"]
            )
            assert (
                await page.locator("section[aria-labelledby='remaining-tasks-heading']").count()
                == 0
            )
            assert await page.get_by_text("Up next").count() == 0
            assert await page.locator(".empty-state").count() == 0
            await expect(page.get_by_role("link", name="Archived tasks")).to_be_visible()

            await page.get_by_role("link", name="Maki Vet", exact=True).click()
            await expect(
                page.get_by_role("heading", name="Maki Vet", exact=True)
            ).to_be_visible()
            await expect(page.get_by_role("link", name="Edit task")).to_be_visible()
            await page.locator(".archive-confirm > summary").click()
            await page.get_by_role("button", name="Confirm archive").click()
            await expect(page).to_have_url(f"{base_url}/")
            done_section = page.locator(
                'section[aria-labelledby="done-today-heading"]'
            )
            await expect(done_section.get_by_role("heading", level=2)).to_have_text(
                "Done today (2)"
            )
            await expect(page.get_by_role("article", name="Maki Vet")).to_have_count(0)
            await page.get_by_role("link", name="Archived tasks").click()
            await expect(
                page.get_by_role("heading", name="Archived tasks", exact=True)
            ).to_be_visible()
            archived_maki = page.get_by_role("article", name="Maki Vet")
            await expect(archived_maki).to_be_visible()
            await archived_maki.get_by_role("link", name="View history").click()
            await expect(
                page.get_by_role("heading", name="Maki Vet", exact=True)
            ).to_be_visible()
            await page.get_by_role("button", name="Restore task").click()
            await expect(page).to_have_url(f"{base_url}/")
            done_section = page.locator(
                'section[aria-labelledby="done-today-heading"]'
            )
            await expect(done_section.get_by_role("heading", level=2)).to_have_text(
                "Done today (3)"
            )
            restored = page.get_by_role("article", name="Maki Vet")
            await expect(restored).to_be_visible()
            await expect(
                restored.locator(".task-next-date time")
            ).to_have_attribute("datetime", "2027-02-13")
        finally:
            await browser.close()


async def care_tasks_two_zone_rows_across_breakpoints(base_url):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            user = await sync_to_async(User.objects.create_user)(
                username="two-zone-owner",
                password="Sensible-care-pass-42!",
            )
            household = await sync_to_async(Household.objects.create)()
            await sync_to_async(Membership.objects.create)(
                user=user, household=household
            )
            await sync_to_async(Task.objects.create)(
                household=household,
                name="Two zone row task",
                target_interval_days=7,
            )
            page = await browser.new_page(viewport={"width": 1280, "height": 800})
            page.set_default_timeout(8000)
            await page.goto(f"{base_url}/login/")
            await page.get_by_label("Username").fill("two-zone-owner")
            await page.get_by_label("Password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Sign in").click()
            await expect(page).to_have_url(f"{base_url}/")

            async def measure_row():
                await page.evaluate(
                    "() => new Promise((resolve) => requestAnimationFrame(() => resolve()))"
                )
                return await page.evaluate(
                    """() => {
                        const card = document.querySelector(".task-card");
                        const copy = card.querySelector(".task-card-copy").getBoundingClientRect();
                        const side = card.querySelector(".task-card-side").getBoundingClientRect();
                        const rect = (box) => ({top: box.top, bottom: box.bottom, left: box.left, right: box.right, width: box.width, height: box.height});
                        return {
                            copy: rect(copy),
                            side: rect(side),
                            scrollWidth: document.documentElement.scrollWidth,
                            innerWidth: window.innerWidth,
                        };
                    }"""
                )

            for width in (1280, 1024, 960, 900, 768):
                await page.set_viewport_size({"width": width, "height": 900})
                await page.goto(f"{base_url}/")
                metrics = await measure_row()
                assert metrics["scrollWidth"] <= metrics["innerWidth"] + 1, (
                    width,
                    metrics,
                )
                copy_box, side_box = metrics["copy"], metrics["side"]
                assert side_box["left"] >= copy_box["right"] - 1, (width, metrics)
                assert side_box["top"] < copy_box["bottom"] and side_box["bottom"] > copy_box["top"], (
                    width,
                    metrics,
                )
                copy_center = (copy_box["top"] + copy_box["bottom"]) / 2
                side_center = (side_box["top"] + side_box["bottom"]) / 2
                assert abs(copy_center - side_center) <= 2, (width, metrics)

            for width, height in ((390, 844), (320, 700)):
                await page.set_viewport_size({"width": width, "height": height})
                await page.goto(f"{base_url}/")
                metrics = await measure_row()
                assert metrics["scrollWidth"] <= metrics["innerWidth"] + 1, (
                    width,
                    metrics,
                )
                assert metrics["side"]["top"] >= metrics["copy"]["bottom"] - 1, (
                    width,
                    metrics,
                )

            await page.set_viewport_size({"width": 1280, "height": 800})
            await page.goto(f"{base_url}/")
            await page.evaluate(
                '() => { document.documentElement.style.fontSize = "200%"; }'
            )
            metrics = await measure_row()
            assert metrics["scrollWidth"] <= metrics["innerWidth"] + 1, metrics
            assert metrics["side"]["top"] >= metrics["copy"]["bottom"] - 1, metrics
        finally:
            await browser.close()


async def mobile_nav_reflow_at_390_200_percent(base_url):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            user = await sync_to_async(User.objects.create_user)(
                username="reflow-owner",
                password="Sensible-care-pass-42!",
            )
            household = await sync_to_async(Household.objects.create)()
            await sync_to_async(Membership.objects.create)(
                user=user, household=household
            )
            task = await sync_to_async(Task.objects.create)(
                household=household,
                name="Reflow audit task",
                target_interval_days=7,
            )
            page = await browser.new_page(viewport={"width": 390, "height": 844})
            page.set_default_timeout(8000)
            await page.goto(f"{base_url}/login/")
            await page.get_by_label("Username").fill("reflow-owner")
            await page.get_by_label("Password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Sign in").click()
            await expect(page).to_have_url(f"{base_url}/")

            paths = (
                "/",
                "/calendar/",
                "/members/",
                "/settings/",
                f"/tasks/{task.pk}/",
                "/tasks/new/",
                "/tasks/archived/",
            )
            for path in paths:
                await page.goto(f"{base_url}{path}")
                await page.evaluate(
                    '() => { document.documentElement.style.fontSize = "200%"; }'
                )
                await page.evaluate(
                    "() => new Promise((resolve) => requestAnimationFrame(() => resolve()))"
                )
                metrics = await page.evaluate(
                    """() => {
                        const nav = document.querySelector(".mobile-nav");
                        const links = [...nav.querySelectorAll("a")].map((el) => {
                            const box = el.getBoundingClientRect();
                            return {left: box.left, right: box.right, top: box.top, text: el.textContent.trim()};
                        });
                        return {
                            scrollWidth: document.documentElement.scrollWidth,
                            innerWidth: window.innerWidth,
                            links,
                        };
                    }"""
                )
                assert metrics["scrollWidth"] <= metrics["innerWidth"], (
                    path,
                    metrics,
                )
                assert len(metrics["links"]) == 4, (path, metrics)
                for link in metrics["links"]:
                    assert link["left"] >= -1 and link["right"] <= 390 + 1, (
                        path,
                        link,
                    )
                if path == "/":
                    rows = {round(link["top"]) for link in metrics["links"]}
                    assert len(rows) >= 2, (path, metrics["links"])
        finally:
            await browser.close()


async def top_level_header_dedup_font_and_focus_visibility(base_url):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            user = await sync_to_async(User.objects.create_user)(
                username="header-refresh-owner",
                password="Sensible-care-pass-42!",
            )
            household = await sync_to_async(Household.objects.create)()
            await sync_to_async(Membership.objects.create)(
                user=user, household=household
            )
            task = await sync_to_async(Task.objects.create)(
                household=household,
                name="Context header task",
                target_interval_days=7,
            )
            today = timezone.localdate()
            await sync_to_async(Completion.objects.create)(
                task=task, completed_on=today - timedelta(days=2)
            )

            context = await browser.new_context(
                viewport={"width": 1280, "height": 800}
            )
            page = await context.new_page()
            page.set_default_timeout(8000)
            requests = []
            page.on("request", lambda request: requests.append(request.url))

            await page.goto(f"{base_url}/login/")
            await page.get_by_label("Username").fill("header-refresh-owner")
            await page.get_by_label("Password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Sign in").click()
            await expect(page).to_have_url(f"{base_url}/")

            await expect(page.locator("#home-title")).to_have_count(1)
            await expect(page.locator("#home-title")).to_have_class("visually-hidden")
            await expect(page.locator("#home-title")).to_have_text("Care tasks")
            await expect(
                page.locator(".page-context-header .context-title")
            ).to_be_visible()
            await expect(
                page.locator(".page-context-header .context-summary")
            ).to_have_text("1 task up next")
            await expect(
                page.locator(".page-context-header .context-note")
            ).to_have_text("Suggested dates are estimates, not deadlines.")
            assert (
                await page.locator("body").inner_text()
            ).count("Suggested dates are estimates, not deadlines.") == 1
            await expect(
                page.locator(".page-context-header").get_by_role(
                    "link", name="Add a task", exact=True
                )
            ).to_be_visible()
            await expect(
                page.locator(".account-menu").get_by_role("link", name="Add a task")
            ).to_have_count(0)
            await expect(
                page.locator(".account-menu").get_by_role("link", name="+ Add task")
            ).to_have_count(0)

            # Self-hosted font loads from the same origin and the grouped list
            # surface does not clip keyboard focus outlines.
            await page.evaluate("() => document.fonts.ready")
            fonts = await page.evaluate(
                """() => [...document.fonts].map((font) => ({
                    family: font.family.replace(/["']/g, ""),
                    status: font.status,
                    weight: font.weight,
                }))"""
            )
            loaded_instrument = [
                font
                for font in fonts
                if font["family"] == "Instrument Sans" and font["status"] == "loaded"
            ]
            assert loaded_instrument, fonts
            assert await page.evaluate('() => document.fonts.check(\'16px "Instrument Sans"\')')
            assert any("instrument-sans-latin-wght.woff2" in url for url in requests), requests
            assert not [
                url for url in requests if not url.startswith(base_url)
            ], requests
            task_list_style = await page.locator(".task-list").first.evaluate(
                """(el) => {
                    const s = getComputedStyle(el);
                    return {overflow: s.overflow, overflowX: s.overflowX, background: s.backgroundColor, borderTopWidth: s.borderTopWidth};
                }"""
            )
            assert task_list_style["overflow"] == "visible", task_list_style
            assert task_list_style["background"] == "rgb(255, 255, 255)", task_list_style
            assert task_list_style["borderTopWidth"] == "1px", task_list_style

            await page.get_by_role("link", name="Calendar").click()
            await expect(page.locator("#calendar-title")).to_have_count(1)
            await expect(page.locator("#calendar-title")).to_have_class("visually-hidden")
            await expect(
                page.locator(".page-context-header .context-title")
            ).to_have_text("Schedule & history")
            await expect(
                page.locator(".page-context-header").get_by_role(
                    "link", name="Add a task", exact=True
                )
            ).to_be_visible()
            await expect(
                page.locator(".account-menu").get_by_role("link", name="Add a task")
            ).to_have_count(0)
            assert (
                await page.locator("body").inner_text()
            ).count("Suggested dates are estimates, not deadlines.") == 1
            assert (
                "Estimates from last completion and target rhythm, plus recorded next dates."
                in await page.locator(".next-dates-note").inner_text()
            )

            await page.get_by_role("link", name="Household members").click()
            await expect(page.locator("#members-title")).to_have_count(1)
            await expect(page.locator("#members-title")).to_have_class("visually-hidden")
            await expect(
                page.locator(".page-context-header .context-title")
            ).to_have_text("1 household member")
            await expect(
                page.locator(".page-context-header").get_by_role(
                    "button", name="Create invitation link"
                )
            ).to_be_visible()
        finally:
            await browser.close()


async def long_unbroken_task_names_fit_card_surfaces(base_url):
    active_name = "Active" + "X" * 118
    archived_name = "Archived" + "Y" * 118
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            user = await sync_to_async(User.objects.create_user)(
                username="long-token-owner",
                password="Sensible-care-pass-42!",
            )
            household = await sync_to_async(Household.objects.create)()
            await sync_to_async(Membership.objects.create)(
                user=user, household=household
            )
            await sync_to_async(Task.objects.create)(
                household=household,
                name=active_name,
                target_interval_days=7,
            )
            await sync_to_async(Task.objects.create)(
                household=household,
                name=archived_name,
                archived_at=timezone.now(),
            )
            page = await browser.new_page(viewport={"width": 1280, "height": 800})
            page.set_default_timeout(8000)
            await page.goto(f"{base_url}/login/")
            await page.get_by_label("Username").fill("long-token-owner")
            await page.get_by_label("Password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Sign in").click()
            await expect(page).to_have_url(f"{base_url}/")

            checks = (
                ("/", active_name, ".task-card-title a"),
                (
                    "/tasks/archived/",
                    archived_name,
                    ".task-card.is-archived .task-card-copy h2",
                ),
            )
            viewports = (
                (1280, 800, False),
                (768, 1024, False),
                (390, 844, False),
                (320, 700, False),
                (1280, 800, True),
                (390, 844, True),
            )
            for width, height, at_200_percent in viewports:
                for path, task_name, title_selector in checks:
                    await page.set_viewport_size(
                        {"width": width, "height": height}
                    )
                    await page.goto(f"{base_url}{path}")
                    if at_200_percent:
                        await page.evaluate(
                            '() => { document.documentElement.style.fontSize = "200%"; }'
                        )
                        await page.evaluate(
                            "() => new Promise((resolve) => requestAnimationFrame(() => resolve()))"
                        )
                    metrics = await page.evaluate(
                        """([taskName, titleSelector]) => {
                            const title = [...document.querySelectorAll(titleSelector)]
                                .find((el) => el.textContent.includes(taskName));
                            const card = title ? title.closest(".task-card") : null;
                            const titleBox = title ? title.getBoundingClientRect() : null;
                            const cardBox = card ? card.getBoundingClientRect() : null;
                            const rect = (box) => box ? {left: box.left, right: box.right, top: box.top, bottom: box.bottom, width: box.width, height: box.height} : null;
                            return {
                                scrollWidth: document.documentElement.scrollWidth,
                                innerWidth: window.innerWidth,
                                title: rect(titleBox),
                                card: rect(cardBox),
                            };
                        }""",
                        [task_name, title_selector],
                    )
                    label = (path, width, at_200_percent)
                    assert metrics["scrollWidth"] <= metrics["innerWidth"], (
                        label,
                        metrics,
                    )
                    assert metrics["title"] is not None, (label, metrics)
                    assert metrics["card"] is not None, (label, metrics)
                    title_box = metrics["title"]
                    card_box = metrics["card"]
                    assert title_box["width"] > 0 and title_box["height"] > 0, (
                        label,
                        metrics,
                    )
                    assert title_box["left"] >= card_box["left"] - 1, (
                        label,
                        metrics,
                    )
                    assert title_box["right"] <= card_box["right"] + 1, (
                        label,
                        metrics,
                    )
                    assert title_box["width"] <= card_box["width"] + 1, (
                        label,
                        metrics,
                    )
                    assert card_box["left"] >= -1, (label, metrics)
                    assert card_box["right"] <= metrics["innerWidth"] + 1, (
                        label,
                        metrics,
                    )
        finally:
            await browser.close()


async def rhythm_separators_stay_attached_across_breakpoints(base_url):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            user = await sync_to_async(User.objects.create_user)(
                username="rhythm-sep-owner",
                password="Sensible-care-pass-42!",
            )
            household = await sync_to_async(Household.objects.create)()
            await sync_to_async(Membership.objects.create)(
                user=user, household=household
            )
            today = timezone.localdate()
            bed_task = await sync_to_async(Task.objects.create)(
                household=household,
                name="Change the bed linen",
                scheduling_mode=Task.SchedulingMode.NEXT_DATE,
            )
            for offset in (12, 6, 0):
                await sync_to_async(Completion.objects.create)(
                    task=bed_task,
                    completed_on=today - timedelta(days=offset),
                )
            single_task = await sync_to_async(Task.objects.create)(
                household=household,
                name="Single log care",
                target_interval_days=7,
            )
            await sync_to_async(Completion.objects.create)(
                task=single_task,
                completed_on=today - timedelta(days=1),
            )

            page = await browser.new_page(viewport={"width": 1280, "height": 800})
            page.set_default_timeout(8000)
            await page.goto(f"{base_url}/login/")
            await page.get_by_label("Username").fill("rhythm-sep-owner")
            await page.get_by_label("Password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Sign in").click()
            await expect(page).to_have_url(f"{base_url}/")

            for width, height, at_200_percent in (
                (1280, 800, False),
                (1280, 800, True),
                (390, 844, False),
                (390, 844, True),
            ):
                await page.set_viewport_size({"width": width, "height": height})
                await page.goto(f"{base_url}/")
                if at_200_percent:
                    await page.evaluate(
                        '() => { document.documentElement.style.fontSize = "200%"; }'
                    )
                await page.evaluate("() => document.fonts.ready")
                await page.evaluate(
                    "() => new Promise((resolve) => requestAnimationFrame(() => resolve()))"
                )
                metrics = await page.evaluate(
                    r"""() => {
                        const lines = [...document.querySelectorAll(".task-rhythm-line")];
                        const directMetaSep = document.querySelectorAll(
                            ".task-rhythm-line > .meta-sep"
                        ).length;
                        const separators = [];
                        for (const line of lines) {
                            for (const sep of line.querySelectorAll(".meta-sep")) {
                                const insideCadence = Boolean(sep.closest(".task-cadence"));
                                const sepRect = sep.getBoundingClientRect();
                                const nextNode = sep.nextSibling;
                                let nextRect = null;
                                if (nextNode && nextNode.nodeType === Node.TEXT_NODE) {
                                    const text = nextNode.textContent;
                                    let start = 0;
                                    while (start < text.length && /\s/.test(text[start])) {
                                        start += 1;
                                    }
                                    if (start < text.length) {
                                        const range = document.createRange();
                                        range.setStart(nextNode, start);
                                        range.setEnd(nextNode, Math.min(text.length, start + 1));
                                        nextRect = range.getBoundingClientRect();
                                    }
                                }
                                const sameLine = Boolean(
                                    nextRect
                                        && sepRect.top < nextRect.bottom - 1
                                        && sepRect.bottom > nextRect.top + 1
                                        && nextRect.left >= sepRect.left
                                );
                                separators.push({
                                    insideCadence,
                                    sameLine,
                                    sepWidth: sepRect.width,
                                    sepHeight: sepRect.height,
                                    sepTop: sepRect.top,
                                    sepBottom: sepRect.bottom,
                                    sepLeft: sepRect.left,
                                    sepRight: sepRect.right,
                                    nextTop: nextRect ? nextRect.top : null,
                                    nextBottom: nextRect ? nextRect.bottom : null,
                                    nextText: nextNode ? nextNode.textContent : null,
                                });
                            }
                        }
                        return {
                            directMetaSep,
                            lineCount: lines.length,
                            lineTexts: lines.map((line) =>
                                line.textContent.replace(/\s+/g, " ").trim()
                            ),
                            separatorCount: separators.length,
                            separators,
                            overflow: lines.map((line) => line.scrollWidth - line.clientWidth),
                            scrollWidth: document.documentElement.scrollWidth,
                            innerWidth: window.innerWidth,
                        };
                    }"""
                )
                label = (width, at_200_percent)
                assert metrics["lineCount"] == 2, (label, metrics)
                assert metrics["directMetaSep"] == 0, (label, metrics)
                assert metrics["separatorCount"] == 3, (label, metrics)
                assert metrics["scrollWidth"] <= metrics["innerWidth"], (
                    label,
                    metrics,
                )
                assert all(overflow <= 1 for overflow in metrics["overflow"]), (
                    label,
                    metrics,
                )
                for separator in metrics["separators"]:
                    assert separator["insideCadence"], (label, separator)
                    assert separator["sameLine"], (label, separator)
                    assert separator["sepWidth"] > 0 and separator["sepHeight"] > 0, (
                        label,
                        separator,
                    )
                joined = " | ".join(metrics["lineTexts"])
                assert "Usually every 6 days" in joined, (label, joined)
                assert "3 recorded" in joined, (label, joined)
                assert "1 recorded" in joined, (label, joined)
        finally:
            await browser.close()


async def appearance_settings_theme_engine(base_url):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            user = await sync_to_async(User.objects.create_user)(
                username="appearance-engine-owner",
                password="Sensible-care-pass-42!",
            )
            household = await sync_to_async(Household.objects.create)()
            await sync_to_async(Membership.objects.create)(
                user=user, household=household
            )

            async def login(page):
                await page.goto(f"{base_url}/login/")
                await page.get_by_label("Username").fill("appearance-engine-owner")
                await page.get_by_label("Password").fill("Sensible-care-pass-42!")
                await page.get_by_role("button", name="Sign in").click()
                await expect(page).to_have_url(f"{base_url}/")

            # Default System preference follows the OS color scheme with no stored value.
            for color_scheme, expected_theme, expected_bg, expected_color, expected_meta in (
                ("light", "light", "rgb(245, 244, 239)", "rgb(29, 42, 37)", "#f5f4ef"),
                ("dark", "dark", "rgb(18, 24, 22)", "rgb(236, 234, 227)", "#121816"),
            ):
                context = await browser.new_context(
                    viewport={"width": 1280, "height": 800},
                    color_scheme=color_scheme,
                )
                page = await context.new_page()
                page.set_default_timeout(8000)
                await login(page)
                await page.goto(f"{base_url}/settings/")
                assert await page.evaluate("localStorage.getItem('homecycle_theme_v1')") is None
                assert await page.evaluate("document.documentElement.dataset.theme") == expected_theme
                assert await page.evaluate("document.documentElement.dataset.themePreference") == "system"
                assert await page.locator('meta[name="theme-color"]').get_attribute("content") == expected_meta
                assert await page.evaluate("getComputedStyle(document.documentElement).backgroundColor") == expected_bg
                assert await page.evaluate("getComputedStyle(document.body).color") == expected_color
                assert await page.evaluate("getComputedStyle(document.documentElement).colorScheme") == expected_theme
                await expect(page.locator("#appearance-system")).to_be_checked()
                await expect(page.locator("[data-theme-status]")).to_have_text(
                    "Following your device setting (currently "
                    + ("Dark" if expected_theme == "dark" else "Light")
                    + ")."
                )
                await context.close()

            # Explicit Light/Dark/System selection, keyboard support, persistence,
            # live matchMedia updates, and non-color-only selected state.
            context = await browser.new_context(
                viewport={"width": 1280, "height": 800},
                color_scheme="dark",
            )
            page = await context.new_page()
            page.set_default_timeout(8000)
            await login(page)
            await page.goto(f"{base_url}/settings/")
            assert await page.evaluate("document.documentElement.dataset.theme") == "dark"
            await expect(page.locator("#appearance-system")).to_be_checked()

            def selected_style_js():
                return """() => {
                    const checked = document.querySelector('input[name="appearance"]:checked');
                    const row = checked.closest('.radio-option-rich');
                    const style = getComputedStyle(row);
                    const check = row.querySelector('.radio-option-check');
                    const others = [...document.querySelectorAll('.radio-option-check')]
                        .filter((el) => el !== check)
                        .map((el) => getComputedStyle(el).visibility);
                    const box = row.getBoundingClientRect();
                    return {
                        value: checked.value,
                        borderColor: style.borderColor,
                        boxShadow: style.boxShadow,
                        backgroundColor: style.backgroundColor,
                        checkDisplay: getComputedStyle(check).display,
                        checkVisibility: getComputedStyle(check).visibility,
                        otherCheckVisibilities: others,
                        height: box.height,
                    };
                }"""

            style_light = None
            # Click Light (OS remains dark).
            await page.locator('label[for="appearance-light"]').click()
            assert await page.evaluate("document.documentElement.dataset.theme") == "light"
            assert await page.evaluate("localStorage.getItem('homecycle_theme_v1')") == "light"
            assert await page.locator('meta[name="theme-color"]').get_attribute("content") == "#f5f4ef"
            await expect(page.locator("#appearance-light")).to_be_checked()
            await expect(page.locator("[data-theme-status]")).to_have_text(
                "Showing Light appearance on this device."
            )
            await page.wait_for_timeout(250)
            style_light = await page.evaluate(selected_style_js())
            assert style_light["borderColor"] == "rgb(40, 99, 79)", style_light
            assert style_light["backgroundColor"] == "rgb(235, 243, 239)", style_light
            assert "inset" in style_light["boxShadow"] and "rgb(40, 99, 79)" in style_light["boxShadow"], style_light
            assert style_light["checkDisplay"] in ("inline-flex", "flex"), style_light
            assert style_light["checkVisibility"] == "visible", style_light
            assert all(
                visibility == "hidden"
                for visibility in style_light["otherCheckVisibilities"]
            ), style_light
            assert style_light["height"] >= 44, style_light

            # Live OS change must not override explicit Light.
            await page.emulate_media(color_scheme="light")
            await page.emulate_media(color_scheme="dark")
            assert await page.evaluate("document.documentElement.dataset.theme") == "light"
            await expect(page.locator("[data-theme-status]")).to_have_text(
                "Showing Light appearance on this device."
            )

            # Persists across full reload and navigation.
            await page.reload()
            assert await page.evaluate("document.documentElement.dataset.theme") == "light"
            await expect(page.locator("#appearance-light")).to_be_checked()
            await page.goto(f"{base_url}/")
            assert await page.evaluate("document.documentElement.dataset.theme") == "light"
            assert await page.locator('meta[name="theme-color"]').get_attribute("content") == "#f5f4ef"
            await page.goto(f"{base_url}/settings/")

            # Keyboard ArrowUp from System selects Dark.
            await page.locator('label[for="appearance-system"]').click()
            assert await page.evaluate("document.documentElement.dataset.theme") == "dark"
            assert await page.evaluate("localStorage.getItem('homecycle_theme_v1')") == "system"
            await page.locator("#appearance-system").focus()
            await expect(page.locator("#appearance-system")).to_be_focused()
            await page.keyboard.press("ArrowUp")
            await expect(page.locator("#appearance-dark")).to_be_checked()
            assert await page.evaluate("localStorage.getItem('homecycle_theme_v1')") == "dark"
            assert await page.evaluate("document.documentElement.dataset.theme") == "dark"
            await expect(page.locator("[data-theme-status]")).to_have_text(
                "Showing Dark appearance on this device."
            )
            await page.wait_for_timeout(250)
            style_dark = await page.evaluate(selected_style_js())
            assert style_dark["borderColor"] == "rgb(85, 168, 136)", style_dark
            assert style_dark["backgroundColor"] == "rgb(26, 47, 39)", style_dark
            assert "rgba(85, 168, 136" in style_dark["boxShadow"] or "rgb(85, 168, 136)" in style_dark["boxShadow"], style_dark
            assert style_dark["checkDisplay"] in ("inline-flex", "flex"), style_dark
            assert style_dark["checkVisibility"] == "visible", style_dark
            assert all(
                visibility == "hidden"
                for visibility in style_dark["otherCheckVisibilities"]
            ), style_dark

            # ArrowDown returns to System; Space selects Light on a focused unchecked radio.
            await page.keyboard.press("ArrowDown")
            await expect(page.locator("#appearance-system")).to_be_checked()
            assert await page.evaluate("localStorage.getItem('homecycle_theme_v1')") == "system"
            await page.locator("#appearance-light").focus()
            await page.keyboard.press("Space")
            await expect(page.locator("#appearance-light")).to_be_checked()
            assert await page.evaluate("localStorage.getItem('homecycle_theme_v1')") == "light"

            # System live follows OS matchMedia changes immediately.
            await page.locator('label[for="appearance-system"]').click()
            await expect(page.locator("#appearance-system")).to_be_checked()
            assert await page.evaluate("document.documentElement.dataset.theme") == "dark"
            await page.emulate_media(color_scheme="light")
            await expect(page.locator("[data-theme-status]")).to_have_text(
                "Following your device setting (currently Light)."
            )
            assert await page.evaluate("document.documentElement.dataset.theme") == "light"
            assert await page.locator('meta[name="theme-color"]').get_attribute("content") == "#f5f4ef"
            await page.emulate_media(color_scheme="dark")
            await expect(page.locator("[data-theme-status]")).to_have_text(
                "Following your device setting (currently Dark)."
            )
            assert await page.evaluate("document.documentElement.dataset.theme") == "dark"
            assert await page.locator('meta[name="theme-color"]').get_attribute("content") == "#121816"

            # Explicit Dark persists and is not overridden by light OS.
            await page.locator('label[for="appearance-dark"]').click()
            await page.emulate_media(color_scheme="light")
            assert await page.evaluate("document.documentElement.dataset.theme") == "dark"
            await page.reload()
            assert await page.evaluate("localStorage.getItem('homecycle_theme_v1')") == "dark"
            assert await page.evaluate("document.documentElement.dataset.theme") == "dark"
            await expect(page.locator("#appearance-dark")).to_be_checked()

            # Selected System persists and follows the stored preference value.
            await page.locator('label[for="appearance-system"]').click()
            await page.reload()
            assert await page.evaluate("localStorage.getItem('homecycle_theme_v1')") == "system"
            assert await page.evaluate("document.documentElement.dataset.theme") == "light"
            await expect(page.locator("#appearance-system")).to_be_checked()

            # Corrupted storage values (including Object.prototype keys) normalize to System.
            for bad_value in ("invalid", "toString", "__proto__", "constructor"):
                await page.evaluate(
                    "(value) => localStorage.setItem('homecycle_theme_v1', value)",
                    bad_value,
                )
                await page.reload()
                assert await page.evaluate("document.documentElement.dataset.themePreference") == "system", bad_value
                assert await page.evaluate("document.documentElement.dataset.theme") == "light", bad_value
                assert await page.locator('meta[name="theme-color"]').get_attribute("content") == "#f5f4ef"
                assert await page.evaluate("window.HomeCycleTheme.getPreference()") == "system", bad_value
                await expect(page.locator("#appearance-system")).to_be_checked()
                await expect(page.locator("[data-theme-status]")).to_have_text(
                    "Following your device setting (currently Light)."
                )
            prototype_result = await page.evaluate(
                "window.HomeCycleTheme.setPreference('toString')"
            )
            assert prototype_result == {
                "preference": "system",
                "effective": "light",
            }, prototype_result
            assert await page.evaluate("localStorage.getItem('homecycle_theme_v1')") == "system"
            assert await page.evaluate("document.documentElement.dataset.themePreference") == "system"
            assert await page.locator('meta[name="theme-color"]').get_attribute("content") == "#f5f4ef"

            # Cross-tab storage events sync valid/invalid/removed values and ignore sessionStorage.
            page2 = await context.new_page()
            page2.set_default_timeout(8000)
            await page2.emulate_media(color_scheme="light")
            await page2.goto(f"{base_url}/settings/")
            assert await page2.evaluate("document.documentElement.dataset.themePreference") == "system"
            assert await page2.evaluate("document.documentElement.dataset.theme") == "light"
            await page.locator('label[for="appearance-dark"]').click()
            await expect(page2.locator("#appearance-dark")).to_be_checked()
            assert await page2.evaluate("document.documentElement.dataset.theme") == "dark"
            assert await page2.evaluate("document.documentElement.dataset.themePreference") == "dark"
            assert await page2.locator('meta[name="theme-color"]').get_attribute("content") == "#121816"
            await expect(page2.locator("[data-theme-status]")).to_have_text(
                "Showing Dark appearance on this device."
            )
            await page.evaluate("localStorage.setItem('homecycle_theme_v1', 'toString')")
            await expect(page2.locator("#appearance-system")).to_be_checked()
            assert await page2.evaluate("document.documentElement.dataset.theme") == "light"
            assert await page2.evaluate("document.documentElement.dataset.themePreference") == "system"
            assert await page2.locator('meta[name="theme-color"]').get_attribute("content") == "#f5f4ef"
            await page.evaluate("window.HomeCycleTheme.setPreference('dark')")
            await expect(page2.locator("#appearance-dark")).to_be_checked()
            assert await page2.evaluate("document.documentElement.dataset.theme") == "dark"
            await page.evaluate("localStorage.removeItem('homecycle_theme_v1')")
            await expect(page2.locator("#appearance-system")).to_be_checked()
            assert await page2.evaluate("document.documentElement.dataset.theme") == "light"
            assert await page2.evaluate("document.documentElement.dataset.themePreference") == "system"
            assert await page2.evaluate("window.HomeCycleTheme.getPreference()") == "system"
            await page2.evaluate(
                """() => window.dispatchEvent(new StorageEvent("storage", {
                    key: "homecycle_theme_v1",
                    newValue: "dark",
                    storageArea: window.sessionStorage,
                }))"""
            )
            assert await page2.evaluate("document.documentElement.dataset.theme") == "light"
            assert await page2.evaluate("document.documentElement.dataset.themePreference") == "system"
            await page2.evaluate(
                """() => window.dispatchEvent(new StorageEvent("storage", {
                    key: "homecycle_theme_v1",
                    newValue: "dark",
                    storageArea: window.localStorage,
                }))"""
            )
            assert await page2.evaluate("document.documentElement.dataset.theme") == "dark"
            assert await page2.evaluate("document.documentElement.dataset.themePreference") == "dark"
            await page2.evaluate(
                """() => window.dispatchEvent(new StorageEvent("storage", {
                    key: "homecycle_theme_v1",
                    newValue: "toString",
                    storageArea: window.localStorage,
                }))"""
            )
            assert await page2.evaluate("document.documentElement.dataset.theme") == "light"
            assert await page2.evaluate("document.documentElement.dataset.themePreference") == "system"
            await page2.close()
            auth_storage_state = await context.storage_state()
            await context.close()

            # Anti-FOUC: preference is applied synchronously before DOMContentLoaded
            # and theme.js is requested before app.css.
            fouc_context = await browser.new_context(
                viewport={"width": 1280, "height": 800},
                color_scheme="light",
            )
            await fouc_context.add_init_script(
                """
                try { localStorage.setItem("homecycle_theme_v1", "dark"); } catch (e) {}
                window.__hcThemeObserved = {};
                document.addEventListener("DOMContentLoaded", () => {
                    window.__hcThemeObserved.atDCL = document.documentElement.getAttribute("data-theme");
                });
                """
            )
            fouc_page = await fouc_context.new_page()
            fouc_page.set_default_timeout(8000)
            requests = []
            fouc_page.on("request", lambda request: requests.append(request.url))
            await fouc_page.goto(f"{base_url}/login/", wait_until="domcontentloaded")
            observed = await fouc_page.evaluate("window.__hcThemeObserved.atDCL")
            assert observed == "dark", observed
            assert await fouc_page.evaluate("document.documentElement.dataset.theme") == "dark"
            assert await fouc_page.evaluate("getComputedStyle(document.documentElement).backgroundColor") == "rgb(18, 24, 22)"
            theme_index = next(
                index for index, url in enumerate(requests) if url.endswith("/static/households/theme.js")
            )
            css_index = next(
                index for index, url in enumerate(requests) if url.endswith("/static/households/app.css")
            )
            app_js_index = next(
                index for index, url in enumerate(requests) if url.endswith("/static/households/app.js")
            )
            assert theme_index < css_index, requests
            assert theme_index < app_js_index, requests
            await fouc_context.close()

            # Storage failure: graceful in-memory fallback without uncaught errors.
            storage_context = await browser.new_context(
                viewport={"width": 1280, "height": 800},
                color_scheme="dark",
            )
            await storage_context.add_init_script(
                """
                (() => {
                    const fail = () => { throw new DOMException("Storage blocked", "SecurityError"); };
                    Storage.prototype.getItem = fail;
                    Storage.prototype.setItem = fail;
                })();
                """
            )
            storage_page = await storage_context.new_page()
            storage_page.set_default_timeout(8000)
            storage_errors = []
            storage_page.on("pageerror", lambda error: storage_errors.append(str(error)))
            await storage_page.goto(f"{base_url}/login/")
            await storage_page.get_by_label("Username").fill("appearance-engine-owner")
            await storage_page.get_by_label("Password").fill("Sensible-care-pass-42!")
            await storage_page.get_by_role("button", name="Sign in").click()
            await expect(storage_page).to_have_url(f"{base_url}/")
            await storage_page.goto(f"{base_url}/settings/")
            assert await storage_page.evaluate("document.documentElement.dataset.theme") == "dark"
            assert await storage_page.evaluate("window.HomeCycleTheme.getPreference()") == "system"
            await storage_page.locator('label[for="appearance-light"]').click()
            assert await storage_page.evaluate("document.documentElement.dataset.theme") == "light"
            assert await storage_page.evaluate("window.HomeCycleTheme.getPreference()") == "light"
            await expect(storage_page.locator("#appearance-light")).to_be_checked()
            await expect(storage_page.locator("[data-theme-status]")).to_have_text(
                "Showing Light appearance on this device."
            )
            await storage_page.locator('label[for="appearance-dark"]').click()
            assert await storage_page.evaluate("document.documentElement.dataset.theme") == "dark"
            assert await storage_page.evaluate("window.HomeCycleTheme.getPreference()") == "dark"
            assert storage_errors == [], storage_errors
            await storage_context.close()

            # JavaScript disabled: CSS prefers-color-scheme fallback applies dark/light
            # tokens and the Settings noscript note is visible.
            for color_scheme, expected_bg, expected_ink in (
                ("light", "rgb(245, 244, 239)", "rgb(29, 42, 37)"),
                ("dark", "rgb(18, 24, 22)", "rgb(236, 234, 227)"),
            ):
                nojs_context = await browser.new_context(
                    viewport={"width": 1280, "height": 800},
                    color_scheme=color_scheme,
                    java_script_enabled=False,
                    storage_state=auth_storage_state,
                )
                nojs_page = await nojs_context.new_page()
                nojs_page.set_default_timeout(8000)
                await nojs_page.goto(f"{base_url}/settings/")
                assert await nojs_page.evaluate(
                    "!document.documentElement.hasAttribute('data-theme')"
                )
                assert await nojs_page.evaluate(
                    "getComputedStyle(document.documentElement).backgroundColor"
                ) == expected_bg, color_scheme
                assert await nojs_page.evaluate(
                    "getComputedStyle(document.documentElement).colorScheme"
                ) == color_scheme
                assert await nojs_page.evaluate(
                    "getComputedStyle(document.documentElement).color"
                ) == expected_ink, color_scheme
                assert await nojs_page.locator(
                    'meta[name="theme-color"]'
                ).get_attribute("content") == "#f5f4ef"
                await expect(nojs_page.locator(".settings-noscript")).to_be_visible()
                await expect(nojs_page.locator(".settings-noscript")).to_have_text(
                    "JavaScript is off. HomeCycle follows your device's light or dark setting automatically."
                )
                await expect(nojs_page.locator("[data-theme-status]")).to_have_text(
                    "Following your device setting."
                )
                await expect(nojs_page.locator("#appearance-system")).to_be_checked()
                await nojs_context.close()

            async def measure_settings_rows(target_page):
                return await target_page.evaluate(
                    """() => {
                        const splitWords = (el) => {
                            const textNode = [...el.childNodes].find(
                                (node) => node.nodeType === 3 && node.textContent.trim().length > 0
                            );
                            if (!textNode) return [];
                            const text = textNode.textContent;
                            const words = text.split(/\\s+/).filter(Boolean);
                            const split = [];
                            let cursor = 0;
                            for (const word of words) {
                                const start = text.indexOf(word, cursor);
                                cursor = start + word.length;
                                const range = document.createRange();
                                range.setStart(textNode, start);
                                range.setEnd(textNode, start + word.length);
                                const tops = new Set(
                                    [...range.getClientRects()].map((rect) => Math.round(rect.top))
                                );
                                if (tops.size > 1) split.push(word);
                            }
                            return split;
                        };
                        const rows = [...document.querySelectorAll(".radio-option-rich")].map((row) => {
                            const title = row.querySelector(".radio-option-title");
                            const desc = row.querySelector(".radio-option-desc");
                            const check = row.querySelector(".radio-option-check");
                            const input = row.querySelector('input[type="radio"]');
                            const copy = row.querySelector(".radio-option-copy");
                            const lineCount = (el) => {
                                const lineHeight = parseFloat(getComputedStyle(el).lineHeight);
                                return lineHeight > 0
                                    ? Math.round(el.getBoundingClientRect().height / lineHeight)
                                    : 0;
                            };
                            const rowRect = row.getBoundingClientRect();
                            return {
                                value: input.value,
                                checked: input.checked,
                                titleText: title.textContent.trim(),
                                descText: desc.textContent.trim(),
                                titleLines: lineCount(title),
                                descLines: lineCount(desc),
                                titleSplitWords: splitWords(title),
                                descSplitWords: splitWords(desc),
                                titleWidth: title.getBoundingClientRect().width,
                                descWidth: desc.getBoundingClientRect().width,
                                rowHeight: rowRect.height,
                                rowLeft: rowRect.left,
                                rowRight: rowRect.right,
                                checkVisibility: getComputedStyle(check).visibility,
                                checkDisplay: getComputedStyle(check).display,
                                checkWidth: check.getBoundingClientRect().width,
                                copyDisplay: copy ? getComputedStyle(copy).display : null,
                            };
                        });
                        return {
                            scrollWidth: document.documentElement.scrollWidth,
                            innerWidth: window.innerWidth,
                            rows,
                        };
                    }"""
                )

            # Settings layout at mobile/200% and coarse touch targets.
            mobile_context = await browser.new_context(
                viewport={"width": 390, "height": 844},
                color_scheme="dark",
                has_touch=True,
            )
            mobile_page = await mobile_context.new_page()
            mobile_page.set_default_timeout(8000)
            await login(mobile_page)
            await mobile_page.goto(f"{base_url}/settings/")
            assert await mobile_page.evaluate(
                "window.matchMedia('(any-pointer: coarse)').matches"
            )
            await expect(mobile_page.locator(".radio-option-rich")).to_have_count(3)

            # Standard width: visibility-based check reserves its cell (no reflow shift).
            standard_before = await measure_settings_rows(mobile_page)
            assert standard_before["scrollWidth"] <= standard_before["innerWidth"]
            assert len(
                {round(row["titleWidth"]) for row in standard_before["rows"]}
            ) == 1, standard_before
            assert all(
                row["copyDisplay"] == "grid" for row in standard_before["rows"]
            ), standard_before
            assert all(
                row["checkDisplay"] != "none" and row["checkWidth"] > 0
                for row in standard_before["rows"]
            ), standard_before
            for row in standard_before["rows"]:
                assert row["rowHeight"] >= 44, row
            await mobile_page.locator('label[for="appearance-light"]').click()
            await mobile_page.wait_for_timeout(250)
            standard_after = await measure_settings_rows(mobile_page)
            for before_row, after_row in zip(
                standard_before["rows"], standard_after["rows"]
            ):
                assert abs(before_row["rowHeight"] - after_row["rowHeight"]) <= 1, (
                    before_row,
                    after_row,
                )
                assert abs(before_row["titleWidth"] - after_row["titleWidth"]) <= 1, (
                    before_row,
                    after_row,
                )
                assert abs(before_row["descWidth"] - after_row["descWidth"]) <= 1, (
                    before_row,
                    after_row,
                )
            assert next(
                row for row in standard_after["rows"] if row["value"] == "light"
            )["checkVisibility"] == "visible", standard_after
            assert all(
                row["checkVisibility"] == "hidden"
                for row in standard_after["rows"]
                if row["value"] != "light"
            ), standard_after

            # Narrow 200% text resize: grid layout keeps titles single-line, descriptions
            # wrapping at word boundaries with stable geometry and zero overflow.
            for width, height, min_desc_width, min_title_width in (
                (390, 844, 230, 150),
                (320, 700, 170, 90),
            ):
                await mobile_page.set_viewport_size({"width": width, "height": height})
                await mobile_page.goto(f"{base_url}/settings/")
                await mobile_page.evaluate(
                    '() => { document.documentElement.style.fontSize = "200%"; }'
                )
                await mobile_page.evaluate(
                    "() => new Promise((resolve) => requestAnimationFrame(() => resolve()))"
                )
                before = await measure_settings_rows(mobile_page)
                assert before["scrollWidth"] <= before["innerWidth"], (width, before)
                assert len(before["rows"]) == 3
                current_value = next(
                    row["value"] for row in before["rows"] if row["checked"]
                )
                target_value = "light" if current_value != "light" else "dark"
                await mobile_page.locator(
                    f'label[for="appearance-{target_value}"]'
                ).click()
                await mobile_page.wait_for_timeout(250)
                after = await measure_settings_rows(mobile_page)
                assert after["scrollWidth"] <= after["innerWidth"], (width, after)
                for before_row, after_row in zip(before["rows"], after["rows"]):
                    label = (width, before_row["value"])
                    assert abs(
                        before_row["rowHeight"] - after_row["rowHeight"]
                    ) <= 1, (label, before_row, after_row)
                    assert abs(
                        before_row["titleWidth"] - after_row["titleWidth"]
                    ) <= 1, (label, before_row, after_row)
                    assert abs(
                        before_row["descWidth"] - after_row["descWidth"]
                    ) <= 1, (label, before_row, after_row)
                    assert after_row["rowHeight"] >= 44, (label, after_row)
                    assert after_row["rowLeft"] >= -1 and after_row["rowRight"] <= width + 1, (label, after_row)
                    assert after_row["titleLines"] == 1, (label, after_row)
                    assert after_row["descLines"] <= 2, (label, after_row)
                    assert after_row["titleSplitWords"] == [], (label, after_row)
                    assert after_row["descSplitWords"] == [], (label, after_row)
                    assert after_row["titleWidth"] >= min_title_width, (label, after_row)
                    assert after_row["descWidth"] >= min_desc_width, (label, after_row)
                    assert after_row["copyDisplay"] == "contents", (label, after_row)
                    assert after_row["checkDisplay"] != "none" and after_row["checkWidth"] > 0, (label, after_row)
                assert next(
                    row for row in after["rows"] if row["value"] == target_value
                )["checkVisibility"] == "visible", (width, after)
                assert all(
                    row["checkVisibility"] == "hidden"
                    for row in after["rows"]
                    if row["value"] != target_value
                ), (width, after)
            await mobile_context.close()
        finally:
            await browser.close()


async def appearance_offline_theme_cache(base_url):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            user = await sync_to_async(User.objects.create_user)(
                username="appearance-offline-owner",
                password="Sensible-care-pass-42!",
            )
            household = await sync_to_async(Household.objects.create)()
            await sync_to_async(Membership.objects.create)(
                user=user, household=household
            )
            context = await browser.new_context(
                viewport={"width": 390, "height": 844}
            )
            page = await context.new_page()
            page.set_default_timeout(10000)
            await page.goto(f"{base_url}/login/")
            await page.get_by_label("Username").fill("appearance-offline-owner")
            await page.get_by_label("Password").fill("Sensible-care-pass-42!")
            await page.get_by_role("button", name="Sign in").click()
            await expect(page).to_have_url(f"{base_url}/")

            await page.wait_for_function(
                "navigator.serviceWorker && navigator.serviceWorker.ready.then(() => true)"
            )
            await page.reload()
            await page.wait_for_function("Boolean(navigator.serviceWorker.controller)")
            await page.wait_for_function(
                """async () => {
                    const cache = await caches.open("homecycle-static-v6");
                    return Boolean(await cache.match("/offline/")) && Boolean(await cache.match("/static/households/theme.js"));
                }"""
            )
            cache_state = await page.evaluate(
                """async () => {
                    const names = await caches.keys();
                    const cache = await caches.open("homecycle-static-v6");
                    const urls = (await cache.keys()).map((request) => new URL(request.url).pathname);
                    return { names, urls };
                }"""
            )
            assert "homecycle-static-v6" in cache_state["names"], cache_state
            for required in (
                "/offline/",
                "/static/households/theme.js",
                "/static/households/app.css",
                "/static/households/app.js",
                "/static/households/fonts/instrument-sans-latin-wght.woff2",
                "/static/households/icon.svg",
                "/static/households/icon-192.png",
                "/static/households/manifest.json",
            ):
                assert required in cache_state["urls"], (required, cache_state)

            await page.evaluate("localStorage.setItem('homecycle_theme_v1', 'dark')")
            await context.set_offline(True)
            await page.goto(f"{base_url}/offline/", wait_until="domcontentloaded")
            await expect(
                page.get_by_role("heading", name="You are offline")
            ).to_be_visible()
            assert await page.evaluate("document.documentElement.dataset.theme") == "dark"
            assert await page.locator('meta[name="theme-color"]').get_attribute("content") == "#121816"
            assert await page.evaluate("getComputedStyle(document.documentElement).backgroundColor") == "rgb(18, 24, 22)"
            await page.evaluate("() => document.fonts.ready.then(() => true)")
            assert await page.evaluate('() => document.fonts.check(\'16px "Instrument Sans"\')')
            assert await page.evaluate(
                "() => [...document.fonts].some((font) => font.family.includes('Instrument Sans') && font.status === 'loaded')"
            )
            assert await page.locator(".brand-mark-bg").count() == 1

            await page.evaluate("localStorage.setItem('homecycle_theme_v1', 'light')")
            await page.reload(wait_until="domcontentloaded")
            await expect(
                page.get_by_role("heading", name="You are offline")
            ).to_be_visible()
            assert await page.evaluate("document.documentElement.dataset.theme") == "light"
            assert await page.locator('meta[name="theme-color"]').get_attribute("content") == "#f5f4ef"
            assert await page.evaluate("getComputedStyle(document.documentElement).backgroundColor") == "rgb(245, 244, 239)"
            assert await page.evaluate('() => document.fonts.check(\'16px "Instrument Sans"\')')
            await context.set_offline(False)
            await context.close()
        finally:
            await browser.close()


async def appearance_dark_light_responsive_sweep(base_url):
    today = timezone.localdate()
    user = await sync_to_async(User.objects.create_user)(
        username="appearance-sweep-owner",
        password="Sensible-care-pass-42!",
        email="",
    )
    household = await sync_to_async(Household.objects.create)()
    await sync_to_async(Membership.objects.create)(
        user=user, household=household
    )
    category = await sync_to_async(TaskCategory.resolve)(
        household, "Home", "Cleaning"
    )
    interval_task = await sync_to_async(Task.objects.create)(
        household=household,
        name="Sweep interval care task",
        target_interval_days=7,
        category=category,
    )
    for days, note in (
        (18, ""),
        (11, ""),
        (4, "Sweep note for history and wrapping"),
        (1, "Latest sweep note"),
    ):
        await sync_to_async(Completion.objects.create)(
            task=interval_task,
            completed_on=today - timedelta(days=days),
            attributed_to=user,
            note=note,
        )
    next_task = await sync_to_async(Task.objects.create)(
        household=household,
        name="Sweep scheduled care task",
        scheduling_mode=Task.SchedulingMode.NEXT_DATE,
    )
    await sync_to_async(Completion.objects.create)(
        task=next_task,
        completed_on=today - timedelta(days=2),
        next_date=today + timedelta(days=3),
    )
    await sync_to_async(User.objects.create_user)(
        username="appearance-sweep-memberless",
        password="Sensible-care-pass-42!",
    )

    auth_routes = (
        ("/", 200),
        ("/calendar/", 200),
        ("/members/", 200),
        ("/settings/", 200),
        (f"/tasks/{interval_task.pk}/", 200),
        (f"/tasks/{next_task.pk}/", 200),
        ("/tasks/new/", 200),
    )
    anon_routes = (
        ("/login/", 200),
        ("/offline/", 200),
    )
    configs = (
        (1280, 800, False, False),
        (768, 1024, False, False),
        (390, 844, True, False),
        (320, 700, False, False),
        (1280, 800, False, True),
        (390, 844, True, True),
        (320, 700, False, True),
    )

    async def login(page, username):
        await page.goto(f"{base_url}/login/")
        await page.get_by_label("Username").fill(username)
        await page.get_by_label("Password").fill("Sensible-care-pass-42!")
        await page.get_by_role("button", name="Sign in").click()
        await page.wait_for_load_state("domcontentloaded")

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            for theme in ("light", "dark"):
                expected_meta = "#121816" if theme == "dark" else "#f5f4ef"
                expected_bg = "rgb(18, 24, 22)" if theme == "dark" else "rgb(245, 244, 239)"
                expected_ink = "rgb(236, 234, 227)" if theme == "dark" else "rgb(29, 42, 37)"
                init_script = (
                    "try { window.localStorage.setItem('homecycle_theme_v1', '"
                    + theme
                    + "'); } catch (e) {}"
                )
                page_errors = []

                async def new_context(has_touch=False, storage_state=None):
                    context = await browser.new_context(
                        viewport={"width": 1280, "height": 800},
                        color_scheme="light",
                        has_touch=has_touch,
                        storage_state=storage_state,
                    )
                    await context.add_init_script(init_script)
                    return context

                auth_normal_context = await new_context()
                auth_normal_page = await auth_normal_context.new_page()
                auth_normal_page.set_default_timeout(10000)
                auth_normal_page.on("pageerror", lambda error: page_errors.append(str(error)))
                await login(auth_normal_page, "appearance-sweep-owner")
                auth_state = await auth_normal_context.storage_state()

                memberless_normal_context = await new_context()
                memberless_normal_page = await memberless_normal_context.new_page()
                memberless_normal_page.set_default_timeout(10000)
                memberless_normal_page.on("pageerror", lambda error: page_errors.append(str(error)))
                await login(memberless_normal_page, "appearance-sweep-memberless")
                memberless_state = await memberless_normal_context.storage_state()

                anon_normal_context = await new_context()
                anon_normal_page = await anon_normal_context.new_page()
                anon_normal_page.set_default_timeout(10000)
                anon_normal_page.on("pageerror", lambda error: page_errors.append(str(error)))

                auth_coarse_context = await new_context(
                    has_touch=True, storage_state=auth_state
                )
                auth_coarse_page = await auth_coarse_context.new_page()
                auth_coarse_page.set_default_timeout(10000)
                auth_coarse_page.on("pageerror", lambda error: page_errors.append(str(error)))

                memberless_coarse_context = await new_context(
                    has_touch=True, storage_state=memberless_state
                )
                memberless_coarse_page = await memberless_coarse_context.new_page()
                memberless_coarse_page.set_default_timeout(10000)
                memberless_coarse_page.on("pageerror", lambda error: page_errors.append(str(error)))

                anon_coarse_context = await new_context(has_touch=True)
                anon_coarse_page = await anon_coarse_context.new_page()
                anon_coarse_page.set_default_timeout(10000)
                anon_coarse_page.on("pageerror", lambda error: page_errors.append(str(error)))

                normal_pages = {
                    "auth": auth_normal_page,
                    "memberless": memberless_normal_page,
                    "anon": anon_normal_page,
                }
                coarse_pages = {
                    "auth": auth_coarse_page,
                    "memberless": memberless_coarse_page,
                    "anon": anon_coarse_page,
                }

                for width, height, coarse, at_200 in configs:
                    selected_pages = coarse_pages if coarse else normal_pages
                    for page in selected_pages.values():
                        await page.set_viewport_size({"width": width, "height": height})

                    route_specs = []
                    for path, status in auth_routes:
                        route_specs.append(("auth", path, status))
                    for path, status in anon_routes:
                        route_specs.append(("anon", path, status))
                    route_specs.append(("memberless", "/", 403))

                    for role, path, expected_status in route_specs:
                        page = selected_pages[role]
                        response = await page.goto(
                            f"{base_url}{path}", wait_until="load"
                        )
                        assert response is not None, (theme, width, at_200, role, path)
                        assert response.status == expected_status, (
                            theme,
                            width,
                            at_200,
                            role,
                            path,
                            response.status,
                        )
                        if at_200:
                            await page.evaluate(
                                '() => { document.documentElement.style.fontSize = "200%"; }'
                            )
                            await page.evaluate(
                                "() => new Promise((resolve) => requestAnimationFrame(() => resolve()))"
                            )
                        metrics = await page.evaluate(
                            """() => {
                                const parse = (value) => {
                                    const numbers = (value.match(/[\\d.]+/g) || []).map(Number);
                                    if (numbers.length < 3) return null;
                                    return [numbers[0], numbers[1], numbers[2], numbers.length > 3 ? numbers[3] : 1];
                                };
                                const luminance = ([r, g, b]) => {
                                    const convert = (channel) => {
                                        const value = channel / 255;
                                        return value <= 0.03928 ? value / 12.92 : Math.pow((value + 0.055) / 1.055, 2.4);
                                    };
                                    return 0.2126 * convert(r) + 0.7152 * convert(g) + 0.0722 * convert(b);
                                };
                                const ratio = (fg, bg) => {
                                    const first = luminance(fg);
                                    const second = luminance(bg);
                                    return (Math.max(first, second) + 0.05) / (Math.min(first, second) + 0.05);
                                };
                                const blend = (top, bottom) => {
                                    const alpha = top[3];
                                    return [
                                        top[0] * alpha + bottom[0] * (1 - alpha),
                                        top[1] * alpha + bottom[1] * (1 - alpha),
                                        top[2] * alpha + bottom[2] * (1 - alpha),
                                        1,
                                    ];
                                };
                                const effectiveBackground = (element) => {
                                    const layers = [];
                                    let node = element;
                                    while (node) {
                                        const background = parse(getComputedStyle(node).backgroundColor);
                                        if (background && background[3] > 0) {
                                            if (background[3] >= 0.999) {
                                                let base = background;
                                                for (let index = layers.length - 1; index >= 0; index -= 1) {
                                                    base = blend(layers[index], base);
                                                }
                                                return base;
                                            }
                                            layers.push(background);
                                        }
                                        node = node.parentElement;
                                    }
                                    let base = [255, 255, 255, 1];
                                    for (let index = layers.length - 1; index >= 0; index -= 1) {
                                        base = blend(layers[index], base);
                                    }
                                    return base;
                                };
                                const headings = [...document.querySelectorAll("h1,h2,h3,h4,h5,h6")].map((heading) => ({
                                    level: Number(heading.tagName[1]),
                                    text: heading.textContent.trim(),
                                }));
                                let outlineOk = headings.length > 0 && headings[0].level === 1;
                                for (let index = 1; index < headings.length; index += 1) {
                                    if (headings[index].level > headings[index - 1].level + 1) {
                                        outlineOk = false;
                                    }
                                }
                                const contrastFailures = [];
                                for (const element of document.querySelectorAll("main *, header *")) {
                                    if (element.closest(".visually-hidden")) continue;
                                    if (element.closest('[aria-hidden="true"], [hidden], script, style, noscript, .skip-link')) continue;
                                    if (element.offsetParent === null) continue;
                                    const rect = element.getBoundingClientRect();
                                    if (rect.width <= 0 || rect.height <= 0) continue;
                                    const hasText = [...element.childNodes].some(
                                        (node) => node.nodeType === 3 && node.textContent.trim().length > 0
                                    );
                                    if (!hasText) continue;
                                    const fg = parse(getComputedStyle(element).color);
                                    if (!fg) continue;
                                    const bg = effectiveBackground(element);
                                    const current = ratio(fg, bg);
                                    if (current < 4.5) {
                                        contrastFailures.push({
                                            tag: element.tagName,
                                            className: String(element.className || "").slice(0, 80),
                                            text: element.textContent.trim().slice(0, 60),
                                            ratio: Number(current.toFixed(2)),
                                            fg: getComputedStyle(element).color,
                                            bg: `rgb(${bg[0].toFixed(0)}, ${bg[1].toFixed(0)}, ${bg[2].toFixed(0)})`,
                                        });
                                    }
                                }
                                const badTargets = [];
                                for (const element of document.querySelectorAll(
                                    "main a, main button, header a, header button, .radio-option-rich"
                                )) {
                                    if (element.classList.contains("skip-link")) continue;
                                    if (element.offsetParent === null) continue;
                                    const rect = element.getBoundingClientRect();
                                    if (rect.width <= 0 || rect.height <= 0) continue;
                                    if (rect.height < 43.5) {
                                        badTargets.push({
                                            tag: element.tagName,
                                            text: (element.getAttribute("aria-label") || element.textContent || "").trim().slice(0, 60),
                                            height: rect.height,
                                        });
                                    }
                                }
                                const themeColor = document.querySelector('meta[name="theme-color"]');
                                const settingsStatus = document.querySelector("[data-theme-status]");
                                const selectedRadio = document.querySelector('input[name="appearance"]:checked');
                                const selectedRow = selectedRadio ? selectedRadio.closest(".radio-option-rich") : null;
                                const overflowing = [];
                                if (document.documentElement.scrollWidth > window.innerWidth) {
                                    for (const element of document.querySelectorAll("body *")) {
                                        if (element.offsetParent === null && element.tagName !== "HTML") continue;
                                        const rect = element.getBoundingClientRect();
                                        if (rect.width > 0 && (rect.right > window.innerWidth + 0.01 || rect.left < -0.01)) {
                                            const chain = [];
                                            let node = element;
                                            for (let depth = 0; depth < 6 && node; depth += 1) {
                                                const nodeRect = node.getBoundingClientRect();
                                                const nodeStyle = getComputedStyle(node);
                                                chain.push({
                                                    tag: node.tagName,
                                                    className: String(node.className || "").slice(0, 50),
                                                    left: Math.round(nodeRect.left),
                                                    right: Math.round(nodeRect.right),
                                                    width: Math.round(nodeRect.width),
                                                    display: nodeStyle.display,
                                                    flex: nodeStyle.flex,
                                                    minWidth: nodeStyle.minWidth,
                                                    overflowWrap: nodeStyle.overflowWrap,
                                                });
                                                node = node.parentElement;
                                            }
                                            overflowing.push({
                                                tag: element.tagName,
                                                className: String(element.className || "").slice(0, 80),
                                                left: Math.round(rect.left),
                                                right: Math.round(rect.right),
                                                width: Math.round(rect.width),
                                                text: (element.textContent || "").trim().slice(0, 40),
                                                chain,
                                            });
                                        }
                                    }
                                }
                                return {
                                    overflowing,
                                    dataTheme: document.documentElement.getAttribute("data-theme"),
                                    dataPreference: document.documentElement.getAttribute("data-theme-preference"),
                                    colorScheme: getComputedStyle(document.documentElement).colorScheme,
                                    bodyBackground: getComputedStyle(document.documentElement).backgroundColor,
                                    bodyColor: getComputedStyle(document.body).color,
                                    themeColor: themeColor ? themeColor.getAttribute("content") : null,
                                    scrollWidth: document.documentElement.scrollWidth,
                                    innerWidth: window.innerWidth,
                                    outlineOk,
                                    headings,
                                    contrastFailures,
                                    badTargets,
                                    settingsStatus: settingsStatus ? settingsStatus.textContent : null,
                                    selectedRadio: selectedRadio ? selectedRadio.value : null,
                                    selectedRowCheckedVisibility: selectedRow
                                        ? getComputedStyle(selectedRow.querySelector(".radio-option-check")).visibility
                                        : null,
                                    otherCheckVisibilities: [...document.querySelectorAll(".radio-option-check")]
                                        .filter((el) => !selectedRow || !selectedRow.contains(el))
                                        .map((el) => getComputedStyle(el).visibility),
                                    h1Hidden: document.querySelector("h1")
                                        ? document.querySelector("h1").classList.contains("visually-hidden")
                                        : false,
                                    contextTitle: document.querySelector(".page-context-header .context-title")
                                        ? document.querySelector(".page-context-header .context-title").textContent
                                        : null,
                                };
                            }"""
                        )
                        label = (theme, width, height, coarse, at_200, role, path)
                        assert metrics["dataTheme"] == theme, (label, metrics)
                        assert metrics["dataPreference"] == theme, (label, metrics)
                        assert metrics["colorScheme"] == theme, (label, metrics)
                        assert metrics["bodyBackground"] == expected_bg, (label, metrics)
                        assert metrics["bodyColor"] == expected_ink, (label, metrics)
                        assert metrics["themeColor"] == expected_meta, (label, metrics)
                        assert metrics["scrollWidth"] <= metrics["innerWidth"], (
                            label,
                            metrics["scrollWidth"],
                            metrics["innerWidth"],
                            metrics["overflowing"][:12],
                        )
                        assert metrics["outlineOk"], (label, metrics)
                        assert not metrics["contrastFailures"], (label, metrics["contrastFailures"][:8])
                        if coarse:
                            assert not metrics["badTargets"], (label, metrics["badTargets"][:8])
                        if path == "/settings/":
                            assert metrics["h1Hidden"] is True, (label, metrics)
                            assert metrics["contextTitle"] == "Device preferences", (label, metrics)
                            assert metrics["selectedRadio"] == theme, (label, metrics)
                            assert metrics["selectedRowCheckedVisibility"] == "visible", (label, metrics)
                            assert all(
                                visibility == "hidden"
                                for visibility in metrics["otherCheckVisibilities"]
                            ), (label, metrics)
                            assert metrics["settingsStatus"] == (
                                "Showing Dark appearance on this device."
                                if theme == "dark"
                                else "Showing Light appearance on this device."
                            ), (label, metrics)
                assert page_errors == [], page_errors

                for context in (
                    auth_normal_context,
                    memberless_normal_context,
                    anon_normal_context,
                    auth_coarse_context,
                    memberless_coarse_context,
                    anon_coarse_context,
                ):
                    await context.close()
        finally:
            await browser.close()


async def _signup_rhythm_user(page, base_url, username):
    await page.goto(f"{base_url}/signup/")
    await page.get_by_label("Username").fill(username)
    await page.get_by_label("Password", exact=True).fill("Sensible-care-pass-42!")
    await page.get_by_label("Confirm password").fill("Sensible-care-pass-42!")
    await page.get_by_role("button", name="Create account").click()
    await expect(page).to_have_url(f"{base_url}/")


def _date_label(value):
    return f"{value.strftime('%b')} {value.day}, {value.year}"


async def target_rhythms_form_ux_validation_and_responsive(base_url):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            context = await browser.new_context(viewport={"width": 1280, "height": 800})
            page = await context.new_page()
            page.set_default_timeout(10000)
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            await _signup_rhythm_user(page, base_url, "rhythm-form-e2e")

            await page.goto(f"{base_url}/tasks/new/")
            await expect(
                page.locator('input[name="target_rhythm"][value="none"]')
            ).to_be_checked()
            titles = [
                text.strip()
                for text in await page.locator(".radio-option-title").all_inner_texts()
            ]
            assert titles == [
                "Every day",
                "Weekly",
                "Monthly",
                "Every N days",
                "No target interval",
            ], titles
            descriptions = [
                " ".join(text.split())
                for text in await page.locator(".radio-option-desc").all_inner_texts()
            ]
            assert descriptions == [
                "Suggest the next date the day after it's logged.",
                "Suggest the next chosen weekday after the last completion.",
                "Suggest the next chosen date after the last completion.",
                "Suggest the next date N days after the last completion.",
                "Track elapsed time only, without a suggested date.",
            ], descriptions
            check_visibility = await page.locator(".radio-option-rich").evaluate_all(
                """(rows) => rows.map((row) => ({
                    title: row.querySelector(".radio-option-title").textContent.trim(),
                    check: getComputedStyle(row.querySelector(".radio-option-check")).visibility,
                }))"""
            )
            for row in check_visibility:
                expected = "visible" if row["title"] == "No target interval" else "hidden"
                assert row["check"] == expected, row
            for panel in ("weekly", "monthly", "every_n_days"):
                panel_locator = page.locator(f'[data-rhythm-panel="{panel}"]')
                await expect(panel_locator).to_be_hidden()
                disabled = await panel_locator.locator("input, select").evaluate_all(
                    "(els) => els.every((el) => el.disabled)"
                )
                assert disabled, panel
            radio_sizes = await page.locator(".radio-option-rich").evaluate_all(
                """(els) => els.map((el) => {
                    const rect = el.getBoundingClientRect();
                    return { width: rect.width, height: rect.height };
                })"""
            )
            assert all(size["width"] >= 44 and size["height"] >= 44 for size in radio_sizes), radio_sizes

            # Keyboard radio navigation and weekday chip keyboard activation.
            await page.locator('input[name="target_rhythm"][value="daily"]').focus()
            await page.keyboard.press("ArrowDown")
            await expect(
                page.locator('input[name="target_rhythm"][value="weekly"]')
            ).to_be_checked()
            await expect(page.locator('[data-rhythm-panel="weekly"]')).to_be_visible()
            await expect(
                page.locator('[data-rhythm-panel="monthly"]')
            ).to_be_hidden()
            await expect(
                page.locator('[data-rhythm-panel="every_n_days"]')
            ).to_be_hidden()
            await expect(page.get_by_role("checkbox", name="Monday", exact=True)).to_have_count(1)
            await expect(page.get_by_role("checkbox", name="Mon", exact=True)).to_have_count(0)
            await page.keyboard.press("Tab")
            active = await page.evaluate(
                """() => ({
                    name: document.activeElement && document.activeElement.name,
                    value: document.activeElement && document.activeElement.value,
                    outlineWidth: (() => {
                        const chip = document.activeElement.closest(".weekday-chip");
                        return chip ? getComputedStyle(chip).outlineWidth : "";
                    })(),
                    outlineStyle: (() => {
                        const chip = document.activeElement.closest(".weekday-chip");
                        return chip ? getComputedStyle(chip).outlineStyle : "";
                    })(),
                })"""
            )
            assert active["name"] == "rhythm_weekdays" and active["value"] == "1", active
            assert active["outlineWidth"] == "3px" and active["outlineStyle"] == "solid", active
            await page.keyboard.press("Space")
            await expect(
                page.locator('input[name="rhythm_weekdays"][value="1"]')
            ).to_be_checked()
            await page.keyboard.press("Space")
            await expect(
                page.locator('input[name="rhythm_weekdays"][value="1"]')
            ).not_to_be_checked()
            chip_sizes = await page.locator(
                '[data-rhythm-panel="weekly"] .weekday-chip'
            ).evaluate_all(
                """(els) => els.map((el) => {
                    const rect = el.getBoundingClientRect();
                    return { width: rect.width, height: rect.height };
                })"""
            )
            assert all(size["width"] >= 44 and size["height"] >= 44 for size in chip_sizes), chip_sizes

            # Server errors focus the right control and progressive panels re-open.
            await page.get_by_label("Task name").fill("Weekly single")
            await page.get_by_role("button", name="Save task").click()
            await expect(page.locator("#id_rhythm_weekdays_error")).to_contain_text(
                "Choose at least one weekday."
            )
            await expect(page.locator(".weekday-chips")).to_have_attribute(
                "aria-invalid", "true"
            )
            await expect(page.locator('[data-rhythm-panel="weekly"]')).to_be_visible()
            await page.wait_for_function(
                "document.activeElement && document.activeElement.name === 'rhythm_weekdays' && document.activeElement.value === '1'"
            )
            legend_clearance = await page.evaluate(
                """() => {
                    const legend = document.getElementById("id_rhythm_weekdays_legend");
                    const chip = document.activeElement.closest(".weekday-chip");
                    const legendRect = legend.getBoundingClientRect();
                    const chipRect = chip.getBoundingClientRect();
                    return {
                        gap: chipRect.top - legendRect.bottom,
                        paddingLeft: getComputedStyle(legend).paddingLeft,
                        marginBottom: getComputedStyle(legend).marginBottom,
                    };
                }"""
            )
            assert legend_clearance["gap"] >= 5, legend_clearance
            assert legend_clearance["paddingLeft"] == "0px", legend_clearance
            await page.locator('.weekday-chip:has(input[value="1"])').click()
            await page.get_by_role("button", name="Save task").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.get_by_role("article", name="Weekly single")).to_contain_text(
                "Target: Every Monday"
            )

            await page.goto(f"{base_url}/tasks/new/")
            await page.get_by_label("Task name").fill("Monthly day")
            await page.locator('input[name="target_rhythm"][value="monthly"]').check()
            await expect(page.locator('[data-rhythm-panel="monthly"]')).to_be_visible()
            await page.get_by_role("button", name="Save task").click()
            await expect(page.locator("#id_rhythm_month_day_error")).to_contain_text(
                "Choose a day of the month or last day."
            )
            await page.wait_for_function(
                "document.activeElement && document.activeElement.id === 'id_rhythm_month_day'"
            )
            await page.get_by_label("Day of month").select_option("15")
            await page.get_by_role("button", name="Save task").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.get_by_role("article", name="Monthly day")).to_contain_text(
                "Target: Monthly on the 15th"
            )

            await page.goto(f"{base_url}/tasks/new/")
            await page.get_by_label("Task name").fill("Monthly last")
            await page.locator('input[name="target_rhythm"][value="monthly"]').check()
            await page.get_by_label("Day of month").select_option("last")
            await page.get_by_role("button", name="Save task").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.get_by_role("article", name="Monthly last")).to_contain_text(
                "Target: Monthly on last day"
            )

            await page.goto(f"{base_url}/tasks/new/")
            await page.get_by_label("Task name").fill("Custom rhythm")
            await page.locator('input[name="target_rhythm"][value="every_n_days"]').check()
            await expect(page.locator('[data-rhythm-panel="every_n_days"]')).to_be_visible()
            await page.get_by_role("button", name="Save task").click()
            await expect(
                page.locator("#id_target_interval_days_error")
            ).to_contain_text("Enter a whole number of days of 1 or more.")
            await page.wait_for_function(
                "document.activeElement && document.activeElement.id === 'id_target_interval_days'"
            )
            await page.get_by_label("Number of days").fill("10")
            await page.get_by_role("button", name="Save task").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.get_by_role("article", name="Custom rhythm")).to_contain_text(
                "Target: Every 10 days"
            )

            await page.goto(f"{base_url}/tasks/new/")
            await page.get_by_label("Task name").fill("Daily rhythm")
            await page.locator('input[name="target_rhythm"][value="daily"]').check()
            for panel in ("weekly", "monthly", "every_n_days"):
                await expect(page.locator(f'[data-rhythm-panel="{panel}"]')).to_be_hidden()
            await page.get_by_role("button", name="Save task").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.get_by_role("article", name="Daily rhythm")).to_contain_text(
                "Target: Every day"
            )

            await page.goto(f"{base_url}/tasks/new/")
            await page.get_by_label("Task name").fill("Weekly multi")
            await page.locator('input[name="target_rhythm"][value="weekly"]').check()
            for value in ("1", "3", "5"):
                await page.locator(f'.weekday-chip:has(input[value="{value}"])').click()
            await page.get_by_role("button", name="Save task").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.get_by_role("article", name="Weekly multi")).to_contain_text(
                "Target: Weekly on Mon, Wed, Fri"
            )

            await page.goto(f"{base_url}/tasks/new/")
            await page.get_by_label("Task name").fill("No target rhythm")
            await page.get_by_role("button", name="Save task").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.get_by_role("article", name="No target rhythm")).to_contain_text(
                "No target interval"
            )

            await page.goto(f"{base_url}/tasks/new/")
            await page.get_by_label("Task name").fill("Next date rhythm")
            await page.get_by_role(
                "radio", name="Set next date after each completion"
            ).check()
            rhythm_wrap = page.locator(".rhythm-field-wrap")
            await expect(rhythm_wrap).to_be_hidden()
            all_disabled = await rhythm_wrap.locator("input, select").evaluate_all(
                "(els) => els.length > 0 && els.every((el) => el.disabled)"
            )
            assert all_disabled
            await page.get_by_role("radio", name="Suggest from target interval").check()
            await expect(rhythm_wrap).to_be_visible()
            await expect(
                page.locator('input[name="target_rhythm"][value="daily"]')
            ).to_be_enabled()
            await expect(
                page.locator('[data-rhythm-panel="weekly"] input').first
            ).to_be_disabled()
            await page.get_by_role(
                "radio", name="Set next date after each completion"
            ).check()
            await expect(rhythm_wrap).to_be_hidden()
            await page.get_by_role("button", name="Save task").click()
            await expect(page).to_have_url(f"{base_url}/")
            next_card = page.get_by_role("article", name="Next date rhythm")
            await expect(next_card).to_contain_text("Next date set each time")
            await expect(next_card).to_contain_text("No next date set")

            # Re-rendered next_date + stale weekly radio must stay hidden/disabled.
            await page.goto(f"{base_url}/tasks/new/")
            async with page.expect_navigation():
                await page.evaluate(
                    """() => {
                        const form = document.querySelector("form[data-task-form]");
                        form.querySelector('input[name="scheduling_mode"][value="next_date"]').checked = true;
                        form.querySelector('input[name="target_rhythm"][value="weekly"]').checked = true;
                        form.querySelector("#id_name").value = "";
                        form.submit();
                    }"""
                )
            await expect(page.locator("form[data-task-form]")).to_be_visible()
            await expect(page.locator(".rhythm-field-wrap")).to_be_hidden()
            await expect(page.locator('[data-rhythm-panel="weekly"]')).to_be_hidden()
            stale_state = await page.evaluate(
                """() => {
                    const wrap = document.querySelector(".rhythm-field-wrap");
                    const panel = document.querySelector('[data-rhythm-panel="weekly"]');
                    const controls = Array.from(wrap.querySelectorAll("input, select"));
                    return {
                        wrapHidden: wrap.hidden,
                        panelHidden: panel.hidden,
                        allDisabled: controls.length > 0 && controls.every((el) => el.disabled),
                        nextChecked: document.querySelector('input[name="scheduling_mode"][value="next_date"]').checked,
                        weeklyChecked: document.querySelector('input[name="target_rhythm"][value="weekly"]').checked,
                    };
                }"""
            )
            assert stale_state == {
                "wrapHidden": True,
                "panelHidden": True,
                "allDisabled": True,
                "nextChecked": True,
                "weeklyChecked": True,
            }, stale_state

            # Switching next_date -> interval re-enables target rhythm radios and saves.
            await page.goto(f"{base_url}/tasks/new/")
            await page.get_by_label("Task name").fill("Switched direction task")
            await page.get_by_role(
                "radio", name="Set next date after each completion"
            ).check()
            await expect(page.locator(".rhythm-field-wrap")).to_be_hidden()
            await page.get_by_role(
                "radio", name="Suggest from target interval"
            ).check()
            await expect(page.locator(".rhythm-field-wrap")).to_be_visible()
            for value in ("daily", "weekly", "monthly", "every_n_days", "none"):
                await expect(
                    page.locator(f'input[name="target_rhythm"][value="{value}"]')
                ).to_be_enabled()
            await page.locator('input[name="target_rhythm"][value="weekly"]').check()
            await expect(page.locator('[data-rhythm-panel="weekly"]')).to_be_visible()
            await page.locator('.weekday-chip:has(input[value="3"])').click()
            await page.get_by_role("button", name="Save task").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(
                page.get_by_role("article", name="Switched direction task")
            ).to_contain_text("Target: Every Wednesday")

            await page.get_by_role("article", name="Next date rhythm").get_by_role(
                "link", name="Next date rhythm", exact=True
            ).click()
            await page.get_by_role("link", name="Edit task").click()
            await expect(
                page.locator('input[name="scheduling_mode"][value="next_date"]')
            ).to_be_checked()
            await expect(page.locator(".rhythm-field-wrap")).to_be_hidden()
            await page.get_by_role(
                "radio", name="Suggest from target interval"
            ).check()
            await expect(page.locator(".rhythm-field-wrap")).to_be_visible()
            for value in ("daily", "weekly", "monthly", "every_n_days", "none"):
                await expect(
                    page.locator(f'input[name="target_rhythm"][value="{value}"]')
                ).to_be_enabled()
            await page.locator('input[name="target_rhythm"][value="monthly"]').check()
            await page.get_by_label("Day of month").select_option("15")
            await page.get_by_role("button", name="Save changes").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.get_by_role("article", name="Next date rhythm")).to_contain_text(
                "Target: Monthly on the 15th"
            )

            # Edit flows preserve initial rhythm state and save changes.
            await page.get_by_role("article", name="Monthly last").get_by_role(
                "link", name="Monthly last", exact=True
            ).click()
            await page.get_by_role("link", name="Edit task").click()
            await expect(
                page.locator('input[name="target_rhythm"][value="monthly"]')
            ).to_be_checked()
            await expect(page.locator('[data-rhythm-panel="monthly"]')).to_be_visible()
            await expect(page.locator("#id_rhythm_month_day")).to_have_value("last")
            await page.get_by_role("link", name="Cancel", exact=True).click()

            await page.get_by_role("article", name="Custom rhythm").get_by_role(
                "link", name="Custom rhythm", exact=True
            ).click()
            await page.get_by_role("link", name="Edit task").click()
            await expect(
                page.locator('input[name="target_rhythm"][value="every_n_days"]')
            ).to_be_checked()
            await expect(page.locator("#id_target_interval_days")).to_have_value("10")
            await page.locator('input[name="target_rhythm"][value="weekly"]').check()
            for value in ("2", "4"):
                await page.locator(f'.weekday-chip:has(input[value="{value}"])').click()
            await page.get_by_role("button", name="Save changes").click()
            await expect(page).to_have_url(f"{base_url}/")
            await expect(page.get_by_role("article", name="Custom rhythm")).to_contain_text(
                "Target: Weekly on Tue, Thu"
            )

            weekly_multi_pk = await sync_to_async(
                lambda: Task.objects.get(name="Weekly multi").pk
            )()
            edit_url = f"{base_url}/tasks/{weekly_multi_pk}/edit/"
            routes = [
                f"{base_url}/",
                f"{base_url}/calendar/",
                f"{base_url}/tasks/{weekly_multi_pk}/",
                edit_url,
            ]
            await page.goto(f"{base_url}/")
            for theme in ("light", "dark"):
                await page.evaluate(
                    "(theme) => localStorage.setItem('homecycle_theme_v1', theme)",
                    theme,
                )
                for width, height in (
                    (1280, 800),
                    (768, 1024),
                    (390, 844),
                    (320, 700),
                ):
                    for zoom in ((100, 200) if width in (390, 320) else (100,)):
                        for route in routes:
                            await page.set_viewport_size({"width": width, "height": height})
                            await page.goto(route)
                            if zoom == 200:
                                await page.evaluate(
                                    "() => { document.documentElement.style.fontSize = '200%'; }"
                                )
                            await expect(page.locator("html")).to_have_attribute(
                                "data-theme", theme
                            )
                            overflow = await page.evaluate(
                                "document.documentElement.scrollWidth - window.innerWidth"
                            )
                            assert overflow <= 1, (theme, width, zoom, route, overflow)
                            if route == edit_url:
                                await expect(
                                    page.locator(
                                        'input[name="target_rhythm"][value="weekly"]'
                                    )
                                ).to_be_checked()
                                await expect(
                                    page.locator('[data-rhythm-panel="weekly"]')
                                ).to_be_visible()
                                metrics = await page.evaluate(
                                    """() => {
                                        const rows = Array.from(document.querySelectorAll(".radio-option-rich"));
                                        const selected = rows.find((row) => row.querySelector('input[type="radio"]:checked'));
                                        const chips = Array.from(document.querySelectorAll('[data-rhythm-panel="weekly"] .weekday-chip'));
                                        const card = document.querySelector(".form-card");
                                        return {
                                            selectedCheck: selected ? getComputedStyle(selected.querySelector(".radio-option-check")).visibility : "",
                                            otherChecksHidden: rows.filter((row) => row !== selected).every((row) => getComputedStyle(row.querySelector(".radio-option-check")).visibility === "hidden"),
                                            rowSizes: rows.map((row) => row.getBoundingClientRect().height),
                                            chipSizes: chips.map((chip) => {
                                                const rect = chip.getBoundingClientRect();
                                                return { width: rect.width, height: rect.height, left: rect.left, right: rect.right };
                                            }),
                                            paddingLeft: card ? getComputedStyle(card).paddingLeft : "",
                                            innerWidth: window.innerWidth,
                                            legendGaps: [
                                                ["id_scheduling_mode_legend", "#id_scheduling_mode"],
                                                ["id_target_rhythm_legend", "#id_target_rhythm"],
                                                ["id_rhythm_weekdays_legend", "#id_rhythm_weekdays"],
                                            ].map(([legendId, nextSelector]) => {
                                                const legend = document.getElementById(legendId);
                                                const next = document.querySelector(nextSelector);
                                                const legendRect = legend.getBoundingClientRect();
                                                const nextRect = next.getBoundingClientRect();
                                                return {
                                                    id: legendId,
                                                    gap: nextRect.top - legendRect.bottom,
                                                    paddingLeft: getComputedStyle(legend).paddingLeft,
                                                    marginBottom: getComputedStyle(legend).marginBottom,
                                                    leftDiff: Math.abs(legendRect.left - nextRect.left),
                                                };
                                            }),
                                            wordBreaks: (() => {
                                                const bad = [];
                                                const selectors = [".radio-option-title", ".radio-option-desc", ".radio-option:not(.radio-option-rich) > span"];
                                                for (const selector of selectors) {
                                                    for (const el of document.querySelectorAll(selector)) {
                                                        const nodes = [];
                                                        const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
                                                        let node;
                                                        while ((node = walker.nextNode())) nodes.push(node);
                                                        const text = nodes.map((n) => n.nodeValue).join("");
                                                        const regex = /\\S+/g;
                                                        let match;
                                                        while ((match = regex.exec(text))) {
                                                            const start = match.index;
                                                            const end = start + match[0].length;
                                                            const range = document.createRange();
                                                            let acc = 0;
                                                            let started = false;
                                                            for (const textNode of nodes) {
                                                                const len = textNode.nodeValue.length;
                                                                const nStart = acc;
                                                                const nEnd = acc + len;
                                                                if (!started && end > nStart && start < nEnd) {
                                                                    range.setStart(textNode, Math.max(0, start - nStart));
                                                                    started = true;
                                                                }
                                                                if (started && end <= nEnd) {
                                                                    range.setEnd(textNode, end - nStart);
                                                                    break;
                                                                }
                                                                acc = nEnd;
                                                            }
                                                            if (!started || range.collapsed) continue;
                                                            const tops = new Set(Array.from(range.getClientRects()).filter((r) => r.width > 0).map((r) => Math.round(r.top)));
                                                            if (tops.size > 1) bad.push(match[0]);
                                                        }
                                                    }
                                                }
                                                return bad;
                                            })(),
                                        };
                                    }"""
                                )
                                assert metrics["selectedCheck"] == "visible", (theme, width, zoom, metrics)
                                assert metrics["otherChecksHidden"], (theme, width, zoom, metrics)
                                assert all(size >= 44 for size in metrics["rowSizes"]), metrics
                                for legend_gap in metrics["legendGaps"]:
                                    assert legend_gap["gap"] >= 5, (theme, width, zoom, legend_gap)
                                    assert legend_gap["paddingLeft"] == "0px", legend_gap
                                    assert legend_gap["leftDiff"] <= 1, legend_gap
                                assert all(
                                    chip["width"] >= 44
                                    and chip["height"] >= 44
                                    and chip["left"] >= -1
                                    and chip["right"] <= metrics["innerWidth"] + 1
                                    for chip in metrics["chipSizes"]
                                ), metrics
                                if zoom == 200:
                                    assert metrics["wordBreaks"] == [], (theme, width, metrics["wordBreaks"])
                                    assert metrics["paddingLeft"] == "16px", metrics
            assert page_errors == [], page_errors
        finally:
            await browser.close()


def _create_target_rhythm_display_data(username):
    user = User.objects.get(username=username)
    household = user.household_membership.household
    today = timezone.localdate()
    full_weekdays = [
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
    ]
    tasks = {}

    def add_task(key, name, last, completions, label, **overrides):
        task = Task.objects.create(household=household, name=name, **overrides)
        for completion_day in completions:
            Completion.objects.create(task=task, completed_on=completion_day)
        expected = (
            compute_suggested_date(task, last)
            if not task.uses_next_date_scheduling
            else None
        )
        tasks[key] = {
            "id": task.pk,
            "name": name,
            "label": label,
            "expected": expected.isoformat() if expected else None,
            "last": last.isoformat() if last else None,
        }
        return task

    add_task(
        "daily",
        "Daily rhythm",
        today - timedelta(days=1),
        [
            today - timedelta(days=1),
            today - timedelta(days=3),
            today - timedelta(days=5),
        ],
        "Every day",
        target_rhythm=Task.TargetRhythm.DAILY,
    )
    add_task(
        "weekly_single",
        "Weekly single",
        today - timedelta(days=7),
        [today - timedelta(days=7)],
        f"Every {full_weekdays[today.isoweekday() - 1]}",
        target_rhythm=Task.TargetRhythm.WEEKLY,
        target_weekdays=str(today.isoweekday()),
    )
    add_task(
        "weekly_multi",
        "Weekly multi",
        today - timedelta(days=2),
        [
            today - timedelta(days=2),
            today - timedelta(days=9),
            today - timedelta(days=16),
        ],
        "Weekly on Mon, Wed, Fri",
        target_rhythm=Task.TargetRhythm.WEEKLY,
        target_weekdays="1,3,5",
    )
    add_task(
        "monthly_day",
        "Monthly day",
        today - timedelta(days=35),
        [today - timedelta(days=35)],
        "Monthly on the 15th",
        target_rhythm=Task.TargetRhythm.MONTHLY,
        target_month_day=15,
    )
    add_task(
        "monthly_last",
        "Monthly last",
        today - timedelta(days=35),
        [
            today - timedelta(days=35),
            today - timedelta(days=65),
            today - timedelta(days=95),
        ],
        "Monthly on last day",
        target_rhythm=Task.TargetRhythm.MONTHLY,
        target_month_last_day=True,
    )
    add_task(
        "custom",
        "Custom rhythm",
        today - timedelta(days=5),
        [today - timedelta(days=5)],
        "Every 10 days",
        target_rhythm=Task.TargetRhythm.EVERY_N_DAYS,
        target_interval_days=10,
    )
    add_task(
        "no_target",
        "No target rhythm",
        today - timedelta(days=2),
        [today - timedelta(days=2)],
        "No target interval",
    )
    add_task(
        "long_name",
        "Long weekly rhythm task name for overflow checking",
        today - timedelta(days=2),
        [today - timedelta(days=2)],
        "Weekly on Mon, Wed, Fri",
        target_rhythm=Task.TargetRhythm.WEEKLY,
        target_weekdays="1,3,5",
    )
    next_task = Task.objects.create(
        household=household,
        name="Next date rhythm",
        scheduling_mode=Task.SchedulingMode.NEXT_DATE,
    )
    next_date = today + timedelta(days=6)
    Completion.objects.create(
        task=next_task,
        completed_on=today - timedelta(days=1),
        next_date=next_date,
    )
    tasks["next_date"] = {
        "id": next_task.pk,
        "name": next_task.name,
        "label": "",
        "expected": None,
        "last": (today - timedelta(days=1)).isoformat(),
        "next_date": next_date.isoformat(),
    }
    unlogged = Task.objects.create(
        household=household,
        name="Unlogged daily",
        target_rhythm=Task.TargetRhythm.DAILY,
    )
    tasks["unlogged"] = {
        "id": unlogged.pk,
        "name": unlogged.name,
        "label": "Every day",
        "expected": None,
        "last": None,
    }
    archived = Task.objects.create(
        household=household,
        name="Archived weekly",
        target_rhythm=Task.TargetRhythm.WEEKLY,
        target_weekdays=str(today.isoweekday()),
        archived_at=timezone.now(),
    )
    Completion.objects.create(
        task=archived, completed_on=today - timedelta(days=7)
    )
    tasks["archived"] = {
        "id": archived.pk,
        "name": archived.name,
        "label": "",
        "expected": None,
        "last": (today - timedelta(days=7)).isoformat(),
    }

    active = list(
        Task.objects.filter(
            household=household, archived_at__isnull=True
        ).prefetch_related("completions")
    )
    sortable = []
    upcoming = {}
    for task in active:
        completions = list(task.completions.all())
        completions.sort(
            key=lambda completion: (completion.completed_on, completion.pk or 0)
        )
        latest = completions[-1] if completions else None
        last_completed = latest.completed_on if latest else None
        if task.uses_next_date_scheduling:
            upcoming_date = latest.next_date if latest else None
            kind_label = "Scheduled"
        else:
            upcoming_date = compute_suggested_date(task, last_completed)
            kind_label = "Suggested"
        sortable.append(
            (
                0 if last_completed is None else 1 if upcoming_date else 2,
                upcoming_date or today,
                task.name.casefold(),
                task.pk,
                task.name,
            )
        )
        if upcoming_date is not None and upcoming_date >= today:
            upcoming.setdefault(upcoming_date, []).append(
                {
                    "name": task.name,
                    "kind_label": kind_label,
                    "scheduled": task.uses_next_date_scheduling,
                }
            )
    sortable.sort()
    order = [item[4] for item in sortable]
    upcoming_groups = []
    for upcoming_date in sorted(upcoming)[:3]:
        entries = sorted(
            upcoming[upcoming_date],
            key=lambda entry: (
                0 if entry["scheduled"] else 1,
                entry["name"].casefold(),
            ),
        )
        upcoming_groups.append(
            {
                "date": upcoming_date.isoformat(),
                "entries": entries,
            }
        )
    return {
        "today": today.isoformat(),
        "tasks": tasks,
        "order": order,
        "upcoming": upcoming_groups,
    }


async def target_rhythms_display_calendar_and_responsive(base_url):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            context = await browser.new_context(viewport={"width": 1280, "height": 800})
            page = await context.new_page()
            page.set_default_timeout(10000)
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            await _signup_rhythm_user(page, base_url, "rhythm-display-e2e")
            data = await sync_to_async(_create_target_rhythm_display_data)(
                "rhythm-display-e2e"
            )
            tasks = data["tasks"]
            today = date.fromisoformat(data["today"])

            async def card_for(key):
                task = tasks[key]
                return page.get_by_role("article", name=task["name"], exact=True)

            await page.goto(f"{base_url}/")
            await expect(
                page.locator(".page-context-header .context-note")
            ).to_have_text("Suggested dates are estimates, not deadlines.")
            assert (
                await page.locator("body").inner_text()
            ).count("Suggested dates are estimates, not deadlines.") == 1
            for key in (
                "daily",
                "weekly_single",
                "weekly_multi",
                "monthly_day",
                "monthly_last",
                "custom",
                "no_target",
                "long_name",
                "unlogged",
                "next_date",
            ):
                task = tasks[key]
                card = await card_for(key)
                if key == "next_date":
                    await expect(card).to_contain_text("Next date set each time")
                    next_label = _date_label(date.fromisoformat(task["next_date"]))
                    await expect(card).to_contain_text(f"Next date: {next_label}")
                    await expect(card.locator(".date-chip.is-scheduled")).to_be_visible()
                    await expect(card.locator(".date-chip.is-suggested")).to_have_count(0)
                    await expect(card).not_to_contain_text("Target:")
                    continue
                if key == "no_target":
                    await expect(card).to_contain_text("No target interval")
                    await expect(card).not_to_contain_text("Target:")
                else:
                    await expect(card).to_contain_text(f"Target: {task['label']}")
                if task["expected"]:
                    expected_label = _date_label(date.fromisoformat(task["expected"]))
                    await expect(card).to_contain_text(f"Suggested: {expected_label}")
                    await expect(card.locator(".date-chip.is-suggested")).to_be_visible()
                else:
                    await expect(card.locator(".date-chip.is-suggested")).to_have_count(0)
            card_titles = [
                text.strip()
                for text in await page.locator(".task-card-title").all_inner_texts()
            ]
            assert card_titles == data["order"], (card_titles, data["order"])

            # Detail surfaces: summary Target, footnote, unlogged helper and rhythm strip.
            for key in (
                "daily",
                "weekly_single",
                "weekly_multi",
                "monthly_day",
                "monthly_last",
                "custom",
                "no_target",
                "unlogged",
                "next_date",
            ):
                task = tasks[key]
                await page.goto(f"{base_url}/tasks/{task['id']}/")
                summary = page.locator(".task-summary")
                if key == "next_date":
                    await expect(summary).to_contain_text("Schedule")
                    await expect(summary).to_contain_text(
                        "Next date set after each completion"
                    )
                    await expect(summary).to_contain_text(
                        _date_label(date.fromisoformat(task["next_date"]))
                    )
                    await expect(page.locator(".summary-footnote")).to_have_count(0)
                    await expect(page.get_by_text("Suggested next date")).to_have_count(0)
                    continue
                await expect(summary).to_contain_text(task["label"])
                if task["expected"]:
                    expected_label = _date_label(date.fromisoformat(task["expected"]))
                    await expect(summary).to_contain_text("Suggested next date")
                    await expect(summary).to_contain_text(expected_label)
                    await expect(page.locator(".summary-footnote")).to_have_text(
                        "Suggested dates are estimates from last completion and target rhythm, not deadlines."
                    )
                else:
                    await expect(summary).to_contain_text("No next date set")
                    await expect(page.locator(".summary-footnote")).to_have_count(0)
                if key == "unlogged":
                    await expect(summary).to_contain_text(
                        "Appears after first completion"
                    )
                if key == "daily":
                    await expect(page.locator(".rhythm-header")).to_contain_text(
                        "Target: Every day"
                    )
                    await expect(page.locator("#rhythm-summary")).to_contain_text(
                        "target: Every day"
                    )
                    await page.locator(".rhythm-table-disclosure summary").click()
                    await expect(
                        page.locator(".rhythm-table th", has_text="Compared to target")
                    ).to_have_count(1)
                if key == "weekly_multi":
                    await expect(page.locator(".rhythm-header")).to_contain_text(
                        "Target: Weekly on Mon, Wed, Fri"
                    )
                    await expect(page.locator("#rhythm-summary")).to_contain_text(
                        "target: Weekly on Mon, Wed, Fri"
                    )
                    await page.locator(".rhythm-table-disclosure summary").click()
                    await expect(
                        page.locator(".rhythm-table th", has_text="Compared to target")
                    ).to_have_count(0)
                if key == "monthly_last":
                    await expect(page.locator(".rhythm-header")).to_contain_text(
                        "Target: Monthly on last day"
                    )
                    await expect(page.locator("#rhythm-summary")).to_contain_text(
                        "target: Monthly on last day"
                    )
                    await page.locator(".rhythm-table-disclosure summary").click()
                    await expect(
                        page.locator(".rhythm-table th", has_text="Compared to target")
                    ).to_have_count(0)

            archived = tasks["archived"]
            await page.goto(f"{base_url}/tasks/{archived['id']}/")
            await expect(page.locator(".tag-archived")).to_be_visible()
            await expect(page.locator(".task-summary")).to_contain_text("Status")
            await expect(page.locator(".task-summary")).to_contain_text(
                "No upcoming dates"
            )
            await expect(page.locator(".summary-footnote")).to_have_count(0)
            await expect(page.get_by_text("Suggested next date")).to_have_count(0)

            # Calendar: upcoming, undated, disclaimer and per-rhythm grid entries.
            await page.goto(f"{base_url}/calendar/")
            await expect(page.locator(".next-dates-note")).to_have_text(
                "Estimates from last completion and target rhythm, plus recorded next dates."
            )
            assert (
                await page.locator("body").inner_text()
            ).count("Suggested dates are estimates, not deadlines.") == 1
            upcoming_section = page.locator(".next-dates")
            await expect(upcoming_section).to_be_visible()
            for group in data["upcoming"]:
                group_date = date.fromisoformat(group["date"])
                await expect(
                    upcoming_section.locator(
                        f'time[datetime="{group["date"]}"]'
                    )
                ).to_have_count(1)
                for entry in group["entries"]:
                    item = upcoming_section.locator(
                        ".next-date-card > ul > li", has_text=entry["name"]
                    ).first
                    await expect(item).to_contain_text(entry["kind_label"])
            await expect(upcoming_section).not_to_contain_text(archived["name"])
            undated = page.locator(".undated-section")
            await expect(undated).to_contain_text(tasks["no_target"]["name"])
            await expect(undated).to_contain_text(tasks["unlogged"]["name"])
            await expect(undated).not_to_contain_text(archived["name"])

            months = {}
            for key in (
                "daily",
                "weekly_single",
                "weekly_multi",
                "monthly_day",
                "monthly_last",
                "custom",
            ):
                expected = date.fromisoformat(tasks[key]["expected"])
                months.setdefault((expected.year, expected.month), []).append(key)
            next_month_date = date.fromisoformat(tasks["next_date"]["next_date"])
            months.setdefault((next_month_date.year, next_month_date.month), []).append(
                "next_date"
            )
            for (year, month), keys in months.items():
                await page.goto(
                    f"{base_url}/calendar/?month={year:04d}-{month:02d}"
                )
                for key in keys:
                    task = tasks[key]
                    if key == "next_date":
                        entry = page.locator(
                            ".calendar-entry.is-scheduled", has_text=task["name"]
                        )
                    else:
                        entry = page.locator(
                            ".calendar-entry.is-suggested", has_text=task["name"]
                        )
                    await expect(entry.first).to_be_visible()
            archived_suggested = page.locator(
                ".calendar-entry.is-suggested", has_text=archived["name"]
            )
            await expect(archived_suggested).to_have_count(0)
            no_target_current = page.locator(
                ".calendar-entry.is-suggested", has_text=tasks["no_target"]["name"]
            )
            await expect(no_target_current).to_have_count(0)

            # Responsive and both theme sweep across rhythm display surfaces.
            routes = [
                f"{base_url}/",
                f"{base_url}/calendar/",
                f"{base_url}/tasks/{tasks['weekly_multi']['id']}/",
            ]
            await page.goto(f"{base_url}/")
            for theme in ("light", "dark"):
                await page.evaluate(
                    "(theme) => localStorage.setItem('homecycle_theme_v1', theme)",
                    theme,
                )
                for width, height in (
                    (1280, 800),
                    (768, 1024),
                    (390, 844),
                    (320, 700),
                ):
                    for zoom in ((100, 200) if width in (390, 320) else (100,)):
                        for route in routes:
                            await page.set_viewport_size(
                                {"width": width, "height": height}
                            )
                            await page.goto(route)
                            if zoom == 200:
                                await page.evaluate(
                                    "() => { document.documentElement.style.fontSize = '200%'; }"
                                )
                            await expect(page.locator("html")).to_have_attribute(
                                "data-theme", theme
                            )
                            overflow = await page.evaluate(
                                "document.documentElement.scrollWidth - window.innerWidth"
                            )
                            assert overflow <= 1, (theme, width, zoom, route, overflow)
                            if route == f"{base_url}/" and width == 320 and zoom == 200:
                                long_card = page.get_by_role(
                                    "article",
                                    name=tasks["long_name"]["name"],
                                    exact=True,
                                )
                                assert await long_card.evaluate(
                                    "(el) => el.scrollWidth <= el.clientWidth + 1"
                                )
            assert page_errors == [], page_errors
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

    def test_calendar_encoding_current_month_and_mobile_today(self):
        async_to_sync(calendar_encoding_current_month_and_mobile_today)(
            self.live_server_url
        )

    def test_tablet_768_header_and_filter_disclosure(self):
        async_to_sync(tablet_768_header_and_filter_disclosure)(
            self.live_server_url
        )

    def test_form_errors_and_status_pages(self):
        async_to_sync(form_errors_and_status_pages)(self.live_server_url)

    def test_members_status_pills_and_revoke_aria(self):
        async_to_sync(members_status_pills_and_revoke_aria)(
            self.live_server_url
        )

    def test_mobile_flex_basis_gap_regression(self):
        async_to_sync(mobile_flex_basis_gap_regression)(self.live_server_url)

    def test_text_resize_200_percent_all_major_pages(self):
        async_to_sync(text_resize_200_percent_all_major_pages)(
            self.live_server_url
        )

    def test_coarse_pointer_task_title_target(self):
        async_to_sync(coarse_pointer_task_title_target)(self.live_server_url)

    def test_completion_notes_create_edit_undo_and_calendar_indicator(self):
        async_to_sync(
            completion_notes_create_edit_undo_and_calendar_indicator
        )(self.live_server_url)

    def test_completion_notes_long_wrapping_mobile_and_200_percent(self):
        async_to_sync(
            completion_notes_long_wrapping_mobile_and_200_percent
        )(self.live_server_url)

    def test_next_date_scheduling_create_log_edit_undo_and_calendar(self):
        async_to_sync(next_date_scheduling_create_log_edit_undo_and_calendar)(
            self.live_server_url
        )

    def test_next_date_scheduling_mobile_and_200_percent_resize(self):
        async_to_sync(next_date_scheduling_mobile_and_200_percent_resize)(
            self.live_server_url
        )

    def test_task_detail_design_overhaul_responsive_and_accessible(self):
        async_to_sync(task_detail_design_overhaul_responsive_and_accessible)(
            self.live_server_url
        )

    def test_care_tasks_landing_redesign_responsive_and_accessible(self):
        async_to_sync(care_tasks_landing_redesign_responsive_and_accessible)(
            self.live_server_url
        )

    def test_care_tasks_two_zone_rows_across_breakpoints(self):
        async_to_sync(care_tasks_two_zone_rows_across_breakpoints)(
            self.live_server_url
        )

    def test_mobile_nav_reflow_at_390_200_percent(self):
        async_to_sync(mobile_nav_reflow_at_390_200_percent)(
            self.live_server_url
        )

    def test_top_level_header_dedup_font_and_focus_visibility(self):
        async_to_sync(top_level_header_dedup_font_and_focus_visibility)(
            self.live_server_url
        )

    def test_long_unbroken_task_names_fit_card_surfaces(self):
        async_to_sync(long_unbroken_task_names_fit_card_surfaces)(
            self.live_server_url
        )

    def test_rhythm_separators_stay_attached_across_breakpoints(self):
        async_to_sync(rhythm_separators_stay_attached_across_breakpoints)(
            self.live_server_url
        )

    def test_appearance_settings_theme_engine(self):
        async_to_sync(appearance_settings_theme_engine)(self.live_server_url)

    def test_appearance_offline_theme_cache(self):
        async_to_sync(appearance_offline_theme_cache)(self.live_server_url)

    def test_appearance_dark_light_responsive_sweep(self):
        async_to_sync(appearance_dark_light_responsive_sweep)(self.live_server_url)

    def test_target_rhythms_form_ux_validation_and_responsive(self):
        async_to_sync(target_rhythms_form_ux_validation_and_responsive)(
            self.live_server_url
        )

    def test_target_rhythms_display_calendar_and_responsive(self):
        async_to_sync(target_rhythms_display_calendar_and_responsive)(
            self.live_server_url
        )
