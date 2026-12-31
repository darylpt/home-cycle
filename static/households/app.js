(() => {
    if ("serviceWorker" in navigator) {
        window.addEventListener("load", async () => {
            try {
                if (navigator.serviceWorker.getRegistrations) {
                    const registrations =
                        await navigator.serviceWorker.getRegistrations();
                    await Promise.all(
                        registrations
                            .filter((registration) =>
                                new URL(registration.scope).pathname.startsWith(
                                    "/static/households/"
                                )
                            )
                            .map((registration) => registration.unregister())
                    );
                }
            } catch (error) {
                // Ignore legacy cleanup errors and still try registering.
            }
            try {
                await navigator.serviceWorker.register("/service-worker.js", {
                    scope: "/",
                });
            } catch (error) {
                // Registration is best effort; the app still works online.
            }
        });
    }

    document.addEventListener("submit", (event) => {
        const form = event.target.closest("form[data-confirm]");
        if (form && !window.confirm(form.dataset.confirm)) {
            event.preventDefault();
        }
    });

    const taskForm = document.querySelector("[data-task-form]");
    if (taskForm) {
        const intervalField = taskForm.querySelector(
            "[data-interval-only-field]"
        );
        const rhythmPanels = Array.from(
            taskForm.querySelectorAll("[data-rhythm-panel]")
        );
        const syncTargetRhythm = () => {
            if (intervalField && intervalField.hidden) {
                return;
            }
            const selected = taskForm.querySelector(
                'input[name="target_rhythm"]:checked'
            );
            const selectedValue = selected ? selected.value : "";
            rhythmPanels.forEach((panel) => {
                const active = Boolean(
                    selectedValue &&
                        panel.dataset.rhythmPanel === selectedValue
                );
                panel.hidden = !active;
                panel
                    .querySelectorAll("input, select")
                    .forEach((element) => {
                        element.disabled = !active;
                    });
            });
        };
        const syncSchedulingMode = () => {
            const selected = taskForm.querySelector(
                'input[name="scheduling_mode"]:checked'
            );
            const isNextDate = Boolean(
                selected && selected.value === "next_date"
            );
            if (intervalField) {
                intervalField.hidden = isNextDate;
                intervalField
                    .querySelectorAll("input, select")
                    .forEach((element) => {
                        element.disabled = isNextDate;
                    });
            }
            if (isNextDate) {
                rhythmPanels.forEach((panel) => {
                    panel.hidden = true;
                    panel
                        .querySelectorAll("input, select")
                        .forEach((element) => {
                            element.disabled = true;
                        });
                });
            } else {
                if (intervalField) {
                    intervalField
                        .querySelectorAll('input[name="target_rhythm"]')
                        .forEach((element) => {
                            element.disabled = false;
                        });
                }
                syncTargetRhythm();
            }
        };
        taskForm.addEventListener("change", (event) => {
            if (!event.target.matches) {
                return;
            }
            if (event.target.matches('input[name="scheduling_mode"]')) {
                syncSchedulingMode();
            } else if (
                event.target.matches('input[name="target_rhythm"]')
            ) {
                syncTargetRhythm();
            }
        });
        syncSchedulingMode();
    }

    let firstInvalid = null;
    for (const candidate of document.querySelectorAll(
        '.field [aria-invalid="true"]'
    )) {
        if (candidate.closest("[hidden]")) {
            continue;
        }
        if (candidate.disabled) {
            continue;
        }
        let target = null;
        if (candidate.matches('[role="radiogroup"]')) {
            target = candidate.querySelector(
                'input[type="radio"]:not(:disabled)'
            );
        } else if (candidate.matches(".weekday-chips")) {
            target = candidate.querySelector(
                'input[type="checkbox"]:not(:disabled)'
            );
        } else if (candidate.matches("input, select, textarea")) {
            target = candidate;
        } else {
            target =
                candidate.querySelector(
                    'input:not(:disabled), select:not(:disabled), textarea:not(:disabled)'
                ) || candidate;
        }
        if (target) {
            firstInvalid = target;
            break;
        }
    }
    if (firstInvalid) {
        firstInvalid.focus();
    } else {
        const formErrors = document.querySelector(
            '.form-errors[role="alert"], .form-errors'
        );
        if (formErrors) {
            formErrors.focus();
        } else {
            const messages = document.querySelector(".messages");
            if (messages) {
                messages.focus();
            }
        }
    }

    const themeSettings = document.querySelector("[data-theme-settings]");
    if (themeSettings && window.HomeCycleTheme) {
        const theme = window.HomeCycleTheme;
        const status = themeSettings.querySelector("[data-theme-status]");
        const renderStatus = (preference, effective) => {
            if (preference === "system") {
                return effective === "dark"
                    ? "Following your device setting (currently Dark)."
                    : "Following your device setting (currently Light).";
            }
            if (preference === "light") {
                return "Showing Light appearance on this device.";
            }
            return "Showing Dark appearance on this device.";
        };
        const syncSettingsUI = ({ preference, effective }) => {
            const input = themeSettings.querySelector(
                `input[name="appearance"][value="${preference}"]`
            );
            if (input) {
                input.checked = true;
            }
            if (status) {
                status.textContent = renderStatus(preference, effective);
            }
        };
        syncSettingsUI({
            preference: theme.getPreference(),
            effective: theme.getEffectiveTheme(),
        });
        themeSettings.addEventListener("change", (event) => {
            if (
                event.target.matches &&
                event.target.matches('input[name="appearance"]')
            ) {
                theme.setPreference(event.target.value);
            }
        });
        theme.subscribe(syncSettingsUI);
    }

    const offlineState = document.querySelector("[data-offline-state]");
    if (offlineState) {
        const offlineStatus = document.querySelector("[data-offline-status]");
        const announceOffline = (text) => {
            if (offlineStatus) {
                offlineStatus.textContent = text;
            }
        };
        const retry = () => {
            if (!navigator.onLine) {
                announceOffline("Still offline. Reconnect and try again.");
                return;
            }
            if (window.location.pathname === "/offline/") {
                window.location.assign("/");
            } else {
                window.location.reload();
            }
        };
        const retryButton = document.querySelector("[data-offline-retry]");
        if (retryButton) {
            retryButton.addEventListener("click", retry);
        }
        window.addEventListener("online", retry);
    }

    const filters = document.querySelector("[data-calendar-filters]");
    if (filters && window.matchMedia) {
        const mediaQuery = window.matchMedia("(max-width: 60em)");
        const filterActive = filters.dataset.filterActive === "true";
        const syncFilters = () => {
            filters.open = !mediaQuery.matches || filterActive;
        };
        syncFilters();
        if (mediaQuery.addEventListener) {
            mediaQuery.addEventListener("change", syncFilters);
        } else if (mediaQuery.addListener) {
            mediaQuery.addListener(syncFilters);
        }
    }

    document.addEventListener("click", (event) => {
        const button = event.target.closest("[data-copy-invite]");
        if (!button) {
            return;
        }
        const section = button.closest(".invite-link");
        const input = section && section.querySelector("[data-invite-url]");
        const status = section && section.querySelector("[data-copy-status]");
        if (!input) {
            return;
        }
        const announce = (text) => {
            if (status) {
                status.textContent = text;
            }
        };
        const selectAndCopy = () => {
            input.focus();
            input.select();
            let copied = false;
            try {
                copied = document.execCommand("copy");
            } catch (error) {
                copied = false;
            }
            announce(
                copied
                    ? "Link copied."
                    : "Copy failed. Select the link and copy it manually."
            );
        };
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard
                .writeText(input.value)
                .then(() => announce("Link copied."))
                .catch(selectAndCopy);
        } else {
            selectAndCopy();
        }
    });

    document.addEventListener("click", (event) => {
        const closeButton = event.target.closest("[data-close-details]");
        if (!closeButton) {
            return;
        }
        const details = closeButton.closest("details");
        if (!details) {
            return;
        }
        event.preventDefault();
        details.open = false;
        const summary = details.querySelector("summary");
        if (summary) {
            summary.focus();
        }
    });

    document.addEventListener("keydown", (event) => {
        if (event.key !== "Escape") {
            return;
        }
        const active = document.activeElement;
        const details =
            active && active.closest && active.closest("details.archive-confirm[open]");
        if (!details) {
            return;
        }
        event.preventDefault();
        details.open = false;
        const summary = details.querySelector("summary");
        if (summary) {
            summary.focus();
        }
    });
})();
